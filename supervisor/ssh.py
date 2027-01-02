"""The hosts an instance may reach over SSH. Stdlib only, through /usr/bin/ssh.

An instance never connects itself and never sees a key: the broker runs one command, or copies one file, on a host the
operator added for that instance in Access. Each host has a key pair of its own for that instance, and the host key the
operator confirmed is the only one accepted. The operator's own ~/.ssh (config, keys, agent) is never used.

A host's `mode` is `ask` (each command waits for the operator's Run on a card, ssh_card.py) or `free`. What an instance
may do on the host is what the host lets that user do: nothing here judges a command.

  hosts(name)                      the grants, as stored
  scan(host, port)                 the key a host shows now
  add / remove / set_mode / trust  the operator's changes
  test(name, id)                   connect once, run `true`
  execute(name, grant, ...)        run one command; a revoke stops it
  put_command / get_command        the remote side of a file copy
  runs(name, id)                   the log
  shown(name)                      what the apps draw (docs/app-api.md §18.6.4)
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import core, jsonl

SSH, KEYGEN, KEYSCAN = "/usr/bin/ssh", "/usr/bin/ssh-keygen", "/usr/bin/ssh-keyscan"
MODES = ("ask", "free")
KEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")  # preferred first
ID_RE = re.compile(r"h-[0-9a-f]{8}")
USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@+-]{0,63}")
HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?)*\.?")
LABEL_MAX = 60
HOSTS_MAX = 50
COMMAND_MAX = 4_000
INPUT_MAX = 100_000
OUTPUT_MAX = 2_000_000
FILE_MAX = 50_000_000
CONNECT_S = 15
RUN_TIMEOUT_S = 90       # the instance's tool runner gives a supervisor call 120 s: it hears why before that
SYSTEM_KEYS = Path("/etc/ssh")
_SSH_FAILED = 255        # ssh's own exit code when it could not connect or log in; a remote command may also use it


class Refused(ValueError):
    """Not done: the message says why, for the operator or the instance."""


@dataclass
class Result:
    code: int | None         # None: stopped here, so what it did on the host is unknown
    out: bytes
    err: bytes
    seconds: float
    stopped: str = ""        # why it was stopped: timeout, output, revoked


# -- what the operator typed -------------------------------------------------------------------------------------------
def check_label(value) -> str:
    label = " ".join(str(value).split()) if isinstance(value, str) else ""
    if not 1 <= len(label) <= LABEL_MAX or not label.isprintable() or ID_RE.fullmatch(label):
        raise Refused(f"a host's name is 1 to {LABEL_MAX} characters, and not another host's id")
    return label


def check_host(value) -> str:
    host = value.strip().removeprefix("[").removesuffix("]") if isinstance(value, str) else ""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if len(host) > 253 or not HOST_RE.fullmatch(host):
        raise Refused("the address is a host name or an IP address, without a user or a port")
    return host.removesuffix(".").lower()


def check_port(value) -> int:
    if type(value) is not int or not 0 < value < 65536:
        raise Refused("the port is a number from 1 to 65535")
    return value


def check_user(value) -> str:
    if not isinstance(value, str) or not USER_RE.fullmatch(value):
        raise Refused("the user is a login name on the host")
    return value


def check_host_key(value) -> str:
    """"<type> <base64>", the type inside the blob being the one named."""
    parts = value.split() if isinstance(value, str) else []
    if len(parts) == 2 and parts[0] in KEY_TYPES:
        try:
            blob = base64.b64decode(parts[1], validate=True)
        except (binascii.Error, ValueError):
            blob = b""
        kind = parts[0].encode()
        if blob.startswith(len(kind).to_bytes(4, "big") + kind) and len(blob) > len(kind) + 4:
            return " ".join(parts)
    raise Refused("not a host key: scan the host again")


def fingerprint(key: str) -> str:
    """As `ssh-keygen -l` prints it."""
    digest = hashlib.sha256(base64.b64decode(key.split()[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def _refuse_this_mac(host: str, key: str = "") -> None:
    """SHAFT's own Mac is never a host: a shell there would reach every instance's keys and the supervisor itself. By
    address, and by host key for a name that leads here another way (a port forwarded back, a DNS name)."""
    why = "this is the Mac SHAFT runs on: an instance never gets a shell here"
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        found = set()         # ssh says it in its own words
    for address in found:
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip.is_loopback or ip.is_unspecified or (getattr(ip, "ipv4_mapped", None) or ip).is_loopback:
            raise Refused(why)
        with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as probe:
            with contextlib.suppress(OSError):
                probe.bind((address, 0))     # only an address of this Mac can be bound
                raise Refused(why)
    if key:
        for path in SYSTEM_KEYS.glob("ssh_host_*_key.pub"):
            with contextlib.suppress(OSError, UnicodeError):
                if path.read_text().split()[:2] == key.split():
                    raise Refused(why)


# -- the grants --------------------------------------------------------------------------------------------------------
def _rows(raw) -> list[dict]:
    """The stored grants that are whole; one that is not is no grant."""
    out: dict[str, dict] = {}
    for g in raw if isinstance(raw, list) else []:
        try:
            if ID_RE.fullmatch(g["id"]) and g["mode"] in MODES:
                out[g["id"]] = {"id": g["id"], "label": check_label(g["label"]), "host": check_host(g["host"]),
                                "port": check_port(g["port"]), "user": check_user(g["user"]), "mode": g["mode"],
                                "host_key": check_host_key(g["host_key"]), "public": str(g["public"]),
                                "changed": g.get("changed") is True, "tested": g.get("tested"),
                                "problem": g.get("problem")}
        except (KeyError, TypeError, Refused):
            continue
    return list(out.values())


def hosts(name: str) -> list[dict]:
    return _rows(core._tool_settings(name).get("ssh"))


def _change(name: str, change) -> list[dict]:
    """Replace the grants by change(current), read and written under the settings' lock."""
    result: list[dict] = []

    def edit(data: dict) -> None:
        nonlocal result
        result = _rows(change(_rows(data.get("ssh"))))
        data["ssh"] = result or None
    core._modify_tool_settings(name, edit)
    return result


def get(name: str, ident: str) -> dict:
    found = next((g for g in hosts(name) if g["id"] == ident), None)
    if found is None:
        raise LookupError("no such SSH host")
    return found


def _update(name: str, ident: str, **fields) -> dict:
    def change(rows: list[dict]) -> list[dict]:
        if not any(g["id"] == ident for g in rows):
            raise LookupError("no such SSH host")
        return [{**g, **fields} if g["id"] == ident else g for g in rows]
    return next(g for g in _change(name, change) if g["id"] == ident)


def resolve(name: str, what) -> dict:
    """The host an instance names, by its label (in any case) or its id."""
    rows, what = hosts(name), str(what or "").strip()
    found = [g for g in rows if what == g["id"] or what.casefold() == g["label"].casefold()]
    if len(found) != 1:
        raise PermissionError(f"SSH host {what[:80]!r} is not granted to you; yours: "
                              + (", ".join(g["label"] for g in rows) or "none"))
    return found[0]


def keys_dir(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    return core.SUP_DIR / "ssh-keys" / name


def _env() -> dict[str, str]:
    """Only what ssh needs: never the supervisor's environment, nor the operator's agent (SSH_AUTH_SOCK)."""
    return {k: v for k, v in os.environ.items() if k in ("HOME", "USER", "LOGNAME", "PATH", "TMPDIR")}


def scan(host, port) -> dict:
    """The key the host shows now, of the kind preferred. Changes nothing."""
    host, port = check_host(host), check_port(port)
    _refuse_this_mac(host)
    try:
        r = subprocess.run([KEYSCAN, "-T", "8", "-p", str(port), "-t", "ed25519,ecdsa,rsa", "--", host],
                           capture_output=True, text=True, errors="replace", timeout=30, env=_env(),
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Refused(f"{host} did not answer on port {port}") from None
    keys = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and not line.startswith("#"):
            with contextlib.suppress(Refused):
                keys[parts[1]] = check_host_key(" ".join(parts[1:]))
    key = next((keys[t] for t in KEY_TYPES if t in keys), None)
    if key is None:
        raise Refused(f"no SSH server answered at {host} on port {port}")
    _refuse_this_mac(host, key)
    return {"host": host, "port": port, "host_key": key, "key_type": key.split()[0], "fingerprint": fingerprint(key)}


def add(name: str, label, host, port, user, host_key) -> dict:
    """A new host, in `ask`, with a new key pair. The operator confirmed `host_key`."""
    row = {"id": f"h-{secrets.token_hex(4)}", "label": check_label(label), "host": check_host(host),
           "port": check_port(port), "user": check_user(user), "mode": "ask", "host_key": check_host_key(host_key)}
    _refuse_this_mac(row["host"], row["host_key"])
    folder = keys_dir(name) / row["id"]
    folder.mkdir(parents=True, mode=0o700)
    try:
        subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", f"shaft-{name}-{row['id']}", "-f",
                        str(folder / "key")], check=True, capture_output=True, timeout=30, env=_env(),
                       stdin=subprocess.DEVNULL)
        row["public"] = (folder / "key.pub").read_text().strip()

        def change(rows: list[dict]) -> list[dict]:
            if any(g["label"].casefold() == row["label"].casefold() for g in rows):
                raise Refused(f"{name} already has a host named {row['label']}")
            if len(rows) >= HOSTS_MAX:
                raise Refused(f"at most {HOSTS_MAX} hosts for one instance")
            return [*rows, row]
        _change(name, change)
    except BaseException as e:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(e, subprocess.SubprocessError):
            raise Refused("the key pair could not be made") from None
        raise
    return get(name, row["id"])


def remove(name: str, ident: str) -> dict:
    """The grant first: whatever runs there now stops at its next look (execute). Then the key. Asked again after a
    deletion that failed, it still deletes the key."""
    folder = keys_dir(name) / ident
    try:
        row = get(name, ident)
    except LookupError:
        if ID_RE.fullmatch(ident) and folder.is_dir():
            shutil.rmtree(folder)
        raise
    _end_allowances(name, ident)
    _change(name, lambda rows: [g for g in rows if g["id"] != ident])
    shutil.rmtree(folder)
    return row


def _end_allowances(name: str, ident: str) -> None:
    from . import allowances
    allowances.keep_access(name, "ssh", {g["id"] for g in hosts(name)} - {ident})


def set_mode(name: str, ident: str, mode) -> dict:
    if mode not in MODES:
        raise Refused("mode is ask or free")
    return _update(name, ident, mode=mode)


def trust(name: str, ident: str, host_key) -> dict:
    row = get(name, ident)
    key = check_host_key(host_key)
    _refuse_this_mac(row["host"], key)
    if key != row["host_key"]:
        _end_allowances(name, ident)
    return _update(name, ident, host_key=key, changed=False, tested=None, problem=None)


# -- running -----------------------------------------------------------------------------------------------------------
def _command_line(name: str, grant: dict, command: str) -> list[str]:
    folder = keys_dir(name) / grant["id"]
    known = folder / "known_hosts"
    line = f"{grant['id']} {grant['host_key']}\n"
    if not known.exists() or known.read_text() != line:
        tmp = folder / f"known_hosts.{secrets.token_hex(4)}"
        tmp.write_text(line)
        os.replace(tmp, known)
    kind = grant["host_key"].split()[0]
    options = {
        "BatchMode": "yes", "IdentitiesOnly": "yes", "IdentityAgent": "none", "PreferredAuthentications": "publickey",
        "StrictHostKeyChecking": "yes", "UserKnownHostsFile": f'"{known}"', "GlobalKnownHostsFile": "/dev/null",
        "HostKeyAlias": grant["id"], "CheckHostIP": "no", "UpdateHostKeys": "no", "VerifyHostKeyDNS": "no",
        "HostKeyAlgorithms": "rsa-sha2-512,rsa-sha2-256" if kind == "ssh-rsa" else kind,
        "ForwardAgent": "no", "ForwardX11": "no", "ClearAllForwardings": "yes", "Tunnel": "no",
        "PermitLocalCommand": "no", "ControlMaster": "no", "ControlPath": "none", "ConnectTimeout": str(CONNECT_S),
        "ServerAliveInterval": "10", "ServerAliveCountMax": "3", "LogLevel": "ERROR"}
    return [SSH, "-F", "/dev/null", "-T", "-i", str(folder / "key"), "-p", str(grant["port"]), "-l", grant["user"],
            *(part for k, v in options.items() for part in ("-o", f"{k}={v}")), "--", grant["host"], command]


def _held(name: str, grant: dict) -> bool:
    """The grant is still this one: not removed, nor waiting for the operator to trust another key."""
    return any(g["id"] == grant["id"] and g["host_key"] == grant["host_key"] and not g["changed"] for g in hosts(name))


def execute(name: str, grant: dict, command: str, stdin: bytes = b"", timeout: float | None = None,
            output_max: int = OUTPUT_MAX, going=contextlib.nullcontext) -> Result:
    """Run `command` once on the host. `going(ssh's process)`: held while it runs (Broker._goes_on). Raises Refused when nothing ran there (no grant, no connection, no login)."""
    timeout = RUN_TIMEOUT_S if timeout is None else timeout
    if not _held(name, grant):
        raise Refused(f"{grant['label']} is no longer granted, or its host key changed")
    _refuse_this_mac(grant["host"])
    started = time.monotonic()
    proc = subprocess.Popen(_command_line(name, grant, command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=_env(), start_new_session=True)
    out, err, over = bytearray(), bytearray(), threading.Event()

    def read(stream, into: bytearray) -> None:
        with contextlib.suppress(OSError, ValueError):
            while data := stream.read1(65536):
                room = output_max - len(into)
                into += data[:room]
                if len(data) > room:
                    over.set()

    def write() -> None:
        with contextlib.suppress(OSError, ValueError):   # a command that reads no input closes it
            proc.stdin.write(stdin)
        with contextlib.suppress(OSError, ValueError):
            proc.stdin.close()

    threads = [threading.Thread(target=read, args=(proc.stdout, out), daemon=True),
               threading.Thread(target=read, args=(proc.stderr, err), daemon=True),
               threading.Thread(target=write, daemon=True)]
    stopped, looked = "", started

    def end() -> None:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    try:
        with going(proc):
            try:
                for t in threads:
                    t.start()
                while True:
                    try:
                        proc.wait(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        now = time.monotonic()
                        if over.is_set():
                            stopped = "output"
                        elif now - started > timeout:
                            stopped = "timeout"
                        elif now - looked > 1:
                            looked = now
                            stopped = "" if _held(name, grant) else "revoked"
                        if stopped:
                            break
            finally:
                end()                            # before `going` ends: that may wait for another call
    finally:
        end()                                    # `going` itself failed
        for t in threads:
            if t.ident:                          # started
                t.join(timeout=5)
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
    if over.is_set():
        stopped = stopped or "output"
    if proc.returncode < 0:                      # ssh itself was ended, not by the above: a service stop
        stopped = stopped or "ended"
    result = Result(None if stopped else proc.returncode, bytes(out), bytes(err), time.monotonic() - started, stopped)
    if result.code == _SSH_FAILED and (why := _not_connected(name, grant, result.err.decode("utf-8", "replace"))):
        raise Refused(why)
    return result


def _not_connected(name: str, grant: dict, said: str) -> str:
    """Why ssh itself failed, or "" when the code may be the command's own."""
    where = f"{grant['label']} ({grant['host']}:{grant['port']})"
    if "Host key verification failed" in said:
        try:       # the command could print those words too: only what the host shows now settles it
            r = scan(grant["host"], grant["port"])
        except Refused:
            return f"{where} did not show the host key the operator confirmed"
        if r["host_key"] != grant["host_key"]:
            _update(name, grant["id"], changed=True)
            return (f"{where} shows another host key than the one the operator confirmed: nothing connects there until "
                    "he reviews it in Access")
        return ""
    for words, why in (("Permission denied", "refused the login: its authorized_keys lacks this key's line, or the user "
                                             "is wrong"),
                       ("Could not resolve", "has a name that does not resolve"),
                       ("Connection refused", "refused the connection: no SSH server on that port"),
                       ("No route to host", "cannot be reached from the SHAFT Mac (off, another network, or macOS's "
                                            "Local Network permission)"),
                       ("Network is unreachable", "cannot be reached from the SHAFT Mac"),
                       ("Connection timed out", "did not answer"), ("Operation timed out", "did not answer")):
        if words in said and re.search(r"(?m)^(ssh: |\S+@\S+: Permission denied|.*port \d+)", said):
            return f"{where} {why}"
    return ""


def test(name: str, ident: str) -> dict:
    """Connect once. The grant as it is afterwards, with what went wrong in `problem`."""
    grant = get(name, ident)
    problem = None
    if grant["changed"]:
        problem = "The host shows another key: review it first."
    else:
        try:
            r = execute(name, grant, "true", timeout=30)
            if r.code != 0:
                said = " ".join(r.err.decode("utf-8", "replace").split())[:300]
                problem = {"timeout": "It did not answer in 30 seconds.",
                           "output": "Connected, but the login itself printed far too much."}.get(r.stopped) or \
                    f"Connected, but the test command ended with {r.code}" + (f": {said}" if said else ".")
        except Refused as e:
            problem = str(e)
    return _update(name, ident, problem=problem,
                   **({} if problem else {"tested": datetime.now().astimezone().isoformat(timespec="seconds")}))


# -- file copies -------------------------------------------------------------------------------------------------------
def remote_path(value) -> str:
    """A path on the host, quoted for its shell: absolute, or relative to the user's home (~/ is dropped)."""
    if not isinstance(value, str) or not value.strip() or len(value) > 1000 or not value.isprintable():
        raise Refused("remote is a file's path on the host, at most 1,000 characters")
    path = value.strip().removeprefix("~/")
    if not path or path.endswith("/") or path.startswith("~"):
        raise Refused("remote is one file's path, absolute or relative to the user's home folder")
    return shlex.quote(path if path.startswith("/") else "./" + path)


def get_command(remote) -> str:
    return f"cat < {remote_path(remote)}"


def put_command(remote, size: int, token: str) -> str:
    """Write beside the file, check that all of it arrived, then put it in place: a lost connection leaves the old one."""
    path, part = remote_path(remote), remote_path(str(remote).strip() + f".shaft-{token}")
    return (f"cat > {part} && [ $(wc -c < {part}) -eq {int(size)} ] && mv -f {part} {path} "
            f"|| {{ rm -f {part}; exit 1; }}")


# -- the log -----------------------------------------------------------------------------------------------------------
def log_path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    return core.SUP_DIR / "ssh" / f"{name}.jsonl"


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))    # commands may hold what only the operator should read
    jsonl.append_locked(path, [json.dumps(row, ensure_ascii=False) + "\n"])


@contextlib.contextmanager
def logged(name: str, grant: dict, what: str, how: str, *, path: Path | None = None, to: str = ""):
    """One run in the log: written before it starts, so a run whose end was lost is still there. The body sets
    `row["result"]`; without one, nothing ran on the host. `path`, `to`: another log of the same shape (mac_commands)."""
    ident, row, path = secrets.token_hex(6), {}, path or log_path(name)
    _append(path, {"run": ident, "ts": datetime.now().isoformat(timespec="seconds"), "id": grant["id"],
                   "label": grant["label"], "to": to or f"{grant['user']}@{grant['host']}:{grant['port']}", "what": what,
                   "how": how})
    try:
        yield row
    finally:
        r: Result | None = row.get("result")
        _append(path, {"run": ident, "end": True, "state": "failed" if r is None else "unknown" if r.code is None
                       else "done", "exit": r.code if r else None, "seconds": round(r.seconds, 1) if r else None})


def runs(name: str, ident: str | None = None, limit: int = 100, *, path: Path | None = None) -> list[dict]:
    """Newest first."""
    out: dict[str, dict] = {}
    for row in jsonl.rows(path or log_path(name)):
        if row.get("end"):
            if row.get("run") in out:
                out[row["run"]].update(state=row["state"], exit=row["exit"], seconds=row["seconds"])
        elif row.get("run"):
            out[row["run"]] = {**row, "state": "running", "exit": None, "seconds": None}
    rows = [r for r in out.values() if ident is None or r["id"] == ident][-limit:][::-1]
    now = datetime.now()
    for r in rows:
        if r["state"] == "running" and (now - datetime.fromisoformat(r["ts"])).total_seconds() > RUN_TIMEOUT_S + 60:
            r["state"] = "unknown"
    return rows


# -- the apps ----------------------------------------------------------------------------------------------------------
def shown(name: str) -> list[dict]:
    return [{"id": g["id"], "label": g["label"], "host": g["host"], "port": g["port"], "user": g["user"],
             "mode": g["mode"], "state": "host_key_changed" if g["changed"] else "ok",
             "key_type": g["host_key"].split()[0], "fingerprint": fingerprint(g["host_key"]),
             # restrict: no terminal, no forwarding of ports, agent or X11, whatever the host allows by default
             "public_key": f"restrict {g['public']}", "tested": g["tested"], "problem": g["problem"]}
            for g in hosts(name)]

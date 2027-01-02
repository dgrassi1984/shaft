"""Commands on another of the operator's Macs, through the SHAFT app there (broker mac_run). Stdlib only.

The app on that Mac decides. It keeps its own record of which instances may run commands and how (`ask`: the operator
presses Run on a card for each one; `free`), and checks every request against it. What is kept here is a copy, used to
offer the tool and to refuse early: it can only be narrower. So nothing here, no other device and no instance can turn
this on or widen it. Anything paired may turn it off.

A request reaches the Mac only as the answer to its own long poll. Each poll carries a fresh nonce, and the request is
signed with it, under a secret the Mac made when the operator turned this on: one that is replayed, altered, or meant for
another Mac is refused there.

  turn_on(device, ...) / narrow(...)    the app on that Mac says what its operator chose there
  turn_off(id)                          any paired device, the CLI
  granted(name)                         the Macs `name` may use now
  work(device, ...) / answer(...)       the app's long poll and its answer
  execute(name, mac, ...)               one command: the Mac runs it, this waits
  forget(name)                          a deleted instance: a new one of that name starts with nothing
  shown(device) / runs(id)              what the apps draw (docs/app-api.md)
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import functools
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import core, hostspool, ssh

MODES = ("ask", "free")
ID_RE = re.compile(r"m-[0-9a-f]{8}")
HEX64 = re.compile(r"[0-9a-f]{64}")
NAME_MAX = 60
COMMAND_MAX, INPUT_MAX = ssh.COMMAND_MAX, ssh.INPUT_MAX
OUTPUT_MAX = 2_000_000          # standard output and error together
BODY_LIMIT = 6_000_000          # both in base64, and the JSON around them
RUN_TIMEOUT_S = ssh.RUN_TIMEOUT_S
PICKUP_S = 10                   # a Mac that is there takes a request at once; one that comes later must not run it
STOPPED = ("timeout", "output", "operator")
IOREG = "/usr/sbin/ioreg"
GONE = ("the Mac stopped answering while this was going on: the command may have run there, so check before you run it "
        "again")
LOST = ("that Mac started the command and could not follow it to its end: it may have run, so check before you run it "
        "again")
_ERRORS = {
    "off": "the operator turned commands off on that Mac: nothing was run",
    "not-allowed": "that Mac does not let you do this: nothing was run",
    "invalid": "that Mac refused the request: nothing was run",
    "busy": "that Mac is running as many commands as it takes at once: nothing was run",
    "failed": "that Mac could not start the command: nothing was run",
}
Refused, Conflict = hostspool.Refused, hostspool.Conflict
_SPOOL = hostspool.Spool("mac-commands-spool", "Mac", GONE)


class Off(Refused):
    """This device has no permission kept here: the app turns itself off."""


class NotTaken(Refused):
    """The Mac never took the command, so it certainly did not run: an approval for it still stands."""


class Unknown(Refused):
    """The Mac took the command, or may have, and did not say how it ended."""


class ThisMac(Refused):
    """The Mac SHAFT runs on is never one of these: a shell there would reach every instance's keys."""


@functools.lru_cache(maxsize=1)
def machine() -> str:
    """This Mac's hardware, as the app names its own: SHA256("shaft-mac:" + IOPlatformUUID). Raises when unreadable."""
    out = subprocess.run([IOREG, "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, timeout=10,
                         check=True, stdin=subprocess.DEVNULL).stdout
    found = re.search(r'"IOPlatformUUID" = "([^"]+)"', out)
    if not found:
        raise Refused("this Mac's hardware id could not be read")
    return hashlib.sha256(f"shaft-mac:{found[1]}".encode()).hexdigest()


# -- the copy of what each Mac allows ----------------------------------------------------------------------------------
def _store() -> Path:
    return core.SUP_DIR / "mac-commands" / "macs.json"


def _valid(device, row) -> bool:
    return isinstance(row, dict) and isinstance(device, str) and bool(
        ID_RE.fullmatch(str(row.get("id"))) and all(isinstance(row.get(k), str) for k in ("name", "epoch", "since")) and HEX64.fullmatch(str(row.get("secret")))
        and HEX64.fullmatch(str(row.get("machine"))) and isinstance(row.get("grants"), dict) and row["grants"]
        and all(isinstance(n, str) and m in MODES for n, m in row["grants"].items()))


def _read() -> dict[str, dict]:
    """By device. What is not whole, a row or the file, is no permission: the Mac is then off, and turned on there again."""
    try:
        data = json.loads(_store().read_text())
    except (OSError, ValueError):
        return {}
    return {d: r for d, r in data.items() if _valid(d, r)} if isinstance(data, dict) else {}


@contextlib.contextmanager
def _rows():
    """The rows under the lock, saved when the body changed them."""
    path = _store()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        rows = _read()
        was = json.dumps(rows)
        yield rows
        if json.dumps(rows) != was:
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as out:
                json.dump(rows, out, indent=1)
            os.replace(tmp, path)


def _here(row: dict) -> bool:
    """This is that Mac (SHAFT moved there since), or that cannot be told."""
    try:
        return row["machine"] == machine()
    except (OSError, subprocess.SubprocessError, Refused):
        return True


def _current() -> dict[str, dict]:
    """The rows that count: of a device still paired, on another Mac than this one."""
    from . import web
    if not (rows := _read()):
        return {}
    paired = web.devices()
    return {d: r for d, r in rows.items() if d in paired and not _here(r)}


def turn_on(device: str, name, mac, secret, grants, ident="", held=None) -> dict:
    """The app on a Mac tells what its operator chose there. Its secret signs what is sent to it from now on.
    An approval given before is for another permission (`epoch`). `ident`: the permission it changes, "" for a new one;
    `held`: what the app had until now. An instance in `held` that is gone here stays gone, whatever was chosen for it, and
    one left as it was keeps at most what it has here: a turn off or a deleted instance that the app has not heard of yet
    is not undone by its next choice, also when a new instance has the name."""
    label = " ".join(name.split()) if isinstance(name, str) else ""
    if not 1 <= len(label) <= NAME_MAX or not label.isprintable():
        raise Refused(f"a Mac's name is 1 to {NAME_MAX} characters")
    if not all(isinstance(v, str) and HEX64.fullmatch(v) for v in (mac, secret)):
        raise Refused("machine and secret are 64 lowercase hexadecimal digits")
    if not isinstance(grants, dict) or not grants or any(m not in MODES for m in grants.values()):
        raise Refused("grants names at least one instance, each ask or free")
    held = {} if held is None else held
    if not isinstance(ident, str) or not isinstance(held, dict) or any(m not in MODES for m in held.values()):
        raise Refused("id is a Mac's id or empty, held what the app had until now, as grants")
    if mac == machine():
        raise ThisMac("This is the Mac SHAFT runs on: an instance never gets a shell here.")
    with _rows() as rows:
        if ident:
            if (had := rows.get(device)) is None or had["id"] != ident:
                raise Off("Commands on this Mac were turned off meanwhile.")
            grants = {n: m for n, m in grants.items() if n not in held or n in had["grants"]}
            grants |= _narrower(had["grants"], {n: m for n, m in grants.items() if held.get(n) == m})
        if unknown := set(grants) - set(core.instance_names()):
            raise Refused(f"no such instance: {sorted(map(str, unknown))[0][:40]}")
        if not grants:
            raise Refused("none of these instances is there any more")
        for other in [d for d, r in rows.items() if d != device and r["machine"] == mac]:
            del rows[other]         # the same Mac, paired again
        taken = {r["name"].casefold() for d, r in rows.items() if d != device}
        shown, n = label, 2
        while shown.casefold() in taken:
            shown, n = f"{label[:NAME_MAX - 4]} {n}", n + 1
        was = rows.get(device, {})
        row = {"id": was.get("id") or f"m-{secrets.token_hex(4)}", "epoch": secrets.token_hex(8),
               "name": shown, "machine": mac, "secret": secret, "grants": dict(grants),
               "since": was.get("since") or datetime.now().astimezone().isoformat(timespec="seconds")}
        rows[device] = row
    _SPOOL.supersede(_host(device))     # the app gave up its poll for this
    return row


def _narrower(had: dict, wanted: dict) -> dict:
    return {n: "ask" if "ask" in (m, wanted[n]) else "free" for n, m in had.items() if n in wanted}


def narrow(device: str, grants) -> dict:
    """The app on a Mac takes something back: what it still allows, never more than is kept here. Said late, after an
    instance was deleted and another made with its name, it gives the new one nothing."""
    if not isinstance(grants, dict) or any(m not in MODES for m in grants.values()):
        raise Refused("grants names instances, each ask or free")
    _own(device)
    with _rows() as rows:
        if (row := rows.get(device)) is None:
            raise Off("Commands on this Mac are off.")
        row["grants"] = _narrower(row["grants"], grants)
        if not row["grants"]:
            del rows[device]
    _SPOOL.supersede(_host(device))
    return row


def turn_off(ident: str) -> dict | None:
    """Off for every instance, from this moment. The Mac learns it from its poll's answer (409 off) and ends what runs:
    a poll that waits now is woken for it."""
    with _rows() as rows:
        device = next((d for d, r in rows.items() if r["id"] == ident), None)
        if device is None:
            return None
        row = rows.pop(device)
    if _live(device):
        with contextlib.suppress(Exception):       # it is off here whatever becomes of this
            _SPOOL.exchange({_host(device): row}, "wake", {}, time.monotonic() + 2, pickup=1)
    return row


def forget(name: str) -> None:
    """`name` was deleted: no Mac keeps it, or one created later with that name would have its permission. The Mac drops
    it too, at its next poll."""
    if not _store().exists():
        return
    with _rows() as rows:
        for device, row in list(rows.items()):
            if row["grants"].pop(name, None) and not row["grants"]:
                del rows[device]


def _host(device: str) -> str:
    """The device's name in the spool. It needs no row: a command that runs when the permission ends still gets its
    answer in."""
    return hashlib.sha256(f"mac:{device}".encode()).hexdigest()[:32]


def _live(device: str) -> bool:
    return _host(device) in _SPOOL.live_in(core.SUP_DIR / _SPOOL.folder, time.time())


def granted(name: str) -> list[dict]:
    """The Macs `name` may run commands on: {id, name, mode, live, epoch}."""
    return [{"id": r["id"], "name": r["name"], "mode": r["grants"][name], "live": _live(d), "epoch": r["epoch"]}
            for d, r in _current().items() if name in r["grants"]]


def resolve(name: str, what) -> dict:
    """The Mac an instance names, by its name (in any case) or its id."""
    rows, what = granted(name), str(what or "").strip()
    found = [g for g in rows if what == g["id"] or what.casefold() == g["name"].casefold()]
    if len(found) != 1:
        raise PermissionError(f"Mac {what[:80]!r} is not open to you; yours: " + (", ".join(g["name"] for g in rows) or "none"))
    return found[0]


def check_there(mac: dict) -> None:
    if not mac["live"]:
        raise Refused(f"{mac['name']} is not connected now (asleep, off, or SHAFT is not open there): nothing was run")


# -- the app on that Mac -----------------------------------------------------------------------------------------------
def _own(device: str) -> dict:
    row = _current().get(device)
    if row is None:
        raise Off("Commands on this Mac are off.")
    return row


def work(device: str, wait: int, nonce) -> dict:
    """{id, grants, request}: the next request for this device's Mac, signed for this poll, waiting up to `wait` seconds.
    Only the device's latest poll takes one: the app gives up a poll whenever its permission changes."""
    if not isinstance(nonce, str) or not HEX64.fullmatch(nonce):
        raise Refused("nonce is 64 lowercase hexadecimal digits")
    _own(device)
    host, request = _host(device), None
    try:
        taken = _SPOOL.work(host, wait, turn=nonce)
    except Conflict:            # its first poll, or the first after a sleep
        _SPOOL.link(host, {})
        taken = _SPOOL.work(host, wait, turn=nonce)
    if taken and taken["op"] == "wake":
        _refuse(host, taken["id"], "off")
    row = _own(device)          # read again: it may have changed while this waited
    if taken and taken["op"] == "run":
        args = taken["args"]
        if args["epoch"] != row["epoch"] or args["instance"] not in row["grants"] \
                or args["how"] == "free" and row["grants"][args["instance"]] != "free":
            _refuse(host, taken["id"], "not-allowed")
        else:
            request = {"op": "run", **{k: args[k] for k in ("instance", "how", "command", "input", "timeout")}}
    answer = {"id": row["id"], "grants": row["grants"], "request": None}
    if request:
        payload = json.dumps({"v": 1, "nonce": nonce, "mac": row["id"], "id": taken["id"], **request}, ensure_ascii=False)
        answer["request"] = {"payload": payload, "mac": hmac.new(bytes.fromhex(row["secret"]), payload.encode(),
                                                                 hashlib.sha256).hexdigest()}
    return answer


def _refuse(host: str, ident: str, error: str) -> None:
    with contextlib.suppress(Conflict):     # who asked is gone
        _SPOOL.answer(host, ident, {"ok": False, "error": error})


def answer(device: str, ident, payload: dict) -> None:
    """What the Mac says of a request it took. Conflict when nobody waits for it."""
    _SPOOL.answer(_host(device), ident, payload)


# -- one command -------------------------------------------------------------------------------------------------------
def check_job(command, text, timeout) -> None:
    if not isinstance(command, str) or not command.strip() or len(command) > COMMAND_MAX or "\0" in command:
        raise ValueError(f"command is one command line, 1 to {COMMAND_MAX:,} characters")
    if not isinstance(text, str) or len(text) > INPUT_MAX:
        raise ValueError(f"input is text, at most {INPUT_MAX:,} characters")
    if type(timeout) is not int or not 1 <= timeout <= RUN_TIMEOUT_S:
        raise ValueError(f"timeout_s is 1 to {RUN_TIMEOUT_S}")


def _blob(value) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (TypeError, ValueError):
        raise Unknown(GONE) from None


def execute(name: str, mac: dict, how: str, command: str, text: str, timeout: int) -> ssh.Result:
    """Run `command` once there. Raises Refused when it did not run, Unknown when that is not known."""
    device, row = next(((d, r) for d, r in _current().items() if r["id"] == mac["id"] and r["epoch"] == mac["epoch"]
                        and name in r["grants"]), (None, None))
    if row is None or how == "free" and row["grants"][name] != "free":
        raise Refused(f"{mac['name']} is no longer open to you for this: nothing was run")
    check_there({**mac, "live": _live(device)})
    host = _host(device)
    said = _SPOOL.exchange({host: row}, "run",
                           {"instance": name, "how": how, "command": command, "input": text, "timeout": timeout,
                            "epoch": mac["epoch"]}, time.monotonic() + PICKUP_S + timeout + 15, pickup=PICKUP_S)[host]
    if said.get("error") == "not-taken":
        raise NotTaken(f"{mac['name']} did not take it (it may have just gone to sleep): nothing was run")
    if not said.get("ok"):
        if said.get("error") in _ERRORS:
            raise Refused(_ERRORS[said["error"]])
        raise Unknown(LOST if said.get("error") == "unknown" else GONE)
    r = said["result"]
    out, err, code, stopped = _blob(r.get("out")), _blob(r.get("err")), r.get("exit"), r.get("stopped") or ""
    seconds = r.get("seconds")
    if len(out) + len(err) > OUTPUT_MAX or stopped and stopped not in STOPPED or type(seconds) not in (int, float) \
            or not 0 <= seconds < math.inf or abs(seconds) > 1e6 or not stopped and type(code) is not int:
        raise Unknown(GONE)
    return ssh.Result(None if stopped else code, out, err, float(seconds), stopped)


# -- the log and the apps ----------------------------------------------------------------------------------------------
def log_path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    return core.SUP_DIR / "mac-commands" / f"{name}.jsonl"


def logged(name: str, mac: dict, what: str, how: str):
    return ssh.logged(name, {"id": mac["id"], "label": mac["name"]}, what, how, path=log_path(name), to=mac["name"])


def runs(ident: str | None = None, name: str | None = None, limit: int = 100) -> list[dict]:
    """Newest first, of one Mac or of all, for one instance or all."""
    rows = [{**r, "instance": n} for n in ([name] if name else core.instance_names())
            for r in ssh.runs(n, ident, limit, path=log_path(n))]
    return sorted(rows, key=lambda r: r["ts"], reverse=True)[:limit]


def shown(device: str = "") -> list[dict]:
    return [{"id": r["id"], "name": r["name"], "live": _live(d), "this": d == device, "grants": r["grants"],
             "since": r["since"]} for d, r in _current().items()]

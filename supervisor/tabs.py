"""The operator's browser tabs, through the SHAFT app's native messaging host."""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import secrets
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import core

LIVE_S = 40
KEEP_S = 120
LOOK_S = 0.1
BODY_LIMIT = 30_000_000
TEXT_MAX = 400_000
ID = re.compile(r"[0-9a-f]{32}", re.IGNORECASE)
HANDLE = re.compile(r"([0-9a-f]{6})/([0-9]{1,16})")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

OFF = "Access to the operator's open tabs is off and the operator can turn it on in Access."
CONVERSATION = "Open browser tabs are restricted to conversation replies unless the operator allows access while the instance works alone."
OFFLINE = "No operator browser is connected, and the operator can connect one with the SHAFT extension."
NEVER = "The operator has blocked this site in the open browser tabs grant."
GONE = "This tab's browser is no longer connected. Ask the operator to reconnect it and list the tabs again."
UNAVAILABLE = "Open browser tabs are unavailable during trial replays and battery exams."
_ERRORS = {
    "no-tab": "This tab is no longer open. List the tabs again.",
    "no-access": "The browser extension needs permission to read this tab.",
    "asleep": "This tab is asleep. The operator can open it and try again.",
    "not-visible": "This tab is not active in its window. The operator can select it and try again.",
    "blocked-download": "The browser could not download the file. The operator can check access in the tab.",
    "too-large": "The browser result is too large to return.",
    "failed": "The browser could not read this tab.",
}


class Refused(ValueError):
    """Invalid input or a browser operation that cannot be carried out."""


class Conflict(Refused):
    """An answer without a matching, outstanding request, or work asked for by a host that is not linked."""


def hostname(value: str) -> str:
    """Canonical spelling of a host in the never list. A URL, port or wildcard is not a host."""
    host = value.strip().rstrip(".")
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        host = ""
    if not host or len(host) > 253 or not all(LABEL.fullmatch(label) for label in host.split(".")):
        raise Refused("Use a host name such as example.com, without a scheme, port or path.")
    return host


def visible(url: str, never: list[str]) -> bool:
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https", "file"):
            return False
        host = hostname(parts.hostname) if parts.hostname else ""
    except (ValueError, TypeError):
        return False
    if not host and parts.scheme != "file":
        return False
    return not any(host == blocked or host.endswith("." + blocked) for blocked in never)


def _blocked(url, never: list[str]) -> bool:
    """Whether an inner frame belongs to a blocked site; about:blank and srcdoc frames are the page's own."""
    return str(url).startswith(("http:", "https:")) and not visible(str(url), never)


def unavailable(grant: dict, talk_id: str | None) -> str:
    if not grant["on"]:
        return OFF
    if not grant["alone"] and not talk_id:
        return CONVERSATION
    return "" if browsers() else OFFLINE


def access(name: str) -> dict:
    return {**core.browser_tabs_settings(name), "linked": browsers()}


@contextmanager
def _locked():
    path = core.SUP_DIR / "browser"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path / ".lock", os.O_CREAT | os.O_RDWR, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield path


def _write(path: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def _sweep(path: Path, now: float) -> None:
    for pattern in ("*.json", ".tmp-*"):
        for file in path.glob(pattern):
            if now - file.stat().st_mtime >= KEEP_S:
                file.unlink()


def _host_path(path: Path, host: str) -> Path:
    return path / f"host-{host}.json"


def _live(path: Path, now: float) -> dict:
    return {file.stem[5:]: row for file in sorted(path.glob("host-*.json"))
            if (row := _read(file)) and now - row["seen"] < LIVE_S}


def link(host: str, browser: str, version: str, all_sites: bool) -> None:
    if not ID.fullmatch(host):
        raise Refused("Use a 32-digit hexadecimal browser host ID.")
    if not all(s.strip() and s.isprintable() and len(s) <= 100 for s in (browser, version)) or type(all_sites) is not bool:
        raise Refused("Link needs a browser name, a version and an all_sites boolean.")
    with _locked() as path:
        now = time.time()
        _sweep(path, now)
        _write(_host_path(path, host.lower()), dict(browser=browser, version=version, all_sites=all_sites, seen=now))


def browsers() -> list[dict]:
    # An unconfigured Access page needs no spool directory.
    if not (core.SUP_DIR / "browser").exists():
        return []
    with _locked() as path:
        now = time.time()
        _sweep(path, now)
        return list(_live(path, now).values())


def work(host: str, wait: int) -> dict | None:
    if not ID.fullmatch(host):
        raise Refused("Use a 32-digit hexadecimal browser host ID.")
    host = host.lower()
    deadline = time.monotonic() + wait
    with _locked() as path:
        now = time.time()
        _sweep(path, now)
        file = _host_path(path, host)
        row = _read(file)
        if not row:   # swept while the Mac slept or the server was down: an empty answer would leave it unlinked for good
            raise Conflict("This browser is not linked. Send its link again.")
        _write(file, {**row, "seen": now})
    while True:
        with _locked() as path:
            now = time.time()
            for file in sorted(path.glob("request-*.json")):
                row = _read(file)
                if row["host"] == host and now < row["expires"]:
                    request = row["request"]
                    file.rename(path / f"work-{request['id']}.json")
                    if linked := _read(_host_path(path, host)):   # it now works on this, and calls again only after
                        _write(_host_path(path, host), {**linked, "seen": now})
                    return request
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        time.sleep(min(LOOK_S, left))


def answer(host: str, id: str, payload: dict) -> None:
    if not ID.fullmatch(host) or not ID.fullmatch(id):
        raise Refused("Use 32-digit hexadecimal browser host and request IDs.")
    host, id = host.lower(), id.lower()
    with _locked() as path:
        now = time.time()
        _sweep(path, now)
        file, replied = path / f"work-{id}.json", path / f"answer-{id}.json"
        row = _read(file)
        if not row or row["host"] != host or now >= row["expires"] or replied.exists():
            raise Conflict("This browser request is no longer waiting for an answer from this host.")
        _write(replied, payload)
        file.unlink()


def _exchange(hosts: dict, op: str, args: dict, deadline: float) -> dict:
    pending, results = {}, {}
    try:
        with _locked() as path:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Refused("The browser did not answer in time.")
            for host in hosts:
                id = secrets.token_hex(16)
                pending[host] = id
                _write(path / f"request-{id}.json",
                       {"host": host, "expires": time.time() + left, "request": {"id": id, "op": op, "args": args}})
        waiting = dict(pending)
        while waiting:
            with _locked() as path:
                now = time.time()
                for host, id in list(waiting.items()):
                    file = path / f"answer-{id}.json"
                    if row := _read(file):
                        file.unlink()
                        results[host] = row
                    elif now - _read(_host_path(path, host)).get("seen", 0) >= LIVE_S:
                        results[host] = {"ok": False, "message": GONE}
                    else:
                        continue
                    del waiting[host]
            left = deadline - time.monotonic()
            if not waiting or left <= 0:
                break
            time.sleep(min(LOOK_S, left))
        return {host: results.get(host, {"ok": False, "message": "The browser did not answer in time."})
                for host in hosts}
    finally:
        with _locked() as path:
            for id in pending.values():
                for state in ("request", "work", "answer"):
                    (path / f"{state}-{id}.json").unlink(missing_ok=True)


def _result(row: dict) -> dict:
    if row["ok"]:
        return row["result"]
    raise Refused(_ERRORS.get(row.get("error"), _ERRORS["failed"]) if "error" in row else row["message"])


def _rows(result: dict, never: list[str]) -> list[dict]:
    rows = result.get("tabs")
    if not isinstance(rows, list):
        raise Refused("The browser returned an invalid tab list.")
    return [row for row in rows if isinstance(row, dict) and type(row.get("tab")) is int
            and 0 <= row["tab"] < 10**16 and isinstance(row.get("url"), str) and visible(row["url"], never)]


def call(op, args, timeout=30) -> dict:
    """Ask the live hosts concurrently for tabs, or route a read or image by its tab handle."""
    deadline = time.monotonic() + timeout
    with _locked() as path:
        now = time.time()
        _sweep(path, now)
        hosts = _live(path, now)
    if not hosts:
        raise Refused(OFFLINE)
    never = args.get("never", [])
    if op == "tabs":
        got, problem = [], ""
        answered = False
        for host, row in _exchange(hosts, op, {}, deadline).items():
            try:
                rows = _rows(_result(row), never)
            except Refused as e:
                problem = str(e)
                continue
            answered = True
            got.extend({**tab, "handle": f"{host[:6]}/{tab['tab']}", "browser": hosts[host]["browser"]} for tab in rows)
        if not answered:
            raise Refused(problem)
        return {"tabs": got}
    handle = HANDLE.fullmatch(str(args.get("tab", "")))
    if op not in ("read", "image") or not handle:
        raise Refused("Use a tab handle from browser_tabs().")
    prefix, tab = handle[1], int(handle[2])
    matching = {host: row for host, row in hosts.items() if host.startswith(prefix)}
    if not matching:
        raise Refused(GONE)
    if len(matching) != 1:
        raise Refused("More than one browser matches this tab handle. Reconnect one browser and list the tabs again.")
    host = next(iter(matching))
    if never:
        rows = _rows(_result(_exchange(matching, "tabs", {}, deadline)[host]), [])
        tab_row = next((row for row in rows if row["tab"] == tab), None)
        if tab_row is None:
            raise Refused(_ERRORS["no-tab"])
        if not visible(tab_row["url"], never):
            raise Refused(NEVER)
    result = _result(_exchange(matching, op, {"tab": tab}, deadline)[host])
    if not isinstance(result.get("url"), str) or not visible(result["url"], never):
        raise Refused(NEVER)
    frames = result.pop("frames", None) or []
    if op == "image" and any(_blocked(url, never) for url in frames):
        raise Refused(NEVER)
    if op == "read":
        parts = [str(result.get("text", ""))]
        parts += [str(f.get("text", "")) for f in frames if isinstance(f, dict) and not _blocked(f.get("url"), never)]
        text = "\n\n".join(part for part in parts if part)
        result["text"], result["truncated"] = text[:TEXT_MAX], bool(result.get("truncated")) or len(text) > TEXT_MAX
    return result

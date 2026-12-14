"""The operator's browser tabs, through the SHAFT app's native messaging host."""
from __future__ import annotations

import ipaddress
import re
import time
from urllib.parse import urlsplit

from . import core, hostspool

LIVE_S, KEEP_S = hostspool.LIVE_S, hostspool.KEEP_S
BODY_LIMIT = 30_000_000
TEXT_MAX = 400_000
ID = hostspool.ID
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


Refused = hostspool.Refused     # invalid input or a browser operation that cannot be carried out
Conflict = hostspool.Conflict   # an answer without an outstanding request, or work for a host that is not linked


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


_SPOOL = hostspool.Spool("browser", "browser", GONE)


def link(host: str, browser: str, version: str, all_sites: bool) -> None:
    if not ID.fullmatch(host):
        raise Refused("Use a 32-digit hexadecimal browser host ID.")
    if not all(s.strip() and s.isprintable() and len(s) <= 100 for s in (browser, version)) or type(all_sites) is not bool:
        raise Refused("Link needs a browser name, a version and an all_sites boolean.")
    _SPOOL.link(host, dict(browser=browser, version=version, all_sites=all_sites))


def browsers() -> list[dict]:
    return list(_SPOOL.live().values())


def work(host: str, wait: int) -> dict | None:
    return _SPOOL.work(host, wait)


def answer(host: str, id: str, payload: dict) -> None:
    _SPOOL.answer(host, id, payload)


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
    hosts = _SPOOL.live()
    if not hosts:
        raise Refused(OFFLINE)
    never = args.get("never", [])
    if op == "tabs":
        got, problem = [], ""
        answered = False
        for host, row in _SPOOL.exchange(hosts, op, {}, deadline).items():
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
        rows = _rows(_result(_SPOOL.exchange(matching, "tabs", {}, deadline)[host]), [])
        tab_row = next((row for row in rows if row["tab"] == tab), None)
        if tab_row is None:
            raise Refused(_ERRORS["no-tab"])
        if not visible(tab_row["url"], never):
            raise Refused(NEVER)
    result = _result(_SPOOL.exchange(matching, op, {"tab": tab}, deadline)[host])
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

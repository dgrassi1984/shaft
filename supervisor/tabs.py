"""The operator's browser tabs, through the SHAFT app's native messaging host."""
from __future__ import annotations

import ipaddress
import re
import socket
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
LOCAL = "Only public web sites can be opened in the operator's browser, never a local, private or tailnet address."
OLD = ("The SHAFT browser extension running in the operator's browser is too old to open pages. The operator can update the "
       "SHAFT app, then open the browser's extensions page (such as vivaldi://extensions) and press Reload on SHAFT Browser "
       "Tabs.")
OPEN_VERSION = (0, 3, 0)   # 0.2.0 refused every page: its guard rule was over the browser's size limit
OPEN_TIMEOUT = 45
ACT_VERSION = (0, 4, 0)
PASSWORD_VERSION = (0, 5, 0)
ACT_OPS = ("look", "facts", "act")
# Names that only make sense inside the operator's own network or the tailnet: never opened with his session.
LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".home.arpa", ".intranet", ".corp", ".ts.net",
                  ".beta.tailscale.net")
_ERRORS = {
    "no-tab": "This tab is no longer open. List the tabs again.",
    "no-access": "The browser extension needs permission to read this tab.",
    "asleep": "This tab is asleep. The operator can open it and try again.",
    "not-visible": "This tab is not active in its window. The operator can select it and try again.",
    "blocked-download": "The browser could not download the file. The operator can check access in the tab.",
    "too-large": "The browser result is too large to return.",
    "no-window": "The browser has no open window, and SHAFT never opens one: the operator can open a window and try again.",
    "changed": "The page changed. Look again.",
    "covered": "The element is covered. Look again.",
    "no-element": "The element is gone. Look again.",
    "not-allowed": "This action is not allowed.",
    "expired": "The browser request expired.",
    "stopped": "The operator stopped this browser run.",
    "unknown": "Outcome unknown. Check on the site.",
    "failed": "The browser could not read this tab.",
}


Refused = hostspool.Refused     # invalid input or a browser operation that cannot be carried out
Conflict = hostspool.Conflict   # an answer without an outstanding request, or work for a host that is not linked


class ActionError(Refused):
    def __init__(self, code):
        self.code = code if code in _ERRORS else "failed"
        super().__init__(_ERRORS.get(code, _ERRORS["failed"]))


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


def _public_ip(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.split("%")[0]).is_global
    except ValueError:
        return False


def openable(url: str, never: list[str]) -> str:
    """The address an instance may open in the operator's browser: a public http(s) site outside the never list.

    His browser carries his sessions and sits inside his network, so a local, private or tailnet address (SHAFT itself
    among them) is refused by name and, for a name, by every address it resolves to."""
    if not isinstance(url, str) or not url.strip() or len(url) > 4000 or not url.strip().isprintable():
        raise Refused("Use a full web address, such as https://example.com/page.")
    url = url.strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise Refused("Use a full web address, such as https://example.com/page.") from None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise Refused("Only http and https addresses can be opened.")
    if parts.username is not None or parts.password is not None:
        raise Refused("Addresses with a user name or password cannot be opened.")
    if port not in (None, 80, 443):
        raise Refused(LOCAL)
    if not parts.hostname.isascii():
        # Python and the browser map some international names to different hosts: check the one the browser will use.
        raise Refused("Write an international site name in its ASCII form (xn--…).")
    host = hostname(parts.hostname)
    if not visible(url, never):
        raise Refused(NEVER)
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if literal:
        if not _public_ip(host):
            raise Refused(LOCAL)
        return url
    if "." not in host or host == "localhost" or host.endswith(LOCAL_SUFFIXES):
        raise Refused(LOCAL)
    try:
        found = {row[4][0] for row in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError):
        found = set()
    if not found:
        raise Refused("This address does not lead to a public web site.")
    if not all(_public_ip(address) for address in found):
        raise Refused(LOCAL)
    return url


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
    """The linked browsers. `outdated`: the extension code running there cannot open pages."""
    return [{**row, "outdated": _version(row.get("version")) < OPEN_VERSION,
             "can_act": _version(row.get("version")) >= ACT_VERSION} for row in _SPOOL.live().values()]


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


def _version(text) -> tuple:
    try:
        return tuple(int(part) for part in str(text).split(".")[:3])
    except ValueError:
        return ()


def open_page(url: str, never: list[str], timeout=OPEN_TIMEOUT) -> dict:
    """Open a public page in a background tab of the operator's browser: never focused, never in front.

    With several browsers linked it opens in the one he used last. The address the tab ends on, after redirects, is
    checked again: a tab that lands on a blocked or local site is closed and refused. Returns the tab row with its
    handle; read it with call("read")."""
    url = openable(url, never)
    hosts = _SPOOL.live()
    if not hosts:
        raise Refused(OFFLINE)
    able = {host: row for host, row in hosts.items() if _version(row.get("version")) >= OPEN_VERSION}
    if not able:
        raise Refused(OLD)
    host = next(iter(able))
    if len(able) > 1:
        last = {}
        for name, row in _SPOOL.exchange(able, "tabs", {}, time.monotonic() + 10).items():
            try:
                rows = _rows(_result(row), [])
            except Refused:
                continue
            used = [r.get("last_used") for r in rows if type(r.get("last_used")) in (int, float)]
            last[name] = max(used, default=-1)
        if not last:
            raise Refused(GONE)
        host = max(last, key=last.get)
    # Its own deadline, longer than the extension's 25-second load wait: a tab is never left without its answer.
    row = _SPOOL.exchange({host: able[host]}, "open", {"url": url}, time.monotonic() + timeout)[host]
    if not row["ok"] and row.get("error") == "failed":   # the extension's own sentence, not "could not read this tab"
        raise Refused("The page was not opened in the operator's browser. "
                      + (" ".join(str(row.get("message", "")).split())[:200] or "The browser gave no reason."))
    result = _result(row)
    if type(result.get("tab")) is not int or not isinstance(result.get("url"), str):
        raise Refused("The browser returned an invalid tab.")
    try:
        openable(result["url"], never)
    except Refused as e:
        problem = str(e)
    else:
        return {**result, "handle": f"{host[:6]}/{result['tab']}", "browser": able[host]["browser"]}
    raise Refused(f"The page went on to another address. {close(host, result['tab'])} {problem}")


def close(host: str, tab: int) -> str:
    """Close a tab the extension opened, on the browser whose host ID starts so; the sentence says whether it did."""
    hosts = {name: row for name, row in _SPOOL.live().items() if name.startswith(host)}
    try:
        if len(hosts) == 1 and _result(next(iter(
                _SPOOL.exchange(hosts, "close", {"tab": tab}, time.monotonic() + 10).values()))).get("closed"):
            return "Its tab was closed."
    except Refused:
        pass
    return "Its tab could not be closed: the operator may have it selected."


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
    if op not in ("read", "image", *ACT_OPS) or not handle:
        raise Refused("Use a tab handle from browser_tabs().")
    prefix, tab = handle[1], int(handle[2])
    matching = {host: row for host, row in hosts.items() if host.startswith(prefix)}
    if not matching:
        raise Refused(GONE)
    if len(matching) != 1:
        raise Refused("More than one browser matches this tab handle. Reconnect one browser and list the tabs again.")
    host = next(iter(matching))
    if op in ACT_OPS:
        if args.keys() & {"account", "secret", "hide"} and _version(matching[host].get("version")) < PASSWORD_VERSION:
            raise Refused("Update the SHAFT browser extension to use an account password.")
        if _version(matching[host].get("version")) < ACT_VERSION:
            raise Refused("Update the SHAFT browser extension to act.")
        # The browser itself keeps an action away from the never list: afterwards the site would already have been visited.
        wire = {k: v for k, v in args.items() if k != "never" or op == "act"}
        wire.update(tab=tab, expires=int((time.time() + timeout) * 1000))
        try:
            row = _SPOOL.exchange(matching, op, wire, deadline)[host]
        except Exception:
            if op == "act":
                raise ActionError("unknown") from None
            raise
        if not row["ok"]:
            raise ActionError(row.get("error", "unknown" if op == "act" else "failed"))
        return row["result"]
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


# Kept outside the swept spool. Ownership survives conversation replies and browser polling.
_CONTROL = hostspool.Spool("browser-control", "browser control", GONE)


def controls(name):
    with _CONTROL.locked() as path:
        return _CONTROL.read(path / f"{name}.json") or {}


def remember(name, handle, talk, url, *, opened=False):
    from .browser_act import origin
    with _CONTROL.locked() as path:
        file = path / f"{name}.json"
        week = time.time() - 7 * 86400
        data = {k: v for k, v in (_CONTROL.read(file) or {}).items() if v.get("at", 0) > week}
        old = data.get(handle, {})
        data[handle] = {"handle": handle, "talk": talk, "host": list(origin(url)),
                        "at": time.time(), "opened": opened or old.get("opened", False),
                        **({"typed": old["typed"]} if "typed" in old else {})}
        _CONTROL.write(file, data)


def set_typed(name, handle, account, doc):
    """An account's password goes into this page (`doc`). Nothing takes the mark away: no click proves that the page sent
    it, or that its script let it go. Another page is another `doc`."""
    with _CONTROL.locked() as path:
        file = path / f"{name}.json"
        data = _CONTROL.read(file) or {}
        row = data.setdefault(handle, {"at": time.time()})
        row["typed"] = {**row.get("typed", {}), doc: account}   # going back can bring an earlier page as it was
        _CONTROL.write(file, data)


def typed(handle, doc):
    """(instance, account) whose password was filled in on this page: the page's script may still hold it
    after its field is gone, and another instance may be the next to act there."""
    with _CONTROL.locked() as path:
        for file in path.glob("*.json"):
            account = (_CONTROL.read(file) or {}).get(handle, {}).get("typed", {}).get(doc)
            if account:
                return file.stem, account
    return None


def foreign(name, handle):
    with _CONTROL.locked() as path:
        return any(file.stem != name and (_CONTROL.read(file) or {}).get(handle, {}).get("opened")
                   for file in path.glob("*.json"))

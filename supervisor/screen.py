"""The operator's Mac screen, captured by the SHAFT app on that Mac when an instance asks (broker screen_look).

The supervisor cannot capture anything itself: it queues a request in the host spool (hostspool.py), the macOS app,
which holds the Screen Recording permission, long-polls for it through the app API, captures the front window or the
screen with ScreenCaptureKit and answers with a JPEG. Nothing clicks, types or navigates.

The operator can also share one window with one instance (the app's Share a Window…). While it lasts, that instance sees
only that window, no capture of it is kept, and screen_point outlines a text in it: the app reads the window, finds the
text and draws over it, so a pointer is never placed from a model's guess of coordinates.
"""
from __future__ import annotations

import base64
import re
import time

from . import core, hostspool, presence

BODY_LIMIT = 30_000_000
JPEG_MAX = 8_000_000
SCOPES = ("window", "screen")
POINT_CHARS = 300
LINES_MAX = 400
# A Mac loads its text recognition once per start, which took up to 30 s; the app does it when a window is shared.
BUNDLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,254}")

OFF = "Looking at the operator's screen is off and the operator can turn it on in Access."
CONVERSATION = ("Looking at the operator's screen is restricted to conversation replies unless the operator allows it "
                "while the instance works alone.")
OFFLINE = "No SHAFT app on the operator's Mac is connected, so his screen cannot be seen now."
GONE = "The SHAFT app on the operator's Mac stopped answering. Ask him whether it is open and try again."
UNAVAILABLE = "The operator's screen is unavailable during trial replays and battery exams."
_ERRORS = {
    "no-permission": "Screen Recording is off for SHAFT on the operator's Mac: he can turn it on in System Settings › "
                     "Privacy & Security › Screen & System Audio Recording.",
    "locked": "The operator's Mac is locked, so there is no screen to look at.",
    "never": "The operator has blocked the app in front from being seen.",
    "no-window": "No window is open in front on the operator's Mac.",
    "failed": "The SHAFT app on the operator's Mac could not capture the screen.",
    "not-shared": "The operator is not sharing a window with you. He can start it with + → Share a Window… in this "
                  "conversation, in the SHAFT app on his Mac.",
    "paused": "The window the operator shares, or the place in it, is out of sight now (minimised, hidden, covered or on "
              "another desktop). Nothing is outlined. Ask him to bring it back.",
}

Refused = hostspool.Refused
Conflict = hostspool.Conflict
_SPOOL = hostspool.Spool("screen", "Mac", GONE)


def captures(name: str):
    """Where the supervisor keeps what an instance looked at, out of the instance's reach: the answer shows these, so
    an instance can neither forge a capture nor swap one afterwards."""
    return core.SUP_DIR / "screen-captures" / name


def keep(name: str, file: str, jpeg: bytes) -> None:
    """Keep a capture an instance took (broker screen_look), for the answer that took it to show."""
    import os
    folder = captures(name)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder / file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(jpeg)


def bundle_id(value: str) -> str:
    """An app's bundle id as the never list keeps it."""
    value = value.strip() if isinstance(value, str) else ""
    if not BUNDLE.fullmatch(value):
        raise Refused("Use an app's bundle id, such as com.example.app.")
    return value


def unavailable(grant: dict, talk_id: str | None) -> str:
    if not grant["on"]:
        return OFF
    if not grant["alone"] and not talk_id:
        return CONVERSATION
    return "" if macs() else OFFLINE


def link(host: str, device: str, version: str, permission: bool, sharing: dict | None = None, *,
         paired_device: str = "") -> None:
    """`sharing`: {instance, app} while the operator shares a window of this Mac with an instance."""
    if not all(isinstance(s, str) and s.strip() and s.isprintable() and len(s) <= 100 for s in (device, version)) \
            or type(permission) is not bool:
        raise Refused("Link needs a device name, a version and a permission boolean.")
    if sharing is not None:
        if not isinstance(sharing, dict) or not isinstance(sharing.get("instance"), str) or not sharing["instance"]:
            raise Refused("A shared window names its instance.")
        sharing = {"instance": sharing["instance"][:100], "app": _plain(sharing.get("app"), 200)}
    _SPOOL.link(host, dict(device=device, version=version, permission=permission,
                           **({"sharing": sharing} if sharing else {})))
    if paired_device:
        presence.note(host.lower(), paired_device, None)


def _sharing(hosts: dict, name: str) -> str | None:
    """The host sharing a window with `name`, the one used last if two do."""
    found = [h for h, row in hosts.items() if row.get("sharing", {}).get("instance") == name]
    return max(found, key=lambda h: _in_use(hosts[h])) if found else None


def shared_app(name: str) -> str | None:
    """The app of the window the operator shares with `name` now; None when he shares none."""
    hosts = _SPOOL.live()
    host = _sharing(hosts, name)
    return None if host is None else hosts[host]["sharing"]["app"] or "an app"


def _in_use(row: dict) -> float:
    return row.get("active", 0)


def live_hosts() -> set[str]:
    """Read the live host ids without sweeping the spool or writing a lock file."""
    return set(_SPOOL.live_in(core.SUP_DIR / _SPOOL.folder, time.time()))


def macs() -> list[dict]:
    """The SHAFT apps on Macs linked now, the one the operator used last first."""
    return sorted(_SPOOL.live().values(), key=_in_use, reverse=True)


def access(name: str) -> dict:
    shared = shared_app(name)
    return {**core.screen_settings(name), "linked": macs(), **({"sharing": shared} if shared else {})}


def work(host: str, wait: int, idle: float | None = None, *, device: str = "") -> dict | None:
    """The next request for this Mac. `idle`: seconds since the operator last touched its keyboard or mouse, which
    decides which Mac is the one in front of him."""
    used = None if idle is None else time.time() - idle
    return _SPOOL.work(host, wait, None if used is None else {"active": used},
                       **({"on_linked": lambda linked: presence.note(linked, device, used)} if device else {}))


def answer(host: str, id: str, payload: dict) -> None:
    _SPOOL.answer(host, id, payload)


def _ask(host: str, hosts: dict, op: str, args: dict, timeout: float) -> dict:
    row = _SPOOL.exchange({host: hosts[host]}, op, args, time.monotonic() + timeout)[host]
    if not row.get("ok"):
        raise Refused(_ERRORS.get(row.get("error"), _ERRORS["failed"]) if "error" in row else row["message"])
    if row["result"].get("bundle") in args["never"]:   # the app decides what it sees; the never list is checked here too
        raise Refused(_ERRORS["never"])
    return row["result"]


def look(scope: str, never: list[str], timeout: float = 45, name: str = "") -> dict:
    """Ask the Mac sharing a window with `name`, else the one the operator used last, for that window, its front window
    or its screen. The result's jpeg is decoded and checked; scope "shared" says it is the shared window."""
    if scope not in SCOPES:
        raise Refused("Use scope window or screen.")
    hosts = _SPOOL.live()
    if not hosts:
        raise Refused(OFFLINE)
    host = sharing = _sharing(hosts, name)
    if host is None:
        host = max(hosts, key=lambda h: _in_use(hosts[h]))   # the Mac he touched last is the one in front of him
    result = _ask(host, hosts, "look", {"scope": scope, "never": never, "instance": name, "shared": bool(sharing)}, timeout)
    if sharing and result.get("scope") != "shared":   # he shares one window: nothing else may come back for it
        raise Refused(_ERRORS["failed"])
    try:
        image = base64.b64decode(result.get("jpeg", ""), validate=True)
    except (ValueError, TypeError):
        raise Refused("The Mac returned an invalid JPEG.") from None
    if not image.startswith(b"\xff\xd8\xff") or len(image) > JPEG_MAX:
        raise Refused("The Mac returned an invalid JPEG.")
    return {"jpeg": image, "scope": result.get("scope") if result.get("scope") in (*SCOPES, "shared") else scope,
            "app": _plain(result.get("app"), 200), "bundle": _plain(result.get("bundle"), 255),
            "title": _plain(result.get("title"), 300), "device": hosts[host].get("device", ""),
            "lines": [line for row in lines[:LINES_MAX] if (line := _plain(row, 300))]
            if isinstance(lines := result.get("lines"), list) else []}


def point(name: str, text: str, row: str, column: str, note: str, never: list[str], timeout: float = 45) -> dict:
    """Outline `text` in the window shared with `name`: {pointed, matches}. `row` and `column` are other texts on its row
    and above or below it. Not pointed: matches holds the lines where it was found more than once, or none."""
    hosts = _SPOOL.live()
    if not hosts:
        raise Refused(OFFLINE)
    host = _sharing(hosts, name)
    if host is None:
        raise Refused(_ERRORS["not-shared"])
    result = _ask(host, hosts, "point", {"scope": "window", "never": never, "instance": name, "shared": True, "text": text,
                                         "row": row, "column": column, "note": note}, timeout)
    matches = result.get("matches")
    return {"pointed": result.get("pointed") is True, "bundle": result.get("bundle"),
            "matches": [_plain(m, 300) for m in matches[:5]] if isinstance(matches, list) else []}


def _plain(value, limit: int) -> str:
    """A name as one plain line: apps put direction marks in their names (WhatsApp's starts with U+200E)."""
    import unicodedata
    text = "".join(ch for ch in str(value or "") if unicodedata.category(ch) not in ("Cf", "Cc"))
    return " ".join(text.split())[:limit]

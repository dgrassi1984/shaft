"""The operator's Mac screen, captured by the SHAFT app on that Mac when an instance asks (broker screen_look).

The supervisor cannot capture anything itself: it queues a request in the host spool (hostspool.py), the macOS app,
which holds the Screen Recording permission, long-polls for it through the app API, captures the front window or the
screen with ScreenCaptureKit and answers with a JPEG. Nothing clicks, types or navigates.
"""
from __future__ import annotations

import base64
import re
import time

from . import core, hostspool

BODY_LIMIT = 30_000_000
JPEG_MAX = 8_000_000
SCOPES = ("window", "screen")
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


def link(host: str, device: str, version: str, permission: bool) -> None:
    if not all(isinstance(s, str) and s.strip() and s.isprintable() and len(s) <= 100 for s in (device, version)) \
            or type(permission) is not bool:
        raise Refused("Link needs a device name, a version and a permission boolean.")
    _SPOOL.link(host, dict(device=device, version=version, permission=permission))


def _in_use(row: dict) -> float:
    return row.get("active", 0)


def macs() -> list[dict]:
    """The SHAFT apps on Macs linked now, the one the operator used last first."""
    return sorted(_SPOOL.live().values(), key=_in_use, reverse=True)


def access(name: str) -> dict:
    return {**core.screen_settings(name), "linked": macs()}


def work(host: str, wait: int, idle: float | None = None) -> dict | None:
    """The next request for this Mac. `idle`: seconds since the operator last touched its keyboard or mouse, which
    decides which Mac is the one in front of him."""
    return _SPOOL.work(host, wait, None if idle is None else {"active": time.time() - idle})


def answer(host: str, id: str, payload: dict) -> None:
    _SPOOL.answer(host, id, payload)


def look(scope: str, never: list[str], timeout: float = 20) -> dict:
    """Ask the Mac the operator used last for its front window or screen. The result's jpeg is decoded and checked."""
    if scope not in SCOPES:
        raise Refused("Use scope window or screen.")
    hosts = _SPOOL.live()
    if not hosts:
        raise Refused(OFFLINE)
    host = max(hosts, key=lambda h: _in_use(hosts[h]))   # the Mac he touched last is the one in front of him
    row = _SPOOL.exchange({host: hosts[host]}, "look", {"scope": scope, "never": never},
                          time.monotonic() + timeout)[host]
    if not row.get("ok"):
        raise Refused(_ERRORS.get(row.get("error"), _ERRORS["failed"]) if "error" in row else row["message"])
    result = row["result"]
    if result.get("bundle") in never:   # the app decides what is in front; the never list is checked here as well
        raise Refused(_ERRORS["never"])
    try:
        image = base64.b64decode(result.get("jpeg", ""), validate=True)
    except (ValueError, TypeError):
        raise Refused("The Mac returned an invalid JPEG.") from None
    if not image.startswith(b"\xff\xd8\xff") or len(image) > JPEG_MAX:
        raise Refused("The Mac returned an invalid JPEG.")
    return {"jpeg": image, "scope": result.get("scope") if result.get("scope") in SCOPES else scope,
            "app": _plain(result.get("app"), 200), "bundle": _plain(result.get("bundle"), 255),
            "title": _plain(result.get("title"), 300), "device": hosts[host].get("device", "")}


def _plain(value, limit: int) -> str:
    """A name as one plain line: apps put direction marks in their names (WhatsApp's starts with U+200E)."""
    import unicodedata
    text = "".join(ch for ch in str(value or "") if unicodedata.category(ch) not in ("Cf", "Cc"))
    return " ".join(text.split())[:limit]

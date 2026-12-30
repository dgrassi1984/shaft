"""Recent keyboard or pointer use of a paired Mac, including over remote desktop."""
from __future__ import annotations

import fcntl
import json
import math
import os
import time
from contextlib import suppress
from pathlib import Path

from . import core, hostspool

USE_S = 300
SETTLE_S = 60


def _epoch(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _read(path: Path) -> dict:
    data = hostspool.Spool.read(path)
    macs = {}
    for host, row in data.get("macs", {}).items():
        device = row["device"]
        if not isinstance(device, str) or ("used" in row and not _epoch(row["used"])):
            raise ValueError("Invalid Mac activity.")
        macs[host] = {"device": device, **({"used": row["used"]} if "used" in row else {})}
    return {"macs": macs, **({"since": data["since"]} if _epoch(data.get("since")) else {})}


def _update(host: str = "", device: str = "", used: float | None = None) -> None:
    from . import web
    sup = core.SUP_DIR
    try:
        sup.mkdir(parents=True, exist_ok=True)
        fd = os.open(sup / "presence.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = sup / "presence.json"
            try:
                saved = _read(path)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                saved = {}
            try:
                paired = web._device_records()
            except (OSError, ValueError):
                if host:
                    raise
                paired = None  # web startup still starts a fresh settle period
            macs = {host: row.copy() for host, row in saved.get("macs", {}).items()
                    if paired is None or row["device"] in paired}
            data = {**saved, "macs": macs}
            if not host:
                data["since"] = time.time()
            elif device in paired:
                row = macs.get(host, {})
                if row.get("device") != device:
                    row = {"device": device}
                if used is not None and ("used" not in row or used > row["used"]):
                    row["used"] = used
                macs[host] = row
            if data != saved:
                hostspool.Spool.write(path, data)  # mkstemp uses mode 0600; readers see either complete snapshot
    except (OSError, ValueError) as e:
        with suppress(OSError):
            core.log(f"presence: could not save Mac activity: {e}")


def note(host: str, device: str, used: float | None) -> None:
    """Remember the newest use reported for this host and pairing."""
    _update(host, device, used)


def started() -> None:
    """Allow Macs time to reconnect when web starts."""
    _update()


class _State(dict):
    """Keep the text's context alongside the three public state fields."""

    def __init__(self, at_mac="unknown", last_used=None, quiet=0, *, total=0, reason="presence could not be read"):
        super().__init__(at_mac=at_mac, last_used=last_used, quiet=quiet)
        self.total, self.reason = total, reason


def state(now: float | None = None) -> dict:
    """Only a live Mac with recent activity is positive evidence."""
    from . import screen, web
    now = time.time() if now is None else now
    try:
        paired = web._device_records()
        data = _read(core.SUP_DIR / "presence.json")
        macs = {host: row for host, row in data.get("macs", {}).items() if row["device"] in paired}
        represented = {row["device"] for row in macs.values()}
        unreported = sum(device not in represented and row.get("platform") == "macos"
                         for device, row in paired.items())
        total = len(macs) + unreported
        if not total:
            return _State(reason="no Mac is paired")
        live = screen.live_hosts()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return _State()
    # abs: a report that came in after the caller took `now` (a message is checked for seconds before it is stored)
    last = max((row["used"] for row in macs.values() if "used" in row), default=None)
    quiet = len(macs.keys() - live) + unreported
    if any(host in live and "used" in row and abs(now - row["used"]) <= USE_S for host, row in macs.items()):
        return _State("yes", last, quiet, total=total)
    since = data.get("since")
    if since is None or now - since < SETTLE_S:
        return _State("unknown", last, quiet, total=total, reason="the server has just started")
    return _State("no", last, quiet, total=total)


def text(snapshot: dict, now: float) -> str:
    """Put the presence decision and its evidence in plain language."""
    status = snapshot["at_mac"]
    if status == "unknown":
        return f"At a Mac: unknown ({getattr(snapshot, 'reason', 'presence could not be read')})."
    line = f"At a Mac: {status}."
    if (used := snapshot.get("last_used")) is not None:
        age = max(0, now - used)
        amount, unit = (int(age // 3600), "hour") if age >= 3600 else (int(age // 60), "minute")
        line += (f" He last used one about {amount} {unit}{'s' if amount != 1 else ''} ago."
                 if amount else " He last used one less than a minute ago.")
    if quiet := snapshot.get("quiet"):
        total = getattr(snapshot, "total", quiet)
        line += (f" {quiet} of his {total} {'Mac' if total == 1 else 'Macs'} "
                 f"{'is' if quiet == 1 else 'are'} not reporting (asleep, off or the app is closed), "
                 f"so {'it counts' if quiet == 1 else 'they count'} as not in use.")
    return line

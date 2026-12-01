"""Check the scheduler from a separate launchd job and report gaps on startup."""
from __future__ import annotations

import fcntl
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import core

OUTAGE_S = 15 * 60
DEPLOY_GRACE_S = 30 * 60


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def heartbeat(sup_dir: Path) -> float | None:
    at = _read(sup_dir / "scheduler-heartbeat").get("at")
    return at if isinstance(at, (int, float)) and math.isfinite(at) and at > 0 else None


def _deploying(now: float) -> bool:
    drain = _read(core.SUP_DIR / "scheduler-drain.json")
    at = drain.get("at")
    if drain.get("state") in ("draining", "drained") and isinstance(at, (int, float)):
        if 0 <= now - at < DEPLOY_GRACE_S:
            return True
    try:
        with (core.SUP_DIR / "deploy.lock").open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0 <= now - os.fstat(lock.fileno()).st_mtime < DEPLOY_GRACE_S
    except FileNotFoundError:
        pass
    return False


def _push(title: str, body: str = "", *, urgent: bool = False) -> None:
    from . import apns, web

    event = {"title": title, "body": body, "url": "/overview", "standalone": True, "urgent": urgent}
    for device, sub in apns.devices().items():
        if device in web.devices():
            # This command exits after the check. Wait for the send to finish.
            result = apns._send_one(device, sub, event)
            core.log(f"watchdog: APNs to device {device} ({title}): {result}")


def check() -> int:
    from . import autonomy

    if not autonomy.scheduler_installed():
        return 0
    core.SUP_DIR.mkdir(parents=True, exist_ok=True)
    with (core.SUP_DIR / "watchdog.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        _check_scheduler()
    return 0


def _check_scheduler() -> None:
    from . import autonomy

    now = time.time()
    last = heartbeat(core.SUP_DIR)
    path = core.SUP_DIR / "watchdog.json"
    state = _read(path)
    if autonomy.running("scheduler") and last is not None and 0 <= now - last < OUTAGE_S:
        path.unlink(missing_ok=True)
        if state.get("alerted"):
            down, up = datetime.fromtimestamp(state.get("last") or state["since"]), datetime.fromtimestamp(last)
            _push(f"SHAFT is running again (down {down:%H:%M}–{up:%H:%M})")
        return

    if not state:   # measured from this first look, not from the last heartbeat: after the Mac slept, the
        # heartbeat is hours old while the scheduler, running again, ticks within its poll
        state = {"since": now, "last": last}
        autonomy._write_json(path, state)
    if state.get("alerted") or now - state["since"] < OUTAGE_S or _deploying(now):
        return

    # Started once if it is not running. One that runs but stopped ticking is not restarted: a restart ends every
    # wake and sleep it runs (autonomy.restart); the alert says so and the operator decides.
    if not state.get("restarted") and not autonomy.running("scheduler"):
        state["restarted"] = True
        autonomy._write_json(path, state)
        core.log("watchdog: the scheduler is not running; starting it")
        try:
            code = autonomy.service("scheduler", "start")
            core.log(f"watchdog: scheduler start exited {code}")
        except (OSError, subprocess.SubprocessError) as e:
            core.log(f"watchdog: scheduler start failed: {e}")
        return   # judged at the next check: a started scheduler ticks well within the interval

    state["alerted"] = True
    autonomy._write_json(path, state)
    down = datetime.fromtimestamp(state.get("last") or state["since"])
    what = "not running" if not autonomy.running("scheduler") else "running but not ticking"
    _push("SHAFT is stopped", f"The scheduler is {what}; last seen {down:%Y-%m-%d %H:%M}.", urgent=True)


def catch_up(names: list[str], since: float, until: float) -> None:
    """Leave a single summary for each instance with operator work due during the gap."""
    from . import commitments, reminders

    start = datetime.fromtimestamp(since).astimezone()
    end = datetime.fromtimestamp(until).astimezone()
    for name in names:
        try:
            lines = [f"- Commitment due {item['due_at']:%Y-%m-%d %H:%M}: {item['promise']}"
                     for item in commitments.coming_due(name, start, end) if item["made_to"] == "operator"]
            for row in reminders.listing(name, limit=sys.maxsize):
                due = datetime.fromisoformat(row["fire_at"]).astimezone()
                if start < due <= end and row["fired_for"] != row["fire_at"]:
                    lines.append(f"- Reminder due {due:%Y-%m-%d %H:%M}: {row['title']}")
            if lines:
                reminders._to_inbox(name, f"These items came due while the SHAFT scheduler was down "
                                    f"({start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}). "
                                    "Tell the operator about them together in your next cycle.\n\n"
                                    + "\n".join(lines))
                core.log(f"watchdog: left a catch-up note for {name} with {len(lines)} due items")
        except Exception as e:
            core.log(f"watchdog: catch-up for {name} failed: {type(e).__name__}: {e}")

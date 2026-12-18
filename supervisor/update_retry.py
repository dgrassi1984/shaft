"""Deferred template updates. If checks ran out of time, the scheduler queues the update again once its wait is over.
An update waiting on held code stays queued, without holding wakes back. A module of its own: a deploy runs the new
cmd_update in a process that still holds the previous release's core."""
from __future__ import annotations

import json
import time

from . import core

TRIES = 3          # in all, the first included
WAIT_S = 3600      # between them, as the gate's warm-up waits after a timeout


def _path(name: str):
    return core.SUP_DIR / f"update-retry-{name}.json"


def read(name: str) -> dict | None:
    """{"tries": how many ran out of time, "template": the commit they were merging, "at": when it is queued again
    (epoch seconds), None once it was}; None when there is none, or it cannot be read."""
    try:
        rec = json.loads(_path(name).read_text())
        at = rec["at"]
        if type(rec["tries"]) is int and rec["tries"] > 0 and isinstance(rec["template"], str) \
                and (at is None or type(at) in (int, float) and at > 0):
            return rec
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def late(name: str, template: str) -> int:
    """How many tries of this template commit ran out of time: a later release starts over."""
    rec = read(name)
    return rec["tries"] if rec and rec["template"] == template else 0


def wait(name: str, template: str, tries: int) -> float:
    """Record that try number `tries` ran out of time. When the next one is."""
    at = time.time() + WAIT_S
    _write(name, {"tries": tries, "template": template, "at": at})
    return at


def forget(name: str) -> None:
    with core.config_lock(_path(name)):
        _path(name).unlink(missing_ok=True)


def _held_path(name: str):
    return core.SUP_DIR / f"update-held-{name}"


def defer_held(name: str) -> bool:
    """Keep the request queued while held code settles. True the first time this request waits."""
    core.set_update_queued(name, True)
    request = core.update_queued(name)
    if request is None or _held_request(name) == request:
        return False
    _held_path(name).write_text(request)
    return True


def _held_request(name: str) -> str | None:
    try:
        return _held_path(name).read_text()
    except OSError:
        return None


def waiting_held(name: str) -> bool:
    from . import gate_held
    request = _held_request(name)
    return bool(request and request == core.update_queued(name)
                and any(m.get("on_code") for m in gate_held.pending(name)))


def forget_held(name: str) -> None:
    _held_path(name).unlink(missing_ok=True)


def _write(name: str, rec: dict) -> None:
    with core.config_lock(_path(name)):
        _path(name).write_text(json.dumps(rec))


def requeue(names: list[str], now: float | None = None) -> list[str]:
    """Queue the updates whose wait is over; which. Until then they hold no wake back. Queued before the record says so:
    stopped in between, it is queued once more, never lost."""
    out = []
    for name in names:
        if not _path(name).exists():
            continue
        with core.config_lock(_path(name)):           # a manual update may be taking it up now
            rec = read(name)
            if rec and rec["at"] is not None and rec["at"] <= (now or time.time()):
                core.set_update_queued(name, True)
                _path(name).write_text(json.dumps({**rec, "at": None}))
                out.append(name)
    return out

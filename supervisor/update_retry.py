"""A `shaft update` whose checks ran out of time is tried again: no check failed, the Mac was slow. cmd_update records the
try, the scheduler queues the update again once its wait is over. A module of its own: a deploy runs the new cmd_update
in a process that still holds the previous release's core."""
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

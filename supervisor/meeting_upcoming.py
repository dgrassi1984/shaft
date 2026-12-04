"""Meetings about to start, for the Mac app's suggestion to record one (docs/app-api.md §20.7).

Read from the primary calendar of every Google account the operator logged in, as Listen reads them to name a
recording (listen_worker.calendar_event), and kept by the rule that opens event threads (event_threads.relevant):
timed, not cancelled or declined, with at least one other person. The calendars are read at most once a minute,
whoever asks; an account that cannot be read is logged and left out, never fails the answer.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

from . import calendar as gcal, core, event_threads, google
from .core import log

BEFORE, AHEAD = timedelta(minutes=15), timedelta(minutes=30)   # starts from 15 min ago to 30 min ahead
CACHE_S = 60

_lock = threading.Lock()
_cache: tuple[float, list[dict]] | None = None


def upcoming(now: datetime | None = None) -> list[dict]:
    """[{key, title, start, end, account}] by start: the relevant meetings starting within the window."""
    global _cache
    with _lock:
        if _cache and time.monotonic() - _cache[0] < CACHE_S:
            return _cache[1]
        events = read(now or datetime.now().astimezone())
        _cache = (time.monotonic(), events)
        return events


def _moment(point: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(point["dateTime"]).astimezone()
    except (KeyError, TypeError, ValueError):
        return None


def read(now: datetime) -> list[dict]:
    found: dict[str, tuple[datetime, dict]] = {}
    secrets = core.secrets_env()
    for alias in sorted(google.accounts()):
        try:
            acct = google.Account(alias, secrets).require(google.CALENDAR)
            items, _ = gcal.events(acct, "primary", now - BEFORE, now + AHEAD)
        except Exception as e:  # noqa: BLE001 -- one account that cannot be read never hides the others
            log(f"upcoming meetings: calendar of {alias} not read: {type(e).__name__}: {e}")
            continue
        for ev in items:
            start, end = _moment(ev.get("start") or {}), _moment(ev.get("end") or {})
            if not (start and end and start >= now - BEFORE) or not event_threads.relevant(ev, acct.address):
                continue
            found.setdefault(event_threads.key(ev), (start, {
                "key": event_threads.key(ev), "title": " ".join((ev.get("summary") or "(no title)").split())[:200],
                "start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
                "account": alias}))
    # By the moment itself, not its text: across a change of UTC offset the strings sort out of time order.
    return [row for _, row in sorted(found.values(), key=lambda pair: pair[0])]

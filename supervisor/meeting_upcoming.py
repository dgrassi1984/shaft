"""Meetings about to start, for the Mac app's suggestion to record one (docs/app-api.md §20.7).

Read from the primary calendar of every Google account the operator logged in, as Listen reads them to name a
recording (listen_worker.calendar_event), and kept by the rule that opens event threads (event_threads.relevant):
timed, not cancelled or declined, with at least one other person. The calendars are read at most once a minute,
whoever asks; an account that cannot be read is logged and left out, never fails the answer.
Each row includes an HTTPS join URL when the event supplies one.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import urlsplit

from . import calendar as gcal, core, event_threads, google
from .core import log

BEFORE, AHEAD = timedelta(minutes=15), timedelta(minutes=30)   # starts from 15 min ago to 30 min ahead
CACHE_S = 60
_URL = re.compile(r"""\bhttps?://[^\s<>"']+""", re.IGNORECASE)
# The links that join a meeting, by host and path: a Zoom download page or a Teams help page in the same invitation
# never wins over the join link.
_JOIN = re.compile(r"""(?x)
    (meet\.google\.com/[a-z]{3,}-[a-z]{3,}-[a-z]{3,}|meet\.google\.com/lookup/)
  | ((?:[a-z0-9-]+\.)?zoom\.us/(?:j|w|my|s|wc/join)/)
  | (teams\.(?:microsoft|live)\.com/(?:l/meetup-join|meet)/)
  | ([a-z0-9-]+\.webex\.com/(?:meet/|join/|[a-z0-9-]+/j\.php|[a-z0-9-]+/join))
""", re.IGNORECASE)

_lock = threading.Lock()
_cache: tuple[float, list[dict]] | None = None


def upcoming(now: datetime | None = None) -> list[dict]:
    """[{key, title, start, end, account, join_url}] by start: the relevant meetings starting within the window."""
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


def _joinable(url: str) -> bool:
    """An https link of at most 2048 characters to a Meet, Zoom, Teams or Webex meeting itself."""
    if len(url) > 2048 or "\\" in url or any(char.isspace() for char in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    # The host and path from their start: evilzoom.us or meet.google.com.example.org never match.
    return parts.scheme == "https" and bool(parts.hostname) and parts.username is None \
        and bool(_JOIN.match(parts.hostname + parts.path))


def join_url(ev: dict) -> str | None:
    """The link that joins the meeting: the conference data's (Meet, or an add-on's video entry point), else the first
    join link in the location or the description (HTML unescaped). Only Meet, Zoom, Teams and Webex links, by host
    and path; None for any other."""
    url = event_threads._link(ev)
    if url and _joinable(url):
        return url
    for field in (ev.get("location") or "", unescape(ev.get("description") or "")):
        for match in _URL.finditer(field):
            url = match.group().rstrip(".,;:'\">")
            if url.endswith(")") and url.count("(") < url.count(")"):
                url = url[:-1]
            if _joinable(url):
                return url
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
            _, row = found.setdefault(event_threads.key(ev), (start, {
                "key": event_threads.key(ev), "title": " ".join((ev.get("summary") or "(no title)").split())[:200],
                "start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
                "account": alias, "join_url": None}))
            # The same invitation on two accounts: the link from whichever copy carries one.
            row["join_url"] = row["join_url"] or join_url(ev)
    # By the moment itself, not its text: across a change of UTC offset the strings sort out of time order.
    return [row for _, row in sorted(found.values(), key=lambda pair: pair[0])]

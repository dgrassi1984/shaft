"""The apps' Calendar section (docs/app-api.md §28): the operator's own calendars, every calendar of every Google
account they signed in that Google Calendar shows them (the primary one always), as one agenda, each event tied to
the thread of the instance the apps have selected.

This is the operator looking at their own calendar through their paired app, not an instance reading it: no
calendar grant is needed to list it, and an instance learns of an event only when the operator opens or prepares its
thread here (event_threads.open_for), which records the event in that instance's event-thread state like the
threads the pass opens, so the same event never gets two threads.

A listing reads each account's calendar list and the events of the window; the same answer is kept CACHE_S seconds
per window, so moving between days does not read Google again. An account that cannot be read is named in
`problems` and left out; it never fails the answer.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from . import calendar as gcal, core, event_threads, google
from .core import log

MAX_DAYS, DEFAULT_DAYS = 62, 14
CACHE_S = 60
PEOPLE_SHOWN = 20
READERS = 8                                       # calendars read side by side


class Invalid(ValueError):
    """A request the apps should never send: a bad window, an event reference that is not one."""


class Gone(LookupError):
    """The event is no longer on that calendar (deleted, or the calendar unshared)."""


_lock = threading.Lock()
_cache: dict[tuple, tuple[float, dict]] = {}


def window(start: str | None, end: str | None, today: date | None = None) -> tuple[date, date]:
    """(first day, last day) both included: default today and the 13 days after it; at most MAX_DAYS days."""
    today = today or datetime.now().astimezone().date()
    try:
        first = date.fromisoformat(start) if start else today
        last = date.fromisoformat(end) if end else first + timedelta(days=DEFAULT_DAYS - 1)
    except (ValueError, OverflowError):
        raise Invalid("from and to must be dates (YYYY-MM-DD).") from None
    if last < first:
        raise Invalid("to must not be before from.")
    if (last - first).days + 1 > MAX_DAYS:
        raise Invalid(f"A listing covers at most {MAX_DAYS} days.")
    if last >= date.max - timedelta(days=1):
        raise Invalid("to is out of range.")
    return first, last


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day).astimezone()


def calendars(acct: google.Account) -> list[dict]:
    """The account's calendars Google Calendar shows the operator (selected in its list), the primary one always:
    [{id, title, color, primary}], primary first."""
    out, token = [], None
    while True:
        data = acct.get(f"{gcal.API}/users/me/calendarList", maxResults=250, pageToken=token)
        for c in data.get("items") or []:
            if c.get("deleted") or not (c.get("primary") or c.get("selected")):
                continue
            out.append({"id": c["id"], "title": c.get("summaryOverride") or c.get("summary") or c["id"],
                        "color": c.get("backgroundColor") or None, "primary": bool(c.get("primary"))})
        token = data.get("nextPageToken")
        if not token:
            return sorted(out, key=lambda c: (not c["primary"], c["title"].casefold()))


def _when(point: dict) -> tuple[str, bool]:
    """An event's start or end as the apps get it: an ISO date-time in the operator's zone, or a date (all-day)."""
    if point.get("date"):
        return point["date"], True
    if point.get("dateTime"):
        return datetime.fromisoformat(point["dateTime"]).astimezone().isoformat(timespec="seconds"), False
    return "", False


def series_key(ev: dict) -> str | None:
    """The recurring series an occurrence belongs to, the same on every calendar it is on; None for a single event."""
    if not ev.get("recurringEventId"):
        return None
    return f"series:{ev.get('iCalUID') or ev['recurringEventId']}"


def _row(alias: str, address: str, cal: dict, ev: dict) -> dict:
    from . import meeting_upcoming
    start, whole = _when(ev.get("start") or {})
    end, _ = _when(ev.get("end") or {})
    response = gcal.own_response(ev)
    return {"key": event_threads.key(ev), "title": " ".join((ev.get("summary") or "(no title)").split())[:200],
            "start": start, "end": end or start, "all_day": whole, "account": alias, "calendar_id": cal["id"],
            "calendar": cal["title"], "color": cal["color"], "event_id": ev["id"],
            "location": " ".join((ev.get("location") or "").split())[:300] or None,
            "people": [(a.get("displayName") or a.get("email") or "?").strip()
                       for a in event_threads.others(ev, address)][:PEOPLE_SHOWN],
            "response": gcal.RESPONSES.get(response) if response else None,
            "join_url": meeting_upcoming.join_url(ev), "recurring": bool(ev.get("recurringEventId")),
            "series": series_key(ev)}


def _read(first: date, last: date) -> dict:
    """Every account's shown calendars over the window, one row per event key (the first account by alias, the
    primary calendar first, when an invitation is on several), by start. The calendars are read side by side: one
    window of two accounts is several calls to Google, each a fraction of a second."""
    t0, t1 = _midnight(first), _midnight(last + timedelta(days=1))
    secrets = core.secrets_env()
    aliases = sorted(google.accounts())

    def account(alias: str):
        acct = google.Account(alias, secrets).require(google.CALENDAR)
        return acct, calendars(acct)

    def read(acct, cal):
        return gcal.events(acct, cal["id"], t0, t1)

    problems = []
    with ThreadPoolExecutor(max_workers=READERS) as pool:
        listed = [(alias, pool.submit(account, alias)) for alias in aliases]
        reads = []
        for alias, job in listed:
            try:
                acct, cals = job.result()
            except Exception as e:  # noqa: BLE001 -- one account that cannot be read never hides the others
                log(f"calendar view: {alias} not read: {type(e).__name__}: {e}")
                problems.append({"account": alias, "message": str(e) or type(e).__name__, **_fix(e)})
                continue
            reads += [(alias, acct, cal, pool.submit(read, acct, cal)) for cal in cals]
        found: dict[str, tuple[datetime, dict]] = {}
        for alias, acct, cal, job in reads:
            try:
                items, more = job.result()
            except Exception as e:  # noqa: BLE001
                log(f"calendar view: {alias}/{cal['title']} not read: {type(e).__name__}: {e}")
                problems.append({"account": alias, "message": f"{cal['title']}: {e}", **_fix(e)})
                continue
            if more:
                problems.append({"account": alias, "message": f"{cal['title']}: more events than one page; the "
                                                              "first ones are shown. Choose a shorter window."})
            for ev in items:
                if ev.get("id") and gcal.EVENT_RE.match(ev["id"]) and _in_window(ev, first, last):
                    found.setdefault(event_threads.key(ev), (gcal.start_key(ev), _row(alias, acct.address, cal, ev)))
    events = [row for _, row in sorted(found.values(), key=lambda pair: (pair[0], pair[1]["title"]))]
    return {"accounts": len(aliases), "events": events, "problems": problems}


def _in_window(ev: dict, first: date, last: date) -> bool:
    """Google tests an all-day event against the window in its calendar's time zone, which may differ from the
    server's: one whose days (the end date excluded) fall outside the asked days is left out. Timed events overlap
    the window as Google read it."""
    start, end = (ev.get("start") or {}).get("date"), (ev.get("end") or {}).get("date")
    if not start:
        return True
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end) if end else a + timedelta(days=1)
    except ValueError:
        return True
    return a <= last and b > first


def _fix(e: BaseException) -> dict:
    fix = getattr(e, "fix", None)
    return {"fix": fix} if isinstance(fix, dict) else {}


def _events(first: date, last: date, fresh: bool = False) -> dict:
    with _lock:
        hit = _cache.get((first, last))
        if hit and not fresh and time.monotonic() - hit[0] < CACHE_S:
            return hit[1]
    data = _read(first, last)
    with _lock:
        for k in [k for k, (at, _) in _cache.items() if time.monotonic() - at >= CACHE_S]:
            del _cache[k]
        _cache[(first, last)] = (time.monotonic(), data)
    return data


def _meetings() -> dict[str, str]:
    """{event key: meeting id} of the recordings Listen tied to an event, the latest one where there are several."""
    from . import meetings
    out: dict[str, str] = {}
    for m in reversed(meetings.list_meetings()):        # oldest first, so the latest recording wins
        if m.get("event_key"):
            out[m["event_key"]] = m["id"]
    return out


def _proposals(first: date, last: date) -> list[dict]:
    """The instances' pending calendar changes whose new time falls in the window, as the agenda shows them."""
    from . import calendar_proposals
    t0, t1 = _midnight(first), _midnight(last + timedelta(days=1))
    out = []
    for row in calendar_proposals.listing():
        if row["state"] != "pending":
            continue
        after = {**row["before"], **row["request"]["body"]}
        start, whole = _when(after.get("start") or {})
        end, _ = _when(after.get("end") or {})
        if not start or not t0 <= gcal.start_key(after) < t1:
            continue
        view = calendar_proposals.view(row)
        out.append({"id": row["id"], "instance": row["instance"], "headline": view["headline"],
                    "title": view["title"], "start": start, "end": end or start, "all_day": whole,
                    "calendar": view["calendar"]})
    return sorted(out, key=lambda p: p["start"])


def listing(name: str, start: str | None = None, end: str | None = None, fresh: bool = False) -> dict:
    """The agenda the apps show for instance `name`: the window's events with that instance's thread for each (an
    open one), the recording Listen tied to it, whether its series is muted; the pending proposals; the accounts
    that could not be read."""
    first, last = window(start, end)
    data = _events(first, last, fresh)
    threads = event_threads.threads_by_key(name)
    muted = event_threads.muted_series(name)
    try:
        recorded = _meetings()
    except Exception as e:  # noqa: BLE001 -- a meetings folder that cannot be read leaves the links out
        log(f"calendar view: meetings not read: {type(e).__name__}: {e}")
        recorded = {}
    events = []
    for row in data["events"]:
        series = row["series"]
        events.append({**{k: v for k, v in row.items() if k != "series"},
                       "muted": bool(series and series in muted), "thread_id": threads.get(row["key"]),
                       "meeting_id": recorded.get(row["key"])})
    try:
        proposals = _proposals(first, last)
    except Exception as e:  # noqa: BLE001
        log(f"calendar view: proposals not read: {type(e).__name__}: {e}")
        proposals = []
    return {"from": first.isoformat(), "to": last.isoformat(), "accounts": data["accounts"], "events": events,
            "proposals": proposals, "problems": data["problems"]}


# -- one event: what an action names ---------------------------------------------------------------------------------
def event(account: str, calendar_id: str, event_id: str) -> tuple[google.Account, dict, dict]:
    """(account, calendar {id, title, color, primary}, event) for an action on an event the listing showed: the
    calendar must be one the account shows, the event one of it, read again now."""
    for value, what in ((account, "account"), (calendar_id, "calendar_id"), (event_id, "event_id")):
        if not isinstance(value, str) or not value:
            raise Invalid(f"{what} is required.")
    if account not in google.accounts():
        raise Invalid(f"No Google account {account!r} is signed in.")
    acct = google.Account(account, core.secrets_env()).require(google.CALENDAR)
    cal = next((c for c in calendars(acct) if c["id"] == calendar_id), None)
    if cal is None:
        raise Gone("That calendar is no longer shown in this account.")
    try:
        ev = gcal.event(acct, calendar_id, event_id)
    except gcal.NotVisible:
        raise Gone("That event is no longer on the calendar.") from None
    if ev.get("status") == "cancelled":
        raise Gone("That event was cancelled.")
    return acct, cal, ev


def open_thread(name: str, account: str, calendar_id: str, event_id: str, prepare: bool) -> dict:
    """The event's open thread of `name`, opened now if it has none; `prepare` asks the instance to prepare it."""
    acct, cal, ev = event(account, calendar_id, event_id)
    return event_threads.open_for(name, acct, cal, ev, prepare=prepare)


def mute(name: str, account: str, calendar_id: str, event_id: str, muted: bool) -> dict:
    _, _, ev = event(account, calendar_id, event_id)
    series = series_key(ev)
    if not series:
        raise Invalid("Only a recurring event's series can be muted.")
    event_threads.set_muted(name, series, muted)
    return {"muted": muted}

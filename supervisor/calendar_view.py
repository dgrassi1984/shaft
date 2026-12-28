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

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from urllib.parse import SplitResult, urlsplit

from . import calendar as gcal, core, event_threads, google
from .core import log

MAX_DAYS, DEFAULT_DAYS = 62, 14
CACHE_S = 60
PEOPLE_SHOWN = 20
READERS = 8                                       # calendars read side by side
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
_RESPONSE_ORDER = ("accepted", "maybe", "not answered", None, "declined")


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


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _objects(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _string(value) -> str:
    return value if isinstance(value, str) else ""


def _clean(text: str, multiline: bool = False) -> str:
    return _CONTROLS.sub(lambda m: m[0] if multiline and m[0] in "\n\t" else "", text)


def _line(value, limit: int = 200) -> str | None:
    return " ".join(_clean(_string(value), multiline=True).split())[:limit] or None


def _cut(text: str, limit: int) -> str:
    """The first `limit` characters, and the rest of a web address they would break: half of one goes elsewhere."""
    if len(text) <= limit:
        return text
    start = max(text.rfind(c, 0, limit) for c in " \n\t") + 1
    word = re.compile(r"\S*").match(text, start, limit + 2049)
    if not re.search(r"https?://", word[0], re.IGNORECASE):
        return text[:limit].rstrip()
    return text[:start if word.end() > limit + 2048 else max(limit, word.end())].rstrip()


def _web_parts(url: str, schemes: tuple[str, ...]) -> SplitResult | None:
    if not url or "\\" in url or _CONTROLS.search(url) or any(c.isspace() for c in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme in schemes and parts.hostname:
            _ = parts.port
            return parts
    except ValueError:
        pass
    return None


def _https(value, hosts: tuple[str, ...] = ()) -> str | None:
    url = _string(value)
    parts = _web_parts(url, ("https",)) if len(url) <= 2048 else None
    if parts and parts.username is None and (not hosts or parts.hostname in hosts):
        return url
    return None


class _Description(HTMLParser):
    BLOCKS = {"address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "footer", "h1", "h2", "h3",
              "h4", "h5", "h6", "header", "hr", "li", "main", "ol", "p", "pre", "section", "table", "tr", "ul"}

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.skip = False
        self.link: tuple[int, str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = True
        elif tag == "br":
            self.out.append("\n")
        elif tag in self.BLOCKS:
            self.break_line()
            if tag == "li":
                self.out.append("• ")
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "a":
            self.handle_endtag("a")
            href = _string(next((v for k, v in attrs if k == "href"), "")).strip()   # the first, as a browser reads it
            if _web_parts(href, ("http", "https")):
                self.link = (len(self.out), href)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = False
        elif tag in self.BLOCKS:
            self.break_line()
        elif tag == "a" and self.link is not None:
            start, href = self.link
            label = "".join(self.out[start:]).strip()
            if label != href:
                self.out.append(f" ({href})" if label else f" {href} ")
            self.link = None

    def handle_data(self, data):
        if not self.skip:
            if clean := _clean(data, multiline=True):
                self.out.append(clean)

    def break_line(self):
        if self.out and not self.out[-1].endswith("\n"):
            self.out.append("\n")


# An address in angle brackets, as mail programs write one in plain text ("Join <https://…>"): never a tag.
_BRACKETED = re.compile(r"<((?:https?://|mailto:)[^\s<>]+|[^\s<>@\"'=]+@[^\s<>\"'=]+)>", re.IGNORECASE)
# The tags that make a description HTML; other words in angle brackets ("the <notes>") are its own text.
_TAG = re.compile(r"</?(?:a|b|i|u|s|p|br|hr|em|strong|span|div|font|ul|ol|li|h[1-6]|table|tbody|tr|td|th|pre|code|"
                  r"blockquote|html|body|head|meta|img)(?:\s[^<>]*)?/?>", re.IGNORECASE)
_BARE_AMP = re.compile(r"&(?!(?:[a-zA-Z][a-zA-Z0-9]*|#[0-9]+|#[xX][0-9a-fA-F]+);)")


def unescape_entities(text: str) -> str:
    """HTML entities decoded only where a semicolon ends them: `&region=` in an address is not "®ion="."""
    return unescape(_BARE_AMP.sub("&amp;", text))


def _description(value) -> tuple[str | None, bool]:
    """(text, cut). Google keeps a description written in its web page as HTML, one from elsewhere as it came: only
    the first is parsed."""
    text = _BRACKETED.sub(lambda m: f"&lt;{m[1]}&gt;", _string(value))
    if _TAG.search(text):
        parser = _Description()
        try:
            parser.feed(_BARE_AMP.sub("&amp;", text))
            parser.close()
        except (AssertionError, ValueError):
            pass
        parser.handle_endtag("a")
        plain = "".join(parser.out)
    else:
        plain = _clean(unescape_entities(text), multiline=True)
    plain = re.sub(r"\n(?:[^\S\n]*\n)+", "\n\n", plain).strip()
    return _cut(plain, 4000) or None, len(plain) > 4000


def _guests(ev: dict, address: str) -> dict:
    org = ev["organizer"]
    org_name, org_email = _line(org.get("displayName")), _line(org.get("email"))
    own_event = gcal.by_operator(ev, address)
    org_address, mine = org["email"].casefold(), _string(address).casefold()
    attendees, rooms = [], []
    counts = dict(total=0, accepted=0, declined=0, maybe=0, not_answered=0)
    for a in ev["attendees"]:
        name, email = _line(a.get("displayName")), _line(a.get("email"))
        if a.get("resource"):
            if (name or email) and len(rooms) < 10:
                rooms.append(name or email)
            continue
        raw_email = a["email"].casefold()
        response = gcal.RESPONSES.get(a["responseStatus"])
        attendees.append(dict(name=name, email=email, response=response,
                              organizer=bool(a.get("organizer") or raw_email and raw_email == org_address),
                              optional=bool(a.get("optional")), me=bool(a.get("self") or raw_email and raw_email == mine)))
        counts["total"] += 1
        if response:
            counts[response.replace(" ", "_")] += 1
    def order(a):
        rank = 0 if a["organizer"] else 1 if a["me"] else 2 + _RESPONSE_ORDER.index(a["response"])
        return rank, (a["name"] or a["email"] or "").casefold(), (a["email"] or "").casefold()

    attendees.sort(key=order)
    return dict(organizer=dict(name=org_name, email=org_email, me=own_event) if org_name or org_email else None,
                attendees=attendees[:100], attendee_counts=counts, rooms=rooms,
                attendees_hidden=ev.get("attendeesOmitted") is True or
                (ev.get("guestsCanSeeOtherGuests") is False and not own_event))


def _row(alias: str, address: str, cal: dict, ev: dict) -> dict:
    from . import meeting_upcoming
    start, whole = _event_when(ev.get("start"))
    end, _ = _event_when(ev.get("end"))
    organizer = _object(ev.get("organizer"))
    conference = _object(ev.get("conferenceData"))
    ev = {**ev, "organizer": {**organizer, "email": _string(organizer.get("email"))},
          "attendees": [{**a, "email": _string(a.get("email")), "responseStatus": _string(a.get("responseStatus"))}
                        for a in _objects(ev.get("attendees"))],
          "hangoutLink": _string(ev.get("hangoutLink")),
          "conferenceData": {"entryPoints": [p for p in _objects(conference.get("entryPoints"))
                                             if _string(p.get("uri"))]},
          "location": _string(ev.get("location")), "description": _string(ev.get("description"))}
    others = event_threads.others(ev, address)
    if not (cal.get("primary") or cal["id"].casefold() == _string(address).casefold()):
        # On a shared calendar Google's `self` is that calendar, not the operator: they are known by their address.
        def own(person: dict) -> dict:
            return {**person, "self": bool(address) and person["email"].casefold() == address.casefold()}
        ev = {**ev, "organizer": own(ev["organizer"]), "attendees": [own(a) for a in ev["attendees"]]}
    response = gcal.own_response(ev)
    join = meeting_upcoming.join_url(ev)
    description, cut = _description(ev["description"])
    attachments = []
    for item in _objects(ev.get("attachments")):
        if url := _https(item.get("fileUrl")):
            attachments.append({"title": _line(item.get("title")) or urlsplit(url).hostname, "url": url})
            if len(attachments) == 10:
                break
    original = _object(ev.get("originalStartTime"))
    try:
        key = event_threads.key({**ev, "originalStartTime": {k: _string(original.get(k)) for k in ("dateTime", "date")}})
    except (OverflowError, OSError):
        key = event_threads.key({**ev, "originalStartTime": {}})
    return {"key": key, "title": _line(ev.get("summary")) or "(no title)",
            "start": start, "end": end or start, "all_day": whole, "account": alias, "calendar_id": cal["id"],
            "calendar": cal["title"], "color": cal["color"], "event_id": ev["id"],
            "location": _cut(_line(ev["location"], 8192) or "", 300) or None,
            "people": [_line(_string(a.get("displayName")) or a["email"] or "?") or ""
                       for a in others][:PEOPLE_SHOWN],
            "response": response if response in _RESPONSE_ORDER else None,
            "join_url": join, "recurring": bool(ev.get("recurringEventId")), "series": series_key(ev),
            **_guests(ev, address), "meeting_url": _https(join or event_threads._link(ev)),
            "description": description, "description_cut": cut,
            "event_url": _https(ev.get("htmlLink"), ("www.google.com", "calendar.google.com")),
            "attachments": attachments}


def _event_when(value) -> tuple[str, bool]:
    point = _object(value)
    try:
        if point.get("date"):
            date.fromisoformat(point["date"])
        return _when(point)
    except (TypeError, ValueError, OverflowError, OSError):
        return "", False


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
                if not isinstance(ev, dict) or not gcal.EVENT_RE.match(_string(ev.get("id"))) \
                        or not _in_window(ev, first, last):
                    continue
                row = _row(alias, acct.address, cal, ev)
                try:
                    start = gcal.start_key(ev) if row["start"] else gcal.start_key({})
                except (OverflowError, OSError):
                    start = gcal.start_key({})
                found.setdefault(row["key"], (start, row))
    events = [row for _, row in sorted(found.values(), key=lambda pair: (pair[0], pair[1]["title"]))]
    return {"accounts": len(aliases), "events": events, "problems": problems}


def _in_window(ev: dict, first: date, last: date) -> bool:
    """Google tests an all-day event against the window in its calendar's time zone, which may differ from the
    server's: one whose days (the end date excluded) fall outside the asked days is left out. Timed events overlap
    the window as Google read it."""
    start, end = _object(ev.get("start")).get("date"), _object(ev.get("end")).get("date")
    if not start:
        return True
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end) if end else a + timedelta(days=1)
    except (TypeError, ValueError, OverflowError):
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

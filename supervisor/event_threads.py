"""Event threads: each relevant event on an instance's granted calendars opens, ahead of time, as a thread of that
instance in the operator's sidebar, which the instance prepares for them.

The operator switches it on per instance (core.event_threads_enabled; Access → Event threads, `shaft event-threads`),
off by default, and it reads only the calendars granted to that instance. A pass every EVERY_S seconds, with no model,
lists the events starting within AHEAD_H hours and opens one thread per relevant event (`relevant`): timed, not
cancelled, not declined by the operator, an ordinary event (no focus time, out of office, working location or
birthday) with at least one other person invited (a room is not one). The same event seen on two granted calendars is
one thread (`key`). The instance is asked in that thread to prepare it — a settled background note, nobody waiting —
and answers there with send_message(conversation=<thread id>), as it answers any note written in a thread.

The event stays in step: moved, the row shows its new time and the instance is told in the thread; cancelled,
declined or left with nobody else, the row says so and the instance is told. The sidebar lists the upcoming event
threads right after the pinned ones, by start time (order.threads). KEEP_H hours after an event ends, its thread is
closed when the operator never wrote in it and did not pin it; one they wrote in closes once the event is over and the
thread has been quiet for ARCHIVE_DAYS days (never while pinned, replying or holding queued messages). A thread the
operator closed is never opened again for that event.

When Listen names a recording after an event (listen_worker.calendar_event), the meeting keeps the event's key; once
it is ready (watch.meeting_ready), an instance that holds that event's open thread and the meeting's grant is asked
in the thread for what was decided and who owes what.

The pass runs in the web server's process (web.serve), the one that writes the chat files under its own locks. State,
per instance, in .supervisor/event-threads/<name>.json: {events: {key: entry}}, read and written under a file lock (the
Listen worker writes the meeting it noted).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import core
from .core import knob, log, positive_int

EVERY_S = knob("SHAFT_EVENT_THREADS_EVERY_S", "300", positive_int,
               "seconds between two passes that open threads for upcoming calendar events (instances with Event "
               "threads on)", group="Inbox and benchmarks", services=("web",))[0]
AHEAD_H = knob("SHAFT_EVENT_THREADS_AHEAD_H", "24", positive_int,
               "hours ahead of an event its thread opens, for the instance to prepare it", group="Inbox and benchmarks",
               services=("web",))[0]
KEEP_H = knob("SHAFT_EVENT_THREADS_KEEP_H", "12", positive_int,
              "hours after an event ends that its thread closes, when the operator never wrote in it nor pinned it",
              group="Inbox and benchmarks", services=("web",))[0]
ARCHIVE_DAYS = knob("SHAFT_EVENT_THREADS_ARCHIVE_DAYS", "7", positive_int,
                    "quiet days after an event ends before a meeting thread the operator wrote in closes (unless pinned)",
                    group="Inbox and benchmarks", services=("web",))[0]
FORGET_DAYS = 30                       # an entry is dropped this long after its event ended (its thread stays)
SKIPPED_TYPES = {"focusTime", "outOfOffice", "workingLocation", "birthday", "fromGmail"}


def _dir() -> Path:
    return core.SUP_DIR / "event-threads"


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    return _dir() / f"{name}.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {"events": {}}
    events = data.get("events") if isinstance(data, dict) else None
    out = {"events": {k: v for k, v in events.items() if isinstance(v, dict)} if isinstance(events, dict) else {}}
    muted = data.get("muted") if isinstance(data, dict) else None
    if isinstance(muted, list) and (muted := sorted({m for m in muted if isinstance(m, str)})):
        out["muted"] = muted
    return out


@contextlib.contextmanager
def _locked(name: str):
    """The instance's state, read and written under one lock: yields it, saves it on the way out, an exception's way
    too, so a thread a pass opened before it failed stays tracked and is never opened twice."""
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read(path)
        before = json.dumps(data, sort_keys=True)
        try:
            yield data
        finally:
            _save(path, data, before)


def _save(path: Path, data: dict, before: str) -> None:
    if json.dumps(data, sort_keys=True) == before:
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# -- events --------------------------------------------------------------------------------------------------------
def key(ev: dict) -> str:
    """One event wherever it shows: its iCalUID (the same on every calendar it is on), and for one occurrence of a
    recurring series the start it was scheduled at (which a move leaves unchanged)."""
    original = ev.get("originalStartTime") or {}
    at = original.get("dateTime") or original.get("date") or ""
    if at:
        with contextlib.suppress(ValueError):
            at = datetime.fromisoformat(at).astimezone().isoformat() if "T" in at else at
    return f"{ev.get('iCalUID') or ev.get('id') or ''}|{at}"


def others(ev: dict, address: str) -> list[dict]:
    """The people invited besides the operator: no room or other resource, not the account itself."""
    mine = (address or "").casefold()
    return [a for a in ev.get("attendees") or []
            if not a.get("self") and not a.get("resource") and (a.get("email") or "").casefold() != mine]


def relevant(ev: dict, address: str) -> bool:
    from . import calendar as gcal
    if ev.get("status") == "cancelled" or ev.get("eventType", "default") in SKIPPED_TYPES:
        return False
    if gcal.all_day(ev) or not (ev.get("start") or {}).get("dateTime"):
        return False
    if gcal.own_response(ev) == "declined":
        return False
    return bool(others(ev, address))


def _alive(ev: dict, address: str) -> bool:
    """Still on for the operator: not cancelled, not declined. What keeps a thread they opened themselves from the
    Calendar in step (`manual`), whatever `relevant` says of the event."""
    from . import calendar as gcal
    return ev.get("status") != "cancelled" and gcal.own_response(ev) != "declined"


def _series(ev: dict) -> str | None:
    """The recurring series an occurrence belongs to (calendar_view.series_key), None for a single event."""
    from . import calendar_view
    return calendar_view.series_key(ev)


def _times(ev: dict) -> tuple[str, str]:
    from . import calendar as gcal
    start = gcal.start_key(ev)
    end_raw = (ev.get("end") or {}).get("dateTime")
    if end_raw:
        end = datetime.fromisoformat(end_raw).astimezone()
    elif (day := (ev.get("end") or {}).get("date")) and gcal.all_day(ev):
        # An all-day event (only ever opened by hand): it ends at the start of Google's end date, which is excluded.
        end = datetime.fromisoformat(day).astimezone()
    else:
        end = start + timedelta(hours=1)
    return start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")


def _over(entry: dict) -> datetime:
    """When the event's thread counts as over: its end, or for a thread the operator opened by hand after the event
    (from the Calendar, to talk about it), when they opened it."""
    end = datetime.fromisoformat(entry["end"])
    if entry.get("manual") and entry.get("opened"):
        end = max(end, datetime.fromisoformat(entry["opened"]))
    return end


def _title(ev: dict) -> str:
    return " ".join((ev.get("summary") or "(no title)").split())[:80]


def _who(ev: dict, address: str) -> list[str]:
    return [(a.get("displayName") or a.get("email") or "?").strip() for a in others(ev, address)][:20]


def _link(ev: dict) -> str:
    if ev.get("hangoutLink"):
        return ev["hangoutLink"]
    return next((p["uri"] for p in (ev.get("conferenceData") or {}).get("entryPoints") or []
                 if p.get("entryPointType") == "video" and p.get("uri")), "")


def _ref(entry: dict) -> str:
    """How the instance names the event: its handle when the calendar is granted to it (calendar_event reads it),
    else the event as the operator's Calendar showed it, its calendar not granted."""
    if entry.get("handle"):
        return f"event {entry['handle']}"
    return f"calendar {entry['where']}, not granted to you"


def _when(entry: dict) -> str:
    start, end = (datetime.fromisoformat(entry[k]) for k in ("start", "end"))
    tail = f"{end:%H:%M}" if end.date() == start.date() else f"{end:%Y-%m-%d %H:%M}"
    return f"{start:%a %Y-%m-%d %H:%M}–{tail} {start.tzname() or ''}".strip()


# -- what the instance is told in the thread ------------------------------------------------------------------------
def _prepare_text(entry: dict) -> str:
    cid = entry["cid"]
    who = ", ".join(entry.get("people") or []) or "?"
    visible = ("This thread is theirs for that event: they will read it before it and may write here."
               if not entry.get("hidden") else "The operator sees this thread only if you write in it.")
    fallback = ("If you find nothing worth the operator's time, send nothing and end your work."
                if entry.get("hidden") else "If it needs no preparation, say so in one line.")
    if entry.get("handle"):
        where, read = f"event {entry['handle']}, calendar {entry['where']}", "Read the event (calendar_event), then look"
    else:
        where = f"calendar {entry['where']}, which is not granted to you: what this note says is all you have of it"
        read = "Look"
        if entry.get("location"):
            who += f"; where: {entry['location']}"
        if entry.get("link"):
            who += f"; link: {entry['link']}"
    return (f"Event thread. The operator has «{entry['title']}» on {_when(entry)} with {who} ({where}). {visible}\n\n"
            f"Prepare it now. {read}, with the tools you have, for what they need "
            "to walk in ready: the people and the last exchanges with them (mail, chat), the documents it is about "
            "(Drive, shared folders), earlier meetings with them (meeting_search), your own notes and commitments. "
            f"Then read_thread(id='{cid}') and send_message(to='operator', conversation='{cid}') with a short brief: "
            "who they are and what it is about, where things stand, the open points, what they may want to decide or "
            f"ask, and links. Say what you could not check. {fallback} Nobody is "
            "waiting on an answer now.")


def _moved_text(entry: dict) -> str:
    return (f"Event moved: «{entry['title']}» is now on {_when(entry)} ({_ref(entry)}). Update this thread "
            f"(conversation='{entry['cid']}') only if the move changes something.")


def _cancelled_text(entry: dict, why: str) -> str:
    return (f"Event {why}: «{entry['title']}» ({_when(entry)}, {_ref(entry)}). No preparation is needed "
            "unless the operator asks for it here.")


def _restored_text(entry: dict) -> str:
    return (f"Event back on: «{entry['title']}» on {_when(entry)} ({_ref(entry)}). If this thread has no "
            f"brief yet, prepare it as asked above (conversation='{entry['cid']}').")


def _tell(name: str, entry: dict, text: str, shown: str, *, preparing: bool = False) -> bool:
    """A settled note to the instance in the event's thread; False (logged) when it could not be left."""
    from . import messages, web_chat
    if entry.get("hidden") and not preparing:
        chat = web_chat.load(entry["cid"])
        if _without_writers(name, {entry["cid"]}, [chat] if chat else []):
            text += " If you have nothing worth adding for the operator, send nothing."
        else:
            entry.pop("hidden")
    try:
        start = datetime.fromisoformat(entry["start"])
        messages.deliver_event_preparation(name, text, shown=shown, thread=(entry["cid"], entry["title"]),
                                           start=(start if start.tzinfo else start.astimezone()).isoformat())
    except Exception as e:
        log(f"event threads: {name}: note for «{entry['title']}» not left: {type(e).__name__}: {e}")
        return False
    return True


def _prepare(name: str, entry: dict) -> None:
    """Ask the instance to prepare the thread; one not asked yet is asked again at the next pass."""
    if _tell(name, entry, _prepare_text(entry), f"📅 {entry['title']} · {_when(entry)} — {name} prepares this thread",
             preparing=True):
        entry.pop("unprepared", None)
    else:
        entry["unprepared"] = True


# -- the pass ------------------------------------------------------------------------------------------------------
def _listing(name: str, now: datetime) -> tuple[dict[str, tuple[dict, str, dict]], set[str]]:
    """{key: (grant, account address, event)} of the events on the granted calendars from KEEP_H ago to AHEAD_H
    ahead, the first grant's copy of an event on two of them, and the grants read ({account}/{calendar})."""
    from . import calendar as gcal, google
    found: dict[str, tuple[dict, str, dict]] = {}
    read: set[str] = set()
    secrets = core.secrets_env()
    for g in core.calendar_grants(name):
        where = f"{g['account']}/{g['calendar']}"
        try:
            acct = google.Account(g["account"], secrets).require(google.CALENDAR)
            items, more = gcal.events(acct, g["calendar"], now - timedelta(hours=KEEP_H), now + timedelta(hours=AHEAD_H))
        except Exception as e:   # one calendar that cannot be read never stops the others, nor marks theirs gone
            log(f"event threads: {name}: {g['account']}/{g['name']} not read: {type(e).__name__}: {e}")
            continue
        read.add(where)
        if more:    # past the first page: an event left out is checked on its own (_gone), never taken as cancelled
            log(f"event threads: {name}: {g['account']}/{g['name']}: more than one page of events, the first read")
        for ev in items:
            if ev.get("id") and gcal.EVENT_RE.match(ev["id"]):
                found.setdefault(key(ev), (g, acct.address, ev))
    return found, read


def _entry(name: str, g: dict, address: str, ev: dict) -> dict:
    from . import calendar as gcal
    start, end = _times(ev)
    return {"title": _title(ev), "start": start, "end": end, "account": g["account"], "calendar": g["calendar"],
            "where": f"{g['account']}/{g['name']}", "event_id": ev["id"],
            "handle": gcal.handle(g["account"], g["calendar"], ev["id"]), "people": _who(ev, address),
            "link": _link(ev), "cancelled": False}


def _open(name: str, entry: dict, now: datetime, register=None) -> None:
    from . import web_chat
    if register and core.event_threads_enabled(name) and core.event_threads_quiet(name):
        def hide(cid: str) -> None:
            entry.update(cid=cid, opened=now.isoformat(timespec="seconds"), hidden=True, unprepared=True)
            register()
        chat = web_chat._new_thread(name, "", entry["title"], before_save=hide)
    else:
        chat = web_chat.new_thread(name, "", entry["title"])
    entry.update(cid=chat["id"], opened=now.isoformat(timespec="seconds"))
    log(f"event threads: {name}: opened {chat['id']} for «{entry['title']}» ({entry['start']})")


def _follow(name: str, entry: dict, fresh: dict, rel: bool) -> None:
    """Bring a tracked event in step with what the calendar says now, telling the instance what changed."""
    if entry.get("closed"):
        entry.update({k: fresh[k] for k in ("title", "start", "end", "people", "link")}, cancelled=not rel)
        return
    moved = (fresh["start"], fresh["end"]) != (entry["start"], entry["end"])
    entry.update({k: fresh[k] for k in ("start", "end", "people", "link")})
    if not rel and not entry.get("cancelled"):
        entry["cancelled"] = True
        _tell(name, entry, _cancelled_text(entry, "cancelled or declined"), f"📅 {entry['title']}: cancelled")
    elif rel and entry.get("cancelled"):
        entry["cancelled"] = False
        _tell(name, entry, _restored_text(entry), f"📅 {entry['title']}: back on, {_when(entry)}")
    elif rel and moved:
        _tell(name, entry, _moved_text(entry), f"📅 {entry['title']}: moved to {_when(entry)}")


def _gone(name: str, entry: dict, now: datetime) -> None:
    """A tracked event the listing no longer holds: cancelled, deleted, moved out of reach, or no longer readable."""
    from . import calendar as gcal, google
    if datetime.fromisoformat(entry["end"]) < now - timedelta(hours=KEEP_H) or entry.get("cancelled"):
        return
    try:
        acct = google.Account(entry["account"], core.secrets_env()).require(google.CALENDAR)
        ev = gcal.event(acct, entry["calendar"], entry["event_id"])
    except gcal.NotVisible:
        ev = {"status": "cancelled"}
    except Exception as e:
        log(f"event threads: {name}: «{entry['title']}» not checked: {type(e).__name__}: {e}")
        return
    if ev.get("status") == "cancelled":
        if not entry.get("closed"):
            entry["cancelled"] = True
            _tell(name, entry, _cancelled_text(entry, "cancelled"), f"📅 {entry['title']}: cancelled")
        else:
            entry["cancelled"] = True
        return
    fresh = _entry(name, {"account": entry["account"], "calendar": entry["calendar"],
                          "name": entry["where"].split("/", 1)[-1]}, acct.address, ev)
    _follow(name, entry, fresh, _alive(ev, acct.address) if entry.get("manual") else relevant(ev, acct.address))


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.astimezone()


def _tidy(name: str, entry: dict, now: datetime) -> None:
    """Close an unpinned, idle thread with no queued messages: KEEP_H after its event when untouched, or once the event
    is over and the thread has been quiet for ARCHIVE_DAYS days when written in. Note one already closed, so it is
    never opened again."""
    from . import order, web_chat
    if entry.get("closed") or not entry.get("cid"):
        return
    # Under the instance's lock from the checks to the close, as reminder_threads._tidy: a pin set meanwhile (it takes
    # this lock) is seen, and the thread stays open.
    with web_chat._inst_lock(name):
        chat = web_chat.load(entry["cid"])
        if not chat or chat.get("state") == "ended":
            entry["closed"] = True
            return
        if chat.get("reopened"):        # taken back by the operator: only they archive it again
            return
        if _over(entry) > now:
            return
        if chat.get("queued") or chat.get("state") != "idle" or entry["cid"] in order.pinned_threads(name):
            return
        touched = bool(chat.get("turns") or _noted_in(name, entry["cid"]))
        if touched:
            last = _parse_ts(web_chat.updated(name, chat))
            if last is None or last + timedelta(days=ARCHIVE_DAYS) > now:
                return
            why = f"quiet for {ARCHIVE_DAYS} d after the event"
        else:
            if _over(entry) + timedelta(hours=KEEP_H) > now:
                return
            why = f"{KEEP_H} h after the event"
        try:
            web_chat.end(entry["cid"], why="meeting")
        except web_chat.Refused as e:
            log(f"event threads: {name}: {entry['cid']} not closed: {e}")
            return
    entry["closed"] = True
    log(f"event threads: {name}: closed {entry['cid']} («{entry['title']}»), {why}")


def _noted_in(name: str, cid: str) -> bool:
    """The operator left a next-cycle note in the thread (a background message of theirs, not the supervisor's own
    settled ones): they wrote in it."""
    from . import messages
    return any(m.get("thread") == cid and m["from"] == "operator" and m["to"] == name and not m.get("settled")
               for m in messages.history())


def sync(name: str, now: datetime | None = None) -> None:
    """One pass for one instance: open, follow and close its event threads."""
    from . import web_chat
    now = (now or datetime.now()).astimezone()
    found, read = _listing(name, now)
    with _locked(name) as st:
        events = st["events"]
        hidden = {e["cid"] for e in events.values() if e.get("hidden") and not e.get("closed")}
        if hidden:
            chats = web_chat._all_chats(name)
            still_hidden = _without_writers(name, hidden, chats)
            revealed = hidden - still_hidden
            existing = {c["id"] for c in chats}
            for k, entry in list(events.items()):
                if entry.get("hidden") and entry["cid"] in revealed:
                    entry.pop("hidden")
                elif entry.get("hidden") and not entry.get("closed") and entry["cid"] not in existing:
                    # The process can stop after registering a quiet thread but before saving its chat.
                    del events[k]
        for k, (g, address, ev) in found.items():
            entry = events.get(k)
            rel = _alive(ev, address) if entry and entry.get("manual") else relevant(ev, address)
            fresh = _entry(name, g, address, ev)
            if entry is None:
                if rel and datetime.fromisoformat(fresh["end"]) > now and _series(ev) not in st.get("muted", ()):
                    def register() -> None:
                        # Publish the hidden id before the chat file exists, even for lock-free list readers.
                        before = json.dumps(st, sort_keys=True)
                        events[k] = fresh
                        _save(_path(name), st, before)

                    try:
                        _open(name, fresh, now, register)
                    except Exception as e:   # tried again at the next pass, the other events go on
                        log(f"event threads: {name}: «{fresh['title']}» not opened: {type(e).__name__}: {e}")
                        continue
                    events[k] = fresh
                    _prepare(name, fresh)
            else:
                _follow(name, entry, fresh, rel)
        unread = {f"{g['account']}/{g['calendar']}" for g in core.calendar_grants(name)} - read
        for k, entry in list(events.items()):
            where = f"{entry['account']}/{entry['calendar']}"
            if where in unread:    # its calendar not read this time: its times may be stale, so nothing is closed
                continue
            if k not in found and where in read:
                _gone(name, entry, now)
            if entry.get("unprepared") and entry.get("cid") and not entry.get("closed") and not entry.get("cancelled") \
                    and datetime.fromisoformat(entry["end"]) > now:
                _prepare(name, entry)
            _tidy(name, entry, now)
            # A hidden archive still needs its id suppressed in Archived threads.
            if not entry.get("hidden") and _over(entry) < now - timedelta(days=FORGET_DAYS):
                del events[k]


def run_pass(now: datetime | None = None) -> None:
    for name in core.instance_names():
        try:
            if core.event_threads_enabled(name) and core.calendar_grants(name) and not core.paused_alone(name):
                sync(name, now)
        except (Exception, SystemExit) as e:   # one instance's trouble (one deleted mid-pass: SystemExit) never
                                               # stops another's, nor the loop
            log(f"event threads: {name}: {type(e).__name__}: {e}")


def start() -> threading.Event:
    """The pass, every EVERY_S seconds, in the web server's process; set the returned event to stop it."""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            run_pass()
            stop.wait(EVERY_S)
    threading.Thread(target=loop, daemon=True, name="event-threads").start()
    return stop


# -- the apps' Calendar section (calendar_view) ---------------------------------------------------------------------
def muted_series(name: str) -> set[str]:
    return set(_read(_path(name)).get("muted") or ())


def set_muted(name: str, series: str, on: bool) -> None:
    """Mute (or unmute) a recurring series: the pass opens no thread for its occurrences; the threads already open
    stay."""
    with _locked(name) as st:
        muted = set(st.get("muted") or ()) | {series} if on else set(st.get("muted") or ()) - {series}
        if muted:
            st["muted"] = sorted(muted)
        else:
            st.pop("muted", None)
    log(f"event threads: {name}: series {series} {'muted' if on else 'unmuted'}")


def threads_by_key(name: str) -> dict[str, str]:
    """{event key: thread id} of the instance's event threads the operator can open: not closed, not hidden (a quiet
    thread nobody wrote in), its chat still there and not ended."""
    from . import web_chat
    out = {}
    for k, e in _entries(name).items():
        if e.get("cid") and not e.get("closed"):
            chat = web_chat.load(e["cid"])
            if not chat or chat.get("state") == "ended":
                continue
            # A quiet thread is listed once a message, a turn or a pin revealed it, as the sidebar shows it, even
            # before the next pass clears its mark.
            if e.get("hidden") and _without_writers(name, {e["cid"]}, [chat]):
                continue
            out[k] = e["cid"]
    return out


def open_for(name: str, acct, cal: dict, ev: dict, *, prepare: bool) -> dict:
    """The operator opens (or goes to) the thread of event `ev` of calendar `cal` ({id, title, primary}) of the
    account `acct`, for instance `name`, from the apps' Calendar: the event's open thread when it has one (a quiet
    one is revealed), else a new one recorded as the pass records its own (`manual`: kept in step while the event is
    on for the operator, whoever else is invited), so the same event never gets two threads. A new thread gets a
    note with the event, nothing asked; `prepare` asks the instance to prepare it now.
    {thread_id, title, opened, prepared}."""
    from . import calendar as gcal, web_chat
    now = datetime.now().astimezone()
    k = key(ev)
    grant = next((g for g in core.calendar_grants(name) if g["account"] == acct.alias
                  and (g["calendar"] == cal["id"] or (g["calendar"] == "primary" and cal.get("primary")))), None)
    calendar_id = grant["calendar"] if grant else cal["id"]
    fresh = _entry(name, {"account": acct.alias, "calendar": calendar_id, "name": cal["title"]}, acct.address, ev)
    if not grant:
        fresh["handle"] = None
    if location := " ".join((ev.get("location") or "").split())[:300]:
        fresh["location"] = location
    opened = False
    with _locked(name) as st:
        entry = st["events"].get(k)
        chat = web_chat.load(entry["cid"]) if entry and entry.get("cid") else None
        if entry is None or entry.get("closed") or not chat or chat.get("state") == "ended":
            entry = {**fresh, "manual": True}
            entry["cid"] = web_chat.new_thread(name, "", entry["title"])["id"]
            entry["opened"] = now.isoformat(timespec="seconds")
            st["events"][k] = entry
            opened = True
            log(f"event threads: {name}: the operator opened {entry['cid']} for «{entry['title']}» ({entry['start']})")
        else:
            entry.pop("hidden", None)
            # As the calendar and the instance's grants are now: a calendar granted since can be read by its handle.
            entry.update({f: fresh[f] for f in ("title", "start", "end", "people", "link", "account", "calendar",
                                                "where", "handle")})
            if fresh.get("location"):
                entry["location"] = fresh["location"]
        if prepare:
            _prepare(name, entry)
        elif opened:
            _tell(name, entry, _opened_text(entry), f"📅 {entry['title']} · {_when(entry)} — opened from Calendar")
        title = web_chat.title(web_chat.load(entry["cid"]) or {"id": entry["cid"], "title": entry["title"]})
        return {"thread_id": entry["cid"], "title": title, "opened": opened,
                "prepared": bool(prepare and not entry.get("unprepared"))}


def _opened_text(entry: dict) -> str:
    who = ", ".join(entry.get("people") or []) or "nobody else"
    extra = "".join(f"; {label}: {entry[f]}" for f, label in (("location", "where"), ("link", "link")) if entry.get(f))
    return (f"The operator opened this thread from their Calendar for «{entry['title']}» on {_when(entry)} with {who}"
            f"{extra} ({_ref(entry)}). It is about that event: read it in that light when they write here. Nothing "
            "is asked now: send nothing and end your work.")


# -- what the sidebar shows ----------------------------------------------------------------------------------------
_cache: dict[str, tuple[tuple, dict]] = {}


def _entries(name: str) -> dict:
    try:
        path = _path(name)
    except ValueError:
        return {}
    key_stamp = (str(path), core.file_stamp(path))
    hit = _cache.get(name)
    if hit and hit[0] == key_stamp:
        return hit[1]
    out = _read(path)["events"]
    _cache[name] = (key_stamp, out)
    return out


def index(name: str) -> dict[str, dict]:
    """{thread id: {start, end, cancelled, link}} of the instance's event threads, for rows and their order."""
    return {e["cid"]: {"start": e["start"], "end": e["end"], "cancelled": bool(e.get("cancelled")),
                      "link": e.get("link") or None}
            for e in _entries(name).values() if e.get("cid") and not e.get("closed")}


def thread_ids(name: str) -> set[str]:
    """Every thread id recorded for `name`'s calendar events (open or closed), cached by state file stamp."""
    return {e["cid"] for e in _entries(name).values() if isinstance(e.get("cid"), str) and e["cid"]}


def _without_writers(name: str, ids: set[str], chats: list[dict]) -> set[str]:
    """A delivered message, a written turn or a pin reveals a quiet thread as soon as it is saved."""
    from . import messages, order
    ids = ids - {c["id"] for c in chats if c.get("turns")}
    if ids:
        ids.difference_update(order.pinned_threads(name))
    if ids:
        ids -= {m["thread"] for m in messages.shared() if m.get("thread") in ids
                and ((m["from"], m["to"]) == (name, "operator")
                     or ((m["from"], m["to"]) == ("operator", name) and not m.get("settled")))}
    return ids


def hidden_threads(name: str, chats: list[dict]) -> set[str]:
    """The quiet threads nobody wrote in. One closed so stays hidden for good, without reading the messages again."""
    hidden = [e for e in _entries(name).values() if e.get("hidden")]
    closed = {e["cid"] for e in hidden if e.get("closed")}
    waiting = {e["cid"] for e in hidden} - closed
    return closed | (_without_writers(name, waiting, chats) if waiting else waiting)


def reveal_pin(name: str, cid: str) -> None:
    if any(e.get("hidden") and e["cid"] == cid for e in _entries(name).values()):
        with _locked(name) as state:
            for entry in state["events"].values():
                if entry.get("cid") == cid:
                    entry.pop("hidden", None)
                    break


def set_quiet(name: str, on: bool) -> None:
    """Change the setting under the same lock used to open threads."""
    from . import web_chat
    with _locked(name) as state:
        if not on:
            now = datetime.now().astimezone()
            for entry in state["events"].values():
                if (entry.get("hidden") and not entry.get("closed") and datetime.fromisoformat(entry["end"]) > now
                        and (chat := web_chat.load(entry["cid"])) and chat.get("state") != "ended"):
                    entry.pop("hidden")
        core._update_tool_settings(name, event_threads_quiet=True if on else None)


def upcoming(event: dict | None, now: datetime | None = None) -> bool:
    """Not over yet and not cancelled: listed right after the pinned threads, by start."""
    if not event or event.get("cancelled"):
        return False
    try:
        return datetime.fromisoformat(event["end"]) > (now or datetime.now()).astimezone()
    except (KeyError, TypeError, ValueError):
        return False


# -- meetings ------------------------------------------------------------------------------------------------------
def meeting_ready(metadata: dict) -> list[str]:
    """A ready meeting named after an event (`event_key`): each instance holding that event's open thread and the
    meeting's grant is asked there, once, for the outcome. The instances told."""
    from . import web_chat
    k, account = metadata.get("event_key"), metadata.get("account")
    if not k:
        return []
    told = []
    for name in core.instance_names():
        try:
            if not _path(name).exists():
                continue
            if not any(g["account"] == account for g in core.meetings_grants(name)):
                continue
            with _locked(name) as st:
                entry = st["events"].get(k)
                if not entry or entry.get("closed") or not entry.get("cid") or entry.get("meeting") == metadata["id"]:
                    continue
                chat = web_chat.load(entry["cid"])
                if not chat or chat.get("state") == "ended":
                    continue
                entry["meeting"] = metadata["id"]
                _tell(name, entry,
                      f"The recording of «{entry['title']}» is ready: meeting {metadata['id']}. Read it "
                      f"(meeting_read), then read_thread(id='{entry['cid']}') and send_message(to='operator', "
                      f"conversation='{entry['cid']}') with what was decided, who owes what by when, and the "
                      "follow-ups you suggest. Nobody is waiting on an answer now.",
                      f"🎙 {entry['title']}: recording ready — {name} writes up the outcome here")
                told.append(name)
        except Exception as e:
            log(f"event threads: {name}: meeting {metadata.get('id')} not noted: {type(e).__name__}: {e}")
    return told

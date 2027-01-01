"""Reminders are for the operator to do, decide or be told something, with an optional time.

One supervisor-owned store, .supervisor/reminders/reminders.json, outside instances/: an instance cannot forge the
operator's Done or Snooze, nor read another instance's reminders. Every change goes through `_store()` (flock on a
side lock file + atomic replace), since the broker of each run, the web/app API and the scheduler all write it; each
change also appends one line to audit.jsonl.

When a reminder falls due, `fire_due` claims its fire time in `fired_for` and pushes immediately for reminders
that notify the operator. The web server claims instance delivery in `told_for` and `told_at`, then records `delivered_for`
after sending the note. The scheduler claims the inbox fallback in `delivered_for` if the firing has been unclaimed
for ten minutes or the web claim is ten minutes old and still undelivered. The supervisor leases the push before
queuing it and records its result in `pushed_for` and `pushed_at`. Older reminders can opt out through `notify_operator`.
Instances keep their own follow-ups in goals or notes, or use `commit_to` for promised work.

A moment reminder waits for the operator's iPhone to report an arrival, departure or car connection, and fires
only while its instance may see his location (core.location_enabled). At firing, due_at becomes the receipt time
and fired_for is claimed at once. With notify_operator false it wakes the instance with its own note: at most once in
WAKE_GAP for the same moment and WAKES_A_DAY times a day in all; past that the note waits for the next time.
Switching his location off between a firing and its delivery stops the note to the instance.

Instances use reminders only when the operator switched them on for that instance (core.reminders_enabled); switched
off, the broker neither offers nor runs the reminder tools, while the reminders already made still fire and stay
the operator's to finish."""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from . import core

STATUSES = ("open", "snoozed", "done", "cancelled")
ACTIVE = ("open", "snoozed")
ID = re.compile(r"r-\d{8}-[0-9a-f]{8}")
TITLE_CHARS, BODY_CHARS, REASON_CHARS = 140, 2000, 300
ACTIVE_PER_INSTANCE = 50
CREATES_PER_RUN = 5
MAX_AHEAD = timedelta(days=366)
SNOOZES = {
    "15m": timedelta(minutes=15), "1h": timedelta(hours=1), "3h": timedelta(hours=3),
    "3d": timedelta(days=3), "1w": timedelta(days=7),
}
WALL_SNOOZES = ("tomorrow", "evening", "saturday", "monday")
EVENING_HOUR = 19
DONE_KEPT = timedelta(days=30)       # finished reminders older than this leave the store (the audit keeps them)
RADIUS_M = (100, 5000)               # a place's circle: iOS region monitoring is unreliable below ~100 m
DEFAULT_RADIUS_M = 200
LABEL_CHARS = 140
PUSH_LEASE = timedelta(seconds=60)
PUSH_RETRY = timedelta(hours=1)
ARRIVAL_FRESH = timedelta(minutes=30)   # a report sent later than this (a queue drained hours on) fires nothing
CAR_FRESH = timedelta(minutes=10)
WAKE_GAP = timedelta(minutes=30)        # an instance's own notes: one wake per same moment in this long
WAKES_A_DAY = 10                        # and this many in any 24 hours, over all its moments
GROUPED_PUSH_CHARS = 600
OWN_NOTE_TIME = ("reminder {} is your own note for a moment and takes no time: complete it, or set a new one for the "
                 "next moment")


class Refused(ValueError):
    """A request the store refuses: its message says why, for the instance or the operator."""


def _dir():
    return core.SUP_DIR / "reminders"


@contextmanager
def store_lock():
    """The lock every writer of reminders.json holds (the store's own changes, an instance's deletion)."""
    folder = _dir()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def _store(write: bool = False):
    """The store's rows by id, under an exclusive lock across processes; written back (atomically) when `write`."""
    folder = _dir()
    path = folder / "reminders.json"
    with store_lock():
        try:
            rows = json.loads(path.read_text()).get("reminders", {})
        except FileNotFoundError:
            rows = {}
        except (OSError, ValueError) as e:   # never silently start over on top of a store that could not be read
            raise RuntimeError(f"reminders store {path} unreadable: {type(e).__name__}: {e}") from e
        yield rows
        if write:
            _save(rows)


def _save(rows: dict) -> None:
    """Replace the store while its lock is held."""
    folder = _dir()
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".reminders-")
    with os.fdopen(fd, "w") as f:
        json.dump({"reminders": rows}, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, folder / "reminders.json")


def _audit(row: dict, op: str, by: str, note: str = "") -> None:
    try:
        with (_dir() / "audit.jsonl").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(json.dumps({"at": _now_iso(), "id": row["id"], "instance": row.get("instance"), "op": op,
                                "by": by, "rev": row["rev"], "status": row["status"], "note": note[:REASON_CHARS]},
                               ensure_ascii=False) + "\n")
    except OSError as e:   # the change is saved already: a lost audit line is logged, never undoes it
        core.log(f"reminders: audit line for {row['id']} not written: {e}")


def _now() -> datetime:
    return datetime.now().astimezone()


def _now_iso() -> str:
    return _now().isoformat(timespec="seconds")


def parse_time(value, tz: str | None = None, now: datetime | None = None) -> datetime:
    """An aware datetime from ISO-8601: with an offset, or naive with an IANA `tz`, or naive in this Mac's zone."""
    if not isinstance(value, str) or not value.strip():
        raise Refused("give an ISO-8601 date-time such as 2026-12-01T09:00:00+01:00")
    try:
        at = datetime.fromisoformat(value.strip())
    except ValueError:
        raise Refused(f"due_at {value[:60]!r} is not an ISO-8601 date-time (e.g. 2026-12-01T09:00:00+01:00)")
    if at.tzinfo is None:
        if tz:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            try:
                at = at.replace(tzinfo=ZoneInfo(tz))
            except (ZoneInfoNotFoundError, ValueError):
                raise Refused(f"unknown time zone {tz[:60]!r} (an IANA name such as Europe/Rome)")
        else:
            at = at.astimezone()            # this Mac's local zone
    return at


def _check_due(at: datetime, now: datetime) -> None:
    if at <= now:
        raise Refused(f"due_at {at.isoformat(timespec='minutes')} is not in the future (now "
                      f"{now.isoformat(timespec='minutes')})")
    if at - now > MAX_AHEAD:
        raise Refused("due_at is more than a year ahead")


def _text(value, field: str, limit: int, required: bool = False) -> str:
    text = str(value or "").strip()
    if field == "title":
        text = " ".join(text.split())
    if required and not text:
        raise Refused(f"{field} is required")
    if len(text) > limit:
        raise Refused(f"{field} is {len(text)} characters; at most {limit}")
    return text


def _due_stamp(value, tz: str | None, now: datetime) -> str | None:
    if value is None or value == "":
        return None
    at = parse_time(value, tz, now)
    _check_due(at, now)
    return at.isoformat(timespec="seconds")


def fire_at(row: dict) -> str | None:
    """The snooze time, the due time, or None for a reminder without either."""
    return row["snoozed_until"] if row["status"] == "snoozed" and row.get("snoozed_until") else row["due_at"]


def public(row: dict) -> dict:
    """A reminder as the apps and the instance see it."""
    from . import reminder_threads

    keys = ("id", "instance", "title", "body", "due_at", "status", "snoozed_until", "notify_operator", "created_by",
            "created_at", "updated_at", "completed_at", "completed_by", "note", "source", "rev", "fired_for", "place",
            "arrived_at", "moment")
    out = {k: row.get(k) for k in keys}
    out["fire_at"] = at = fire_at(row)
    out["due"] = row["status"] in ACTIVE and at is not None and _parse(at) <= _now()
    out["thread_instance"], out["thread_id"] = reminder_threads._thread(row["instance"], row["id"])
    return out


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def place(latitude, longitude, radius_m=None, label="") -> dict:
    """A place reminder's circle, checked: its centre, its radius in metres (RADIUS_M, default DEFAULT_RADIUS_M), and
    the name it is shown by."""
    def number(value, field, low, high):
        if type(value) not in (int, float) or not low <= value <= high:   # bool, NaN and text fail here
            raise Refused(f"{field} is a number from {low:g} to {high:g}")
        return float(value)
    radius = DEFAULT_RADIUS_M if radius_m is None or radius_m == "" else radius_m
    return {"label": _text(label, "place", LABEL_CHARS, True),
            "latitude": round(number(latitude, "latitude", -90, 90), 6),
            "longitude": round(number(longitude, "longitude", -180, 180), 6),
            "radius_m": round(number(radius, "radius_m", *RADIUS_M))}


def create(instance: str | None, title, due_at, *, body="", tz: str | None = None, by: str,
           source: dict | None = None, at_place: dict | None = None, notify_operator: bool = True) -> dict:
    """Set an open timed or arrival reminder."""
    return _create(instance, title, due_at, body=body, tz=tz, by=by, source=source, at_place=at_place,
                   notify_operator=notify_operator)


def create_moment(instance: str, title, *, body="", moment: str, at_place: dict | None, notify_operator: bool,
                  source: dict | None = None) -> dict:
    """Set a departure or car reminder for its instance."""
    return _create(instance, title, None, body=body, by=instance, source=source, at_place=at_place,
                   notify_operator=notify_operator, moment=moment)


def _create(instance, title, due_at, *, body, tz=None, by, source, at_place, notify_operator, moment=None) -> dict:
    now = _now()
    title, body = _text(title, "title", TITLE_CHARS, True), _text(body, "body", BODY_CHARS)
    if moment not in (None, "leave", "car") or (moment == "leave" and at_place is None) \
            or (moment == "car" and at_place is not None):
        raise Refused("a departure needs a place and a car reminder has no place")
    event = at_place is not None or moment == "car"
    if event and (instance is None or due_at):
        raise Refused("a moment reminder belongs to an instance and has no due time")
    if not event and not notify_operator:
        raise Refused("only a moment reminder can be an instance's own note")
    row = {"id": f"r-{now:%Y%m%d}-{secrets.token_hex(4)}", "instance": instance, "title": title, "body": body,
           "due_at": _due_stamp(due_at, tz, now), "status": "open", "snoozed_until": None,
           "notify_operator": bool(notify_operator), "place": at_place, "arrived_at": None, "moment": moment,
           "created_by": "operator" if by == "operator" else "instance", "source": source or None,
           "created_at": now.isoformat(timespec="seconds"), "updated_at": now.isoformat(timespec="seconds"),
           "completed_at": None, "completed_by": None, "rev": 1, "fired_for": None, "told_for": None,
           "delivered_for": None, "pushed_for": None, "pushed_at": None,
           "push_claimed_at": None, "push_claimed_for": None}
    with _store(True) as rows:
        if instance is not None and sum(r["instance"] == instance and r["status"] in ACTIVE
                                        for r in rows.values()) >= ACTIVE_PER_INSTANCE:
            raise Refused(f"{instance} has {ACTIVE_PER_INSTANCE} active reminders already: complete or cancel some")
        if event:
            _wait_again(row, now, rows)
        rows[row["id"]] = row
        _prune(rows, now)
    _audit(row, "create", by)
    if by == "operator":
        from . import apns
        apns.refresh_widgets()
    return public(row)


def _prune(rows: dict, now: datetime) -> None:
    """Finished reminders older than DONE_KEPT leave the store (each tick: fire_due), as the docs promise."""
    for rid, r in list(rows.items()):
        try:
            if r["status"] not in ACTIVE and now - _parse(r["updated_at"]) > DONE_KEPT:
                del rows[rid]
        except (KeyError, TypeError, ValueError):
            pass


def get(rid: str) -> dict | None:
    with _store() as rows:
        row = rows.get(rid)
    return public(row) if row else None


def _is_active(row: dict, fired_for: str) -> bool:
    try:
        return row.get("status") in ACTIVE and fired_for is not None and fire_at(row) == fired_for
    except KeyError:
        return False


def _can_deliver(current: dict, claimed: dict) -> bool:
    fired = claimed["fired_for"]
    if _moment_firing(current) and not core.location_enabled(current["instance"]):
        return False                    # switched off since it fired: the note would say where he is
    # A scheduler takeover changes delivered_for under the same lock used to send the note.
    return (current.get("fired_for") == fired and current.get("fired_at") == claimed.get("fired_at")
            and _is_active(current, fired)
            and current.get("delivered_for", fired) == claimed.get("delivered_for", fired))


def listing(instance: str | None = None, status: str = "active", limit: int = 200) -> list[dict]:
    """Active reminders by fire time, then undated and finished reminders newest first within each group.
    `instance` filters to that instance's reminders. `status` accepts active, all, or one of STATUSES."""
    if status not in ("active", "all", *STATUSES):
        raise Refused(f"status must be active, all or one of {', '.join(STATUSES)}")
    with _store() as rows:
        picked = [r for r in rows.values() if (instance is None or r["instance"] == instance)
                  and (status == "all" or (r["status"] in ACTIVE if status == "active" else r["status"] == status))]
    active, undated = [], []
    for r in picked:
        if r["status"] in ACTIVE:
            at = fire_at(r)
            if at is None:
                undated.append(r)
            else:
                active.append((_parse(at), r))
    active.sort(key=lambda pair: pair[0])
    undated.reverse()
    undated.sort(key=lambda r: _parse(r["created_at"]), reverse=True)
    done = sorted((r for r in picked if r["status"] not in ACTIVE), key=lambda r: r["updated_at"], reverse=True)
    return [public(r) for r in ([r for _, r in active] + undated + done)[:limit]]


def counts(instance: str | None = None) -> dict:
    """Count active reminders with and without a fire time, those already due, and every reminder still kept."""
    now = _now()
    with _store() as rows:
        mine = [r for r in rows.values() if instance is None or r["instance"] == instance]
    active = [r for r in mine if r["status"] in ACTIVE]
    times = [at for r in active if (at := fire_at(r)) is not None]
    return {"due": sum(_parse(at) <= now for at in times), "open": len(times),
            "undated_open": len(active) - len(times), "kept": len(mine)}


def _change(rid: str, by: str, instance: str | None, expect_rev: int | None, op: str, note: str, apply) -> dict:
    """Apply `apply(row, now, rows)` to one reminder under the lock. An instance (`instance` given) changes only its own."""
    now = _now()
    with _store(True) as rows:
        row = rows.get(str(rid or "").strip())
        if row is None or (instance is not None and row["instance"] != instance):
            raise Refused(f"no reminder {str(rid)[:40]!r}" + (" of yours" if instance is not None else ""))
        if expect_rev is not None and int(expect_rev) != row["rev"]:
            raise Refused(f"reminder {row['id']} changed meanwhile (now at revision {row['rev']}): reload it")
        apply(row, now, rows)
        row["rev"] += 1
        row["updated_at"] = now.isoformat(timespec="seconds")
        saved = dict(row)
    _audit(saved, op, by, note)
    if by == "operator":
        from . import apns
        apns.refresh_widgets()
    return public(saved)


def _active(row: dict) -> None:
    if row["status"] not in ACTIVE:
        raise Refused(f"reminder {row['id']} is {row['status']} already")


def update(rid: str, *, by: str, instance: str | None = None, expect_rev: int | None = None, title=None, body=None,
           due_at=None, tz: str | None = None) -> dict:
    """Change an active reminder's text or time. An empty due time clears it and ends any snooze."""
    if title is None and body is None and due_at is None:
        raise Refused("nothing to change: give title, body or due_at")

    def apply(row, now, rows):
        _active(row)
        if instance is not None and row["created_by"] == "operator":
            raise Refused("the operator made this reminder: only he changes it")
        if due_at is not None and _waiting(row):
            hidden = instance is not None and not core.location_enabled(instance)
            raise Refused(f"reminder {row['id']} {_moment_text(row, hidden=hidden)}: "
                          "cancel it and set a timed one instead")
        if due_at and _moment(row) and not row["notify_operator"]:    # a way round the wake limit
            raise Refused(OWN_NOTE_TIME.format(row["id"]))
        if title is not None:
            row["title"] = _text(title, "title", TITLE_CHARS, True)
        if body is not None:
            row["body"] = _text(body, "body", BODY_CHARS)
        if due_at is not None:
            at = _due_stamp(due_at, tz, now)
            row.update(due_at=at, status="open", snoozed_until=None)
            if _moment(row):
                row["moment_for"] = None         # its next firing is this time, not the moment
            if at is None:
                row.update(fired_for=None, told_for=None, delivered_for=None, pushed_for=None, pushed_at=None,
                           push_claimed_at=None, push_claimed_for=None)
                if _moment(row):
                    _wait_again(row, now, rows)
    return _change(rid, by, instance, expect_rev, "update", "", apply)


def _wall_snooze(preset: str, tz: str | None, now: datetime) -> datetime:
    if tz:
        zone = parse_time(now.replace(tzinfo=None).isoformat(), tz, now).tzinfo
        now = now.astimezone(zone)
    wall = now.replace(tzinfo=None)
    hour = EVENING_HOUR if preset == "evening" else 9
    target = wall.replace(hour=hour, minute=0, second=0, microsecond=0)
    if preset == "tomorrow":
        target += timedelta(days=1)
    elif preset == "evening":
        if target <= wall:
            target += timedelta(days=1)
    else:
        weekday = 5 if preset == "saturday" else 0
        target += timedelta(days=(weekday - wall.weekday()) % 7)
        if target <= wall:
            target += timedelta(days=7)
    return parse_time(target.isoformat(), tz, now)


def snooze(rid: str, *, by: str, until=None, preset: str | None = None, tz: str | None = None,
           instance: str | None = None, expect_rev: int | None = None, fired_for: str | None = None) -> dict:
    """Fire again at `until` or use 15m, 1h, 3h, 3d, 1w, tomorrow, evening, saturday, or monday.
    The 3d and 1w presets keep the current local time. An undated reminder gets the new time as its due time."""
    def apply(row, now, rows):
        _active(row)
        _same_firing(row, fired_for)
        if instance is not None and row["created_by"] == "operator":
            raise Refused("the operator made this reminder: only he changes it")
        if _waiting(row):
            raise Refused(f"reminder {row['id']} {_moment_text(row)}: there is no time to snooze yet")
        if preset in WALL_SNOOZES:
            at = _wall_snooze(preset, tz, now)
        elif preset in SNOOZES:
            delay = SNOOZES[preset]
            if delay.days:
                wall = now.replace(tzinfo=None)
                if tz:
                    zone = parse_time(wall.isoformat(), tz, now).tzinfo
                    wall = now.astimezone(zone).replace(tzinfo=None)
                at = parse_time((wall + delay).isoformat(), tz, now)
            else:
                at = now + delay
        elif preset is not None:
            raise Refused(f"preset must be one of {', '.join((*SNOOZES, *WALL_SNOOZES))}")
        else:
            at = parse_time(until, tz, now)
        _check_due(at, now)
        stamp = at.isoformat(timespec="seconds")
        if row["due_at"] is None:            # released apps decode due_at as a date in every reminder that fires
            row.update(due_at=stamp)
        else:
            row.update(status="snoozed", snoozed_until=stamp)
    return _change(rid, by, instance, expect_rev, "snooze", "", apply)


def finish(rid: str, status: str, *, by: str, note: str = "", instance: str | None = None,
           expect_rev: int | None = None, fired_for: str | None = None) -> dict:
    """Mark done or cancelled. An instance must say why (`note`), and cannot finish one the operator made."""
    if status not in ("done", "cancelled"):
        raise Refused("status must be done or cancelled")
    note = _text(note, "note", REASON_CHARS, required=instance is not None)

    def apply(row, now, rows):
        _active(row)
        _same_firing(row, fired_for)
        if instance is not None and row["created_by"] == "operator":
            raise Refused("the operator made this reminder: only he completes or cancels it")
        row.update(status=status, completed_at=now.isoformat(timespec="seconds"),
                   completed_by="operator" if by == "operator" else by, note=note or None)
    return _change(rid, by, instance, expect_rev, status, note, apply)


def _same_firing(row: dict, fired_for: str | None) -> None:
    """A notification's button acts on the firing it showed: a reminder moved to another time since is not finished
    or snoozed by it."""
    if fired_for is not None and (at := fire_at(row)) != fired_for:
        change = f"was moved to {at}" if at is not None else "has no date"
        raise Refused(f"reminder {row['id']} {change} since this notification: open Reminders")


def reopen(rid: str, *, by: str, expect_rev: int | None = None) -> dict:
    """The operator's undo of Done/Cancel: open again; one past its time fires again at once."""
    def apply(row, now, rows):
        if row["status"] in ACTIVE:
            raise Refused(f"reminder {row['id']} is {row['status']} already")
        # fired_for too: one past its time fires again at once, as this promises
        row.update(status="open", snoozed_until=None, completed_at=None, completed_by=None, note=None,
                   fired_for=None, told_for=None, delivered_for=None, pushed_for=None, pushed_at=None,
                   push_claimed_at=None, push_claimed_for=None)
        if _moment(row) and row.get("moment_for", "") is not None:   # one moved to a time keeps that time
            _wait_again(row, now, rows)
    return _change(rid, by, None, expect_rev, "reopen", "", apply)


# -- falling due -------------------------------------------------------------------------------------------------------
def _claim_due(now: datetime) -> list[dict]:
    """Active reminders whose fire time has come and not fired yet, marked fired (claimed) before they are told."""
    with _store(True) as rows:
        due = []
        for rid, row in rows.items():
            try:   # one malformed row (an offset-less time, a missing field) never holds back the others
                if (row["status"] in ACTIVE and (at := fire_at(row)) is not None
                        and at != row.get("fired_for") and _parse(at) <= now):
                    # A legacy row's previous firing was already handled. Its next firing can be claimed.
                    row.setdefault("told_for", row.get("fired_for"))
                    row.setdefault("delivered_for", row.get("fired_for"))
                    row.update(fired_for=at, fired_at=now.isoformat(), pushed_for=None, pushed_at=None,
                               push_claimed_at=None, push_claimed_for=None)
                    due.append(dict(row))
            except (KeyError, TypeError, ValueError) as e:
                core.log(f"reminders: {rid} skipped, malformed: {type(e).__name__}: {e}")
        _prune(rows, now)
    return due


def seconds_until_next_fire() -> float | None:
    """Seconds to the next active, unfired time, or None if there is none."""
    now = _now()
    with _store() as rows:
        waits = []
        for row in rows.values():
            try:
                if row["status"] in ACTIVE and (at := fire_at(row)) and at != row.get("fired_for"):
                    waits.append((_parse(at) - now).total_seconds())
            except (KeyError, TypeError, ValueError):
                continue
    return max(0, min(waits)) if waits else None


def claim_untold(now: datetime, *, older_than: timedelta | None = None) -> list[dict]:
    """Claim new firings for the web pass or stale, undelivered firings for the scheduler."""
    claimed = []
    with _store() as rows:
        for rid, row in rows.items():
            fired = row.get("fired_for")
            if not row.get("instance") or not fired or "told_for" not in row:
                continue
            told = row["told_for"] == fired
            try:
                if older_than is None:
                    if told:
                        continue
                    row.setdefault("delivered_for", row["told_for"])
                    row["told_at"] = now.isoformat()
                else:
                    if told and row.get("delivered_for", fired) == fired:
                        continue
                    since = row.get("told_at") if told else row.get("fired_at") or fired
                    if not since or now - _parse(since) < older_than:
                        continue
                    row["delivered_for"] = fired
            except (TypeError, ValueError) as e:
                core.log(f"reminders: {rid} skipped, malformed firing time: {e}")
                continue
            row["told_for"] = fired
            claimed.append(dict(row))
        if claimed:
            _save(rows)
    return claimed


def _needs_push(row: dict) -> bool:
    fired = row.get("fired_for")
    return bool(fired and row.get("pushed_for", fired) != fired and row.get("notify_operator")
                and _is_active(row, fired))


def _push_groups(rows: list[dict]) -> list[list[dict]]:
    """What each notification tells: one reminder, or all those one car connection fired."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        together = _moment(row) == "car" and _moment_firing(row) and row.get("fired_at")
        groups.setdefault(f"car {together}" if together else row["id"], []).append(row)
    return list(groups.values())


def _may_push(row: dict, current: dict, now: datetime) -> bool:
    if (not _needs_push(current) or current["fired_for"] != row["fired_for"]
            or current.get("fired_at") != row.get("fired_at")):
        return False
    fired = current["fired_for"]
    if current.get("push_claimed_for") == fired and (claimed := current.get("push_claimed_at")):
        return (now - _parse(claimed) >= PUSH_LEASE
                and now - _parse(current.get("fired_at") or fired) < PUSH_RETRY)
    return True


def _push_event(told: list[dict]) -> dict:
    titles = [(f"{r['instance']}: " if r.get("instance") else "") + r["title"] for r in told]
    first = told[0]
    if len(told) == 1:
        return {"title": titles[0], "body": first.get("body") or "Reminder", "url": reminder_url(first["id"]),
                "tag": "reminder-" + first["id"], "reminder_at": first["fired_for"]}
    text = ". ".join(titles)
    if len(text) > GROUPED_PUSH_CHARS:
        text = text[:GROUPED_PUSH_CHARS - 1].rstrip() + "…"
    # `grouped`: the apps show it without Done and Snooze, which would act on the first reminder only.
    return {"title": f"{len(told)} reminders", "body": text,
            "url": reminder_url(first["id"]), "tag": f"reminders-{first['fired_at']}", "grouped": True}


def _notify_firing(*group: dict) -> None:
    """Lease the push of these firings across processes; record the result only after notify returns."""
    ids = ", ".join(row["id"] for row in group)
    try:
        with _store() as rows:
            now = _now()
            told = [rows[row["id"]] for row in group if _may_push(row, rows.get(row["id"], {}), now)]
            if not told:
                return
            lease = now.isoformat()
            for current in told:
                current.update(push_claimed_at=lease, push_claimed_for=current["fired_for"])
            _save(rows)
        ids = ", ".join(row["id"] for row in told)
        from . import webpush
        devices = webpush.notify(_push_event(told))
        pushed_at = _now_iso() if devices else None
        with _store() as rows:
            for row in told:
                current, fired = rows.get(row["id"], {}), row["fired_for"]
                if (current.get("fired_for") == fired and current.get("fired_at") == row.get("fired_at")
                        and _is_active(current, fired) and current.get("push_claimed_at") == lease
                        and current.get("push_claimed_for") == fired):
                    current.update(pushed_for=fired, pushed_at=pushed_at, push_claimed_at=None, push_claimed_for=None)
            _save(rows)
        core.log(f"reminders: {ids} " + ("pushed to the operator" if devices else "no devices to notify"))
    except Exception as e:
        core.log(f"reminders: {ids} notification failed: {type(e).__name__}: {e}")


def _push_status(row: dict) -> str:
    if not row["notify_operator"]:
        return "The operator was not notified."
    if row.get("pushed_for") == row.get("fired_for") and row.get("fired_for"):
        if at := row.get("pushed_at"):
            return f"SHAFT notified the operator's devices at {_parse(at).astimezone():%H:%M}."
        return "SHAFT could not notify any of the operator's devices."
    return "SHAFT has not managed to notify the operator's devices yet."


def _instance_note(row: dict, *, threaded: bool = False) -> str:
    who = "The operator's reminder" if row["created_by"] == "operator" else "Your reminder"
    lines = [f"{who} {row['id']} is due now: {row['title']}"]
    if _moment_firing(row):
        subject = who if row["notify_operator"] else "Your note to yourself"
        event = {"arrive": "reports him at", "leave": "reports that he left",
                 "car": "reports that he got in the car"}[_moment(row)]
        if row.get("place"):
            event += f" {row['place']['label']}"
        lines = [f"{subject} {row['id']}: the operator's iPhone {event} "
                 f"({_parse(row['arrived_at']).astimezone():%H:%M}). {row['title']}"]
    if row.get("body"):
        lines.append(row["body"])
    lines.append(_push_status(row))
    if _moment(row) == "car" and _moment_firing(row):
        lines.append("While he is in the car, use send_message for anything he needs to hear. Send a short "
                     "notification that reads aloud well. Do not start a conversation or include links or tables.")
    elif row["notify_operator"] and not threaded:
        lines.append("Do your part first with the tools you have. Message the operator only if you add something "
                     "he needs (what you found or prepared, or what only he can do). Unless his devices were "
                     "notified, always message him, even if you have nothing to add.")
    elif not row["notify_operator"] and _moment(row):
        lines.append("Tell him only if it helps him now.")
    if row["created_by"] != "operator":
        move = "reminder_update to change its time, " if row["notify_operator"] or not _moment(row) else ""
        lines.append(f"Use reminder_complete when it is done, {move}or reminder_cancel if it is no longer needed.")
    return "\n\n".join(lines)


def _to_inbox(name: str, text: str, *, topic: str = "reminders",
              on_written: Callable[[Path], None] | None = None) -> None:
    """Write and log a supervisor note. Let the caller remember delivery before logging it."""
    from . import messages
    stamp = datetime.now()
    sender = f"supervisor ({topic})"
    path = core.safe_write(core.INSTANCES / name, f"inbox/{stamp:%Y%m%d-%H%M%S-%f}-from-supervisor-{topic}.md",
                           f"From: {sender}\nTo: {name}\nKind: note\nDate: {stamp:%Y-%m-%d %H:%M}\n\n{text}\n")
    if on_written is not None:
        on_written(path)
    messages.record(core.SUP_DIR, path, sender, name, "note", stamp, text)


def _tell_inbox(row: dict) -> None:
    """Send the fallback note. A paused instance reads it after resume."""
    from .autonomy import event_wake

    name, rid = row["instance"], row["id"]
    try:
        if not (core.INSTANCES / name).is_dir():
            core.log(f"reminders: {rid} not told to {name}: no such instance")
            return
        with _store() as rows:
            current = rows.get(rid, {})
            if not _can_deliver(current, row):
                return
            _to_inbox(name, _instance_note(current))
            if current.get("delivered_for") != row["fired_for"]:
                current["delivered_for"] = row["fired_for"]
                _save(rows)
        event_wake(name, f"reminder {rid} due")
        core.log(f"reminders: {rid} told to {name} via inbox fallback")
    except (Exception, SystemExit) as e:
        core.log(f"reminders: {rid} not told to {name}: {type(e).__name__}: {e}")


def fire_due(now: datetime | None = None) -> int:
    """Push due reminders and handle stale, undelivered instance firings."""
    now = now or _now()
    try:
        due = _claim_due(now)
    except Exception as e:
        core.log(f"reminders: due reminders not read: {type(e).__name__}: {e}")
        return 0
    try:
        with _store() as rows:
            pending = [row for row in rows.values() if _needs_push(row)]
        for group in _push_groups(pending):
            _notify_firing(*group)
    except Exception as e:
        core.log(f"reminders: pending pushes not read: {type(e).__name__}: {e}")
    for row in due:
        core.log(f"reminders: {row['id']} fired" + (f" for {row['instance']}" if row.get("instance") else ""))
    try:
        untold = claim_untold(now, older_than=timedelta(minutes=10))
    except Exception as e:
        core.log(f"reminders: inbox fallback claims not read: {type(e).__name__}: {e}")
    else:
        for row in untold:
            _tell_inbox(row)
    return len(due)


# -- waiting for a moment --------------------------------------------------------------------------------------------
def _moment(row: dict) -> str | None:
    return row.get("moment") or ("arrive" if row.get("place") else None)


def _moment_text(row: dict, *, past: bool = False, hidden: bool = False) -> str:
    """`hidden`: for an instance that may not see his location now, which is told neither the place nor the event."""
    if hidden:
        return "waits for a place or event you cannot see while your location access is off"
    moment = _moment(row)
    if moment == "car":
        return "he got in the car" if past else "fires when he gets in the car"
    if past:
        verb = "left" if moment == "leave" else "arrived at"
        return f"he {verb} {row['place']['label']}"
    verb = "leaves" if moment == "leave" else "arrives at"
    return f"fires when he {verb} {row['place']['label']}"


def _waiting(row: dict) -> bool:
    return _moment(row) is not None and not row.get("arrived_at")


def _moment_firing(row: dict) -> bool:
    """Its current firing is the moment itself: not a snooze's, nor a time it was moved to since (`moment_for`, absent
    in rows fired before it was kept)."""
    if row.get("moment_for", row.get("fired_for")) != row.get("fired_for"):
        return False
    return bool(_moment(row) and row.get("arrived_at") and row.get("fired_for") == row.get("due_at")
                and row["status"] != "snoozed")


def _wait_again(row: dict, now: datetime, rows: dict) -> None:
    moment = _moment(row)
    row.update(due_at=None, arrived_at=None)
    row.pop("moment_for", None)
    if moment == "arrive":
        row["wait_leave"] = there_now(row["place"], rows)
    elif moment == "leave":
        row["wait_there"] = not there_now(row["place"], rows)
    # A queued report from before this wait cannot fire it. A fix's time has whole seconds: an arrival may share one.
    row["waiting_since"] = now.isoformat(timespec="seconds" if moment == "arrive" else "auto")


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres (haversine), as the apps' LocationFilter computes it."""
    import math
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(min(1.0, h)))


def _off(report: dict, circle: dict) -> tuple[float, float]:
    d = distance_m(report["latitude"], report["longitude"], circle["latitude"], circle["longitude"])
    return d, float(report.get("accuracy_m") or 0)


def inside(report: dict, circle: dict) -> bool:
    """The report's fix falls in the circle: its centre within the radius, widened by the fix's own uncertainty up to
    one more radius, and the fix no coarser than twice the radius (a 1 km fix cannot say he reached a 200 m circle;
    the iPhone's own report on entering the circle has the radius as its accuracy)."""
    d, accuracy = _off(report, circle)
    return accuracy <= 2 * circle["radius_m"] and d <= circle["radius_m"] + min(accuracy, circle["radius_m"])


def outside(report: dict, circle: dict) -> bool:
    """The report's fix is surely out of the circle: even its uncertainty does not reach it."""
    d, accuracy = _off(report, circle)
    return d - accuracy > circle["radius_m"]


def _within(circle: dict, other: dict) -> bool:
    """`circle` lies in `other`, or is the same."""
    d = distance_m(circle["latitude"], circle["longitude"], other["latitude"], other["longitude"])
    return d + circle["radius_m"] <= other["radius_m"]


def _crossed(report: dict, rows: dict) -> dict | None:
    """The circle whose edge the iPhone reports crossing: it sends the watched circle itself, centre and radius."""
    if report.get("arrived_at"):        # a visit
        return None
    for row in rows.values():
        circle = row.get("place")
        if circle and (circle["latitude"], circle["longitude"], circle["radius_m"]) == (
                report["latitude"], report["longitude"], report.get("accuracy_m")):
            return circle
    return None


def _was_inside(report: dict, circle: dict, crossed: dict | None) -> bool:
    """He is in the circle, or was as he left. Crossing the edge of another circle says so only of one around it."""
    return _within(crossed, circle) if crossed else inside(report, circle)


def _went_out(report: dict, circle: dict, crossed: dict | None) -> bool:
    """He is out of the circle. Leaving one circle does not take him out of a larger one around it, nor does ending a
    visit out of one wider than DEFAULT_RADIUS_M: that one's own edge, or a fix beyond it, does."""
    if outside(report, circle):
        return True
    if report.get("kind") != "left":
        return False
    if crossed:
        return _within(circle, crossed)
    return inside(report, circle) and circle["radius_m"] <= DEFAULT_RADIUS_M


def _same_moment(row: dict, other: dict) -> bool:
    if _moment(row) != _moment(other):
        return False
    if _moment(row) == "car":
        return True
    a, b = row["place"], other["place"]
    return distance_m(a["latitude"], a["longitude"], b["latitude"], b["longitude"]) <= max(a["radius_m"], b["radius_m"])


def _wakes(rows: dict, now: datetime) -> list[tuple[dict, datetime]]:
    """The instances' own notes a moment fired in the last 24 hours, one entry per firing."""
    return [(row, at) for row in rows.values() for at in map(_parse, row.get("wakes") or [])
            if now - at < timedelta(days=1)]


def _may_wake(row: dict, before: list[tuple[dict, datetime]], fired: list[dict], now: datetime) -> bool:
    """Its own note may wake the instance now. Several notes for this one event count one by one towards the day's
    limit, and do not hold each other back."""
    mine = [(r, at) for r, at in before if r["instance"] == row["instance"]]
    together = sum(r["instance"] == row["instance"] and not r["notify_operator"] for r in fired)
    return len(mine) + together < WAKES_A_DAY and not any(
        now - at < WAKE_GAP and _same_moment(row, r) for r, at in mine)


def puts_him_in(report: dict, circle: dict, rows: dict | None = None) -> bool:
    """An iPhone report, his last one, that has him in the circle. `rows`: the store's, when its lock is held."""
    if rows is None:
        with _store() as rows:
            return puts_him_in(report, circle, rows)
    return report["kind"] != "left" and _was_inside(report, circle, _crossed(report, rows))


def there_now(circle: dict, rows: dict) -> bool:
    """His last iPhone report puts him inside the circle (and is not a departure): a place reminder made now fires
    only after he has left and come back."""
    from . import location
    try:
        last = [r for r in location.reports() if r.get("source") != "mac"][-1:]
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return False
    return bool(last) and puts_him_in(last[0], circle, rows)


def arrived(report: dict, now: datetime | None = None) -> list[str]:
    """Fire the place reminders a report just kept (location.record) answers: arrivals inside a circle, departures
    from one. Only the iPhone's reports count (a Mac's says where the Mac is), never one sent long after it happened
    nor one made before the reminder; only for instances that may still see his location. An arrival reminder made
    while he was there (`wait_leave`) first waits for him to be away; a departure reminder made while he was not
    (`wait_there`) first waits to see him there. Returns the ids fired."""
    if report.get("source") == "mac":
        return []
    now = now or _now()
    try:
        at = _parse(report["at"])
    except (KeyError, TypeError, ValueError):
        return []
    if now - at > ARRIVAL_FRESH:
        return []
    return _fire_moment(at, now, report)


def in_car(at: datetime | str, now: datetime | None = None) -> list[str]:
    """Fire reminders waiting for this fresh car connection. Return the ids fired."""
    now = now or _now()
    if isinstance(at, str):
        at = _parse(at)
    if now - at > CAR_FRESH:
        return []
    return _fire_moment(min(at, now), now)   # a phone clock ahead never answers a reminder made after he got in


def _waiting_on_location(row: dict) -> bool:
    return bool(row.get("instance") and row["status"] in ACTIVE and _waiting(row)
                and core.location_enabled(row["instance"]))


def _fire_moment(at: datetime, now: datetime, report: dict | None = None) -> list[str]:
    fired, changed = [], False
    stamp = now.isoformat(timespec="seconds")
    observed = report["at"] if report is not None else at.isoformat()
    from . import location
    with _store() as rows:
        if location.forgotten(at):          # deleted since it was received
            return []
        before = _wakes(rows, now)
        crossed = _crossed(report, rows) if report is not None else None
        for rid, row in rows.items():
            try:
                moment = _moment(row)
                if (moment == "car") != (report is None) or not _waiting_on_location(row):
                    continue
                since = _parse(row.get("waiting_since") or row["created_at"])
                if at < since or (moment != "arrive" and at == since):
                    continue
                if report is not None:
                    left = report.get("kind") == "left"
                    circle = row["place"]
                    if moment == "leave":
                        visit = report.get("arrived_at")   # a whole visit: he came and left since the wait began
                        was_there, out = _was_inside(report, circle, crossed), _went_out(report, circle, crossed)
                        if row.get("wait_there") and not (left and visit and _parse(visit) >= since
                                                          and was_there and out):
                            if was_there and not out:
                                row.update(wait_there=False, waiting_since=at.isoformat())
                                changed = True
                            continue
                        if not out:
                            continue
                    elif row.get("wait_leave"):
                        if _went_out(report, circle, crossed):
                            row.update(wait_leave=False, waiting_since=at.isoformat())
                            changed = True
                        continue
                    elif left or not _was_inside(report, circle, crossed):
                        continue
                if not row["notify_operator"]:
                    if not _may_wake(row, before, fired, now):
                        if moment == "leave":           # this time is missed: it waits for the next one
                            row.update(wait_there=True, waiting_since=at.isoformat())
                        elif moment == "arrive":
                            row.update(wait_leave=True, waiting_since=at.isoformat())
                        changed = True
                        core.log(f"reminders: {rid} not fired for {row['instance']}: past its wake limit, waits on")
                        continue
                    kept = [w for w in row.get("wakes") or [] if now - _parse(w) < timedelta(days=1)]
                    row["wakes"] = [*kept, now.isoformat()]
                # Claim the firing now so the web pass can tell the instance without another scheduler tick.
                row.update(moment_for=stamp, due_at=stamp, arrived_at=observed, status="open", snoozed_until=None,
                           fired_for=stamp, fired_at=now.isoformat(), told_for=None, delivered_for=None, pushed_for=None, pushed_at=None,
                           push_claimed_at=None, push_claimed_for=None, rev=row["rev"] + 1, updated_at=stamp)
                fired.append(dict(row))
            except (KeyError, TypeError, ValueError) as e:
                core.log(f"reminders: {rid} skipped, malformed moment: {type(e).__name__}")
        if fired or changed:
            _save(rows)
    for group in _push_groups(fired):
        _notify_firing(*group)
    for row in fired:
        op, event = {"arrive": ("arrived", "arrival"), "leave": ("left", "departure"),
                     "car": ("in_car", "car connection")}[_moment(row)]
        _audit(row, op, "supervisor")
        core.log(f"reminders: {row['id']} fired for {row['instance']} on {event}")
    return [r["id"] for r in fired]


def places() -> list[dict]:
    """The circles still waiting for him, of instances that may see his location: what the iPhone app watches (iOS
    region monitoring), so a crossing is reported when it happens rather than at the next visit or larger move. An
    arrival that first waits for him to leave is watched as a departure until he has."""
    with _store() as rows:
        return [{"id": r["id"], "moment": "leave" if r.get("wait_leave") else _moment(r),
                 **{k: r["place"][k] for k in ("latitude", "longitude", "radius_m")}}
                for r in rows.values() if r.get("place") and _waiting_on_location(r)]


def car_waiting() -> bool:
    with _store() as rows:
        return any(r.get("moment") == "car" and _waiting_on_location(r) for r in rows.values())


def reminder_url(rid: str) -> str:
    """Where a reminder's push points: the web UI's Reminders page, naming it for the apps."""
    return f"/reminders?reminder={rid}"


def reminder_of(event: dict) -> str | None:
    """The reminder a push is about (reminder_url), else None."""
    import urllib.parse
    parts = urllib.parse.urlsplit(event.get("url", ""))
    found = urllib.parse.parse_qs(parts.query).get("reminder", [""])[0] if parts.path == "/reminders" else ""
    return found if ID.fullmatch(found) else None

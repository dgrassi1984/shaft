"""Fire due reminders and manage their threads. Archive finished, unpinned threads after KEEP_H hours."""
from __future__ import annotations

import fcntl
import json
import threading
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from . import core, reminders
from .core import knob, positive_int
from .event_threads import _noted_in, _parse_ts, _save

EVERY_S = knob("SHAFT_REMINDER_THREADS_EVERY_S", "30", positive_int,
               "maximum seconds between passes that fire reminders and open their threads",
               group="Inbox and benchmarks", services=("web",))[0]
KEEP_H = knob("SHAFT_REMINDER_THREADS_KEEP_H", "12", positive_int,
              "hours after a reminder finishes or goes missing (and quiet hours when written in) before an unpinned thread closes",
              group="Inbox and benchmarks", services=("web",))[0]
FORGET_AFTER = timedelta(days=30)


class InstanceRequired(reminders.Refused):
    """The operator must choose an instance for a reminder of their own."""


def _dir() -> Path:
    return core.SUP_DIR / "reminder-threads"


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("invalid instance name")
    return _dir() / f"{name}.json"


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {"reminders": {}}


@contextmanager
def _locked(name: str):
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read(path)
        before = json.dumps(data, sort_keys=True)
        try:
            yield data["reminders"]
        finally:
            _save(path, data, before)


def _open(name: str, row: dict, now: datetime) -> dict:
    from . import web_chat, work_groups

    title = row["title"]
    key = "reminder:" + row["id"]
    group = work_groups.resolve(name, {key: row})[key]["group"]
    try:
        chat = web_chat.new_thread(name, "", "⏰ " + title, group=group["id"] if group else None)
    except web_chat.Refused:
        if not group:
            raise
        chat = web_chat.new_thread(name, "", "⏰ " + title)
    core.log(f"reminder threads: {name}: opened {chat['id']} for «{title}»")
    return {"cid": chat["id"], "title": title, "opened": now.isoformat(), "fired": []}


def open_for(rid: str, instance: str | None = None) -> tuple[dict, bool]:
    """Open or return the reminder's thread without delivering a message."""
    from . import web_chat

    def find(rows):
        if (row := rows.get(rid)) is None:
            raise reminders.Refused(f"no reminder {rid!r}")
        return row

    with reminders._store() as rows:
        assigned = find(rows)["instance"]
    if assigned is not None and instance is not None and assigned != instance:
        raise reminders.Refused(f"reminder {rid} belongs to {assigned}")
    name = assigned if assigned is not None else instance
    if name is None:
        raise InstanceRequired("Choose an instance to open a thread for this reminder.")
    if not isinstance(name, str) or not core.NAME_RE.fullmatch(name) or name not in core.instance_names():
        raise reminders.Refused(f"no instance named {name!r}")
    # Publish the entry before releasing the store lock so two choices for an unassigned reminder serialize.
    with ExitStack() as locks, _locked(name) as entries:
        locks.enter_context(web_chat._inst_lock(name))
        row = find(locks.enter_context(reminders._store()))
        opened = _thread(assigned, rid)[1] is None
        if opened:
            try:
                entries[rid] = _open(name, row, reminders._now())
            except web_chat.Refused as e:
                raise reminders.Refused(str(e)) from None
    return reminders.public(row), opened


def _tell(name: str, row: dict, cid: str) -> None:
    from . import messages

    title = row["title"]
    at = datetime.fromisoformat(row["fired_for"]).astimezone()
    text = reminders._instance_note(row, threaded=row["notify_operator"])
    if row["notify_operator"] and not (row.get("moment") == "car" and reminders._moment_firing(row)):
        text += ("\n\nDo your part first with the tools you have. "
                 f"Read the thread with read_thread(id='{cid}'), then send_message(to='operator', conversation='{cid}') "
                 "only when you add something he needs: what you found or prepared, or what only he can do. "
                 "Never merely repeat the reminder. Unless his devices were notified, always send it, "
                 "even if you have nothing to add.")
    messages.deliver_background(name, text, shown=f"⏰ {title} · due {at:%H:%M} — {name} looks at it here",
                                thread=(cid, title), settled=True)


def _deliver(row: dict, now: datetime) -> None:
    from . import web_chat

    name, rid = row["instance"], row["id"]
    delivered = False
    try:
        if not (core.INSTANCES / name).is_dir():
            core.log(f"reminder threads: {rid} not told to {name}: no such instance")
            return
        with _locked(name) as entries, web_chat._inst_lock(name), reminders._store() as rows:
            current = rows.get(rid, {})
            if not reminders._can_deliver(current, row):
                return
            entry = entries.get(rid)
            if not entry or not _is_open(name, entry["cid"]):
                entry = entries[rid] = _open(name, current, now)
            _tell(name, current, entry["cid"])
            delivered = True
            current["delivered_for"] = row["fired_for"]
            reminders._save(rows)
            entry["fired"].append(row["fired_for"])
    except (Exception, SystemExit) as e:
        core.log(f"reminder threads: {name}: {rid}: {type(e).__name__}: {e}")
        if not delivered:
            reminders._tell_inbox(row)


def _tidy(name: str, entry: dict, row: dict | None, now: datetime) -> None:
    """Close a finished or missing reminder's unpinned, idle thread with no queued messages once KEEP_H hours have
    passed since it finished and its thread opened (and, when written in, since the thread last moved)."""
    from . import order, web_chat

    if entry.get("closed"):
        return
    cid = entry["cid"]
    with web_chat._inst_lock(name):
        chat = web_chat.load(cid)
        if not chat or chat.get("state") == "ended":
            ended = (chat or {}).get("ended")
            entry["closed"] = datetime.fromisoformat(ended).astimezone().isoformat() if ended else now.isoformat()
            return
        if chat.get("reopened"):        # taken back by the operator: only they archive it again
            return
        if row is None:
            finished = entry.setdefault("missing_since", now.isoformat())
        else:
            entry.pop("missing_since", None)
            finished = row.get("completed_at") if row["status"] not in reminders.ACTIVE else None
        if not finished:
            return
        since = max(datetime.fromisoformat(finished), datetime.fromisoformat(entry["opened"]))
        if since + timedelta(hours=KEEP_H) > now:
            return
        if chat.get("queued") or chat.get("state") != "idle" or cid in order.pinned_threads(name):
            return
        touched = bool(chat.get("turns") or _noted_in(name, cid))
        if touched:
            last = _parse_ts(web_chat.updated(name, chat))
            if last is None or last + timedelta(hours=KEEP_H) > now:
                return
        try:
            web_chat.end(cid, why="reminder")
        except web_chat.Refused as e:
            core.log(f"reminder threads: {name}: {cid} not closed: {e}")
            return
        entry["closed"] = now.isoformat()
        why = f", quiet for {KEEP_H} h" if touched else ""
        core.log(f"reminder threads: {name}: closed {cid} («{entry['title']}»){why}")


def run_pass(now: datetime | None = None) -> None:
    clock = reminders._now if now is None else lambda: now
    now = clock()
    try:
        claimed = reminders.claim_untold(now)
        for row in claimed:
            _deliver(row, clock())
        paths = list(_dir().glob("*.json"))
        if not paths:
            return
        with reminders._store() as rows:
            pass
        now = clock()
    except (Exception, SystemExit) as e:
        core.log(f"reminder threads: pass failed: {type(e).__name__}: {e}")
        return
    for path in paths:
        name = path.stem
        try:
            with _locked(name) as entries:
                for rid, entry in list(entries.items()):
                    row = rows.get(rid)
                    _tidy(name, entry, row, now)
                    if ((closed := entry.get("closed")) and now - datetime.fromisoformat(closed) >= FORGET_AFTER
                            and not _is_open(name, entry["cid"])):      # not one the operator reopened
                        del entries[rid]
        except (Exception, SystemExit) as e:
            core.log(f"reminder threads: {name}: could not tidy: {type(e).__name__}: {e}")


def start() -> threading.Event:
    """Run the reminder pass until the returned stop event is set."""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            wait = EVERY_S
            try:
                reminders.fire_due()
                run_pass()
                if (delay := reminders.seconds_until_next_fire()) is not None:
                    wait = min(wait, delay)
            except (Exception, SystemExit) as e:
                try:
                    core.log(f"reminder threads: pass failed: {type(e).__name__}: {e}")
                except (Exception, SystemExit):
                    pass
            stop.wait(max(1, wait))

    threading.Thread(target=loop, daemon=True, name="reminder-threads").start()
    return stop


@lru_cache(maxsize=256)
def _index(path: Path, stamp: tuple) -> dict[str, str]:
    try:
        return {rid: e["cid"] for rid, e in _read(path)["reminders"].items()
                if isinstance(e, dict) and isinstance(e.get("cid"), str) and e["cid"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


@lru_cache(maxsize=512)
def _chat_open(name: str, cid: str, stamp: tuple) -> bool:
    from . import web_chat

    chat = web_chat.load(cid)
    return bool(chat and chat.get("instance") == name and chat.get("state") != "ended")


def _is_open(name: str, cid: str) -> bool:
    from . import web_chat

    stamp = core.file_stamp(web_chat._dir() / f"{cid}.json")
    return bool(stamp and _chat_open(name, cid, stamp))


def _entries(name: str) -> dict[str, str]:
    if not name or not core.NAME_RE.fullmatch(name):
        return {}
    path = _path(name)
    return _index(path, stamp) if (stamp := core.file_stamp(path)) else {}


def _reminder_id(name: str, cid: str) -> str | None:
    return next((rid for rid, recorded in _entries(name).items() if recorded == cid), None)


def thread_ids(name: str) -> set[str]:
    """Every thread id ever recorded for `name`'s reminders (open or closed), cached by state file stamp."""
    return set(_entries(name).values())


def _thread(name: str | None, rid: str) -> tuple[str | None, str | None]:
    for candidate in core.instance_names() if name is None else (name,):
        if (cid := _entries(candidate).get(rid)) and _is_open(candidate, cid):
            return candidate, cid
    return None, None


def thread_id(name: str | None, rid: str) -> str | None:
    """Read the thread ID without reparsing unchanged state or chat files."""
    return _thread(name, rid)[1]

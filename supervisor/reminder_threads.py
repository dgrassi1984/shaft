"""Open reminder threads in the web process, push if the instance has not replied in time, and close finished unpinned
threads KEEP_H hours after the reminder finishes or goes missing (and after KEEP_H quiet hours when written in)."""
from __future__ import annotations

import fcntl
import json
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from . import core, reminders
from .core import knob, positive_int
from .event_threads import _noted_in, _parse_ts, _save

EVERY_S = knob("SHAFT_REMINDER_THREADS_EVERY_S", "30", positive_int,
               "seconds between two passes that open threads for due reminders",
               group="Inbox and benchmarks", services=("web",))[0]
GRACE_S = knob("SHAFT_REMINDER_THREADS_GRACE_S", "600", positive_int,
               "seconds an instance has to notify the operator after receiving a reminder in its thread",
               group="Inbox and benchmarks", services=("web",))[0]
KEEP_H = knob("SHAFT_REMINDER_THREADS_KEEP_H", "12", positive_int,
              "hours after a reminder finishes or goes missing (and quiet hours when written in) before an unpinned thread closes",
              group="Inbox and benchmarks", services=("web",))[0]
FORGET_AFTER = timedelta(days=30)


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


def _tell(name: str, row: dict, cid: str) -> None:
    from . import messages

    title = row["title"]
    at = datetime.fromisoformat(row["fired_for"]).astimezone()
    text = reminders._instance_note(row, threaded=row["notify_operator"])
    if row["notify_operator"]:
        text += ("\n\nThe operator has NOT been notified: you tell them. Do your part first. Use the tools you have "
                 "to check mail, look something up, or prepare what the operator needs. "
                 f"Read the thread with read_thread(id='{cid}'), then send_message(to='operator', conversation='{cid}') "
                 "with what you found and what only the operator can do. That message is what reaches their devices. "
                 "Always send it, even if you could add nothing (then just remind them in one line).")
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
            chat = web_chat.load(entry["cid"]) if entry and not entry.get("closed") else None
            if not chat or chat.get("state") == "ended":
                entry = entries[rid] = _open(name, current, now)
            _tell(name, row, entry["cid"])
            delivered = True
            current["delivered_for"] = row["fired_for"]
            reminders._save(rows)
            entry["fired"].append(row["fired_for"])
            entry.update(told_at=now.isoformat(timespec="seconds"), fired_at=row.get("fired_at"))
    except (Exception, SystemExit) as e:
        core.log(f"reminder threads: {name}: {rid}: {type(e).__name__}: {e}")
        if not delivered:
            reminders._tell_inbox(row)
        else:
            reminders._notify_firing(row)  # the note went out but the thread state could not be saved


def _notify(name: str, entry: dict, row: dict, now: datetime, history: list[dict]) -> None:
    from . import web_alerts

    if (not reminders._needs_push(row) or row.get("instance") != name or not entry.get("told_at")
            or entry["fired"][-1:] != [row["fired_for"]] or entry.get("fired_at") != row.get("fired_at")):
        return
    told = datetime.fromisoformat(entry["told_at"])
    deadline = told + timedelta(seconds=GRACE_S)
    for message in history:
        if message.get("from") != name or message.get("to") != "operator":
            continue
        try:
            sent = datetime.fromisoformat(message["ts"]).astimezone()
        except (KeyError, TypeError, ValueError):
            continue
        if told <= sent <= min(deadline, now) and web_alerts._cid_of_message(message) == entry["cid"]:
            reminders._notify_firing(row, replied=True)
            return
    if now >= deadline:
        reminders._notify_firing(row)


def _tidy(name: str, entry: dict, row: dict | None, now: datetime) -> None:
    """Close a finished or missing reminder's unpinned, idle thread with no queued messages once KEEP_H hours have
    passed since it finished (and, when written in, since the thread last moved)."""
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
        if not finished or datetime.fromisoformat(finished) + timedelta(hours=KEEP_H) > now:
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
    from . import messages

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
        history = messages.history() if any(r.get("instance") and reminders._needs_push(r) for r in rows.values()) else []
    except (Exception, SystemExit) as e:
        core.log(f"reminder threads: pass failed: {type(e).__name__}: {e}")
        return
    for path in paths:
        name = path.stem
        try:
            with _locked(name) as entries:
                for rid, entry in list(entries.items()):
                    row = rows.get(rid)
                    if row:
                        _notify(name, entry, row, now, history)
                    _tidy(name, entry, row, now)
                    if (closed := entry.get("closed")) and now - datetime.fromisoformat(closed) >= FORGET_AFTER:
                        del entries[rid]
        except (Exception, SystemExit) as e:
            core.log(f"reminder threads: {name}: could not tidy: {type(e).__name__}: {e}")


def start() -> threading.Event:
    """Run the reminder pass until the returned stop event is set."""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                run_pass()
            except (Exception, SystemExit) as e:
                try:
                    core.log(f"reminder threads: pass failed: {type(e).__name__}: {e}")
                except (Exception, SystemExit):
                    pass
            stop.wait(EVERY_S)

    threading.Thread(target=loop, daemon=True, name="reminder-threads").start()
    return stop


@lru_cache(maxsize=256)
def _index(path: Path, stamp: tuple) -> dict[str, str]:
    try:
        return {rid: e["cid"] for rid, e in _read(path)["reminders"].items() if not e.get("closed")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


@lru_cache(maxsize=512)
def _chat_open(cid: str, stamp: tuple) -> bool:
    from . import web_chat

    chat = web_chat.load(cid)
    return bool(chat and chat.get("state") != "ended")


@lru_cache(maxsize=256)
def _all_cids(path: Path, stamp: tuple) -> frozenset[str]:
    try:
        items = _read(path).get("reminders")
        if not isinstance(items, dict):
            return frozenset()
        return frozenset(e["cid"] for e in items.values() if isinstance(e, dict) and isinstance(e.get("cid"), str) and e["cid"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return frozenset()


def thread_ids(name: str) -> set[str]:
    """Every thread id ever recorded for `name`'s reminders (open or closed), cached by state file stamp."""
    if not name or not core.NAME_RE.fullmatch(name):
        return set()
    path = _path(name)
    stamp = core.file_stamp(path)
    return set(_all_cids(path, stamp)) if stamp else set()


def thread_id(name: str | None, rid: str) -> str | None:
    """Read the thread ID without reparsing unchanged state or chat files."""
    from . import web_chat

    if not name or not core.NAME_RE.fullmatch(name):
        return None
    path = _path(name)
    if (stamp := core.file_stamp(path)) and (cid := _index(path, stamp).get(rid)):
        if (chat_stamp := core.file_stamp(web_chat._dir() / f"{cid}.json")) and _chat_open(cid, chat_stamp):
            return cid
    return None

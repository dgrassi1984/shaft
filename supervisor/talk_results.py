"""Cycle results spoken in the app while Talk is open."""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import core, messages, pushes, receipts
from .hostspool import Spool

OPEN_S = 20
RECENT_S = 600
RESULTS_MAX = 20
CLOSED_KEPT = 8       # closed sessions of a chat whose late polls are still known
SESSION = re.compile(r"[A-Za-z0-9-]{1,64}")


def _path(name: str, chat_id: str) -> Path | None:
    if (isinstance(name, str) and core.NAME_RE.fullmatch(name)
            and isinstance(chat_id, str) and re.fullmatch(r"web-[A-Za-z0-9]+", chat_id)):
        return core.SUP_DIR / "talk-open" / name / f"{chat_id}.json"
    return None


def _read(path: Path | None, *, live: bool = False) -> dict:
    if path:
        try:
            with path.open() as f:
                # Read the age and contents of the same snapshot if a poll replaces it meanwhile.
                if not live or time.time() - os.fstat(f.fileno()).st_mtime <= OPEN_S:
                    mark = json.load(f)
                    if (isinstance(mark, dict) and isinstance(mark.get("session"), str)
                            and SESSION.fullmatch(mark["session"])
                            and type(mark.get("since")) is int and type(mark.get("over")) is bool):
                        return mark
        except (OSError, ValueError):
            pass
    return {}


def is_open(name: str, chat_id: str) -> bool:
    mark = _read(_path(name, chat_id), live=True)
    return bool(mark) and not mark["over"]


def speakable(row: dict) -> bool:
    """Whether a message a cycle sent into a conversation has words to read aloud: a file alone is notified as ever."""
    return (row.get("to") == "operator" and bool(row.get("thread")) and not row.get("talk")
            and bool(messages.text_without_attachments(row).strip()))


def _results(name: str, chat_id: str) -> list[dict]:
    """The messages marked at sending (messages.record) as waiting for the Talk open in this chat, oldest first."""
    return [row for row in messages.shared() if row.get("talk_wait") and row.get("thread") == chat_id
            and row.get("from") == name and not row.get("cancelled")]


def poll(name: str, chat_id: str, session: str, said: list[str], over: bool, platform: str,
         ended: bool = False) -> list[dict]:
    """What the app is to say now. `said` is kept and a closing noted also once the chat has ended."""
    path = _path(name, chat_id)
    if path is None or not SESSION.fullmatch(session):
        return []
    results = None
    if said:
        files, results = set(said), _results(name, chat_id)
        for row in results:
            if row["file"] in files:
                receipts.note(name, {"file": row["file"]}, receipts.device_source(platform), "voice")
    if ended and not path.exists():
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mark, live = _read(path), is_open(name, chat_id)
        closed = mark.get("closed") if isinstance(mark.get("closed"), list) else []
        mine = mark.get("session") == session
        if session in closed or mine and mark["over"]:
            return []                                  # a late poll does not open it again
        since = mark["since"] if mine or live else int(time.time())      # a second device talks in it too
        if over:
            closed = [session, *closed][:CLOSED_KEPT]
        if over and live and not mine:                 # the other one goes on
            mark["closed"] = closed
        else:
            mark = {"session": session, "since": since, "over": over or ended, "closed": closed}
        Spool.write(path, mark)
    if over or ended:
        return []
    found = []
    for row in results if results is not None else _results(name, chat_id):
        # One left unsaid when Talk closed a moment ago is still news. Older, it is in the chat and was notified.
        at = receipts._time(row.get("ts"))
        if at is not None and at.timestamp() >= since - RECENT_S:
            found.append(row)
    if not found:
        return []
    notified = pushes.claimed()
    found = [row for row in found if row["file"] not in notified and not receipts.person_saw(name, row["file"])]
    return [{"file": row["file"], "text": messages.text_without_attachments(row)} for row in found[:RESULTS_MAX]]

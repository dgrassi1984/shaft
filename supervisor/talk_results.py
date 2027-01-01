"""Cycle results spoken in the app while Talk is open."""
from __future__ import annotations

import fcntl
import json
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


def _read(path: Path | None) -> dict:
    """{"since", "sessions": {session: when it last asked}, "given": {file: session to say it}, "closed": [session]}
    of a chat, or {}."""
    try:
        mark = json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}
    good = (isinstance(mark, dict) and type(mark.get("since")) is int and isinstance(mark.get("closed"), list)
            and isinstance(mark.get("sessions"), dict)
            and isinstance(mark.get("given"), dict)
            and all(type(at) in (int, float) for at in mark["sessions"].values()))
    return mark if good else {}


def _live(mark: dict) -> dict:
    """The sessions that asked within OPEN_S: each device in Talk there is one."""
    now = time.time()
    return {session: at for session, at in mark.get("sessions", {}).items() if 0 <= now - at <= OPEN_S}


def is_open(name: str, chat_id: str) -> bool:
    return bool(_live(_read(_path(name, chat_id))))


def speakable(row: dict) -> bool:
    """Whether a message a cycle sent into a conversation has words to read aloud: a file alone is notified as ever."""
    return (row.get("to") == "operator" and bool(row.get("thread")) and not row.get("talk")
            and bool(messages.text_without_attachments(row).strip()))


def _results(name: str, chat_id: str, cleared: str) -> list[dict]:
    """The messages marked at sending (messages.record) as waiting for the Talk open in this chat, oldest first.
    `cleared`: when the chat last started fresh; what was said before is no longer of it."""
    return [row for row in messages.shared() if row.get("talk_wait") and row.get("thread") == chat_id
            and row.get("from") == name and not row.get("cancelled") and row["ts"] >= cleared]


def _aloud(row: dict) -> str:
    """Its words, and the choices of a question after them."""
    options = (row.get("choices") or {}).get("options") or []
    return "\n\n".join([messages.text_without_attachments(row), *(f"{option['label']}." for option in options)])


def poll(name: str, chat_id: str, session: str, said: list[str], over: bool, platform: str,
         ended: bool = False, cleared: str = "") -> list[dict]:
    """What the app is to say now. `said` is kept and a closing noted also once the chat has ended. Each result is
    given to one session, and to another only when that one closes or vanishes. Raises OSError when `said` could not
    be kept: the app tells it again."""
    path = _path(name, chat_id)
    if path is None or not SESSION.fullmatch(session):
        return []
    for row in _results(name, chat_id, "") if said else []:
        if row["file"] in said and not receipts.note(name, {"file": row["file"]}, receipts.device_source(platform), "voice"):
            raise OSError("what was said could not be kept")
    if ended and not path.exists():
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mark = _read(path)
        live, closed = _live(mark), mark.get("closed", [])
        if session in closed:
            return []                                  # a late poll does not open it again
        # A second device talks in it too, and one back from a gap goes on with what it had.
        since = mark["since"] if live or session in mark.get("sessions", {}) else int(time.time())
        live.pop(session, None)
        if over:
            closed = [session, *closed][:CLOSED_KEPT]
        else:
            live[session] = time.time()
        given = {file: to for file, to in mark.get("given", {}).items() if to in live}
        mark = {"since": since, "sessions": {} if ended else live, "given": given, "closed": closed}
        Spool.write(path, mark)
        if over or ended:
            return []
        found = []
        for row in _results(name, chat_id, cleared):
            # One left unsaid when Talk closed a moment ago is still news. Older, it is in the chat and was notified.
            at = receipts._time(row.get("ts"))
            if (at is not None and at.timestamp() >= since - RECENT_S and not row["read"]
                    and given.get(row["file"], session) == session):
                found.append(row)
        if not found:
            return []
        # Read after the mark is written: a notification about to go out was claimed by now, or sees Talk open.
        notified, results = pushes.claimed(), []
        for row in found:
            if len(results) == RESULTS_MAX:
                break
            if row["file"] not in notified and not receipts.person_saw(name, row["file"]):
                results.append({"file": row["file"], "text": _aloud(row)})
        mine = {result["file"]: session for result in results}
        if any(given.get(file) != session for file in mine):
            Spool.write(path, mark | {"given": given | mine})
        return results

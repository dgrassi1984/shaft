"""Cycle results spoken in the app while Talk is open."""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import core, messages, receipts
from .hostspool import Spool

OPEN_S = 20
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


def _since(name: str, chat_id: str) -> int | None:
    mark = _read(_path(name, chat_id), live=True)
    return mark["since"] if mark and not mark["over"] else None


def is_open(name: str, chat_id: str) -> bool:
    return _since(name, chat_id) is not None


def _text(name: str, chat_id: str, row: dict) -> str:
    if (row.get("from") == name and row.get("to") == "operator" and row.get("thread") == chat_id
            and not row.get("talk") and not row.get("cancelled")):
        return messages.text_without_attachments(row)
    return ""


def _results(name: str, chat_id: str):
    try:
        rows = messages.log_rows(core.SUP_DIR / messages.LOG_NAME)
    except FileNotFoundError:
        return
    for row in rows:
        if (text := _text(name, chat_id, row)) and row.get("file"):
            yield row, text


def poll(name: str, chat_id: str, session: str, said: list[str], over: bool, platform: str) -> list[dict]:
    path = _path(name, chat_id)
    if path is None or not SESSION.fullmatch(session):
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = int(time.time())
        mark = _read(path)
        if said:
            files = set(said)
            for row, _ in _results(name, chat_id):
                if row["file"] in files:
                    receipts.note(name, {"file": row["file"]}, receipts.device_source(platform), "voice")
        if mark.get("session") == session:
            if mark["over"]:
                return []
        else:
            closed = mark.get("closed") if isinstance(mark.get("closed"), list) else []
            if session in closed:
                return []
            # A delayed poll can arrive after a different session replaced the closed mark.
            closed = ([mark["session"]] if mark.get("over") else []) + closed
            mark = {"session": session, "since": now, "over": False, "closed": closed[:CLOSED_KEPT]}
        mark["over"] = over
        Spool.write(path, mark)
        if over:
            return []
        found = [(at, row["file"], text) for row, text in _results(name, chat_id)
                 if (at := receipts._time(row.get("ts"))) and at.timestamp() >= mark["since"]]
        results = []
        for _, file, text in sorted(found):
            if not receipts.person_saw(name, file):
                results.append({"file": file, "text": text})
                if len(results) == 20:
                    break
        return results

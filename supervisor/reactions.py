"""Emoji reactions on chat messages, by the operator and by the instance, kept in an append-only supervisor log.

A reaction is a quiet acknowledgement: it is never a message — it is not in messages.jsonl, it reaches no inbox, wakes
no one and never pushes a notification. Each side holds at most one reaction per message: a new one replaces it, an
empty one takes it back. A message is addressed as feedback addresses it (feedback.key): a chat turn by (chat, k), a
logged message by its file.
"""
from __future__ import annotations

import copy
import fcntl
import json
import unicodedata
from datetime import datetime

from . import core

OPERATOR, INSTANCE = "operator", "instance"
EMOJI_MAX = 16          # characters: a flag or a family is several code points, a word is not an emoji
_cache: dict = {"stamp": None, "rows": {}}


def _file():
    return core.SUP_DIR / "reactions.jsonl"


def key(target: dict) -> str:
    if target["kind"] == "chat":
        return f"chat:{target['chat']}:{target['k']}"
    return f"message:{target['file']}"


def valid_emoji(emoji: str) -> bool:
    """One emoji (with its modifiers, joiners and variation selectors), never text: what a reaction may be."""
    if not isinstance(emoji, str) or not emoji or len(emoji) > EMOJI_MAX or emoji != emoji.strip():
        return False
    for ch in emoji:
        cat = unicodedata.category(ch)
        if ch.isascii() and ch not in "#*0123456789":   # keycaps (#️⃣, 1️⃣) start with one; letters never
            return False
        if cat.startswith(("L", "Z", "C")) and ch not in "‍️︎" and not 0xE0020 <= ord(ch) <= 0xE007F:
            return False
    return any(not ch.isascii() for ch in emoji)


def _valid_target(target) -> bool:
    return isinstance(target, dict) and (
        (target.get("kind") == "chat" and isinstance(target.get("chat"), str) and type(target.get("k")) is int
         and target["k"] >= 0)
        or (target.get("kind") == "message" and isinstance(target.get("file"), str) and target["file"]))


def put(instance: str, by: str, target: dict, emoji: str, login: str = "") -> list[dict]:
    """Set (`emoji`) or take back ("") `by`'s reaction on the message `target`; the message's reactions after it."""
    if by not in (OPERATOR, INSTANCE):
        raise ValueError(f"unknown reactor {by!r}")
    if not _valid_target(target):
        raise ValueError("a reaction needs a message: a chat turn (chat, k) or a message file")
    if emoji and not valid_emoji(emoji):
        raise ValueError(f"{emoji!r} is not one emoji")
    row = {"ts": datetime.now().isoformat(timespec="seconds"), "instance": instance, "by": by,
           "target": {k: target[k] for k in (("kind", "chat", "k") if target["kind"] == "chat" else ("kind", "file"))},
           "emoji": emoji, **({"login": login} if login else {})}
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    _wake_feeds()
    return of(instance, target)


def _wake_feeds() -> None:
    """A feed held by a long-poll shows the reaction at once, not at its next half-second look."""
    from . import web_chat
    with web_chat.chat_saved:
        web_chat.chat_saved.notify_all()


def _rows() -> dict[str, dict[str, dict[str, dict]]]:
    """{instance: {message key: {by: {emoji, ts}}}}, folded; a broken line is skipped, never the feed broken."""
    path = _file()
    try:
        st = path.stat()
    except OSError:
        return {}
    stamp = (str(path), st.st_ino, st.st_mtime_ns, st.st_size)
    if _cache["stamp"] != stamp:
        folded: dict = {}
        with path.open("rb") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not (isinstance(row, dict) and isinstance(row.get("instance"), str)
                        and row.get("by") in (OPERATOR, INSTANCE) and _valid_target(row.get("target"))
                        and isinstance(row.get("emoji"), str) and isinstance(row.get("ts"), str)):
                    continue
                mine = folded.setdefault(row["instance"], {}).setdefault(key(row["target"]), {})
                if row["emoji"]:
                    mine[row["by"]] = {"emoji": row["emoji"], "ts": row["ts"]}
                else:
                    mine.pop(row["by"], None)
        _cache.update(stamp=stamp, rows=folded)
    return _cache["rows"]


def by_target(instance: str) -> dict[str, dict[str, dict]]:
    """{message key: {by: {emoji, ts}}} of the instance's messages that hold a reaction."""
    return copy.deepcopy({k: v for k, v in _rows().get(instance, {}).items() if v})


def listed(held: dict[str, dict] | None) -> list[dict]:
    """What the apps show under a message: the operator's first, then the instance's."""
    held = held or {}
    return [{"by": by, "emoji": held[by]["emoji"]} for by in (OPERATOR, INSTANCE) if by in held]


def of(instance: str, target: dict) -> list[dict]:
    return listed(_rows().get(instance, {}).get(key(target)))


def note(held: dict[str, dict] | None, instance_name: str) -> str:
    """How a reaction reads in the conversation the instance is shown (web_chat._dialogue): one line, or ""."""
    held = held or {}
    parts = ([f"the operator reacted {held[OPERATOR]['emoji']}"] if OPERATOR in held else []) + \
            ([f"I reacted {held[INSTANCE]['emoji']}"] if INSTANCE in held else [])
    return f"[{'; '.join(parts)}]" if parts else ""

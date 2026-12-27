"""The operator's read marks, shared by native apps and web browsers.

seen.json holds {"operator": {instance: {cid: {last, last_count, at}}}}.
Writes and migration are atomic under a lock. Legacy timestamp-only marks keep
that comparison until the conversation is read again. Stdlib only.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime

STORE = "seen.json"
_lock = threading.Lock()


def _rank(mark: dict) -> tuple:
    return (mark.get("last") or mark.get("at") or "", mark.get("last_count", -1))


def _operator(data: dict) -> dict:
    """Fold device and legacy single-conversation marks into the shared store."""
    from . import web_chat
    shared = {}
    for instances in data.values():
        for name, marks in (instances or {}).items():
            marks = marks or {}
            if "version" in marks or "last" in marks or "at" in marks:
                chats = web_chat.chats(name)
                opened = [c for c in chats if c.get("state") != "ended"]
                def activity(c):
                    turns = c.get("turns") or []
                    return (turns[-1]["ts"] if turns else c.get("created", ""), c.get("created", ""))
                chat = max(opened, key=activity) if opened else next(iter(chats), None)
                marks = {"from": marks, **({web_chat.public_id(name, chat["id"]): marks} if chat else {})}
            target = shared.setdefault(name, {})
            for cid, mark in marks.items():
                if cid not in target or _rank(mark) > _rank(target[cid]):
                    target[cid] = mark
    return {"operator": shared}


def _marks(device: str, name: str) -> dict:
    """Read shared marks; device is retained for caller compatibility only."""
    from . import web
    with _lock:
        old = web._read(STORE)
        data = _operator(old)
        if data != old:
            web._write(STORE, data)
        return data["operator"].get(name, {})


def shared_mark(name: str, cid: str) -> dict | None:
    """Read an actual shared mark, without pairing fallbacks or migrating the store on a reply."""
    from . import core
    try:
        data = json.loads((core.SUP_DIR / "web" / STORE).read_text())
    except FileNotFoundError:
        return None
    # The file is atomically replaced. Legacy folding can consult chats, so do it outside the seen lock.
    return _operator(data)["operator"].get(name, {}).get(cid)


def _advance(name: str, cid: str, mark: dict) -> None:
    from . import web
    with _lock:
        old = web._read(STORE)
        data = _operator(old)
        marks = data["operator"].setdefault(name, {})
        if cid not in marks or _rank(mark) > _rank(marks[cid]):
            marks[cid] = {**mark, "at": datetime.now().isoformat(timespec="seconds")}
        if data != old:
            web._write(STORE, data)


def seen(device: str, name: str, version: str, cid: str | None = None) -> bool:
    """Accept only the drawn feed version. device is unused for shared storage."""
    from . import web_chat
    model = web_chat.from_feed(name) if cid == "from" else web_chat.feed(name, cid)
    if model is None or model["version"] != version:
        return False
    key = cid or (model.get("chat") or {}).get("id") or "from"
    key = web_chat.public_id(name, key) or "from"
    _advance(name, key, {"version": version, "last": model["last"], "last_count": model["last_count"]})
    return True


def seen_until(device: str, name: str, cid: str, last: str) -> bool:
    """Mark actual instance items at or before last. device is unused for storage.

    Bound future browser stamps to the feed, so later arrivals remain unread.
    """
    return _seen_until(device, name, cid, last, None)


def _seen_until(device: str, name: str, cid: str, last: str, count: int | None) -> bool:
    """Bound browser counts to both the rendered items and the current feed."""
    from . import web_chat
    model = web_chat.from_feed(name, whole=True) if cid == "from" else web_chat.feed(name, cid, whole=True)
    if model is None:
        return False
    stamps = [i["ts"] for i in _reply_items(name, model) if i["ts"] <= last]
    if stamps:
        at = max(stamps)
        available = model["last_count"] if at == model["last"] else stamps.count(at)
        count = available if count is None else min(count, available)
        _advance(name, web_chat.public_id(name, cid) or "from", {"last": at, "last_count": count})
    return True


def _beyond(ts: str, count: int, since: str, seen_count: int | None) -> bool:
    return ts > since or (ts == since and seen_count is not None and count > seen_count)


def _unheard_replies(name: str, chat: dict, heard: set[int], since: str, seen_count: int | None) -> set[int | str]:
    from . import web_chat

    clear = web_chat._last_clear(chat)
    turns = [{**t, "k": k} for k, t in enumerate(chat["turns"])
             if not t.get("reaction_only") and not (t["role"] == "user" and (t.get("hidden") or t.get("retried")))]
    sent = web_chat.sent_during(name, chat, chat.get("state") == "ended")
    remaining = set()
    count = 0
    for item in web_chat.in_time(turns, sent, lambda item: item["ts"]):
        if clear and not web_chat._after(item, clear):
            continue
        k = item.get("k")
        if k is None:
            if item.get("to") != "operator":
                continue
        elif item["role"] != "assistant" or (not item.get("retried") and web_chat.empty_stopped_reply(item)):
            continue
        ts = item["ts"]
        if ts == since:
            count += 1  # Heard replies and retried placeholders still occupy their positions in the mark.
        if _beyond(ts, count, since, seen_count) and k not in heard and not (item.get("retried") or item.get("hidden")):
            remaining.add(k if k is not None else item["file"])
    return remaining


def _unread_feeds(device: str, name: str, feeds: dict[str, dict]):
    """Yield unread feed keys with the boundary used to select their items."""
    from . import web, web_chat
    marks = _marks(device, name)
    paired = min((d["created"] for d in web.devices().values() if d.get("created")), default="")
    for cid, model in feeds.items():
        mark = marks.get(cid)
        since = (mark.get("last") or mark.get("at") or "") if mark else paired
        seen_count = mark.get("last_count") if mark else None
        if model and model.get("last") and _beyond(model["last"], model.get("last_count", 0), since, seen_count):
            chat = web_chat.from_chat(name) if cid == "from" else web_chat.load(cid)
            remaining = None
            if chat and (heard := web_chat.voice_heard_turns(chat)):
                remaining = _unheard_replies(name, chat, heard, since, seen_count)
                if not remaining:
                    continue
            yield cid, since, seen_count, remaining


def unread_feeds(device: str, name: str, feeds: dict[str, dict]) -> dict[str, bool]:
    """Compare shared marks; device is unused. Unmarked feeds use earliest pairing."""
    unread = {cid for cid, _, _, _ in _unread_feeds(device, name, feeds)}
    return {cid: cid in unread for cid in feeds}


def _reply_items(name: str, model: dict):
    """Instance replies since the last clear, even when the whole feed includes older items."""
    from . import web_chat
    chat = model.get("chat") or {}
    clear = web_chat._last_clear(web_chat.load(chat["id"])) if chat.get("cleared") else None
    # "retried" (a failed answer's placeholder) counts toward the feed's read count as web_chat._instance_stamps does,
    # so equal-stamp ties line up with the mark; it has nothing to read, so unread_items never lists it.
    return (i for i in model["items"] if i["type"] in ("assistant", "sent", "retried") and i.get("ts")
            and not web_chat.empty_stopped_reply(i) and (not clear or web_chat._after(i, clear)))


def unread_items(device: str, name: str, feeds: dict[str, dict]) -> dict[str, list[dict]]:
    """Select unread replies from whole feeds, counting equal stamps in feed order."""
    out = {}
    for cid, since, seen_count, remaining in _unread_feeds(device, name, feeds):
        if remaining is not None:
            replies = [i for i in feeds[cid]["items"] if (i["type"] == "assistant" and i["k"] in remaining)
                       or (i["type"] == "sent" and i["file"] in remaining)]
            if replies:
                out[cid] = sorted(replies, key=lambda item: item["ts"])
            continue
        replies = []
        count = 0
        for item in _reply_items(name, feeds[cid]):
            ts = item["ts"]
            if ts == since:
                count += 1
            if _beyond(ts, count, since, seen_count) and item["type"] != "retried":
                replies.append(item)
        out[cid] = sorted(replies, key=lambda item: item["ts"])
    return out


def conversation_chats(name: str) -> list[dict]:
    """Sidebar threads, including the shown ended chat for older clients."""
    from . import web_chat
    chats = web_chat.threads(name)
    if not chats and (chat := web_chat.shown(name)) and not web_chat.is_from(chat):
        return [chat]
    return chats


def unread_conversations(device: str, name: str) -> dict[str, bool]:
    from . import web_chat
    marks = {c["id"]: web_chat.last_mark(name, c) for c in conversation_chats(name)}
    marks["from"] = web_chat.last_mark(name, web_chat.from_chat(name))
    return unread_feeds(device, name, marks)


def unread(device: str, summaries: dict[str, dict] | None = None) -> dict[str, bool]:
    """Aggregate shared unread by instance; device is retained for compatibility."""
    from .core import instance_names
    return {name: any(unread_conversations(device, name).values())
            for name in (summaries if summaries is not None else instance_names())}


def badge(device: str) -> int:
    """Count unread instances for the operator; device is unused for storage."""
    return sum(unread(device).values())


def forget(device: str) -> None:
    """Retain shared marks on unpair; device is unused except for compatibility."""
    # Migrate before old device records can be forgotten by any caller.
    _marks(device, "")

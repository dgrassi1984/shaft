"""Per-message receipts, shared by the operator's devices."""
from __future__ import annotations

import fcntl
import json
import os
import threading
from datetime import datetime, timezone

from . import core, feedback

_STATES = ("delivered", "shown", "read")
_SOURCES = {"": "web", "macos": "mac", "ios": "iphone", "android": "android"}
_lock = threading.Lock()
_cache: dict = {"stamp": None, "rows": {}}
_read_versions: dict = {}
_read_marks: dict = {}


def _file():
    return core.SUP_DIR / "receipts.jsonl"


def device_source(platform: str = "", claimed=None) -> str:
    if claimed == "watch" and platform in ("ios", "macos"):
        return "watch"
    if claimed is not None:
        raise ValueError("Only a paired iOS or macOS app can report a Watch receipt.")
    return _SOURCES.get(platform, "web")


def _time(value, *, require_offset: bool = False) -> datetime | None:
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(timezone.utc) if at.tzinfo or not require_offset else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _rows(f) -> dict:
    stamp = (_file(), core._stat_stamp(os.fstat(f.fileno())))
    if _cache["stamp"] != stamp:
        f.seek(0)
        rows = {}
        for line in f:
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if (isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ("instance", "target", "source"))
                    and row.get("state") in _STATES and (at := _time(row.get("ts"))) is not None):
                rows.setdefault((row["instance"], row["target"], row["state"], row["source"]), (at, row))
        _cache.update(stamp=stamp, rows=rows)
    return _cache["rows"]


def _snapshot(instance: str, as_of: datetime | None = None, state: str | None = None) -> dict:
    try:
        with _file().open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            result = {}
            cut = as_of.astimezone(timezone.utc) if as_of else None
            for (name, target, level, _), (at, row) in _rows(f).items():
                if name != instance or (cut is not None and at >= cut) or (state and level != state):
                    continue
                rank = _STATES.index(level)
                previous = result.get(target)
                if previous is None or rank > previous[0] or (rank == previous[0] and at < previous[1]):
                    result[target] = (rank, at, row)
            return {target: value[2] for target, value in result.items()}
    except OSError:
        return {}


def known(instance: str, target: dict | str, states, source: str) -> bool:
    key = feedback.key(target) if isinstance(target, dict) else target
    try:
        with _lock, _file().open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            rows = _rows(f)
            return any((instance, key, state, source) in rows for state in states)
    except OSError:
        return False


def person_saw(instance: str, file: str) -> bool:
    """An explicit read or a display on an iPhone or Watch is evidence of seeing this message."""
    target = f"message:{file}"
    try:
        with _lock, _file().open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            return any(name == instance and key == target and (state == "read" or
                       (state == "shown" and source in ("iphone", "watch")))
                       for name, key, state, source in _rows(f))
    except OSError:
        return False


def read_version(instance: str) -> int:
    """Only the web service writes receipts. A new read invalidates its held feeds."""
    return _read_versions.get((_file(), instance), 0)


def read_marks(instance: str) -> dict:
    with _lock:
        key = (_file(), instance)
        version = read_version(instance)
        if key not in _read_marks or _read_marks[key][0] != version:
            _read_marks[key] = (version, {target: {"at": row["ts"], "source": row["source"]}
                                          for target, row in _snapshot(instance, state="read").items()})
        return _read_marks[key][1]


def written_reply(turn: dict) -> bool:
    return (turn.get("role") == "assistant" and not (turn.get("hidden") or turn.get("reaction_only"))
            and any(turn.get(k) for k in ("content", "maps", "docs", "artifacts", "attachments")))


def _own_messages(instance: str):
    from . import messages

    return [m for m in messages.conversation(instance) if m["from"] == instance and m["to"] == "operator"]


def _lookup(instance: str, events: list[dict]):
    """Resolve untrusted targets against the instance's messages and chats."""
    from . import web_chat

    files = {m["file"]: m for m in _own_messages(instance)} if any("file" in e for e in events) else {}
    chats = {}
    for event in events:
        if isinstance(file := event.get("file"), str) and "cid" not in event and "k" not in event:
            if file in files:
                yield event, feedback.key({"kind": "message", "file": file}), files[file]
        elif ("file" not in event and isinstance(cid := event.get("cid"), str)
              and type(k := event.get("k")) is int and k >= 0):
            if cid not in chats:
                try:
                    chats[cid] = web_chat.thread_of(instance, cid, writing=False)
                except web_chat.Refused:
                    chats[cid] = None
            chat = chats[cid]
            if chat and k < len(chat["turns"]) and written_reply(turn := chat["turns"][k]):
                yield event, feedback.key({"kind": "chat", "chat": chat["id"], "k": k}), turn


def _append(instance: str, events: list[dict]) -> int:
    now = datetime.now(timezone.utc)
    rows = []
    for event, target, message in _lookup(instance, events):
        at = _time(event.get("at"), require_offset=True)
        if at is None or not (_time(message["ts"]) or now) <= at <= now:
            at = now
        rows.append((at, {"ts": at.isoformat(), "target": target, "instance": instance, "state": event["state"],
                          "source": event["source"], "how": event["how"]}))
    if not rows:
        return 0
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    new = {}
    with _lock, path.open("a+b") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        known = _rows(f)
        for at, row in rows:
            key = (instance, row["target"], row["state"], row["source"])
            if key in known or key in new:
                continue
            f.write((json.dumps(row) + "\n").encode())
            new[key] = (at, row)
        f.flush()
        known.update(new)
        read = any(key[2] == "read" for key in new)
        _cache["stamp"] = (path, core._stat_stamp(os.fstat(f.fileno())))
        if read:
            _read_versions[path, instance] = read_version(instance) + 1
    if read:
        from .reactions import _wake_feeds
        _wake_feeds()
    return len(new)


def submit(instance: str, events, platform: str) -> int:
    if not isinstance(events, list) or not 1 <= len(events) <= 100:
        raise ValueError("Send 1 to 100 receipt events.")
    batch = []
    for event in events:
        if not isinstance(event, dict) or event.get("state") not in ("shown", "read"):
            raise ValueError("Each receipt event must have state shown or read.")
        if "source" in event and event["source"] != "watch":
            raise ValueError("A receipt source claim must be watch.")
        source = device_source(platform, event.get("source"))
        batch.append({**event, "source": source, "how": "screen" if event["state"] == "shown" else "button"})
    return _append(instance, batch)


def note(instance: str, target: dict, source: str, how: str, state: str = "read") -> None:
    """Record an accepted action without failing that action if the receipt cannot be kept."""
    if not source or not target:
        return
    try:
        _append(instance, [{**target, "state": state, "source": source, "how": how}])
    except OSError as e:
        try:
            core.log(f"receipts: could not store {how} receipt: {e}")
        except OSError:
            pass


def target_of(target: dict) -> dict:
    if target["kind"] == "chat":
        return {"cid": target["chat"], "k": target["k"]}
    return {"file": target["file"]} if target["kind"] == "message" else {}


def reply_target(ref) -> dict:
    if isinstance(ref, str) and ref.startswith("chat:"):
        cid, _, turn = ref.removeprefix("chat:").partition(":")
        if turn.isascii() and turn.isdecimal() and len(turn) <= 10:
            return {"cid": cid, "k": int(turn)}
    return {"file": ref} if ref is not None else {}


def record_text(instance: str, limit: int, as_of: datetime | None, *, message: str = "", thread: str = "",
                turn: int | None = None) -> str:
    """Describe the instance's own messages and the signals known by the cutoff."""
    from . import opconfig, web_chat

    if core.instance_config(instance).get("READING_PROGRESS", opconfig.VOICE_DEFAULTS["READING_PROGRESS"]) != "on":
        return ""
    if (message and thread) or (turn is not None and not thread):
        raise ValueError("Choose message or thread. A turn needs a thread.")
    cut = as_of.astimezone(timezone.utc) if as_of else None

    def before(ts) -> bool:
        return cut is None or ((at := _time(ts)) is not None and at < cut)

    entries = []
    chat = web_chat.thread_of(instance, thread, writing=False) if thread else None
    if chat and not before(chat.get("created")):
        return ""
    if turn is None:
        routed = {m["file"] for m in web_chat.sent_during(instance, chat, True)} if chat else None
        for m in _own_messages(instance):
            file = m["file"]
            if (not message or file == message) and (routed is None or file in routed) and before(m["ts"]):
                entries.append((_time(m["ts"]), f"message:{file}", file, ""))
    if not message:
        chats = [chat] if chat else web_chat._all_chats(instance)
        for chat in chats:
            for k, item in enumerate(chat["turns"]):
                if (turn is not None and k != turn) or not written_reply(item) or not before(item["ts"]):
                    continue
                position = web_chat._valid_spoken(item)
                voice = ""
                if position and before(position.get("at")):
                    voice = " | voice: stopped part-way" if position["text"].strip() else " | voice: none heard"
                elif item.get("position_reported") and before(item.get("position_reported_at")):
                    voice = " | voice: played through"
                key = f"chat:{chat['id']}:{k}"
                cid = "from" if web_chat.is_from(chat) else chat["id"]
                entries.append((_time(item["ts"]), key, f"{cid} turn {k}", voice))
    with _lock:
        marks = _snapshot(instance, as_of)
    lines = []
    earliest = datetime.min.replace(tzinfo=timezone.utc)
    for _, key, label, voice in sorted(entries, key=lambda e: e[0] or earliest)[-limit:]:
        row = marks.get(key)
        value = f"{row['state']} | {row['ts']} | {row['source']}" if row else "unknown | — | —"
        lines.append(f"{label} | {value}{voice}")
    return "\n".join(lines)

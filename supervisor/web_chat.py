"""Chat with an instance in the browser. Stdlib only.

Each web chat is a conversation of SHAFT's own API, as Telegram's are: the web server calls 127.0.0.1's
/v1/chat/completions (streamed) with SHAFT_API_KEY and the operator's tailnet login, naming the conversation with
X-Shaft-Conversation (the chat's id). So the reply is the API's — a normal sandboxed run with the run lock, the gate
and the commit; its narration rule; waiting while the instance is busy — and the key never reaches the browser.

A reply keeps going when the browser drops: it is relayed by a thread of the web server, which
saves its activity as it streams and the answer when it ends, so a reload, a phone that locked or a second device
shows it. Only Stop stops it (the relay closes the API connection; the API then stops the agent). A message sent while
that thread replies is an interjection (/v1/chat/interject): the instance reads it at its next step; one it did not hear in
time is answered by a reply of its own once this one ends, as on Telegram. End asks for the journal write-up now
(/v1/chat/end does not wait for the entry to be written) instead of after SHAFT_IDLE_MINUTES.

Files go in with a message: saved in the instance's folder by messages.from_operator (as Telegram's are), and the
message says where. Messages sent during a reply belong to that thread. Cycle messages belong to the From feed.

Chats are kept in .supervisor/web/chats/<id>.json, written only by this process, but for the file of a thread an
instance opens, which its run creates (open_by_instance).

The feed and rail share last_from; their internal last_count distinguishes instance items in the same second.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import bisect
import itertools
import json
import os
import re
import secrets
import socket
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from . import delivery_tags, surface as screens, tones
from .core import SUP_DIR, UNANSWERED, UnsafePath, file_stamp, log
from .web_md import first_line

SAID_KEEP = 20                     # a running reply's working lines kept for the apps (reply_of `said`), newest
ACTIVITY_KEPT = 200                # the last lines of a reply's activity that are saved
SAVE_EVERY_S = 1.0                 # how often a streaming reply's activity is written for the page to read
STREAM_KEEP_S = 30.0               # a reply's stream events are kept this long after it ends: a reconnect gets its end
MAX_TEXT = 20000                   # a message, at most


# Added, unseen by the operator, to the first message of each web chat: how the instance shares a document with them
#. In the message rather than its prompts, so every instance gets it whatever its own code says.
UNSURE_NOTE = ("[Supervisor: the speech model was unsure of the words of this spoken message, so some may be wrong. If they do "
               "not make sense, or something important depends on them, ask the operator before acting.]")
DOCS_NOTE = ("[Web chat: a Markdown file you write under notes/docs/ appears beside this chat as a document the operator sees "
             "live and can edit. Write it whole (write_file with replace=true when you drop lines). His edits reach you "
             "as a diff in their next message. The operator's comments on notes/docs/X.md, sent or not, are in "
             "notes/comments/X.md. To propose a change for him to accept or reject instead of making it, open a thread in "
             "your final reply with a line '### comment on notes/docs/X.md: \"exact text from it\"', and under it a "
             "```suggestion fence holding <<<<<<<, the exact Markdown now, =======, the new Markdown, >>>>>>>, each mark "
             "on its own line. Use doc_suggestion to decide an open suggestion by the operator in the comments copy.]")


# A new instance's opening (opening): what setup asks it, as a user turn the operator never sees (`hidden`) — the API
# needs a request that ends with a user message — so the first message in Main is the instance's own welcome. Its failed
# reply offers Retry with this text, never the opening's: the page and the apps put a retry's text in the composer or a
# "sending" bubble, and send() with `retry_of` asks for the welcome again, still hidden (_reopen).
OPENING_RETRY = "Ask for the welcome again"


class Refused(Exception):
    pass


def _docs_now(name: str) -> dict[str, str]:
    """The instance's documents as they are ({path: sha}); a reply's cards are what changed. What moved since it was
    last seen is kept as a version (doc_history). Never fails a reply."""
    from . import doc_history, docs
    try:
        now = docs.snapshot(name)
        doc_history.observe(name, now)
        return now
    except (Exception, SystemExit) as e:          # noqa: BLE001 — a folder it broke must not stop the chat; SystemExit
        #                                           is core.instance_root's way to say the instance is not there
        log(f"web: could not read {name}'s documents: {type(e).__name__}: {e}")
        return {}


def _artifacts_now(name: str) -> dict[str, str] | None:
    """The instance's artifacts as they are ({slug: version}); a reply's artifact cards are what changed. None when they
    cannot be read: that reply then shows no artifact card, rather than every artifact as made by it. Never fails a
    reply."""
    from . import artifacts
    try:
        return artifacts.snapshot(name)
    except (Exception, SystemExit) as e:          # noqa: BLE001 — as _docs_now
        log(f"web: could not read {name}'s artifacts: {type(e).__name__}: {e}")
        return None


def _screens_now(name: str) -> list[str]:
    """The screen captures the broker kept for this instance (screen.keep): a reply shows the ones it took."""
    from . import screen
    folder = screen.captures(name)
    try:
        return sorted(p.name for p in folder.iterdir() if p.suffix == ".jpg" and not p.is_symlink() and p.is_file())
    except OSError:
        return []


def _screens_made(name: str, before: list[str] | None) -> list[dict]:
    """The screen captures a reply took, as its answer's attachments: the operator sees what it looked at. None when
    the reply recorded no `before` (begun before this was deployed)."""
    if before is None:
        return []
    from . import screen
    out = []
    for n in sorted(set(_screens_now(name)) - set(before)):
        path = screen.captures(name) / n
        try:
            size, at = path.stat().st_size, datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            continue
        out.append({"name": f"screen-{at:%H%M%S}.jpg", "path": f".supervisor/screen-captures/{name}/{n}", "bytes": size})
    return out


def _before(name: str) -> dict:
    """What a reply compares with when it ends: the documents, artifacts and screen captures as they were when it
    began."""
    return {"docs_before": _docs_now(name), "artifacts_before": _artifacts_now(name), "screens_before": _screens_now(name),
            "maps_started": datetime.now().astimezone().isoformat()}


def _artifacts_made(name: str, before: dict | None) -> list[dict]:
    """The artifacts a reply created or changed ({slug, title, created}); none when the reply recorded no `before`
    (one begun before this was deployed), so an upgrade never shows every artifact as made by it."""
    if before is None:
        return []
    from . import artifacts, deck_history, page_seen
    try:
        now = artifacts.listing(name)
        deck_history.record_changes(name, before, now)
        return artifacts.changed(before, [
            art for art in now if not page_seen.imported(name, art["slug"], art["version"])
            and (art.get("kind") != "deck" or before.get(art["slug"]) == art["version"]
                 or not deck_history.operator_only(name, art["slug"], before.get(art["slug"]), art["version"]))
        ])
    except (Exception, SystemExit) as e:          # noqa: BLE001
        log(f"web: could not read {name}'s artifacts: {type(e).__name__}: {e}")
        return []


def _own_cards(name: str, wrote: dict | str | None, made: list[dict], built: list[dict]) -> tuple[list, list]:
    """A reply's document and artifact cards: what its own tool calls wrote (Relay.wrote), never what another thread
    or the operator wrote while it ran. Replies in other threads of the instance run at the same time (2026-12-21: an
    answer that only made a promise showed a document and an artifact another thread had just rebuilt). `made` and
    `built` are everything that changed while it ran: they stay the cards when the agent did not say what its calls
    wrote (an older agent, or a call it could not look at). A document or artifact its calls removed has no card:
    there is nothing to open."""
    if not isinstance(wrote, dict):
        return made, built
    try:
        from . import docs
        now = _docs_now(name)
        wrote_docs, created = ({docs.nfc(p) for p in wrote[k]} for k in ("docs", "docs_created"))
        docs_cards = [{"path": p, "created": p in created} for p in sorted(wrote_docs) if p in now]
        if not wrote["artifacts"]:
            return docs_cards, []
        from . import artifacts
        return docs_cards, [{"slug": a["slug"], "title": a["title"], "created": a["slug"] in wrote["artifacts_created"]}
                            for a in artifacts.listing(name) if a["slug"] in wrote["artifacts"]]   # last changed first
    except (Exception, SystemExit) as e:          # noqa: BLE001 — as _docs_now: never fails a reply
        log(f"web: could not read {name}'s documents or artifacts for a reply's cards: {type(e).__name__}: {e}")
        return made, built


def _dir() -> Path:
    return SUP_DIR / "web" / "chats"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _lock(cid: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(cid, threading.Lock())


_inst_locks: dict[str, threading.RLock] = {}


def _inst_lock(name: str) -> threading.RLock:
    """One instance's chat lifecycle at a time — which chat is open, a new one, End, Clear — so two devices never open
    two chats at once and End never closes a reply that a message started meanwhile (Codex review, 2026-10-19). Taken
    before a chat's own lock, never after it; re-entrant, as a save during a reply sends through send()."""
    with _locks_lock:
        return _inst_locks.setdefault(name, threading.RLock())


def load(cid: str) -> dict | None:
    if not cid.startswith("web-") or not cid[4:].isalnum():
        return None
    try:
        return json.loads((_dir() / f"{cid}.json").read_text())
    except (OSError, ValueError):
        return None


def save(chat: dict) -> None:
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{chat['id']}.{os.getpid()}.{threading.get_ident()}"
    tmp.write_text(json.dumps(chat, ensure_ascii=False, indent=1))
    os.replace(tmp, d / f"{chat['id']}.json")
    with chat_saved:                                # a feed held by a long-poll answers now (app_api, wait_change)
        chat_saved.notify_all()
    # The persisted user turn is the delivery receipt, including after a restart.
    ids = {fid for t in chat.get("turns", []) for fid in t.get("feedback", [])}
    if ids:
        from . import feedback
        for item in feedback.items(chat["instance"]):
            if item["id"] in ids and not item["sent"]:
                feedback.mark_sent(item["id"], "chat", chat["id"])


_parsed: dict[str, tuple[tuple, dict]] = {}     # path -> ((inode, mtime_ns, size), chat): read again only when it changes


FROM = "from"      # the From conversation's kind, and how pages, apps, pushes and seen marks name it


def chats(name: str) -> list[dict]:
    """This instance's visible threads (open or ended), newest first. From has its own row (from_chat)."""
    from . import event_threads
    records = [c for c in _all_chats(name) if c.get("kind") != FROM]
    hidden = event_threads.hidden_threads(name, records)
    return [c for c in records if c["id"] not in hidden]


_listed: tuple[tuple, list[dict]] | None = None    # ((folder, its stamp), every instance's chats, newest first)


def _all_chats(name: str) -> list[dict]:
    """Every chat record of this instance, newest first. Read-only: a change goes through load() and save(). Every
    feed, panel and rail refresh asks for them, several times each: the folder is looked through again only when it
    changed (save() renames a file into it and a delete takes one out, so its own times move with every chat), and
    then only a changed chat is parsed."""
    global _listed
    folder = _dir()
    key = (str(folder), file_stamp(folder))            # before the look: a chat saved meanwhile is found by the next
    held = _listed
    if key[1] is None or held is None or held[0] != key:
        found = []
        for p in folder.glob("web-*.json") if key[1] is not None else []:
            try:
                st = p.stat()
                stamp = (st.st_ino, st.st_mtime_ns, st.st_size)       # save() replaces the file: a new inode each time
                hit = _parsed.get(str(p))
                if hit and hit[0] == stamp:
                    c = hit[1]
                else:
                    c = json.loads(p.read_text())
                    _parsed[str(p)] = (stamp, c)
            except (OSError, ValueError):
                continue
            found.append(c)
        held = (key, sorted(found, key=lambda c: c.get("created", ""), reverse=True))
        _listed = held
    return [c for c in held[1] if c.get("instance") == name]


def _activity(chat: dict) -> tuple[str, str]:
    turns = chat.get("turns") or []
    return (turns[-1]["ts"] if turns else chat.get("created", ""), chat.get("created", ""))


_moved: dict[str, tuple] = {}     # instance -> ((log path, stamp), (by thread, by talk)): read again when the log changes


def _moved_by(name: str) -> tuple[dict[str, str], dict[str, str]]:
    """When each thread and each talk of `name` last had a message in it — the rows sent_during puts in a thread's feed
    that carry a thread or a talk (a legacy row, in every thread whose time span holds it, moves none) — by thread id
    and by talk id. Read once per change of the message log: every poll of the sidebar asks for it."""
    from . import messages
    path = SUP_DIR / messages.LOG_NAME
    stamp = file_stamp(path)
    hit = _moved.get(name)
    if stamp is not None and hit and hit[0] == (str(path), stamp):
        return hit[1]
    by_thread: dict[str, str] = {}
    by_talk: dict[str, str] = {}
    for m in messages.conversation(name):
        if m.get("thread"):
            by_thread[m["thread"]] = max(by_thread.get(m["thread"], ""), m["ts"])
        elif not m.get("re") and m.get("talk") is not None and m.get("via") != messages.BACKGROUND:
            by_talk[m["talk"]] = max(by_talk.get(m["talk"], ""), m["ts"])
    if stamp is not None:
        _moved[name] = ((str(path), stamp), (by_thread, by_talk))
    return by_thread, by_talk


def updated(name: str, chat: dict) -> str:
    """When `chat` last moved: its newest turn (the operator's or the instance's), message routed to it or sent in one
    of its talks, clear, reopening or its creation — what orders the unpinned threads."""
    by_thread, by_talk = _moved_by(name)
    return max([chat.get("created", ""), chat.get("reopened") or "", by_thread.get(chat["id"], "")]
               + [c.get("at") or "" for c in chat.get("clears") or []]
               + [t.get("ts", "") for t in chat.get("turns") or []]
               + [by_talk.get(t, "") for t in chat.get("talks") or [] if t is not None])


def threads(name: str) -> list[dict]:
    """An instance's open threads, as every device lists them (order.threads): pinned first, then upcoming calendar
    events by start (event_threads), the rest by last update."""
    from . import event_threads, order, thread_groups
    open_ = [c for c in chats(name) if c.get("state") != "ended"]
    rows = order.threads(name, open_, {c["id"]: updated(name, c) for c in open_}, event_threads.index(name))
    membership = thread_groups.of(name)
    return [{**c, "group_id": membership.get(c["id"])} for c in rows]


def target(name: str, cid: str | None, login: str = "", *, writing: bool = True) -> dict | None:
    """The conversation a message, a stream, a document or an action names: a thread's id, or Main — no cid, "from" or
    "current" (the plain chat page of a build from before Main). Main is the instance's own conversation (from_chat),
    made when first written to; None while there is none and nothing writes (2026-11-11: the instance opens Main; an
    untargeted message went to the most recently active thread, a target that moved with every reply)."""
    if not cid or cid in (FROM, "current"):
        return from_chat(name, login, create=writing)
    return thread_of(name, cid, writing=writing)


def from_chat(name: str, login: str = "", create: bool = False) -> dict | None:
    """The From conversation: what the operator writes in From is answered there, like a thread's message
    (2026-11-11: it was only ever left for the next cycle). One per instance, made on its first message, never ended;
    its replies read From's messages too (routed). None while there is none and `create` is false."""
    found = next((c for c in _all_chats(name) if c.get("kind") == FROM), None)
    if found or not create:
        return found
    with _inst_lock(name):
        if found := next((c for c in _all_chats(name) if c.get("kind") == FROM), None):
            return found
        chat = {"id": f"web-{secrets.token_hex(8)}", "instance": name, "kind": FROM, "login": login,
                "created": _now(), "state": "idle", "turns": [], "reply": None, "title": name}
        save(chat)
        return chat


def is_from(chat: dict | None) -> bool:
    return bool(chat) and chat.get("kind") == FROM


def empty(name: str, chat: dict | None, model: dict | None = None) -> bool:
    """Nothing in it yet: no turn, nothing queued and nothing routed into it (a Next-cycle note, an instance's message).
    Closing it then ends no conversation and requests no write-up, so nothing asks first (the apps and the web closed
    an empty thread behind "It writes up its journal", 2026-11-25). `model`: its feed (build), when already made."""
    if not chat or chat.get("turns") or chat.get("queued"):
        return False
    return not (model["items"] if model is not None else sent_during(name, chat, chat.get("state") == "ended"))


def empty_cowork(name: str, chat: dict) -> bool:
    return bool(chat.get("cowork")) and empty(name, chat)


def archived_chats(name: str) -> list[dict]:
    return [c for c in chats(name) if c.get("state") == "ended" and not empty_cowork(name, c)]


class NotEmpty(Refused):
    """A close sent as "only if it is still empty" found something in the thread: the client asks first, then."""


def public_id(name: str, cid: str | None) -> str | None:
    """How pages, apps, pushes and seen marks name a conversation: "from" for the From conversation (by its id too),
    else its id."""
    if cid and cid != FROM and cid == (from_chat(name) or {}).get("id"):
        return FROM
    return cid


def open_chats(name: str) -> list[dict]:
    """Where a message may be in flight: the open threads and the From conversation."""
    return threads(name) + [c for c in [from_chat(name)] if c]


def thread_of(name: str, cid: str, *, writing: bool = True) -> dict:
    """The conversation `cid` names — a thread's id, or "from" (the From conversation, made when written to)."""
    if cid == FROM:
        chat = from_chat(name, create=writing)
        if not chat:
            raise Refused(f"no conversation with {name} yet")
        return chat
    chat = load(cid)
    if not chat or chat.get("instance") != name:
        raise Refused(f"not a chat of {name}")
    if writing and chat.get("state") == "ended":     # its first words are matched by the Mac app (CoworkAPI.swift)
        raise Refused("that thread has ended: reopen it from Archived threads to go on")
    return chat


def _title(text: str) -> str:
    return " ".join(text.split())[:80]


def title(chat: dict) -> str:
    """A thread's title; Main is called by its instance's name (it is the instance's own conversation)."""
    if is_from(chat):
        return chat["instance"]
    return chat.get("title") or excerpt(chat)[0][:80] or "New thread"


def rename(name: str, cid: str, title: str) -> str:
    with _inst_lock(name):
        if is_from(thread_of(name, cid)):
            raise Refused(f"From {name} keeps its name")
        value = _title(title)
        if not value:
            raise Refused("a thread needs a title")
        with _lock(cid):
            chat = thread_of(name, cid)
            chat["title"] = value
            save(chat)
    return "thread renamed"


# A chat being looked at, per paired device: its feed is refreshed every 1.5 s while its page is visible (a hidden
# page does not refresh it). A reply that ends while a device looks at it needs no notification on that device — only
# on that one: a desktop tab left open silenced every push to the phone (W9, review 2026-10-24). A page that goes
# hidden (the phone locks, the app goes to the background) says so (?away=1), so the next 6 s are not silent either.
# Both say when the page sent them, on its own clock (`at`, ms): a poll sent before the latest away but arriving after
# it does not make the device watching again (Grok review of 8735c62).
WATCH_S = 6.0
_watched: dict[tuple[str, str, str], float] = {}
_away: dict[tuple[str, str, str], float] = {}


def watching(name: str, device: str, at: float | None = None, cid: str | None = None) -> None:
    cid = public_id(name, cid or "from") or "from"          # the From conversation, by its id or as "from": one key
    if at is not None and at <= _away.get((name, cid, device), float("-inf")):
        return
    _watched[(name, cid, device)] = time.monotonic()


def unwatch(name: str, device: str, at: float | None = None, cid: str | None = None) -> None:
    cid = public_id(name, cid or "from") or "from"          # the From conversation, by its id or as "from": one key
    _watched.pop((name, cid, device), None)
    if at is not None:
        _away[(name, cid, device)] = max(at, _away.get((name, cid, device), float("-inf")))


def watchers(name: str, cid: str | None = None) -> set[str]:
    """Only devices looking at this thread suppress its push."""
    cid = public_id(name, cid or "from") or "from"          # the From conversation, by its id or as "from": one key
    now = time.monotonic()
    return {d for (n, c, d), at in list(_watched.items()) if n == name and c == cid and now - at < WATCH_S}


def reply_event(chat: dict) -> dict:
    """What the push for this chat's reply shows: its first line. A reply that failed says so (a stopped one is never
    pushed): on 2026-10-29 tundra's upstream timeout reached the phone as "tundra replied"."""
    name = chat["instance"]
    turns = chat.get("turns") or []
    k = next((k for k in range(len(turns) - 1, -1, -1) if turns[k]["role"] == "assistant"), -1)
    t = turns[k] if k >= 0 else {}
    interrupted = t.get("note_kind") == "interrupted"
    first = first_line(t.get("content") or "") or (FAILURE_WHY["interrupted"] if interrupted else t.get("note") or "")
    if not first:
        first = "(a file)" if t.get("attachments") else "(a map)" if t.get("maps") else ""
    title = (f"{name}'s reply was interrupted" if interrupted else
             f"{name}'s reply failed" if t.get("note") else f"{name} replied")
    main = is_from(chat)
    url = f"/i/{name}/chat" if main else f"/i/{name}/chat?id={chat['id']}"
    cid = FROM if main else chat["id"]
    return {"title": title, "body": first[:160], "url": url, "cid": cid, "tag": name,
            "_receipt": {"cid": cid, "k": k}}


def empty_stopped_reply(item: dict) -> bool:
    """Whether an assistant turn or feed item was stopped with nothing to read."""
    if item.get("type") == "assistant":
        stopped = (item.get("failure") or {}).get("kind") == "stopped"
    elif item.get("role") == "assistant":
        stopped = item.get("note_kind", "stopped" if item.get("note") == "stopped by you" else None) == "stopped"
    else:
        return False
    return stopped and not any(item.get(k) for k in ("content", "maps", "docs", "artifacts", "attachments"))


def _instance_stamps(chat: dict | None, sent: list[dict]) -> list[str]:
    """The times of what the instance said in `chat` since its last clear (what came before is no longer on screen:
    an answer unread when the chat was cleared must not keep it unread with nothing to read)."""
    mark = _last_clear(chat)
    return ([t["ts"] for k, t in enumerate((chat or {}).get("turns") or [])
             if t["role"] == "assistant" and not t.get("reaction_only") and not _turn_cleared(chat, k)
             and (t.get("retried") or not empty_stopped_reply(t))]
            + [m["ts"] for m in sent if m.get("to") == "operator" and (not mark or _after(m, mark))])


def last_count(chat: dict | None, sent: list[dict]) -> int:
    """How many instance items share `last`: another in the same second must make the chat unread again."""
    return _instance_stamps(chat, sent).count(last_from(chat, sent))


def last_from(chat: dict | None, sent: list[dict]) -> str | None:
    """The newest thing from the instance: an answer in `chat`, or a message to the operator among `sent` — what the
    rail's `last` and a feed's `last` both are, so the apps' unread mark (web_seen) never drifts from the rail. None
    when there is neither."""
    return max(_instance_stamps(chat, sent), default="") or None


def last_mark(name: str, chat: dict | None) -> dict:
    """What the read marks compare of a conversation's feed (its `last` and `last_count`, as build gives them), without
    building the feed: the sidebar asks for every thread's at each poll. `chat`: its record, or None for the From
    conversation before its first message."""
    sent = (from_rows(name) if chat is None or is_from(chat)
            else sent_during(name, chat, chat.get("state") == "ended"))
    return {"last": last_from(chat, sent), "last_count": last_count(chat, sent)}


def _short_line(line: str) -> str:
    return line[:80] + ("…" if len(line) > 80 else "")


def summary(name: str, history: list[dict] = ()) -> dict:
    """For the rail and the apps' instance rows: Main's last line (what the instance row opens: its last turn or
    message, the operator's own as they wrote it), when it last moved, and whether any conversation of the instance
    is replying. Main's model holds its turns and every message from the instance outside a thread, so it reads them
    whether or not its record exists yet. `history`: kept for callers; Main reads the message log itself."""
    model = from_feed(name)
    item = next((i for i in reversed(model["items"]) if i.get("text") or i.get("content") or i.get("attachments") or i.get("maps")), None)
    out = {"replying": True} if any(x.get("state") == "replying" for x in open_chats(name)) else {}
    if not item:
        return out
    text = item.get("text") or item.get("content") or ""
    mine = item["type"] in ("user", "later")
    # The instance's reply as the page shows it, not its Markdown; the operator's own text without the lines they quoted
    first = (next((l.strip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith(">")), "") if mine
             else first_line(text, quotes=False))
    if not first:
        first = "(a file)" if item.get("attachments") else "(a map)" if item.get("maps") else ""
    return {**out, "line": _short_line(("you: " if mine else "") + first), "last": model["last"] or "",
            "last_count": model["last_count"]}


def shown(name: str) -> dict | None:
    """The conversation the instance's own page shows: Main (none before its first message)."""
    return from_chat(name)


def sent_during(name: str, chat: dict | None, archived: bool = False) -> list[dict]:
    """Messages from this thread's talks. Legacy rows retain their time-span display. The From conversation's: From's
    messages (from_rows)."""
    from . import messages
    if is_from(chat):
        return from_rows(name)
    if chat:
        # reopened: what came while it was archived was never its own
        start, end = chat["created"], chat.get("first_ended") or ((chat.get("ended") if archived else None) or "9999")
    else:
        last = next(iter(chats(name)), None)
        start, end = (last.get("cleared") or last.get("ended") or last["created"]) if last else "", "9999"
    talks, cid = (chat or {}).get("talks", []), (chat or {}).get("id")

    def here(m: dict) -> bool:
        if m.get("thread"):                    # routed to one thread (a cycle's answer, a note written there)
            return m["thread"] == cid
        if m.get("re"):                        # for an ended thread: From, whatever conversation sent it
            return False
        if "talk" in m:
            return m.get("talk") in talks and m.get("talk") is not None and m.get("via") != messages.BACKGROUND
        return start <= m["ts"] <= end         # legacy rows: by time span
    rows = [m for m in messages.conversation(name) if here(m)]
    return rows if chat or start else [m for m in rows if not m["read"]]


def thread_of_talk(name: str, talk: str | None) -> str | None:
    """The web thread whose replies ran as conversation `talk`, or None: a cycle (no talk), or a conversation that
    is not a web thread (a terminal talk, Telegram). The one rule the From feed and its pushes (web_alerts) share."""
    if not talk:
        return None
    return next((c["id"] for c in _all_chats(name) if talk in (c.get("talks") or [])), None)


def from_rows(name: str, history: list[dict] | None = None) -> list[dict]:
    """What the instance sent outside any web thread — from a cycle, or during a terminal or Telegram conversation,
    which has a talk id but no web thread (it showed nowhere on the web before this rule), or in a reply of the From
    conversation — and the operator's next-cycle notes, oldest first. Rows without the `talk` key are legacy: they keep
    showing by time span in the chats (sent_during). A row routed to a thread (`thread`) shows there instead — unless
    that is the From conversation; one whose thread had ended (`re`) shows here, linked to it."""
    from . import messages
    fid = (from_chat(name) or {}).get("id")
    own = {t for c in chats(name) for t in c.get("talks") or []}
    return sorted((m for m in (messages.conversation(name) if history is None else history)
                   if "talk" in m and m.get("thread") in (None, fid) and (
        (m["from"] == name and m["to"] == "operator" and (m["talk"] not in own or m.get("re"))) or
        (m["from"] == "operator" and m["to"] == name and m.get("via") == messages.BACKGROUND))),
        key=lambda m: m["ts"])


def from_feed(name: str, whole: bool = False) -> dict:
    """The From <instance> page: From's messages (from_rows) and the From conversation's turns, in time order, the
    last CHAT_WINDOW of them unless `whole` ("Show the N earlier messages": its turns are in no other page), with
    revisions over the whole feed."""
    chat = from_chat(name)
    if chat and chat.get("clears"):              # build windows it from its last clear
        return build(name, chat, from_rows(name), whole=whole)
    model = build(name, chat, from_rows(name), whole=True)
    if not whole:
        model["earlier"] = max(0, len(model["items"]) - CHAT_WINDOW)
        model["items"] = model["items"][-CHAT_WINDOW:]
    return model


def excerpt(chat: dict) -> tuple[str, int]:
    """(the first line of the operator's first message, at most 80 characters; how many messages they sent in it): how
    Archived threads lists a chat."""
    users = [t for t in chat.get("turns") or [] if t["role"] == "user" and not t.get("hidden")]   # never the opening
    text = users[0].get("shown", users[0].get("content", "")) if users else ""
    first = (text or "").splitlines()
    line = first[0].strip() if first else ""
    return _short_line(line), len(users)


# -- what a chat shows (docs/app-api.md §13): one model for the HTML feed and the apps' JSON --------------------------
# web_views.chat_feed renders build(); app_api serialises it. A fix to one cannot miss the other.
CHAT_WINDOW = 80          # turns a chat shows (review C13/M21); "Show the N earlier messages" asks for them all

# Feeds held by a long-poll (app_api) wait on this: every save() of a chat — a turn, a reply's activity as it streams
# (the relay saves it every SAVE_EVERY_S) — wakes them at once. What changes elsewhere (a message it sent, a rating,
# its inbox read) is found by looking again every half second.
chat_saved = threading.Condition()


def wait_change(timeout: float) -> None:
    """Until a chat is saved, or `timeout` seconds."""
    with chat_saved:
        chat_saved.wait(timeout)


def inputs(name: str, cid: str | None) -> tuple:
    """What moves when a feed of `name` does: the stamps of the records build reads, and the replies running here. A
    held long-poll builds its feed again only when one moved (app_api._poll), not at every look."""
    from . import feedback, messages, reactions, receipts
    web = SUP_DIR / "web"
    record = cid if cid and cid != FROM else (from_chat(name) or {}).get("id")
    return (messages.revision(), file_stamp(_dir()), file_stamp(web), file_stamp(web / "cards" / f"{record}.json"),
            file_stamp(SUP_DIR / "maps" / f"{name}.json"), file_stamp(web / "thread-pins" / f"{name}.json"), file_stamp(SUP_DIR / "event-threads"),
            file_stamp(feedback.FILE), file_stamp(reactions._file()), file_stamp(SUP_DIR / "question-answers.json"),
            file_stamp(SUP_DIR / "drafts" / f"{name}.json"), file_stamp(SUP_DIR / "tools" / f"{name}.json"),
            receipts.read_version(name), tuple((key, relay.id, relay.ended) for key, relay in list(_relays.items())))


def _rev(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                          .encode()).hexdigest()[:16]


FAILURE_WHY = {"connection": "The connection to the instance failed.",
               "service": "The service could not finish the reply.",
               "model": "The model could not finish the reply.",
               "interrupted": "The reply was interrupted before it finished."}
RESTARTED = "interrupted: the web service restarted while it replied"
RETRY_CONFIRM = "Actions may already have run. Send it again anyway?"


def failed(chat: dict | None) -> bool:
    """The latest assistant turn failed, excluding a stopped or retried reply."""
    turns = (chat or {}).get("turns") or []
    turn = next((t for k, t in reversed(list(enumerate(turns)))
                 if t.get("role") == "assistant" and not _turn_cleared(chat, k)), {})
    return bool(turn.get("note") and not turn.get("retried")
                and turn.get("note_kind", "stopped" if turn.get("note") == "stopped by you" else "unknown") != "stopped")


def pending_notes(name: str) -> list[dict]:
    """Unread next-cycle notes across the instance, independent of the feed window."""
    from . import event_threads, messages
    rows = [row for row in messages.conversation(name) if row.get("from") == "operator" and not row.get("read") and not row.get("cancelled")]
    if not rows:
        return []
    hidden = event_threads.hidden_threads(name, _all_chats(name))
    opened = {c["id"]: c for c in threads(name)}
    main = from_chat(name)
    busy = (any(c.get("state") == "replying" for c in opened.values())
            or bool(main and main.get("state") == "replying") or _cycle_alive(name))
    out = []
    for row in rows:
        if row.get("thread") in hidden:
            continue
        chat = opened.get(row.get("thread"))
        cancellable = takes_back(row) and not busy
        out.append({"file": row["file"], "mid": row.get("mid"), "text": row.get("shown", row.get("text", "")),
                    "ts": row["ts"], "cid": chat["id"] if chat else "from",
                    "title": title(chat) if chat else name, "cancellable": cancellable,
                    "reason": None if cancellable else ("A cycle or reply may already have read this note." if busy else
                                                       "This note delivered an answer, comment, rating or decision.")})
    return out


def failure(name: str, turn: dict, archived: bool, k: int = -1, asked: dict | None = None) -> dict | None:
    """Why a reply failed and how to recover, in words (raw errors stay available as `detail`). Retry is offered whenever
    there is a message to send again: in one tap when the failed request ran no tools (note_retry), folding the failed
    try (`retry_of`); else after a confirm, as a new message — the failed try stays in view and in the conversation,
    since what it ran may matter. `asked`: the turn before, for a failure saved when retry_text was kept only for a safe
    retry. None for a reply that ended normally."""
    note = turn.get("note") or ""
    if not note:
        return None
    kind = turn.get("note_kind", "stopped" if note == "stopped by you" else "unknown")
    if kind == "stopped":
        return {"kind": "stopped", "why": "You stopped this reply.", "action": None, "detail": note, "retry": None,
                "links": []}
    if asked and asked.get("role") == "user" and asked.get("hidden"):
        # The opening's reply failed: Retry asks for the welcome again, still hidden (send → _reopen) — never with the
        # opening's text, which is setup's, not the operator's. As any Retry: one tap folding the failed try only when
        # nothing ran (note_retry); else after the confirm, the failed try kept. Always with retry_of: a re-ask is
        # known by it, never by its text (a message that says the same is the operator's own).
        safe = bool(turn.get("note_retry"))
        if safe:
            action, retry, links = "No external actions ran: Retry asks for the welcome again.", {
                "text": OPENING_RETRY, "retry_of": k, "confirm": None}, []
        else:
            # retry_of still names it — the only way a re-ask is told from a message — and the client asks first
            action, retry, links = ("Actions may already have run. Check Activity and Services before you retry.",
                                    {"text": OPENING_RETRY, "retry_of": k, "confirm": RETRY_CONFIRM},
                                    [{"label": "Activity", "url": f"/i/{name}/activity"},
                                     {"label": "Services", "url": "/services"}])
        return {"kind": kind, "why": FAILURE_WHY.get(kind, "The reply failed."), "action": action, "detail": note,
                "retry": None if archived else retry, "links": links}
    safe = bool(turn.get("note_retry") and turn.get("retry_text"))
    # An interjection before the failure means one message cannot stand for the request: nothing to fall back on.
    text = turn.get("retry_text") or (
        asked.get("shown", asked.get("content", "")) if asked and asked.get("role") == "user"
        and not asked.get("interjected") else "")
    # one longer than a message can be is refused when sent (_send): no Retry button that always fails
    text = "" if archived or len(text) > MAX_TEXT else text
    links = [{"label": "Activity", "url": f"/i/{name}/activity"}, {"label": "Services", "url": "/services"}]
    if safe and text:
        action, retry, links = "No external actions ran: Retry sends it again.", {
            "text": text, "retry_of": k, "confirm": None}, []
    elif text.strip():
        action, retry = ("Actions may already have run. Check Activity and Services before you retry.",
                         {"text": text, "retry_of": None, "confirm": RETRY_CONFIRM})
    else:
        action, retry = "Actions may already have run. Check Activity and Services before sending again.", None
    return {"kind": kind, "why": FAILURE_WHY.get(kind, "The reply failed."), "action": action, "detail": note,
            "retry": retry, "links": links}


def _attachments(atts: list[dict] | None, where: str) -> list[dict]:
    """A message's files: `path` names it for the HTML (/chatfiles/, /files/) and the apps (/app/v1/file/)."""
    from .web_views import IMAGE_TYPES, TEXT_TYPES
    return [{"name": a["name"], "bytes": a.get("bytes", 0), "image": a["name"].lower().endswith(IMAGE_TYPES),
             "text": a["name"].lower().endswith(TEXT_TYPES), "path": f"{where}/{j}"} for j, a in enumerate(atts or [])]


def _rating(item: dict | None, pending: set[str]) -> dict | None:
    if not item:
        return None
    return {"id": item["id"], "thumb": item["thumb"], "reason": item.get("reason") or "", "sent": item.get("sent"),
            "pending": item["id"] in pending, **({"about": item["about"]} if item.get("about") else {})}


def message_item(name: str, m: dict, ratings: dict, pending: set[str] = frozenset(),
                 reacted: dict | None = None) -> dict:
    """A logged message in the chat: one the instance sent the operator (`sent`), or one the operator left for its next
    cycle (`later`, messages.BACKGROUND). `ratings`: feedback.by_target(name); `reacted`: reactions.by_target(name),
    looked up when not given."""
    from urllib.parse import quote
    from . import feedback, messages, reactions
    f = quote(m["file"], safe="")
    held = (reactions.by_target(name) if reacted is None else reacted).get(
        reactions.key({"kind": "message", "file": m["file"]}))
    atts = _attachments(m.get("attachments"), f"message/{m['file']}")
    if m.get("from") == "operator":
        return {"key": f"b{f}", "type": "later", "file": m["file"], "ts": m["ts"], "text": m.get("shown", m["text"]),
                "mid": m.get("mid") or None, "read": bool(m.get("read")), "attachments": atts,
                "cancelled": m.get("cancelled") or None,
                # still in its inbox (history's `read`: no run has moved it out); uncycle checks again, under the run lock
                "cancellable": not m.get("cancelled") and not m.get("read") and takes_back(m),
                # the same rule: words a run has not read yet can still change (recycle checks again, as uncycle)
                "editable": not m.get("cancelled") and not m.get("read") and takes_back(m),
                "edited": m.get("edited") or None,
                "comments": [{"id": c["id"], "doc": c["doc"]} for c in m.get("comments") or []],
                "reactions": reactions.listed(held)}
    from . import core, docs_card, file_card, mail_card, outbox, questions, receipts
    answer = questions.answers().get(m["file"], {}).get("answer")
    opened = m.get("kind") == "question" and not m.get("read") and answer is None
    draft = None
    if opened and m.get("choices"):
        found = outbox.of_card(name, m["file"])
        if found and found["app"] == "gchat" and found["state"] == "pending":
            signed = any(g["account"] == found["account"] and g.get("signed") for g in core.gchat_grants(name))
            draft = {"app": "gchat", "label": found["label"], "text": found["text"],
                     "signature": outbox.signed_text(name, "").strip() if signed else None, "max": outbox.TEXT_MAX}
    mail = outbox.mail_of(name, m) if m.get("choices") else None
    opened = opened and not (mail and mail["state"] != "pending")   # settled in Gmail, or sent and its answer not kept
    doc = docs_card.of_message(name, m) if m.get("choices") else None
    opened = opened and not (doc and doc["state"] != "pending")
    file_request = file_card.of_message(name, m) if m.get("choices") else None
    if file_request:
        if file_request["state"] == "pending":
            answer = None   # kept before it is delivered: a decline that never got there leaves the card open
        opened = m.get("kind") == "question" and not m.get("read") and file_request["state"] == "pending"
    re_chat = load(m["re"]) if m.get("re") else None
    target = {"kind": "message", "file": m["file"]}
    read = receipts.read_marks(name).get(feedback.key(target))
    return {"key": f"s{f}", "type": "sent", "file": m["file"], "ts": m["ts"],
            "kind": "question" if m.get("kind") == "question" else "message", "read": bool(m.get("read")),
            "text": messages.text_without_attachments(m), "attachments": atts,
            "choices": m.get("choices"), "answer": answer, "draft": draft,
            **({"mail_draft": mail_card.shown(name, mail)} if mail else {}),
            **({"doc_edit": docs_card.shown(doc)} if doc else {}),
            **({"file_request": file_card.shown(file_request)} if file_request else {}),
            "open": opened,
            # an answer from a cycle to work queued in this thread; in From, the ended thread it was for
            "from_cycle": bool(m.get("thread")) and not m.get("talk"),
            "re": {"cid": re_chat["id"], "title": title(re_chat)} if re_chat and re_chat.get("instance") == name else None,
            **({"receipt": read} if read else {}), "rating": _rating(ratings.get(feedback.key(target)), pending),
            "reactions": reactions.listed(held)}


def _said_text(turn: dict) -> str:
    """A user turn's words in the feed: the operator's, or those a page proposed and he sent."""
    return turn["page"]["text"] if turn.get("page") else turn.get("shown", turn.get("content", ""))


def _page_ref(turn: dict) -> dict:
    return {k: turn["page"][k] for k in ("slug", "title")}


def _turn_items(name: str, chat: dict, archived: bool, ratings: dict, pending: set[str],
                reacted: dict | None = None) -> list[dict]:
    from . import chatmodel, feedback, maps, reactions, receipts
    reacted = reactions.by_target(name) if reacted is None else reacted

    def held(k: int) -> list[dict]:
        return reactions.listed(reacted.get(reactions.key({"kind": "chat", "chat": chat["id"], "k": k})))
    reads = receipts.read_marks(name)
    turns = chat["turns"]
    last_answer = max((k for k, t in enumerate(turns) if t["role"] != "user" and not t.get("retried")
                       and not t.get("reaction_only")), default=-1)
    items = []
    cut, _ = _went_on(chat)
    listened = None                              # what the device measured of the spoken turn last shown (voice_heard)
    for k, t in enumerate(turns):
        if t.get("hidden"):                      # the opening (opening): the instance read it, the operator never wrote it
            continue
        if t.get("reaction_only"):               # its answer was a reaction on the operator's message: shown there only
            continue
        if t.get("retried"):                     # a try that failed and was sent again (Retry): one quiet line
            if t["role"] != "user":
                items.append({"key": f"a{k}", "type": "retried", "k": k, "ts": t["ts"]})
            continue
        if t["role"] == "user":
            listened = t.get("heard") or (listened if t.get("interjected") else None)
            items.append({"key": f"u{k}", "type": "user", "k": k, "ts": t["ts"],
                          "text": _said_text(t), "mid": t.get("mid") or None,
                          **({"page": _page_ref(t)} if t.get("page") else {}),
                          **({"looking": t["looking"]} if t.get("looking") else {}),
                          **({"after": t["after"]} if "after" in t and _watch_mids([t]) else {}),
                          **({"watch_mids": t["watch_mids"]} if "watch_mids" in t else {}),
                          **({"mids": t["mids"]} if t.get("mids") else {}),
                          "interjected": bool(t.get("interjected")),
                          "via": "voice" if t.get("via") == "voice" else None,
                          "attachments": _attachments(t.get("attachments"), f"chat/{chat['id']}/{k}"),
                          "edits": list(t.get("edits") or []), "deleted": list(t.get("deleted") or []),
                          "comments": [{"id": c["id"], "doc": c["doc"]} for c in t.get("comments") or []],
                          "feedback": list(t.get("feedback") or []), "reactions": held(k)})
            continue
        boxes = maps.items(name, t["maps"]) if t.get("maps") else []
        position = _valid_spoken(t)
        read = reads.get(feedback.key({"kind": "chat", "chat": chat["id"], "k": k}))
        items.append({"key": f"a{k}", "type": "assistant", **({"receipt": read} if read else {}),
                      **({"maps": boxes} if boxes else {}), "k": k, "ts": t["ts"], "content": t.get("content") or "",
                      **({"spoken": _spoken_item(position, k in cut)} if position is not None else {}),
                      **({"watch_mids": t["watch_mids"]} if "watch_mids" in t else {}),
                      "activity": list(t.get("activity") or []), "incomplete": bool(t.get("content") and t.get("note")),
                      **({"model": chatmodel.shown(t["model"])} if t.get("model") else {}),
                      **({"timing": _timing_item(t["timing"], listened)} if isinstance(t.get("timing"), dict) else {}),
                      **({"delivery": t["delivery"]} if t.get("delivery") else {}),   # Co-work: done, voice or note
                      **({"aloud": t["aloud"]} if "aloud" in t else {}),
                      **({"closes_talk": True} if t.get("closes_talk") else {}),
                      "failure": failure(name, t, archived or _turn_cleared(chat, k), k, turns[k - 1] if k else None),
                      "docs": [{"path": d["path"], "created": bool(d.get("created"))} for d in t.get("docs") or []],
                      "artifacts": [{"slug": a["slug"], "title": a.get("title") or a["slug"], "created": bool(a.get("created"))}
                                    for a in t.get("artifacts") or []],
                      # what it looked at on the operator's screen (screen_look), shown under the answer
                      **({"attachments": _attachments(t["attachments"], f"chat/{chat['id']}/{k}")}
                         if t.get("attachments") else {}),
                      "answered": [{"id": c["id"], "doc": c["doc"]} for c in t.get("answered") or []],
                      "opened": [{"id": c["id"], "doc": c["doc"]} for c in t.get("opened") or []],
                      "rating": _rating(ratings.get(feedback.key({"kind": "chat", "chat": chat["id"], "k": k})), pending),
                      "reactions": held(k), "last": k == last_answer})
        listened = None                          # it was that answer's
    return items


def _so_far(chat: dict, reply: dict) -> str:
    """The answer of a running reply as far as it is written, as it is shown: `writing` may still prove a working line."""
    text = reply.get("answer") or reply.get("writing") or ""
    text = text if text.strip() else ""
    return delivery_tags.split(text, partial=True).shown if chat.get("cowork") else text


def reply_of(chat: dict | None) -> dict | None:
    """The reply running now in `chat`: when it began, what it has done so far, the answer as it streams. None when
    none runs."""
    if not chat or chat.get("state") != "replying":
        return None
    r = chat.get("reply") or {}
    relay = _relays.get(chat.get("id", ""))
    watch = ({"stream_id": relay.id, "watch_mids": relay.watch_mids}
             if relay and relay.watch_mids and relay.ended is None else {})
    return {"started": r.get("started") or "", "activity": list(r.get("activity") or []), "answer": _so_far(chat, r),
            "said": list(r.get("said") or []), **watch}


def sent_mids(chat: dict | None, sent: list[dict]) -> list[str]:
    """Every message id this chat holds — its sent turns, its queued ones, the Next-cycle messages over its span: a
    client's "sending" copy whose id is here has arrived."""
    c = chat or {}
    return list(dict.fromkeys(c.get("mids", []) + [t["mid"] for t in c.get("turns", []) + c.get("queued", [])
                                                   if t.get("mid") and not t.get("hidden")]
                              + [m["mid"] for m in sent if m.get("from") == "operator" and m.get("mid")]))


def in_time(own: list, others: list, at) -> list:
    """A thread's own turns (`own`) in the order they were written, never their clock's, and `others` (what came from
    outside its replies) placed among them by time (`at`): each goes before the first turn stamped after it, a turn
    first at the same second. With a clock that only goes forward this is a sort by time; with one set back, a sort by
    time put an earlier exchange after the newest answer — a follow-up then ended with an assistant turn and the API
    refused it, and the feed showed the turns out of order (#16)."""
    others = sorted(others, key=at)
    out, j = [], 0
    for item in own:
        while j < len(others) and at(others[j]) < at(item):
            out.append(others[j])
            j += 1
        out.append(item)
    return out + others[j:]


def _forked(chat: dict) -> dict | None:
    if not (fork := chat.get("forked_from")):
        return None
    source = load(fork["cid"])
    return {"cid": FROM if is_from(source) else fork["cid"],
            "title": title(source) if source else fork["title"],
            **{field: fork[field] for field in ("key", "by", "text")}}


def build(name: str, chat: dict | None, sent: list[dict], archived: bool = False, whole: bool = False) -> dict:
    """What a chat shows (docs/app-api.md §4.2, before app_api.to_json stamps its times and turns each file's `path`
    into a URL): its turns, its talk messages (`sent`: sent_during), the reply running now, what is queued, the
    thumbs down waiting for the next message. `archived`: a past chat's page, where nothing acts on the current chat.
    The last CHAT_WINDOW turns unless `whole`; `version` and `live` are computed over every turn, before the window."""
    from . import chatmodel, feedback, reactions
    ratings = feedback.shared_by_target(name)
    reacted = reactions.by_target(name)
    current = {r["id"]: r for r in ratings.values() if not r["sent"]}
    pending = [] if archived or not chat else [
        {"key": f"queue-feedback-{p['id']}", "id": p["id"], "reply_ts": current[p["id"]]["reply_ts"]}
        for p in chat.get("pending_feedback", []) if p["id"] in current]
    ids = {p["id"] for p in pending}
    items = [message_item(name, m, ratings, ids, reacted) for m in sent]
    reply = reply_of(chat)
    pinned = _pinned(chat)
    if chat:
        if chat["state"] == "ended":         # in time order: what it sent you after the chat ended shows below the line
            items.append({"key": "ended", "type": "ended", "ts": chat.get("ended", ""),
                          **({"why": chat["ended_why"]} if chat.get("ended_why") else {})})
        turns = _turn_items(name, chat, archived, ratings, ids, reacted)
        items = in_time(turns, items, lambda i: i["ts"])
    model = {"instance": name, "partial": False, "version": "", "live": "", "reply": reply,
             "chat": {"id": chat["id"], "title": title(chat), "state": chat["state"], "created": chat.get("created", ""),
                      "ended": chat.get("ended") or None,
                      "cleared": (chat.get("clears") or [{}])[-1].get("at"), "forked": _forked(chat),
                      **({"model": chatmodel.shown(chat["model"])} if chat.get("model") else {}),
                      **({"model_once": chatmodel.shown(chat["model_once"])} if chat.get("model_once") else {})}
             if chat else None,
             "archived": archived, "earlier": 0, "items": items, "cards": pinned,
             "queued": [{"key": f"queue-{t['mid']}", "mid": t["mid"], "text": _said_text(t),
                         **({"page": _page_ref(t)} if t.get("page") else {}),
                         "edited": t.get("edited") or None,
                         **({"model": chatmodel.shown(t["model"])} if t.get("model") else {}),
                         **({"looking": t["looking"]} if t.get("looking") else {}),
                         "attachments": [{"name": a["name"], "bytes": a.get("bytes", 0)} for a in t.get("attachments", [])]}
                        for t in (chat or {}).get("queued", [])],
             "pending_feedback": pending,
             "pending_edits": sorted(chat.get("pending_edits") or {}) if chat and not archived else [],
             "mids": sent_mids(chat, sent), "last": last_from(chat, sent),
             "can_stop": reply is not None and not archived,
             "can_end": bool(chat and not archived and not is_from(chat) and chat["state"] not in ("replying", "ended")
                             and chat["turns"]),
             "can_reopen": bool(chat and chat["state"] == "ended" and not is_from(chat)),
             "can_clear": bool(chat and not archived and chat["state"] not in ("replying", "ended")
                               and (_clearable(items, chat) or any(c["state"] == "active" for c in pinned)))}
    model["version"] = _rev({**model, "reply": reply and {k: v for k, v in reply.items()
                                                         if k not in ("activity", "answer", "said")}})
    model["live"] = _rev({"activity": reply["activity"], "answer": reply["answer"], "said": reply["said"]}) \
        if reply else ""
    # Internal seen tie-breaker, over the whole feed; keep it out of the public JSON and its revisions.
    model["last_count"] = last_count(chat, sent)
    if chat and chat.get("clears"):
        return _window_cleared(model, chat, whole)
    first = 0 if whole or not chat else max(0, len(chat["turns"]) - CHAT_WINDOW)
    if first:
        # from the window's first turn on, in the feed's order (in_time): by time, a clock set back kept a message
        # placed among turns the window dropped
        start = next((j for j, i in enumerate(items) if i.get("k", -1) >= first), len(items))
        model["earlier"] = first
        model["items"] = [i for j, i in enumerate(items) if j >= start or i["type"] == "ended"]
    return model


def mail_access(name: str) -> str:
    """Changes with the mail `name` may read: the apps then forget the email previews they hold. "" for none."""
    from .core import mail_grants
    grants = sorted((g["account"], g["label"]) for g in mail_grants(name))
    return _rev(grants) if grants else ""


def with_mail_access(name: str, model: dict | None) -> dict | None:
    """A feed an app follows, with `mail_access` in it and after its version, so that a change reaches the app
    (`feed_version` takes it off again). Not in `build`: the sidebar builds every feed at each poll and needs no
    settings read for it."""
    if model is None or not (access := mail_access(name)):
        return model
    return {**model, "mail_access": access, "version": f"{model['version']}.{access}"}


def feed_version(version: str) -> str:
    """The feed's own version, of one an app sends back: what was drawn is the same whatever mail may be read."""
    return version.partition(".")[0]


def _clearable(items: list[dict], chat: dict) -> bool:
    """Something said since the chat's last clear (or ever): a turn, or a message from or for the instance."""
    mark = (chat.get("clears") or [None])[-1]
    return any(it["type"] in ("user", "assistant", "sent", "later") and (mark is None or _after(it, mark))
               for it in items)


def feed(name: str, cid: str | None = None, whole: bool = False) -> dict | None:
    """What `name`'s chat shows now (build): the current one (`shown`), or its chat `cid` — read-only when that one has
    ended. None when `cid` is not a chat of `name`."""
    if cid is None or cid == FROM:                 # the instance's own page: Main
        return from_feed(name, whole=whole)
    else:
        chat = load(cid)
        if not chat or chat.get("instance") != name:
            return None
        archived = chat.get("state") == "ended"
    return build(name, chat, sent_during(name, chat, archived), archived, whole)


def _after(item: dict, mark: dict) -> bool:
    """`item` (a feed item, or a message row) came after the clear `mark`: a turn by its index (the turns the chat held
    then), a message by its time — one stamped in the clear's own second by whether it was already there (`same`: the
    message files of that second the clear saw; times are to the second, so a note delivered just after a clear has
    its time)."""
    k = item.get("k")
    if isinstance(k, int):
        return k >= mark["turn"]
    ts = item.get("ts", "")
    return ts > mark["at"] or (ts == mark["at"] and item.get("file") not in mark.get("same", ()))


def _last_clear(chat: dict | None) -> dict | None:
    return ((chat or {}).get("clears") or [None])[-1]


def _turn_cleared(chat: dict | None, k: int) -> bool:
    """Turn `k` of `chat` came before its last clear: no longer part of the conversation."""
    mark = _last_clear(chat)
    return bool(mark) and k < mark["turn"]


def _cleared_item(k: int, mark: dict) -> dict:
    return {"key": f"cleared-{k}", "type": "cleared", "ts": mark["at"]}


def _window_cleared(model: dict, chat: dict, whole: bool) -> dict:
    """A conversation cleared (clear): the feed starts at its last clear, a "cleared" line first, then at most
    CHAT_WINDOW items; what came before is behind "Show the N earlier messages" (`whole`: all of it, a "cleared" line
    where each clear was). `model`: build's, its items not windowed yet."""
    marks, items = chat["clears"], model["items"]
    if whole:
        out, pending = [], list(enumerate(marks))
        for it in items:
            while pending and (it["type"] == "ended" or _after(it, pending[0][1])):
                out.append(_cleared_item(*pending.pop(0)))
            out.append(it)
        model["items"], model["earlier"] = out + [_cleared_item(*p) for p in pending], 0
        return model
    kept = [it for it in items if it["type"] == "ended" or _after(it, marks[-1])]
    window = kept[-CHAT_WINDOW:]
    model["earlier"] = len(items) - len(window)
    model["items"] = [_cleared_item(len(marks) - 1, marks[-1])] + window
    return model


def new_thread(name: str, login: str, title: str = "", group: str | None = None) -> dict:
    return _new_thread(name, login, title, group=group)


def _fork_message(item: dict) -> tuple[str, str] | None:
    kind = item["type"]
    if kind not in ("user", "assistant", "sent", "later"):
        return None
    text = item.get("content" if kind == "assistant" else "text")
    if isinstance(text, str) and text.strip():
        if page := item.get("page"):
            text = f"(The page «{page['title']}» wrote this and he sent it.)\n{text}"
        return ("operator" if kind in ("user", "later") else "instance", text)
    return None


def _fork_title(text: str) -> str:
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    line = _title(re.sub(r"^(?:[>#]\s*|(?:[-*]|\d+\.)(?:\s+|$))+", "", line))
    if len(line) > 60:
        prefix = line[:59]
        if line[59] != " ":
            prefix = prefix.rpartition(" ")[0] or prefix
        line = prefix + "…"
    return line


def fork_thread(name: str, login: str, source_cid: str, key: str, title: str = "",
                group: str | None = None) -> dict:
    """Start an open thread with a snapshot of a feed message and the messages just before it."""
    model = from_feed(name, whole=True) if source_cid == FROM else feed(name, source_cid, whole=True)
    if model is None:
        raise Refused("The source conversation could not be found.")
    items = model["items"]
    index = next((i for i, item in enumerate(items) if item["key"] == key), None)
    if index is None:
        raise Refused("The message could not be found in the source conversation.")
    item = items[index]
    if not (message := _fork_message(item)):
        raise Refused("Choose a message with text to start a thread from.")
    by, text = message
    context = []
    for earlier in reversed(items[:index]):
        if previous := _fork_message(earlier):
            context.append({"by": previous[0], "text": previous[1][:600]})
            if len(context) == 6:
                break
    from . import thread_groups
    with _inst_lock(name):
        if group is not None:
            try:
                thread_groups._require_group(name, group)
            except thread_groups.Refused as e:
                raise Refused(str(e)) from None
        source = model["chat"]
        if source is None:  # Main can already have messages from cycles before its first conversation turn.
            source = from_chat(name, login, create=True)
        fork = {"cid": source["id"], "title": source["title"], "key": key, "ts": item["ts"],
                "by": by, "text": text[:4000], "context": context[::-1]}
        return _new_thread(name, login, title.strip() or _fork_title(text), extra={"forked_from": fork}, group=group)


def artifact_thread(name: str, login: str, slug: str) -> dict:
    """The artifact's own thread: its open one, else a new one named after it (Refused once the artifact is gone).
    Every sent comment on the artifact goes there (send_comment, send_comment_background)."""
    from . import artifacts
    summary = artifacts.summary(name, slug)
    if summary is None:                  # deleted since the comment was kept: nothing to work on
        raise Refused(f"the artifact {slug} is gone")
    with _inst_lock(name):
        for chat in _all_chats(name):
            if chat.get("artifact") == slug and chat.get("state") != "ended":
                return chat
        return _new_thread(name, login, summary.get("title") or slug, extra={"artifact": slug})


# Co-work (the Mac's always-listening mode): what the operator says to the instance by name lands in one thread a day.
# Its answers can mark delivery (template prompts.COWORK_NOTE).
_cowork_lock = threading.Lock()
SPOKEN_MAX = 320   # an untagged answer this short, in plain sentences, is said aloud


def cowork_thread(name: str, login: str, today: date | None = None) -> dict:
    """Return today's open Co-work thread. The day's first request can reuse an earlier unused thread."""
    today = today or date.today()
    day = today.isoformat()
    with _cowork_lock:                             # two first requests of the day make one thread, not two
        opened = [c for c in _all_chats(name) if c.get("cowork") and c.get("state") != "ended"]
        found = next((c for c in opened if c["cowork"] == day), None)
        if found:                                  # no instance lock: ending a thread holds it while the API answers
            return found
        title = f"Co-work {today.day} {today:%b}"
        for cid in [c["id"] for c in opened if c["cowork"] < day]:
            with _inst_lock(name), _lock(cid):
                chat = load(cid)
                if chat and chat.get("state") != "ended" and empty(name, chat):
                    chat.update(cowork=day, title=title, created=_now())
                    save(chat)
                    return chat
        return _new_thread(name, login, title, extra={"cowork": day})


def delivery(answer: str) -> tuple[str, str]:
    """How a Co-work reply is delivered, and its text with the tags removed."""
    parts = delivery_tags.split(answer or "")
    return _delivery_kind(parts), parts.shown


def in_cowork(chat: dict, surface: dict | None) -> bool:
    """Whether what the operator says in `chat` from this screen is said in Co-work, at his Mac. Its thread opens on the
    other devices too, where it is an ordinary Talk: told both "he is at his Mac" and "he writes from his iPhone", the
    instance had two answers to where he is (#559). An app that does not name its screen counts as the Mac."""
    return bool(chat.get("cowork")) and (surface or screens.UNKNOWN).get("on") in ("mac", "unknown")


def _last_spoken(turns: list[dict]) -> dict:
    """The last of these turns the operator said aloud: a message typed on another device meanwhile moves no Talk."""
    return next((t for t in reversed(turns) if t["role"] == "user" and t.get("via") == "voice"), {})


def _delivery_kind(parts: delivery_tags.Parts) -> str:
    if not parts.lead:
        return "voice" if _speakable(parts.aloud) else "note"
    if not parts.shown.strip():
        return "done"
    return parts.lead


def _speakable(text: str) -> bool:
    """Short plain sentences: no table, list, code, link or heading, at most three sentences."""
    text = text.strip()
    if not text or len(text) > SPOKEN_MAX or re.search(r"^\s*([|#>*-]|\d+\.)\s|```|\]\(|https?://", text, re.M):
        return False
    return len(re.findall(r"[.!?…](\s|$)", text)) <= 3


def _new_thread(name: str, login: str, title: str, before_save=None, extra: dict | None = None,
                group: str | None = None) -> dict:
    from . import thread_groups
    chat = {"id": f"web-{secrets.token_hex(8)}", "instance": name, "login": login, "created": _now(), "state": "idle",
            "turns": [], "reply": None, **(extra or {})}
    if value := _title(title):
        chat["title"] = value
    with _inst_lock(name):
        if group is not None:
            try:
                thread_groups._assign_new(name, chat["id"], group)
            except thread_groups.Refused as e:
                raise Refused(str(e)) from None
        try:
            _adopt_edits(name, chat)
            if before_save:
                before_save(chat["id"])
            save(chat)
        except Exception:
            if group is not None:
                thread_groups._unassign_new(name, chat["id"])
            raise
    return chat


def open_by_instance(name: str, title: str, source: str | None = None) -> dict:
    """A thread the instance opens (send_message's new_thread), from the conversation `source` when it was in one. Runs
    in the process of the run, not the web service's: it writes only the new file, under an id nobody else holds yet,
    and leaves edits waiting on an ended chat (_adopt_edits) to the next thread the operator starts."""
    chat = {"id": f"web-{secrets.token_hex(8)}", "instance": name, "login": "", "created": _now(), "state": "idle",
            "turns": [], "reply": None, "title": _title(title), "opened_by": name}
    if source:
        chat["opened_from"] = source
    save(chat)
    log(f"{name}: opened the thread {chat['id']}" + (f" from {source}" if source else ""))
    return chat


def unanswered(name: str, open_: list[dict]) -> list[dict]:
    """Among `open_`, the threads the instance opened in which the operator has not written."""
    from . import messages
    mine = [c for c in open_ if c.get("opened_by") == name and not c.get("queued")]
    history = messages.history() if mine else []
    return [c for c in mine if not thread_mark(c, history)[0]]


def _opened_note(chat: dict) -> str:
    """Where a thread the instance opened came from: its replies are new conversations, which would not know."""
    source = load(chat.get("opened_from") or "")
    if not source:
        return ""
    where = "your main conversation" if is_from(source) else f"the thread «{title(source)}»"
    return (f"You opened this thread at {chat['created'][:16].replace('T', ' ')} from {where}: "
            f"read_thread(id='{source['id']}') reads what was said there.")


def _forked_note(chat: dict) -> str:
    if not (fork := chat.get("forked_from")):
        return ""
    note = (f"The operator started this thread from a message in «{fork['title']}» "
            f"(read_thread(id='{fork['cid']}') reads the source conversation).")
    if fork["context"]:
        note += "\nJust before it:\n" + "\n".join(f"{m['by']}: {m['text']}" for m in fork["context"])
    by = "you" if fork["by"] == "instance" else "him"
    at = fork["ts"][:16].replace("T", " ")
    return (f"{note}\nThe message he started it from, written by {by} at {at}:\n"
            f"{fork['text']}\nPick up from that message here.")


def _adopt_edits(name: str, chat: dict) -> None:
    """Edits to its documents saved but not yet sent, left on a chat that was ended since: the new chat
    takes them, so the instance still hears of them with the next message (they were lost with the old chat)."""
    for old in _all_chats(name):
        if (is_from(old) or old["id"] == chat["id"] or not old.get("pending_edits")
                or old.get("state") != "ended"):
            continue
        with _lock(old["id"]):
            o = load(old["id"])
            pend = o.pop("pending_edits", None) or {}
            save(o)
        for path, e in pend.items():
            chat.setdefault("pending_edits", {}).setdefault(path, e)


def pending_feedback(chat: dict) -> list[dict]:
    """Only current, unsent ratings can accompany another user turn."""
    from . import feedback
    current = {r["id"] for r in feedback.items(chat["instance"]) if not r["sent"]}
    return [p for p in chat.get("pending_feedback", []) if p["id"] in current]


def send_feedback(name: str, item: dict, text: str) -> str:
    """Called under the instance lock, after validating the recorded reply."""
    from . import feedback
    target = item["target"]
    chat = load(target["chat"]) if target["kind"] == "chat" and feedback.is_content_down(item) else None
    if item["sent"]:
        raise ValueError("That feedback was already delivered.")
    if chat and chat.get("instance") == name and chat.get("state") != "ended":
        with _lock(chat["id"]):
            chat = load(chat["id"])
            if any(p["id"] == item["id"] for p in pending_feedback(chat)):
                raise ValueError("That feedback is already queued for your next message.")
            chat["pending_feedback"] = pending_feedback(chat) + [{"id": item["id"], "note": text}]
            save(chat)
            return "Feedback goes with your next message."
    feedback.deliver(item, text)
    return "Feedback delivered to its inbox."


def unpend_feedback(name: str, item: dict) -> None:
    target = item["target"]
    if target["kind"] != "chat":
        raise ValueError("That feedback is not pending in a chat.")
    with _lock(target["chat"]):
        chat = load(target["chat"])
        if chat:
            chat["pending_feedback"] = [p for p in pending_feedback(chat) if p["id"] != item["id"]]
            save(chat)


def _take_feedback(chat: dict, turn: dict) -> None:
    pending = pending_feedback(chat)
    chat.pop("pending_feedback", None)
    if pending:
        turn["content"] += "\n\n" + "\n\n".join(p["note"] for p in pending)
        turn["feedback"] = [p["id"] for p in pending]


def _deliver_pending_feedback(chat: dict) -> None:
    from . import feedback
    current = {r["id"]: r for r in feedback.items(chat["instance"])}
    for p in pending_feedback(chat):
        feedback.deliver(current[p["id"]], p["note"])
    chat.pop("pending_feedback", None)


def _turn_mids(turn: dict) -> list[str]:
    return turn.get("watch_mids", []) + ([turn["mid"]] if turn.get("mid") else [])


def _watch_mids(turns) -> list[str]:
    return [mid for turn in turns for mid in _turn_mids(turn) if mid.startswith("watch-")]


def _deck_notices(turn: dict, notices: list[str], taken: dict) -> None:
    if taken:
        block = "\n\n" + "\n\n".join(notices)
        turn["content"] += block
        turn["deck_notices"] = taken
        turn["deck_notice_block"] = block


def _return_deck_notices(name: str, turn: dict) -> None:
    from . import deck_history
    if taken := turn.get("deck_notices"):
        deck_history.put_back_notices(name, taken)
        turn.pop("deck_notices")
        if block := turn.pop("deck_notice_block", ""):
            turn["content"] = turn["content"].replace(block, "", 1)


def _save_after_queue(chat: dict, queued: bool) -> None:
    try:
        save(chat)
    except OSError:
        if queued:
            _return_deck_notices(chat["instance"], chat["turns"][-1])
        raise


def _flush_queue(chat: dict, beside: list[dict] | None = None) -> bool:
    """#70: the queued messages become one user turn (in order, attachments combined), with the document edits and
    comment notices that were waiting, taken now; the caller starts the reply. True when there was something. One reply
    runs on one model: only the first messages that share theirs go, the others wait for that reply to end. `beside`:
    messages the same reply answers too; a queue on another model waits for it whole. What a page proposed goes alone: a
    reply to it never holds words of the operator's written before (page_message.py)."""
    from . import chatmodel, doc_comments, deck_history, spoken_words
    waiting = chat.get("queued") or []
    if not waiting:
        return False
    on = chatmodel.key((beside or waiting)[0].get("model"))
    queued = list(itertools.takewhile(lambda t: chatmodel.key(t.get("model")) == on and not t.get("page"), waiting))
    if waiting[0].get("page") and not beside:
        queued = waiting[:1]
    if not queued:
        return False
    turn = {"role": "user", "content": "\n\n".join(t["content"] for t in queued),
            "shown": "\n\n".join(t.get("shown", "") for t in queued), "ts": _now(),
            "sent_at": min(t.get("ts", "") for t in queued),
            "surface": queued[-1].get("surface") or dict(screens.UNKNOWN),
            **_files_of(queued),
            **({"model": queued[0]["model"]} if queued[0].get("model") else {}),
            **({"page": queued[0]["page"]} if queued[0].get("page") else {})}
    if looking := [t["looking"] for t in queued if "looking" in t]:
        turn["looking"] = looking[0] if len(looking) == 1 else looking
    if mids := _watch_mids(queued):
        turn["watch_mids"] = mids
    if len(queued) > 1 and (sent := [t["mid"] for t in queued if t.get("mid")]):
        turn["mids"] = sent                        # each message it combines: a client finds its own (Co-work's queue)
        first = 0
        turn["attachment_ranges"] = {}
        for item in queued:
            end = first + len(item.get("attachments", []))
            if item.get("mid"):
                turn["attachment_ranges"][item["mid"]] = [first, end]
            first = end
    elif queued[0].get("mid") and queued[0]["mid"] not in turn.get("watch_mids", []):
        turn["mid"] = queued[0]["mid"]             # so a late Edit or Cancel of it is told it went (_sent_in)
    if any(t.get("edited") for t in queued):
        turn["edited"] = max(t["edited"] for t in queued if t.get("edited"))
    if queued[-1].get("via") == "voice":           # the reply is heard as the latest message was said
        turn["via"] = "voice"
        if any(t.get("via") != "voice" for t in queued):
            turn["all_spoken"] = False
        if len({(t.get("surface") or {}).get("on") for t in queued}) > 1:
            turn["screens_mixed"] = True           # not all of it was said where the last was (_said_in_car)
        from . import manner
        if merged := manner.merge([t.get("manner") for t in queued if t.get("via") == "voice" and t.get("manner")]):
            turn["manner"] = merged
        if len(queued) > 1 and any(spoken_words.starts_anew(t.get("shown", "")) for t in queued):
            turn["own"] = True                     # one of them stands alone: no part of a longer message (_said_in_car)
        if went_on := _goes_on(chat, turn):
            turn["went_on"] = went_on
    if turn.get("page"):                           # what waits of his own goes with his next message
        chat["turns"].append(turn)
        chat["queued"] = waiting[len(queued):]
        return True
    _take_feedback(chat, turn)
    edits, paths, deleted = _take_edits(chat)
    if edits:
        turn["content"] = (turn["content"] + "\n\n" + edits).strip()
        if paths:
            turn["edits"] = paths
        if deleted:
            turn["deleted"] = deleted
    notices = doc_comments.take_notices(chat["instance"])
    deck_notices, taken = deck_history.take_notices(chat["instance"])
    if notices:
        turn["content"] += "\n\n" + "\n\n".join(notices)
    _deck_notices(turn, deck_notices, taken)
    chat["turns"].append(turn)
    chat["queued"] = waiting[len(queued):]
    return True


def _answers_page(chat: dict) -> bool:
    """The reply running answers what a page proposed: nothing of the operator's joins it (page_message.py)."""
    if chat.get("state") != "replying":
        return False
    return any(t.get("page") for t in itertools.takewhile(lambda t: t["role"] != "assistant", reversed(chat["turns"])))


def _on_model(turns: list[dict]) -> dict:
    """The reply's `model`: what the messages it answers were sent with ({} for the instance's own)."""
    sel = next((t["model"] for t in reversed(turns) if t.get("model")), None)
    return {"model": sel} if sel else {}


def set_model(name: str, login: str, cid: str, model: str, effort: str | None = None, once: bool = False) -> str:
    """The operator's pick in the chat: for its next message (`once`) or for the conversation from its next message on.
    An empty `model` takes the pick back. The reply running now keeps the model it started with."""
    from . import chatmodel
    with _inst_lock(name):
        try:
            sel = chatmodel.pick(name, model, effort) if model else None
        except chatmodel.Refused as e:
            raise Refused(str(e)) from None
        chat = target(name, cid, login)
        if chat.get("state") == "ended":
            raise Refused("that thread has ended: reopen it from Archived threads first")
        with _lock(chat["id"]):
            chat = load(chat["id"])
            chat.pop("model_once", None)            # the last pick stands alone
            chat["model_rev"] = chat.get("model_rev", 0) + 1   # a Retry of an earlier one-message pick gives way to it
            if once and sel:
                chat["model_once"] = {**sel, "once": True, "rev": chat["model_rev"]}
            elif not once:
                chat.pop("model", None)
                if sel:
                    chat["model"] = sel
            save(chat)
    what = (chatmodel.display_name(model) + (f" ({effort})" if effort else "")) if sel else f"{name}'s own model"
    log(f"web: {login or 'operator'} set {what} for {'the next message' if once else 'the conversation'} in {chat['id']}")
    return f"{what} answers " + ("your next message" if once and sel else "this conversation")


def reap() -> None:
    """At start: a chat whose relay died with the previous web server is not replying any more (the API stopped that
    reply when its connection went), and says so."""
    for p in _dir().glob("web-*.json") if _dir().is_dir() else []:
        try:
            c = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if c.get("state") == "replying":
            r = c.get("reply") or {}
            # The request may have reached the API and run tools, so this is not a safe retry: Retry asks first.
            request, _, asked = _retry_request(c["turns"], r, len(c["turns"]))
            c["turns"].append({"role": "assistant", "content": _so_far(c, r), "ts": _now(),
                               **({"model": r["model"]} if r.get("model") else {}),
                               "activity": r.get("activity", []),
                               "note": RESTARTED,
                               "note_kind": "interrupted", "note_retry": False,
                               "retry_text": "" if r.get("interjections") else request,
                               **({"asked": asked} if asked else {})})
            c["state"], c["reply"] = "idle", None
            if _flush_queue(c):                     # #70: what was queued for after that reply goes now
                c["state"], c["reply"] = "replying", {"started": _now(), "activity": [], "answer": "",
                                                      "interjections": 0, **_before(c["instance"]),
                                                      **_on_model(c["turns"][-1:]),
                                                      "asked": [len(c["turns"]) - 1], "turn_start": len(c["turns"])}
                _save_after_queue(c, True)
                _start(c["id"])
                continue
            save(c)


# -- the API, as the operator -----------------------------------------------------------------------------------------
def _api_conn(timeout: float) -> http.client.HTTPConnection:
    from . import api
    return http.client.HTTPConnection("127.0.0.1", api.PORT, timeout=timeout)


def _headers(chat: dict) -> dict:
    from .core import secrets_env
    key = secrets_env().get("SHAFT_API_KEY")
    if not key:
        raise Refused("the API is not set up: shaft api on")
    return {"Content-Type": "application/json", "Authorization": f"Bearer {key}", "Tailscale-User-Login": chat["login"],
            "X-Shaft-Conversation": chat["id"], "X-Shaft-Thread-Title": quote(title(chat), safe=""),
            "X-Shaft-Channel": "web", "User-Agent": "SHAFT web UI"}


def _post(chat: dict, route: str, body: dict, timeout: float = 15) -> tuple[int, dict]:
    conn = _api_conn(timeout)
    try:
        conn.request("POST", f"/v1/chat/{route}", json.dumps(body), _headers(chat))
        r = conn.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw or b"{}")
        except ValueError:
            return r.status, {"error": {"message": raw.decode(errors="replace")[:300]}}
    except OSError as e:
        raise Refused(f"the API is not reachable ({e}): shaft api status") from None
    finally:
        conn.close()


def spoken(chat: dict) -> bool:
    """The operator's last message in the conversation was spoken (`via: voice`): the API is told so."""
    last = next((t for t in reversed(chat.get("turns") or []) if t["role"] == "user" and not t.get("retried")), {})
    return last.get("via") == "voice"


def asked_aloud(cid: str | None) -> bool:
    """The reply running in the web thread `cid` answers a spoken message, or was told one: what it asks is heard."""
    chat = load(cid) if cid else None
    return bool(((chat or {}).get("reply") or {}).get("voiced"))


FROM_NOTE = ("This is your main conversation with the operator. It also holds what you sent them from your cycles "
             "outside any thread, and what they left for your next cycle. Its earliest part may be cut: read_thread "
             "reads more of it.")
CLEARED_NOTE = ("The operator cleared this conversation at {at}: it starts fresh here. What was said before is no "
                "longer part of it; read_thread still reads it, if they refer to it.")
FROM_ITEM_CHARS = 3000      # one From message in a From reply's request: a cycle's report can be long
FROM_CHARS = 50000          # a From reply's request has at least the newest this much of it (From never ends, and every
FROM_STEP_CHARS = 20000     # cycle message is in it) and about this much more at most: its start moves by such steps


def _from_window(items: list[tuple]) -> list[tuple]:
    """The From conversation as a reply reads it: each message routed in cut to FROM_ITEM_CHARS, and the newest
    of it — never starting after the operator's last turn. How much: FROM_CHARS, and up to FROM_STEP_CHARS more, so the
    start stays where it is while that much is said. A start that moved with every message changed what a plan's model
    session had read, and 44 of 100 requests made the model read it all again (2026-12-27)."""
    cut = [(ts, role, text if not rt or len(text) <= FROM_ITEM_CHARS else
            text[:FROM_ITEM_CHARS] + f" … [{len(text) - FROM_ITEM_CHARS} more characters cut]", rt, *rest)
           for ts, role, text, rt, *rest in items]
    last_user = max((k for k, it in enumerate(cut) if it[1] == "user" and not it[3]), default=len(cut))
    before = list(itertools.accumulate((len(it[2]) for it in cut), initial=0))     # characters before each item
    steps = max(0, before[-1] - FROM_CHARS) // FROM_STEP_CHARS
    start = bisect.bisect_right(before, steps * FROM_STEP_CHARS) - 1      # the message the step falls in is whole
    return cut[min(start, last_user):]


def _pinned(chat: dict | None) -> list[dict]:
    """The chat's pinned cards (pinned_cards), active first. A store that cannot be read is logged and shows none: the
    chat itself still opens and replies, and the instance's card tools say what is wrong."""
    if not chat or not chat.get("instance"):
        return []
    from . import pinned_cards
    try:
        return pinned_cards.public(chat["instance"], chat["id"])
    except (OSError, ValueError) as e:
        log(f"{chat['instance']}: pinned cards of {chat['id']} not shown ({e})")
        return []


def _pinned_note(chat: dict) -> str:
    """The chat's active cards in full, and the last ones the operator closed since its last clear: what makes "the
    second one" clear to the instance in every reply. A system message, never part of the operator's: that would keep
    an old copy of each card in every episode, and recall and corrections would match the cards instead of his words.
    A voice session builds its prompt again when a card changed."""
    from . import pinned_cards
    since = (_last_clear(chat) or {}).get("at", "")
    try:
        return pinned_cards.prompt_block(chat["instance"], chat["id"], since)
    except (OSError, ValueError) as e:
        log(f"{chat['instance']}: pinned cards of {chat['id']} not given to the reply ({e})")
        return ""


def _group_note(chat: dict) -> str:
    from . import group_context, thread_groups
    if chat.get("state") == "ended" or is_from(chat):
        return ""
    try:
        gid = thread_groups.of(chat["instance"]).get(chat["id"])
        return group_context.prompt_block(chat["instance"], gid) if gid else ""
    except (OSError, ValueError) as e:
        log(f"{chat['instance']}: group context of {chat['id']} not given to the reply ({e})")
        return ""


def _reminder_thread_note(chat: dict) -> str:
    from . import core, reminder_threads, reminders

    name = chat["instance"]
    if not (rid := reminder_threads._reminder_id(name, chat["id"])):
        return ""
    try:
        with reminders._store() as rows:
            row = rows.get(rid)
        if not row or row["instance"] not in (None, name):
            return ""
        at = reminders.fire_at(row)
        when = f"fire time {at}" if at else "no date"
        if moment := reminders._moment(row):
            if core.location_enabled(name):
                event = {"arrive": "arrival at", "leave": "departure from", "car": "getting in the car"}[moment]
                if moment != "car":
                    event += f" {row['place']['label']}"
                when = f"{event}, {when}" if at else event
            elif not row.get("arrived_at"):
                when = "waits for a place or event hidden by the location setting"
            elif not (at and row["status"] in reminders.ACTIVE and reminders._parse(at) > reminders._now()):
                when = "the moment already occurred"
        owner = "This is the operator's own reminder." if row["instance"] is None else "This reminder is assigned to you."
        body = f"\n{row['body']}" if row.get("body") else ""
        return (f"This thread is about the reminder {rid} «{row['title']}».{body}\n"
                f"Status: {row['status']}. Timing: {when}. {owner} Read what the operator writes here in that light.")
    except Exception as e:
        log(f"{name}: reminder thread context not given to the reply ({type(e).__name__}: {e})")
        return ""


def _reminder_note(chat: dict) -> str:
    """Recent active firings for this instance, with their recorded notification results."""
    from . import reminders
    try:
        now = reminders._now()
        recent = []
        with reminders._store() as rows:
            for row in rows.values():
                try:
                    if row.get("instance") != chat["instance"] or not reminders._is_active(row, row.get("fired_for")):
                        continue
                    fired = datetime.fromisoformat(row["fired_at"])
                    if now - timedelta(hours=12) <= fired <= now:
                        title = " ".join(row["title"].split())
                        recent.append((fired, f"- {title} ({row['id']}, fired {fired.astimezone():%H:%M}). "
                                              + reminders._push_status(row)))
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue
        if recent:
            recent.sort(reverse=True)
            return ("Recent reminders (information only; mention only if relevant):\n"
                    + "\n".join(line for _, line in recent[:5]))
    except Exception as e:
        log(f"{chat['instance']}: recent reminders not given to the reply ({type(e).__name__}: {e})")
    return ""


# How the digest of the other open threads begins. A voice session's agent knows it by this (template
# talk.THREADS_DIGEST, the same words): it reads the digest beside the message, never in its kept prompt, since every
# move of another thread would otherwise cost the next spoken reply its model session.
THREADS_DIGEST = "Other open threads:\n"


def _api_messages(chat: dict, voiced: bool | None = None) -> list[dict]:
    """The conversation for the API — without a try that failed and was retried (mark_retried): the model would read the
    question twice and a failed answer between. A short digest names the other open threads. `voiced`: the request is a
    spoken turn's (None: as the last message was)."""
    others = [c for c in threads(chat["instance"]) if c["id"] != chat["id"]]
    digest = []
    for c in others:
        last = {role: next(((_valid_spoken(t) or {}).get("text", t.get("content", "")).split("\n", 1)[0] for t in reversed(c["turns"])
                           if t["role"] == role and not t.get("retried")), "") for role in ("user", "assistant")}
        digest.append(f"- {c['id']} «{title(c)}» (last moved {_activity(c)[0]}): "
                      f"you: {last['user']} / me: {last['assistant']}")
    from . import progress
    note = progress.block(chat["instance"], chat)
    content = ("\n".join(digest) + "\nread_thread reads any of them.") if digest else "- none"
    prefix = [{"role": "system", "content": THREADS_DIGEST + content
               + ("\n\n" + note if note else "")}] if digest or note else []
    items = _dialogue(chat, fresh=True, voiced=spoken(chat) if voiced is None else voiced)
    if clears := chat.get("clears"):
        prefix += [{"role": "system", "content": CLEARED_NOTE.format(at=clears[-1]["at"][:16].replace("T", " "))}]
    if opened := _opened_note(chat):
        prefix += [{"role": "system", "content": opened}]
    if forked := _forked_note(chat):
        prefix += [{"role": "system", "content": forked}]
    if slug := chat.get("artifact"):
        from . import doc_comments
        word = doc_comments.word_target(chat["instance"], f"notes/artifacts/{slug}/")
        target = word or f"the artifact notes/artifacts/{slug}/"
        prefix += [{"role": "system", "content":
                    f"This thread is dedicated to {target} («{title(chat)}»). "
                    + ("The artifact shows the text from that Word file. " if word else "")
                    + "The operator's comments on it are sent here. Do the work on that artifact here."}]
    if context := _group_note(chat):
        prefix += [{"role": "system", "content": context}]
    if reminder_thread := _reminder_thread_note(chat):
        prefix += [{"role": "system", "content": reminder_thread}]
    if reminder := _reminder_note(chat):
        prefix += [{"role": "system", "content": reminder}]
    if pinned := _pinned_note(chat):
        prefix += [{"role": "system", "content": pinned}]
    if is_from(chat):
        items = _from_window(items)
        if any(it[3] for it in items):        # said only when something from outside its replies is in it
            prefix += [{"role": "system", "content": FROM_NOTE}]
    since = clears[-1]["turn"] if (clears := chat.get("clears")) else 0
    if any((_valid_spoken(t) or {}).get("why") == "speech" for t in chat["turns"][since:] if not t.get("retried")):
        prefix += [{"role": "system", "content": NOT_SPOKEN_NOTE}]
    own = [k for k, it in enumerate(items) if not it[3]]          # the thread's own turns, not routed in
    if own and items[own[-1]][1] == "user":
        # The reply answers the operator's last message: what a cycle routed here at or after it (the same second, or
        # in the instant before the cycle paused) goes before it, never after — a request ends with the operator
        # (api.py refuses one that does not; found reviewing the routing)
        last = own[-1]
        items = items[:last] + items[last + 1:] + [items[last]]
    items = [{"role": it[1], "content": it[2]} for it in items]     # the setup's opening is a user message too
    return prefix + items


def _model_body(sel: dict | None) -> dict:
    return {"shaft_model": {"model": sel["model"], "effort": sel.get("effort")}} if sel else {}


def _reply_body(chat: dict, surface: dict, *, preparing: bool = False) -> dict:
    """A preparation has the typed reply's instructions and model, without a turn to answer."""
    messages = _api_messages(chat, voiced=False) if preparing else _api_messages(chat)
    if preparing:
        messages = [m for m in messages if m["role"] == "system"]
        pick = chat.get("model_once") or chat.get("model")
    else:
        pick = chat["reply"].get("model")
    return {"model": chat["instance"], "messages": messages, "surface": surface, **_model_body(pick),
            **({"typed": True} if preparing else {"stream": True})}


def prepare_typed(chat: dict, surface: dict) -> None:
    try:
        status, _ = _post(chat, "warm", _reply_body(chat, surface, preparing=True), timeout=120)
        if status != 200:
            log(f"{chat['instance']}: typed session not warmed (API {status})")
    except (Refused, OSError, http.client.HTTPException) as e:
        log(f"{chat['instance']}: typed session not warmed ({e})")


def warm_voice(chat: dict, text: str = "", over: bool = False, *, changed: bool = False,
               stale: Callable[[], bool] = lambda: False, surface: dict | None = None) -> None:
    """Prepare the voice process with the next reply's request, all but the message to come. `text`: what the operator
    has said so far of it, for which memory is searched already. `over`: he closed Talk, so nothing waits for him.
    `changed`: a spoken answer was interrupted, so the open session needs the updated history. `stale`: asked last thing
    before the request, which waits up to two minutes: nothing may wait for it, so no lock is held. `surface`: the
    screen he talks from, so what is prepared is what the reply will ask for (in_cowork)."""
    from . import spoken_words, voices
    name = chat["instance"]
    if text and (surface or {}).get("on", "carplay") in ("carplay", "iphone"):     # memory is searched for what the reply will be asked
        text = " ".join(filter(None, (not spoken_words.starts_anew(text) and _may_go_on(chat).get("said"), text)))
    try:
        so_far = [] if over else _api_messages(chat, voiced=True)
        messages = [m for m in so_far if m["role"] == "system"]
        history = [m for m in so_far if m["role"] != "system"]
        if stale():
            return
        status, body = _post(chat, "warm", {"model": name, "messages": messages,   # it answers once ready
                                            **({"history": history} if history else {}),
                                            **({"over": True} if over else {}),
                                            **({"changed": True} if changed else {}),
                                            **_model_body(chat.get("model_once") or chat.get("model")),
                                            **({"text": text} if text else {}),
                                            **({"cowork": True} if in_cowork(chat, surface) else {}),
                                            **({"tones": True} if voices.tones_wanted(name) else {})}, timeout=120)
        if status != 200:
            log(f"{name}: voice session not warmed (API {status}: {body.get('error', {}).get('message', '')})")
    except (Refused, OSError, http.client.HTTPException) as e:
        log(f"{name}: voice session not warmed ({e})")


def routed(name: str, cid: str | None, history: list[dict] | None = None) -> list[dict]:
    """The message rows routed into thread `cid` (messages.record's `thread`): its instance's answers sent from a cycle
    for work queued there (send_message's conversation), and the operator's notes for the next cycle written there."""
    from . import messages
    if not cid:
        return []
    fc = from_chat(name)
    if fc and cid == fc["id"]:
        # The From conversation: everything From shows but its own replies' messages (as a thread's, they are not
        # routed in) — its cycles' messages and the notes left there, so a reply knows what was sent from a cycle
        mine = set(fc.get("talks") or [])
        rows = [m for m in from_rows(name, history) if not (m.get("talk") and m["talk"] in mine)]
    else:
        rows = [m for m in (messages.history() if history is None else history)
                if m.get("thread") == cid and name in (m["from"], m["to"])]
    return [m for m in rows if not m.get("cancelled")]     # a note taken back before any run read it was never said


# How a reply that was only a reaction (_finish: reaction_only) reads in the conversation the instance is shown: its
# reaction reads under the operator's message it was on.
REACTION_ONLY_TEXT = "[I answered with a reaction on your message, no words]"

# Who wrote an item of a conversation (dialogue's senders): its kind — never its name, which an instance chooses (one
# may be called "setup") — and the name it goes by.
OPERATOR, SETUP, INSTANCE = "operator", "setup", "instance"   # SETUP: the hidden opening, on the operator's behalf
PAGE = "page"                # what an artifact's page wrote and the operator sent (page_message.py)


def dialogue(chat: dict, history: list[dict] | None = None, *, senders: bool = False) -> list[tuple]:
    """The thread as one conversation, oldest first: (ts, role, text) — its turns (without a try that failed and was
    retried) and, in time order among them, what was routed into it from outside its replies: the instance's answers
    from a cycle (assistant) and the operator's notes for the next cycle (user), each saying so. What a reply's API call
    and read_thread both read, so the thread never has two voices (2026-11-10: a cycle's answer sent at 21:15
    that the replies after it never knew about). `senders`: (ts, role, text, sender) — sender {"kind", "name"}: kind
    OPERATOR, SETUP (the hidden opening: a user message to the API, but not the operator's), PAGE (name: the artifact's
    slug) or INSTANCE (name: the instance's); read_thread says who wrote each line by its kind."""
    return [(ts, role, text, who) if senders else (ts, role, text) for ts, role, text, _, who in _dialogue(chat, history)]


def _sender(kind: str, name: str = "") -> dict:
    return {"kind": kind, "name": name or kind}


def _turn_sender(name: str, t: dict) -> dict:
    return _sender(INSTANCE, name) if t["role"] != "user" else _sender(SETUP) if t.get("hidden") else (
        _sender(PAGE, t["page"]["slug"]) if t.get("page") else _sender(OPERATOR))


def _valid_spoken(turn: dict) -> dict | None:
    position = turn.get("spoken")
    if not isinstance(position, dict) or not isinstance(position.get("text"), str):
        return None
    try:
        position["text"].encode("utf-8")
    except UnicodeEncodeError:
        return None
    if type(position.get("exact")) is not bool or position.get("why") not in ("speech", "stop", "end", "sound"):
        return None
    if "chars" not in position:
        return None
    chars = position["chars"]
    if chars is not None and (type(chars) is not int or not 0 <= chars <= len(turn.get("content") or "")):
        return None
    return position


# How soon the operator goes on after a message said in the car, for the two to be one; and how long a turn takes to come
# beside its words, its pause and transcription with it. Later, or in doubt, it is a message of its own.
GOES_ON_WITHIN_S = 3
GOES_ON_TAKES_S = 5
GOES_ON_WORDS_PER_S = 1.5
_cut_here: dict[str, str] = {}      # chat -> the reply talked over in the Talk open now; forgotten when it closes


def _said_in_car(turn: dict) -> bool:
    return (turn["role"] == "user" and turn.get("via") == "voice" and turn.get("all_spoken", True) and not turn.get("page")
            and "after" not in turn and not turn.get("screens_mixed") and not turn.get("own")
            and (turn.get("surface") or {}).get("on") == "carplay")


def _may_go_on(chat: dict) -> dict:
    """{said, began, cut}: what the operator had said, when they began it and when they spoke again, if what they say now
    may complete it: in the car a pause ends the message, and they had only stopped to think. Only in the same open Talk,
    within GOES_ON_WITHIN_S, and before a word of the answer was heard. {} otherwise."""
    from . import spoken_words
    turns = chat.get("turns") or []
    seen = [t for t in turns if not (t.get("retried") or t.get("hidden"))]
    if len(seen) < 2 or seen[-1]["role"] == "user" or any(c["turn"] >= len(turns) for c in chat.get("clears") or []):
        return {}
    asked, cut = seen[-2:]
    position = _valid_spoken(cut)
    at = asked.get("sent_at") or asked["ts"]
    if (not _said_in_car(asked) or len(seen) > 2 and seen[-3]["role"] == "user" or not position
            or position["why"] != "speech" or position["text"].strip() or not position.get("at")
            or cut.get("note") and cut.get("note_kind") != "stopped" or cut.get("talk_closed")
            or not cut.get("reply_id") or _cut_here.get(chat["id"]) != cut["reply_id"]
            or spoken_words.stands_alone(asked.get("shown", ""))
            or not 0 <= _seconds(at, position["at"]) <= GOES_ON_WITHIN_S):
        return {}
    earlier = asked.get("went_on") or {}
    return {"said": f"{earlier.get('said', '')} {asked['shown'].strip()}".strip(), "began": earlier.get("began") or at,
            "cut": position["at"]}


def _goes_on(chat: dict, turn: dict) -> dict:
    """What `turn`, about to be added, completes: {said, began}, kept on it as `went_on`; {} when it is a message of its
    own. Decided once, as it comes."""
    from . import spoken_words
    words, first = turn.get("shown", ""), _may_go_on(chat)
    if (not first or not _said_in_car(turn) or spoken_words.starts_anew(words)
            or not 0 <= _seconds(first["cut"], turn.get("sent_at") or turn["ts"])
            <= GOES_ON_TAKES_S + len(words.split()) / GOES_ON_WORDS_PER_S):
        return {}
    return {k: first[k] for k in ("said", "began")}


def whole(turn: dict) -> dict:
    """An operator's message as it is to be judged: one that completes another is the whole of it, from when it began
    (superseded.py, broker._request_turns). A condition in its first words holds, and what was made since is not older."""
    went_on = turn.get("went_on")
    if not went_on:
        return turn
    return {**turn, "shown": f"{went_on['said']} {turn['shown'].strip()}".strip(), "ts": went_on["began"],
            "sent_at": went_on["began"], "turn": turn}


def _seconds(start: str, end: str) -> float:
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except (TypeError, ValueError):
        return -1


def _went_on(chat: dict) -> tuple[set[int], dict[int, str]]:
    """The answers cut because the operator had not finished (_goes_on), and what was said before each message that goes
    on, by its index. The turns stay as they were sent."""
    cut, before, last = set(), {}, None
    for k, t in enumerate(chat.get("turns") or []):
        if t.get("retried") or t.get("hidden"):
            continue
        if t["role"] != "user":
            last = k
            continue
        if said := (t.get("went_on") or {}).get("said"):
            before[k] = said
            if last is not None:
                cut.add(last)
        last = None
    return cut, before


def message_began(chat: dict) -> str:
    """Since when what was made is unknown to the operator, though they have spoken again ("" when they know of it): the
    message being answered was said in pieces, or in the car over answers of which they had heard nothing ("ok" then
    confirms none of them). Not once that Talk was closed, nor for a plain order to send."""
    from . import spoken_words
    seen = [t for t in chat.get("turns") or [] if not (t.get("retried") or t.get("hidden"))]
    began, back = "", False
    while True:
        while seen and seen[-1]["role"] != "user":
            seen.pop()
        said = []                                  # what one reply answers: often one message
        while seen and seen[-1]["role"] == "user":
            said.insert(0, seen.pop())
        if not said:
            return began
        if pieces := next((g["began"] for t in said if (g := t.get("went_on"))), ""):
            return pieces
        if back:
            began = said[0].get("sent_at") or said[0]["ts"]
        elif spoken_words.says_to_send(" ".join(t.get("shown", "") for t in said)):
            return ""
        in_car = all(t.get("via") == "voice" and (t.get("surface") or {}).get("on") == "carplay" for t in said)
        if not in_car or not seen or seen[-1].get("talk_closed") or _was_heard(seen):
            return began
        back = True


def _was_heard(turns: list[dict]) -> bool:
    """Whether anything of the last answer is known to have been heard aloud. Not known, as without a network: no."""
    answer = turns[-1]
    if position := _valid_spoken(answer):
        return bool(position["text"].strip())
    asked = next((t for t in reversed(turns) if t["role"] == "user"), {})
    return bool(answer.get("position_reported") or asked.get("heard"))


def queued_whole(chat: dict, turn: dict) -> dict:
    """A message still waiting, as whole(): one said in the car may turn out to complete the one being answered. Until it
    goes it counts as said with it, so never as newer than what was recorded from its first words."""
    from . import spoken_words
    last = next((t for t in reversed(chat.get("turns") or []) if t["role"] == "user"), None)
    if last is None or not _said_in_car({"role": "user", **turn}) or spoken_words.starts_anew(turn.get("shown", "")):
        return turn
    at = (last.get("went_on") or {}).get("began") or last.get("sent_at") or last["ts"]
    return {**turn, "ts": at, "sent_at": at}


def _whole(before: str, turn: dict) -> str:
    """The content of a message that goes on with what was said `before` it, from the start."""
    shown, content = turn.get("shown", "").strip(), turn["content"]
    if shown and not content.startswith(shown) and (at := content.find(f"\n\n{shown}")) >= 0:
        return f"{content[:at]}\n\n{before} {content[at + 2:]}"       # after what the screen showed (deck.looking)
    return f"{before} {content}".strip()


def _spoken_text(turn: dict, omit_remainder: bool, went_on: bool = False) -> str:
    """`went_on`: the operator had not finished their message (_went_on)."""
    from . import web_md
    position = _valid_spoken(turn)
    if position is None:
        return turn.get("content") or ""
    text, chars = position["text"], position["chars"]
    remainder = turn["content"][chars or 0:]
    action = {"speech": "talked over me", "stop": "told me to stop",
              "end": "closed the voice conversation"}.get(position["why"])
    when = ("while I was saying this aloud and heard nothing after it" if text.strip()
            else "before any of it was heard")
    estimate = " The last words are an estimate." if text.strip() and not position["exact"] else ""
    written = " The rest is only written in the chat: do not assume they read it." if remainder else ""
    if remainder and omit_remainder:
        written += " read_thread shows it."
    lines = text.splitlines()
    announced = (" Code blocks and tables were only announced aloud, not read."
                 if any(web_md._FENCE.match(line) or web_md._is_table(lines, i) for i, line in enumerate(lines))
                 else "")
    opening = ("The sound broke off here: nothing after this was heard." if position["why"] == "sound"
               else "Interrupted here: the operator had not finished, and went on speaking before any of this was heard. "
                    "Their next message is the whole of it, from the start: answer that, as one message." if went_on
               else f"Interrupted here: the operator {action} {when}.")
    marker = f"[{opening}{estimate}{announced}{written}]"
    result = f"{text}\n\n{marker}" if text else marker
    if not omit_remainder and remainder:
        result += f"\n\n[Written in the chat, not heard aloud:]\n{remainder.lstrip()}"
    return result


# The microphone may hear the instance's own voice, and that stops it like the operator's (apps, VoiceTurn). The stopped
# work never goes on by itself: a call under way when the reply was stopped may have been carried out with no trace of it here,
# so doing the work again could do it twice.
NOT_SPOKEN_NOTE = (
    "If the operator says they had not spoken when an answer of yours was interrupted aloud, what you were given as their "
    "message after it was your own voice heard back, not their words (where it was given whole, only what comes after "
    "what they had said before): do not act on it. Say the rest of that answer from "
    "where it stopped, without starting over (read_thread shows what was written). If work of that answer was stopped "
    "too, do not go on with it or repeat any of it yet: say what you know had been started, and that something more may "
    "have been, then ask whether to go on. Before you go on, check what was really done wherever you can.")


WENT_ON_WORK = ("[Their whole message may ask again for what was already started or done here: I do not do it twice. Where "
                "the result is not known I check first, and if I cannot check I ask.]")


def _work_stopped(turn: dict, finished: bool = False) -> str:
    """Said to the instance under an answer talked over or stopped while it was still at work: what it had started, as far
    as the stream told before it closed. Names only: the arguments may hold a secret. A call that returned may still have
    failed or been held."""
    calls: list[list] = []
    activity = turn.get("activity") or []
    whole = len(activity) < ACTIVITY_KEPT      # else an earlier call's end may look like that of a later one
    for line in activity:
        mark, _, call = line.partition(" ")
        call = call.strip().split(" ")[0]
        if not call:
            continue
        if mark == "⚙":
            calls.append([call, "no result seen"])
        elif mark in ("✓", "✗"):
            waiting = [c for c in calls if c[1] == "no result seen" and c[0] == call]
            if whole and len(waiting) == 1:    # of two at once it is not known which one returned
                waiting[0][1] = "returned" if mark == "✓" else "failed"
    more = f"{len(calls) - 8} earlier ones, then " if len(calls) > 8 else ""
    began = more + "; ".join(f"{call} ({how})" for call, how in calls[-8:]) if calls else "nothing I know of"
    if finished:
        return (f"[The work of this answer was finished. Called in it: {began}. A call that only put a card before the "
                "operator has done nothing yet.]")
    return f"[The work of this answer was stopped there too. Started by then: {began}. Something more may have been.]"


def _cut_off(turn: dict) -> str:
    """Said to the instance under an answer that was stopped or broke off: read as it is, half a sentence is its answer."""
    note = turn["note"]
    kind = turn.get("note_kind", "stopped" if note == "stopped by you" else "unknown")
    why = ("the web service restarted" if note == RESTARTED else
           {"stopped": "the operator stopped this reply", "connection": "the connection was lost",
            "interrupted": "the reply was interrupted"}.get(kind, "the reply failed"))
    return (f"[Cut off here: {why}. This is only what was on screen by then, maybe just a working line, "
            "not a finished answer.]")


def _dialogue(chat: dict, history: list[dict] | None = None, *,
              fresh: bool = False, voiced: bool = False,
              identities: bool = False) -> list[tuple[str, str, str, bool, dict]]:
    """dialogue(), each item also saying whether it was routed in (True) or is a turn of the thread (False), and who
    wrote it. `fresh`: only what came after the chat's last clear (clear) — what a reply's request carries. `voiced`:
    that request is a spoken turn's, and its answers keep their tone marks; a typed reply would copy them."""
    from . import reactions, receipts
    name = chat["instance"]
    turns = chat.get("turns") or []
    mark = (chat.get("clears") or [None])[-1] if fresh else None
    reacted = reactions.by_target(name)

    def said(text: str, target: dict) -> str:       # a reaction on it, by either side, reads under it (reactions.note)
        line = reactions.note(reacted.get(reactions.key(target)), name)
        return f"{text}\n{line}" if line else text
    own = []
    cut, before = _went_on(chat)
    if voiced and _may_go_on(chat):              # prepared while they speak: most often it is the rest
        cut.add(max(k for k, t in enumerate(turns) if t["role"] != "user" and not t.get("retried")))
    for k, t in enumerate(turns):
        position = _valid_spoken(t)
        if t.get("retried") or not (t.get("content") or t["role"] == "user" or t.get("reaction_only")
                                    or position is not None or (fresh and (t.get("written") or t.get("tag")))
                                    or (identities and receipts.written_reply(t))):
            continue
        if mark and k < mark["turn"]:
            continue
        # A message the reply running when it was sent did not hear (_finish: `after`) comes after that reply's answer,
        # though sent before it ended: the reply after answers it, and a request must end with the operator (api.py;
        # 2026-11-23: sorted by time, the follow-up ended with the answer and was refused). Its own time is kept.
        after = t.get("after")
        at, pos = ((turns[after].get("ts", ""), after + .5) if isinstance(after, int) and k < after < len(turns)
                   else (t.get("ts", ""), k))
        text = REACTION_ONLY_TEXT if t.get("reaction_only") else t["content"]
        if fresh:                      # the answer as the instance wrote it, for plan session reuse (planchannel._select)
            text = t.get("written") or t.get("tag", "") + text
        if k in before:
            text = _whole(before[k], t)
        if voiced and t.get("marked"):  # the same, with its tone marks (tones)
            text = t["marked"]
        if position is not None:
            omit_remainder = False
            if fresh and position["why"] != "end":
                # Late interjections may be stored before this answer but read after it.
                following = [u for j, u in enumerate(turns) if u["role"] == "user" and not u.get("retried")
                             and not u.get("hidden") and (j > k or (isinstance(u.get("after"), int)
                                                                    and k <= u["after"] < len(turns)))]
                omit_remainder = (bool(following) or voiced) and all(u.get("all_spoken", u.get("via") == "voice") for u in following)
            text = _spoken_text(t, omit_remainder, k in cut)
            if k in cut or t.get("note_kind") == "stopped" and position["why"] in ("speech", "stop"):
                text += "\n\n" + _work_stopped(t, finished=not t.get("note"))
            if k in cut:
                text += "\n\n" + WENT_ON_WORK
        elif text.strip() and t["role"] == "assistant" and t.get("note"):
            text += "\n\n" + _cut_off(t)
        who = _turn_sender(name, t)
        if identities and receipts.written_reply(t):
            who["id"] = f"turn {k}"
            if not text:
                text = "(a map)" if t.get("maps") else "(a file)"
        own.append((at, pos, t.get("ts", ""), t["role"], said(text, {"kind": "chat", "chat": chat["id"], "k": k}),
                    False, who))
    own.sort(key=lambda x: x[1])                       # in the order written, never the clock's (in_time, #16)
    items = []
    for m in routed(name, chat["id"], history):
        if mark and not _after(m, mark):
            continue
        if m["from"] == name and not m.get("thread") and m.get("talk"):     # From: sent in a terminal or Telegram talk
            role, who = "assistant", _sender(INSTANCE, name)
            text = f"[sent at {m['ts'][11:16]} in another conversation, shown in From]\n{m['text']}"
        elif m["from"] == name:
            where = "into this thread" if m.get("thread") else "shown in From"
            role, who = "assistant", _sender(INSTANCE, name)
            sent = "in another conversation" if m.get("talk") else "from my cycle"
            # What never changes of it: a message that reads otherwise later costs the reply its open model session.
            note = "; the operator hears it read aloud here, so I do not say it again" if m.get("talk_wait") else ""
            text = f"[sent {sent} at {m['ts'][11:16]}, {where}{note}]\n{m['text']}"
        else:
            role, who = "user", _sender(OPERATOR)
            text = f"[left for my next cycle at {m['ts'][11:16]}, not answered then]\n{m['text']}"
        if identities and who["kind"] == INSTANCE:
            who["id"] = f"message_file {m['file']}"
        items.append((m["ts"], 0, m["ts"], role, said(text, {"kind": "message", "file": m["file"]}), True, who))
    return [tuple(it[2:]) for it in in_time(own, items, lambda x: x[0])]


def thread_mark(chat: dict, history: list[dict] | None = None) -> tuple[int, str]:
    """What the operator has written in the thread so far — (how many, the newest one's time): its turns and the notes
    for the next cycle routed into it. read_thread records it; a send_message into the thread needs it unchanged, so
    an answer from a cycle is written knowing what was said since (broker._conversation_target)."""
    said = [ts for ts, _, _, who in dialogue(chat, history, senders=True)
            if who["kind"] in (OPERATOR, PAGE)]                                                # never setup's
    return len(said), max(said, default="")


def _failed_pick(chat: dict | None, text: str) -> dict | None:
    """The one-message pick of the last reply, when it failed and `text` sends its message again (Retry, in one tap or
    after its confirm): the message goes to that model again, unless the operator has picked since (model_rev)."""
    failed = (chat.get("turns") or [{}])[-1] if chat else {}
    sel = failed.get("model") or {}
    if (chat or {}).get("state") == "replying" or not failed.get("note") or not sel.get("once") \
            or sel.get("rev") != chat.get("model_rev"):
        return None
    asked = [chat["turns"][i] for i in failed.get("asked") or [len(chat["turns"]) - 2]]
    sent = failed.get("retry_text") or "\n\n".join(t.get("shown", "").strip() for t in asked)
    return {k: v for k, v in sel.items() if k != "fallback"} if text.strip() and sent.strip() == text.strip() else None


def mark_retried(chat: dict, k: int, text: str, undo: bool = False) -> bool:
    """Retry in place (iPad review P9): the failed reply `k` and the question it answered are kept, marked retried —
    the feed folds them into one line, the API no longer sees them. Only a failure that offered Retry (note_retry: no
    tools ran), the question being the text sent again. The question is every turn the failed reply answered (its
    `asked`, _finish): a follow-up's late message sits after the answer it missed, not before the failure (#16: folding
    only the turn before it sent the late message twice). A failure saved without `asked` answered the turn before it.
    False: nothing marked, the message is sent as any other. `undo`: the send it was folded for was refused — the
    folded turns are unmarked, so nothing the operator wrote leaves the thread. The files of a folded question go again
    with its words (_files_of): the instance no longer sees the turn that brought them."""
    turns = chat.get("turns") or []
    if not 0 < k < len(turns):
        return False
    failed = turns[k]
    idx = failed.get("asked") or [k - 1]
    asked = [turns[i] for i in idx if isinstance(i, int) and 0 <= i < k]
    if undo:
        for t in [failed, *asked]:
            t.pop("retried", None)
        return True
    if (failed.get("role") != "assistant" or not failed.get("note_retry") or failed.get("retried")
            or len(asked) != len(idx) or any(t.get("role") != "user" or t.get("retried") for t in asked)
            or (failed.get("retry_text") or "").strip() != text.strip()
            or any(t.get("attachments") and not t.get("file_lines") for t in asked)):   # its files cannot go along
        return False
    failed["retried"] = True
    for t in asked:
        t["retried"] = True
    return True


def _files_of(turns: list[dict]) -> dict:
    """What `turns` attached, for the one turn that carries them on: a queued batch, or a Retry (the files stay where
    they were saved)."""
    return {"attachments": [a for t in turns for a in t.get("attachments", [])],
            **({"file_lines": lines} if (lines := "".join(t.get("file_lines", "") for t in turns)) else {}),
            **({"pictures": pictures} if (pictures := [p for t in turns for p in t.get("pictures", [])]) else {})}


# -- why a reply failed ----------------------------------------------------------------------------------------------
_STREAM_ERROR = re.compile(r"^\[error: (.*)\]$", re.DOTALL)  # older APIs put failures in content


def classify_reply(*, stopped: bool, status: int | None, exc: BaseException | None, text: str,
                   posted: bool, tools: bool | None, error_kind: str | None = None) -> tuple[str, bool]:
    """Retry requires evidence that the request could not have run tools. Unknown means inspect first."""
    if stopped:
        return "stopped", False
    if error_kind == "interrupted":
        return "interrupted", tools is False
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "connection", isinstance(exc, ConnectionRefusedError) and not posted
    if (status and status != 200) or isinstance(exc, Refused):
        return "service", False
    if "CloudError" in text or "OpenRouter" in text:
        code = re.search(r"\bHTTP (\d{3})\b", text)
        return "model", bool(code and 500 <= int(code[1]) < 600 and tools is False)
    return "unknown", False


# -- the relay: one reply, streamed, saved as it goes ----------------------------------------------------------------
# What the stream endpoint (app_api, GET /app/v1/chat/<n>/stream; docs/app-api.md §6.1) passes on from the API's chunks:
# its `shaft_event`, only these types and only these fields. Then `answer` and `end` when the reply ends.
STREAM_EVENTS = {"draft": ("text",), "step_end": ("answer",), "status": ("phase", "detail"),
                 "tool_start": ("name",), "tool_end": ("name", "ok")}


class Relay:
    """One reply: the API connection it reads, and its events in order for the stream endpoint, held in memory as the
    chunks arrive — never through the chat file, which is written every SAVE_EVERY_S and read by a 0.5 s poll (up to
    1.5 s added before each piece of a spoken reply)."""

    def __init__(self, cid: str):
        self.cid, self.conn, self.sock, self.stopped = cid, None, None, False
        self.id = secrets.token_hex(8)                 # the reply, as its events name it
        self.events: list[dict] = []                   # {seq, type, reply, …}; seq = index + 1
        self.changed = threading.Condition()
        self.ended: float | None = None                # time.monotonic() when `end` went in
        self.answered_operator = False                 # it ended well, answering something the operator wrote (_finish)
        self.watch_mids: list[str] = []             # turns that started this reply
        self.fallback = ""                             # the model that answered when the picked plan failed
        self.voiced: bool | None = None                # whether it was asked for aloud (_run)
        self.in_cowork: bool | None = None             # and in Co-work, at the Mac (_run)
        self.closes_talk: bool = False
        self.aloud: str | None = None                  # spoken text when it differs from the saved answer
        self.upto: int | None = None                   # how many turns its request was built from (_run)
        self.position: dict | None = None              # first report, under the chat lock until _finish saves it
        # What its own tool calls wrote, as the agent saw each call (template writes.py): {docs, docs_created,
        # artifacts, artifacts_created} as sets, or "unknown" once a call could not be looked at. None when the agent
        # does not say: then its cards are every change while it ran, as before (_own_cards).
        self.wrote: dict | str | None = None

    def note_writes(self, se: dict) -> None:
        """The agent's `writes_tracked` (this reply's calls say what they wrote) or one call's `wrote`."""
        if se.get("type") == "writes_tracked":
            if self.wrote is None:
                self.wrote = {k: set() for k in ("docs", "docs_created", "artifacts", "artifacts_created")}
            return
        if not isinstance(self.wrote, dict):
            return
        got = se.get("wrote")
        if not isinstance(got, dict) or not all(isinstance(got.get(k, []), list) for k in self.wrote):
            self.wrote = "unknown"           # not seen, or not in the shape the agent sends: every change, as before
            return
        for k in self.wrote:
            self.wrote[k].update(x for x in got.get(k, []) if isinstance(x, str))

    def emit(self, kind: str, **fields) -> None:
        """Buffer one event and wake every stream holding this reply. Nothing goes in after `end`."""
        with self.changed:
            if self.ended is not None:
                return
            self.events.append({"seq": len(self.events) + 1, "type": kind, "reply": self.id, **fields})
            if kind == "end":
                self.ended = time.monotonic()
            self.changed.notify_all()

    def events_after(self, after: int, timeout: float) -> list[dict]:
        """The events with seq > `after`, waiting up to `timeout` seconds for one when there are none yet and the reply
        has not ended."""
        with self.changed:
            if len(self.events) <= after and self.ended is None:
                self.changed.wait(timeout)
            return self.events[max(0, after):]

    def close_stream(self, answer: str, failure: str | None) -> None:
        """`answer` (the answer as the chat keeps it) and `end`, once: a stream ends when its reply does."""
        if self.ended is None:
            self.emit("answer", text=answer, **({"aloud": self.aloud} if self.aloud is not None else {}))
            self.emit("end", failure=failure, **({"closes_talk": True} if self.closes_talk else {}))

    def stop(self) -> None:
        """Close the connection under the reading thread. The socket is kept from before the response: the API answers
        HTTP/1.0, and http.client then hands the socket to the response and sets conn.sock to None (Stop did nothing,
        found by its test)."""
        self.stopped = True
        sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)           # unblocks the read: the API sees its client go
            except OSError:
                pass


_relays: dict[str, Relay] = {}
_streams: dict[str, Relay] = {}            # the chat's latest reply, kept STREAM_KEEP_S after it ended


def replying(cid: str) -> bool:
    return cid in _relays


def stream_of(cid: str) -> Relay | None:
    """The chat's reply for the stream endpoint: the running one, or the last one for STREAM_KEEP_S after it ended."""
    relay = _streams.get(cid)
    if relay is not None and relay.ended is not None and time.monotonic() - relay.ended > STREAM_KEEP_S:
        _streams.pop(cid, None)
        return None
    return relay


def _start(cid: str) -> None:
    relay = Relay(cid)
    for old in [c for c, r in _streams.items() if r.ended is not None and time.monotonic() - r.ended > STREAM_KEEP_S]:
        _streams.pop(old, None)
    _relays[cid] = _streams[cid] = relay
    threading.Thread(target=_run, args=(relay,), daemon=True, name=f"chat-{cid}").start()


def _reply_turns(chat: dict) -> list[dict]:
    """The operator turns this reply answers, in order."""
    turns = chat.get("turns") or []
    reply = chat.get("reply") or {}
    asked = [k for k in reply.get("asked") or [] if isinstance(k, int) and 0 <= k < len(turns)]
    turn_start = reply.get("turn_start", len(turns))
    extra = [k for k in range(turn_start, len(turns))
             if turns[k].get("role") == "user" and turns[k].get("interjected")
             and turns[k].get("refused") and not turns[k].get("retried") and k not in asked]
    return [turns[k] for k in asked + extra if turns[k].get("role") == "user"]


def _reply_surface(chat: dict) -> dict:
    """The screen of the last message this reply answers, where the answer is wanted; unknown when it named none."""
    turns = _reply_turns(chat)
    return (turns[-1].get("surface") if turns else None) or dict(screens.UNKNOWN)


def _reply_manner(chat: dict) -> str:
    """Spoken-manner lines for the user turns this reply answers, in order, when the operator's switch is on."""
    from . import manner, voices
    if not voices.hears_manner(chat["instance"]):
        return ""
    merged = manner.merge([t["manner"] for t in _reply_turns(chat) if t.get("via") == "voice" and t.get("manner")])
    return manner.lines(merged) if merged else ""


def _run(relay: Relay) -> None:
    from . import voices
    cid = relay.cid
    answer, activity, error, heard, last_save = "", [], None, None, 0.0   # heard: None until the API says
    said: list[str] = []                         # its working lines (api.INTERIM_NOTE), shown while it runs
    writing = ""                                 # the step's text so far: shown as the answer until it proves a working line
    status, posted, exc, tools, error_kind = None, False, None, None, None
    drafted = False                                 # some of it was sent to be said
    timing = None                                   # where the reply's time went, as the API measured it (Timing)
    complete = False
    with _lock(cid):
        chat = load(cid)
        relay.voiced = voiced = spoken(chat)
        cowork = bool(chat.get("cowork"))           # its tags are never shown, whoever wrote one
        surface = _reply_surface(chat)
        relay.in_cowork = in_cowork(chat, surface)
        toned = voiced and voices.tones_wanted(chat["instance"])        # its voice can say a sentence in a tone
        # Nor a tone mark (tones), in any spoken reply; the asterisks of a word leant on, only when it was told of them
        unmarked = (lambda line: tones.strip(line, toned)) if voiced else (lambda line: line)
        live_text = (lambda line: tones.Reader(lean=toned).feed(line)) if voiced else (lambda line: line)
        untagged = (lambda line: delivery_tags.split(unmarked(line)).shown) if cowork else unmarked
        drafts = tones.Reader(chat["instance"], toned)                         # ... whose sentences it remembers
        tags = delivery_tags.Stream() if cowork and voiced else None
        chat["reply"]["voiced"] = voiced            # asked_aloud: a message refused meanwhile is not what it answers
        # If this save fails, keep replying without automatically opening the camera for photo requests.
        with contextlib.suppress(OSError):
            save(chat)
        sent = chat["reply"].get("interjections", 0)
        relay.upto = len(chat["turns"])             # the turns its request carries (_finish)
        relay.watch_mids = _watch_mids(chat["turns"][k] for k in chat["reply"].get("asked", []))

    def flush_draft(last=True, whole="", cut=False):
        text = drafts.feed(whole) + drafts.finish(cut)
        if tags is not None:
            text = tags.feed(text) + tags.finish(last, whole=bool(whole))
        if text and not relay.stopped:           # a note held back is not said after Stop
            relay.emit("draft", text=text)

    try:
        relay.conn = conn = _api_conn(3600)
        body = _reply_body(chat, surface)
        if spoken(chat):                            # the API tells the instance it is heard aloud
            body["voice"] = True
            if relay.in_cowork:                     # ... in Co-work: it answers with a delivery tag
                body["cowork"] = True
            if toned:                                   # ... in a voice that can say a sentence in a tone
                body["tones"] = True
            if note := _reply_manner(chat):
                body["manner"] = note
        conn.request("POST", "/v1/chat/completions", json.dumps(body), _headers(chat))
        posted = True
        relay.sock = conn.sock
        if relay.stopped:                           # Stop came before the socket was there
            relay.stop()
        resp = conn.getresponse()
        status = resp.status
        if talk := resp.getheader("X-Shaft-Talk"):
            with _lock(cid):
                chat = load(cid)
                chat["talks"] = list(dict.fromkeys([*chat.get("talks", []), talk]))
                save(chat)
        if resp.status != 200:
            try:
                error = json.loads(resp.read())["error"]["message"]
            except (ValueError, KeyError, TypeError):
                error = f"API HTTP {resp.status}"
        else:
            for raw in resp:
                line = raw.decode(errors="replace").strip()
                if not line.startswith("data: "):
                    continue
                if line == "data: [DONE]":
                    complete = True
                    break
                try:
                    ev = json.loads(line[6:])
                except ValueError:
                    continue
                if ev.get("reply_error"):
                    failure = ev["reply_error"]
                    error = failure["message"]
                    tools = failure.get("tools_ran")
                    error_kind = failure.get("kind")
                if "interjections_heard" in ev:
                    heard = int(ev["interjections_heard"])
                if ev.get("model_fallback"):
                    relay.fallback = str(ev["model_fallback"])
                if isinstance(ev.get("timing"), dict):
                    timing = ev["timing"]
                se = ev.get("shaft_event")
                if isinstance(se, dict) and se.get("type") == "status":
                    phase = se.get("phase", "")
                    if phase == "started" or phase.startswith("waiting:"):
                        with _lock(cid):
                            chat = load(cid)
                            chat["reply"]["waiting"] = None if phase == "started" else phase
                            if phase == "started":
                                before = _before(chat["instance"])
                                before["maps_started"] = chat["reply"].get("maps_started", before["maps_started"])
                                chat["reply"].update(before)
                            save(chat)
                if isinstance(se, dict) and se.get("type") in ("writes_tracked", "wrote"):
                    relay.note_writes(se)
                if isinstance(se, dict) and se.get("type") == "writing":
                    before = bool(writing.strip())
                    writing = "" if se.get("again") else writing + str(se.get("text") or "")
                    if bool(writing.strip()) != before:
                        last_save = 0.0                  # its first words, and that it was no answer, are shown at once
                if isinstance(se, dict) and se.get("type") == "said" and str(se.get("text") or "").strip():
                    said.append(" ".join(untagged(str(se["text"])).split()))
                    last_save = 0.0                      # shown at once, not up to SAVE_EVERY_S later
                # `started` only tells this relay the reply holds the instance now: not a line for the apps to show
                if isinstance(se, dict) and se.get("type") in STREAM_EVENTS and se.get("phase") != "started":
                    fields = {k: se.get(k) for k in STREAM_EVENTS[se["type"]]}
                    if voiced and se["type"] == "draft":
                        drafted = True
                        fields["text"] = drafts.feed(str(fields["text"] or ""))
                        if tags is not None:
                            fields["text"] = tags.feed(fields["text"])
                    elif voiced and se["type"] == "step_end":
                        flush_draft(last=bool(se.get("answer")))
                    if fields != {"text": ""}:           # a piece that was all mark says nothing
                        relay.emit(se["type"], **fields)
                delta = (ev.get("choices") or [{}])[0].get("delta") or {}
                if delta.get("reasoning_content"):
                    activity.append(untagged(delta["reasoning_content"]).strip())
                if delta.get("content"):
                    answer += delta["content"]
                    writing = ""
                if time.monotonic() - last_save >= SAVE_EVERY_S:
                    last_save = time.monotonic()
                    with _lock(cid):
                        chat = load(cid)
                        chat["reply"].update(activity=activity[-ACTIVITY_KEPT:], answer=live_text(answer),
                                             writing=live_text(writing), said=said[-SAID_KEEP:])
                        sent = chat["reply"].get("interjections", 0)
                        save(chat)
            if not complete and not error and not relay.stopped:
                raise ConnectionResetError("API stream ended before [DONE]")
    except (OSError, http.client.HTTPException, Refused) as e:
        if not relay.stopped and error is None:
            exc = e
            error = f"{type(e).__name__}: {e}"
    finally:
        try:
            if relay.conn:
                relay.conn.close()
        except OSError:
            pass
    cut = relay.stopped or not complete or bool(error)      # perhaps in the middle of a mark
    if voiced:
        flush_draft(cut=cut)
        ended_well = complete and not error and exc is None and not _STREAM_ERROR.fullmatch(answer.strip())
        if tags is not None and drafted and not tags.answered and ended_well and answer.strip():
            flush_draft(whole=answer)        # the answer is only a note, or came as no draft: Talk says no other text now
    if not answer and (relay.stopped or exc is not None):
        answer = _so_far(chat, {"writing": writing})     # cut off while it wrote: what was on screen stays
    # Older APIs put an error in the answer. Keep partial content, but remove the whole-answer error wrapper.
    if not relay.stopped:
        wrapped = _STREAM_ERROR.fullmatch(answer.strip())
        if wrapped:
            error = wrapped.group(1).strip()
            answer = ""
    if voiced and error:
        error = unmarked(error).strip() or "reply failed"
    marked = answer
    if voiced:
        answer = tones.strip(answer, toned, cut=cut)
    relay.closes_talk = (voiced and not relay.in_cowork and complete and not error and not relay.stopped
                         and tones.ends_talk(marked))
    # A comment send must mark its post sent before even a very fast reply is attached.
    with _inst_lock(chat["instance"]):
        docs_to_sync = _finish(relay, answer, activity, error, heard, status=status, posted=posted, exc=exc, tools=tools,
                               timing=timing, marked=marked if marked != answer else "", error_kind=error_kind)
    # _finish ends the stream once the answer is saved; a reply it had nothing to save for (a chat cleared, or taken
    # over by a newer relay meanwhile) ends it here
    if relay.ended is None:
        relay.closes_talk = False
        answer = answer.strip()
        if cowork:
            parts = delivery_tags.split(answer)
            answer = parts.shown.strip()
            if voiced:
                relay.aloud = _aloud(parts, answer, failed=relay.stopped or bool(error))
        relay.close_stream(answer, "stopped by you" if relay.stopped else f"error: {error}" if error else None)
    _sync_copies(chat["instance"], docs_to_sync)
    if relay.answered_operator:                  # outside every lock: `shaft resume` may take a while
        _first_reply(chat["instance"])


def _aloud(parts, shown: str, *, failed: bool) -> str | None:
    """What a device says of a spoken Co-work reply where it differs from what it shows, else None. A reply that failed
    or was stopped while it wrote only a note says nothing (""): what there is of the note is not its answer."""
    if failed and parts.lead == "note":
        return ""
    return parts.aloud if parts.aloud != shown else None


def _retry_request(turns: list[dict], reply: dict | None, upto: int) -> tuple[str, dict, list[int]]:
    """What Retry sends again for a reply that failed, of turns[:upto]: (its text, the last user turn, `asked`). What
    the reply answered is the turns that started it (`asked`: _send, or a follow-up's late messages) — not merely the
    last user turn, which a follow-up's first answer may sit between (#16: Retry sent a late message twice). A reply
    without the record (the opening, or one started before it) answered the last one, whose text goes back as it was.
    Several go back as one message, only when one can carry them: each has text and none a file (Retry sends text
    only), and together they fit in a message (MAX_TEXT) — else "", and nothing is folded (mark_retried)."""
    idx = [i for i in (reply or {}).get("asked") or [] if isinstance(i, int) and 0 <= i < upto]
    original = next((t for t in reversed(turns[:upto]) if t["role"] == "user"), {})
    asked = [turns[i] for i in idx]
    if len(asked) <= 1:
        t = asked[0] if asked else original
        request = whole(t).get("shown", t.get("content", ""))     # a queued batch is one turn, and may pass MAX_TEXT
        return request if len(request) <= MAX_TEXT else "", original, idx
    shown = [whole(t).get("shown", t.get("content", "")).strip() for t in asked]
    request = "\n\n".join(shown)
    if not all(shown) or any(t.get("attachments") for t in asked) or len(request) > MAX_TEXT:
        request = ""
    return request, original, idx


def span(s) -> str:
    s = round(float(s or 0))
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def timing_lines(t: dict) -> list[str]:
    """The lines of a reply's time breakdown (api.Timing, _spent), longest phase first, phases under half a
    second left out; the web chat and the apps show these lines as they are (docs/app-api.md §4.6)."""
    waited = ", ".join(f"{w['for']} {span(w['s'])}" for w in t.get("waited") or [])
    tools = ", ".join(f"{x['name']} {span(x['s'])}" + (f" ×{x['n']}" if x.get("n", 1) > 1 else "")
                      for x in (t.get("tools") or [])[:5])
    first = t.get("first_token_s")
    memory = ", ".join(f"{what} {t[k]:g}s" for what, k in (("what happened since", "context_s"), ("recall", "recall_s"),
                                                           ("corrections", "corrections_s")) if t.get(k))
    phases = [("waited" + (f" ({waited})" if waited else ""), t.get("waited_s")),
              ("start-up", t.get("startup_s")), ("its context", t.get("prompt_s")),
              ("memory recall" + (f" ({memory})" if memory else ""), t.get("memory_s")),
              (f"model, {t.get('model_calls', 0)} calls" + (f", first token {first:g}s" if first is not None else ""),
               t.get("model_s")),
              ("tools" + (f" ({tools})" if tools else ""), t.get("tools_s")),
              ("saving and commit", t.get("finish_s")), ("between steps", t.get("other_s")),
              ("before it reached the instance", (t["web_s"] - t.get("total_s", 0)) if "web_s" in t else 0)]
    return [f"{span(v)} {label}" for label, v in sorted(phases, key=lambda p: -(p[1] or 0)) if (v or 0) >= 0.5]


def _timing_item(t: dict, heard: dict | None = None) -> dict:
    """A kept breakdown as the feed carries it: its numbers, the whole time as shown ("2m 01s") and its lines, what
    the operator heard first (`heard`, of the spoken turn it answers: voice_heard)."""
    try:
        return {**t, "whole": span(t.get("web_s", t.get("total_s"))),
                "lines": ([_heard_line(heard)] if heard else []) + timing_lines(t)}
    except (TypeError, ValueError, KeyError):
        return {}


VOICE_TIMINGS = "voice_timings.jsonl"   # one row per spoken turn whose answer was heard, as its device measured it


# What the device saw on the way, from the operator's last word too: the server took the turn, the reply's first text
# came, its first sentence was ready to be said (the rest, to `total_s`, is the voice's).
VOICE_MARKS = ("taken_s", "text_s", "sentence_s")


# Mirrors the default for SHAFT_TALK_HOLD_S.
TALK_LIVE_S = 120
_talk_live: dict[str, float] = {}


def _renew_talk(cid: str) -> None:
    _talk_live[cid] = time.monotonic() + TALK_LIVE_S


def _talked_over(cid: str, position: dict, request: tuple[object, bool] | None) -> None:
    if position["why"] == "speech":
        _renew_talk(cid)
        if not (request and request[1]):          # Talk is still open
            _cut_here[cid] = position["reply"]


def _voice_reply_heard(chat: dict, k: int, turn: dict, asked: list[dict], following: list[dict], live: bool) -> bool:
    from . import receipts

    listened = any(t.get("heard") for t in asked)
    note = turn.get("note")
    kind = turn.get("note_kind", "stopped" if note == "stopped by you" else "unknown" if note else None)
    if kind not in (None, "stopped") or (chat.get("cowork") and turn.get("delivery") == "note"):
        return False
    if turn.get("position_reported"):
        return True
    if position := _valid_spoken(turn):
        return position["why"] in ("speech", "stop") and bool(position["text"].strip() or kind == "stopped" or live)
    closed = turn.get("talk_closed")
    if closed == "before":
        return False
    if turn.get("delivery") or in_cowork(chat, _last_spoken(asked).get("surface")):
        return listened or live
    if any(mid.startswith("watch-") for t in asked for mid in (t.get("mid"), *(t.get("mids") or [])) if mid):
        return live or receipts.known(chat["instance"], {"kind": "chat", "chat": chat["id"], "k": k},
                                      ("shown", "read"), "watch")
    if closed == "after":
        return listened
    if following:
        # A legacy answer may have arrived after Talk closed without a record of the close.
        return listened or ("talk_closed" in turn and following[0].get("via") == "voice")
    return live


def voice_heard_turns(chat: dict, *, live: bool = True) -> set[int]:
    """Assistant turns to leave out of Unread, including while Talk is live. A reply answers the messages since the one
    before it, but one sent too late for a reply (`after`) is answered by the next (_finish)."""
    turns = [(k, t) for k, t in enumerate(chat["turns"])
             if not (t.get("hidden") or t.get("retried") or t.get("reaction_only"))]
    exchanges, asked = [], []                    # (k, the reply, the messages it answers)
    for k, turn in turns:
        if turn["role"] == "user":
            asked.append(turn)
        elif turn["role"] == "assistant":
            late = [t for t in asked if t.get("after") == k]
            exchanges.append((k, turn, [t for t in asked if t.get("after") != k]))
            asked = late
    following = [e[2] for e in exchanges[1:]] + [asked]
    live = live and time.monotonic() < _talk_live.get(chat["id"], 0)
    return {k for (k, turn, own), then in zip(exchanges, following)
            if any(t.get("via") == "voice" for t in own) and _voice_reply_heard(chat, k, turn, own, then, live)}


def voice_heard(name: str, cid: str, mid: str, turn_end_s: float, total_s: float, marks: dict | None = None) -> bool:
    """A device says how long a spoken turn took, from the operator's last word: to the turn being sent
    (`turn_end_s`) and to the first sound of the answer (`total_s`). Only the device knows either. The first report counts. Kept on the turn,
    so the answer shows it above its other times (_heard_line), and in VOICE_TIMINGS. False: no such spoken turn."""
    with _lock(cid):
        chat = load(cid)
        turn = next((t for t in reversed(chat["turns"]) if t["role"] == "user"
                     and mid in (t.get("mid"), *(t.get("mids") or []))), None) if chat["instance"] == name else None
        if turn is None or turn.get("via") != "voice":
            return False
        _renew_talk(cid)
        if "heard" in turn:                      # the first sound is heard once
            return True
        turn["heard"] = {"turn_end_s": round(turn_end_s, 2), "total_s": round(total_s, 2),
                         **{k: round(float(s), 2) for k, s in (marks or {}).items()}}
        save(chat)
    row = {"ts": _now(), "instance": name, "chat": cid, "mid": mid, "cowork": in_cowork(chat, turn.get("surface")),
           **turn["heard"]}
    log(f"{name}: spoken turn heard after {total_s:.1f}s (its end took {turn_end_s:.1f}s)")
    try:
        with (SUP_DIR / VOICE_TIMINGS).open("a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as e:
        log(f"{name}: {VOICE_TIMINGS} not written ({e})")
    return True


def _spoken_chars(content: str, prefix: str) -> int | None:
    """Match source text, ignoring Co-work's delivery tag and differences in whitespace."""
    prefix = prefix[len(delivery_tags.leading_prefix(prefix)):].strip()
    if not prefix:
        return 0
    source = content[len(delivery_tags.leading_prefix(content)):].lstrip()
    pattern = r"\s+".join(re.escape(word) for word in prefix.split())
    match = re.match(pattern, source)
    return len(content) - len(source) + match.end() if match else None


def _apply_voice_position(turn: dict, position: dict) -> None:
    current = position["heard"] + position["cut_heard"]
    text = "\n\n".join(part for part in (position["before"], current) if part)
    content = turn["content"]
    speech = turn.get("aloud")          # "": nothing was to be said of it
    source = speech or content
    heard = _spoken_chars(source, current)
    chars = heard
    if heard is not None and speech:
        chars = delivery_tags.shown_offset(turn["written"], heard)
    if not content and turn.get("note_kind") == "stopped":
        turn["content"] = text
        chars = len(text)
    elif heard == len(source) and position["cut_heard"] == position["cut"]:
        turn["position_reported"] = True    # even a report of the whole answer wins over later reports
        turn["position_reported_at"] = position["at"]
        return
    turn["spoken"] = {"text": text, "chars": chars, "exact": not position["cut"],
                      "why": position["why"], "at": position["at"]}
    turn.pop("reaction_only", None)


def _spoken_item(position: dict, went_on: bool = False) -> dict:
    tail = " ".join(position["text"].split()[-8:])
    line = f"Interrupted aloud after “…{tail}”" if tail else "Interrupted before any of it was heard aloud"
    if position["why"] == "sound":
        line = f"The sound broke off after “…{tail}”" if tail else "The sound broke off before any of it was heard aloud"
    if went_on:
        line = "You went on speaking: answered together with what you said next"
    return {**{k: position[k] for k in ("chars", "exact", "why")}, "line": line}


# Per conversation: a mark replaced when Talk closes, the thread is cleared or it ends, and whether Talk is closed. A
# warm-up started under an older mark is not sent: it would hold the instance again.
_warm_requests: dict[str, tuple[object, bool]] = {}


def _run_voice_warm(chat: dict, request: tuple[object, bool] | None, text: str = "", over: bool = False,
                    *, turn_index: int | None = None, surface: dict | None = None) -> None:
    cid = chat["id"]

    def stale() -> bool:
        return _warm_requests.get(cid) != request
    current = load(cid)
    if stale() or not current or current["state"] == "ended" or current.get("clears") != chat.get("clears"):
        return
    if turn_index is None:
        warm_voice(current, text, over, stale=stale, surface=surface)
    elif (current["state"] == "idle" and not _turn_cleared(current, turn_index)
            and not current["turns"][turn_index].get("retried")):
        warm_voice(current, changed=True, stale=stale,
                   surface=_last_spoken(current["turns"][:turn_index]).get("surface"))


def _close_talk(chat: dict) -> None:
    """Keep that Talk closed: before the running reply finished, and after the last answer if nothing followed it."""
    changed = False
    if chat["state"] == "replying" and not chat["reply"].get("talk_closed"):
        chat["reply"]["talk_closed"] = changed = True
    said = [t for t in chat["turns"] if not (t.get("hidden") or t.get("retried"))]
    if said and said[-1]["role"] == "assistant" and not said[-1].get("talk_closed"):
        said[-1]["talk_closed"], changed = "after", True      # read only of an answer to a spoken message
    if changed:
        save(chat)


def schedule_voice_warm(chat: dict, text: str, over: bool, surface: dict | None = None) -> None:
    # Register closing Talk before starting the thread. A position from the previous Talk is stale,
    # even if it is only saved after the over request. Ordinary warm requests share the same generation.
    cid = chat["id"]
    with _locks_lock:
        request = _warm_requests.get(cid)
        if over or (request and request[1]):
            request = _warm_requests[cid] = (object(), over)
    if over:
        with _lock(cid):
            _talk_live.pop(cid, None)
            _cut_here.pop(cid, None)
            if current := load(cid):
                _close_talk(current)
    elif text or not in_cowork(chat, surface):
        _renew_talk(cid)
    threading.Thread(target=_run_voice_warm, args=(chat, request, text, over), kwargs={"surface": surface},
                     daemon=True).start()


def _warm_after_position(chat: dict, turn: dict, request: tuple[object, bool] | None) -> None:
    position = _valid_spoken(turn)
    if (chat["state"] == "idle" and position and position["why"] in ("speech", "stop", "sound")
            and not turn.get("retried") and not (request and request[1])):
        k = next(i for i, t in enumerate(chat["turns"]) if t is turn)
        if not _turn_cleared(chat, k):
            threading.Thread(target=_run_voice_warm, args=(chat, request), kwargs={"turn_index": k}, daemon=True).start()


def voice_position(name: str, cid: str, position: dict) -> bool:
    """The first report wins, whether it arrives before or after the turn is saved."""
    with _lock(cid):
        chat = load(cid)
        if not chat or chat["instance"] != name:
            return False
        request = _warm_requests.get(cid)
        turn = next((t for t in reversed(chat["turns"]) if t.get("reply_id") == position["reply"]), None)
        if turn is not None:
            if _valid_spoken(turn) is None and not turn.get("position_reported"):
                _talked_over(cid, position, request)
                _apply_voice_position(turn, {**position, "at": _now()})
                save(chat)
                _warm_after_position(chat, turn, request)
            return True
        relay = _relays.get(cid)
        if chat["state"] != "replying" or relay is None or relay.id != position["reply"]:
            return False
        if relay.position is None:
            _talked_over(cid, position, request)
            relay.position = {**position, "at": _now(), "warm_request": request}
        return True


VOICE_AUDIO = "voice_audio.jsonl"
_voice_audio_lock = threading.Lock()
VOICE_AUDIO_TRIM_BYTES = 4 * 1024 * 1024
_voice_audio_trim_at = VOICE_AUDIO_TRIM_BYTES


def voice_log(name: str, cid: str, rows: list[dict]) -> None:
    global _voice_audio_trim_at
    path = SUP_DIR / VOICE_AUDIO
    with _voice_audio_lock:
        with path.open("a") as f:
            for row in rows:
                f.write(json.dumps({"ts": _now(), "instance": name, "chat": cid, **row}) + "\n")
        if path.stat().st_size <= _voice_audio_trim_at:
            return
        with path.open() as f:
            lines = f.readlines()
        if len(lines) > 5000:
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(lines[-5000:]))
            os.replace(tmp, path)
        # A large retained row can leave the file above the usual threshold. Allow another batch of
        # growth before reading it again; every compaction still retains at most 5000 rows.
        _voice_audio_trim_at = max(VOICE_AUDIO_TRIM_BYTES, path.stat().st_size + VOICE_AUDIO_TRIM_BYTES)


def _heard_line(heard: dict) -> str:
    voice = heard["total_s"] - heard["text_s"] if "text_s" in heard else None
    return (f"{heard['total_s']:.1f}s from your last word to the first sound "
            f"({heard['turn_end_s']:.1f}s to know you had finished"
            + (f", {voice:.1f}s from the first text to its voice" if voice is not None and voice >= 0 else "") + ")")


def _spent(timing: dict | None, started: str | None) -> dict | None:
    """The API's breakdown of a reply (api.Timing) with `web_s`, the whole time from the send to the saved answer as
    the operator lived it (the API's own clock starts once it has the request). None without a breakdown."""
    if not isinstance(timing, dict):
        return None
    try:
        web = (datetime.now() - datetime.fromisoformat(started)).total_seconds() if started else None
    except (TypeError, ValueError):
        web = None
    return {**timing, **({"web_s": round(max(0.0, web), 1)} if web is not None else {})}


REACTED_WORDS = re.compile(r"\[?\s*reacted\s*\]?\.?", re.I)


def operator_react(name: str, login: str, emoji: str, *, cid: str = "", k: int | None = None,
                   file: str = "") -> list[dict]:
    """The operator's reaction (`emoji`; "" takes it back) on a message the chat shows: a turn of chat `cid` (`k`), or
    a logged message (`file`) the instance sent them or they left for its next cycle. The message's reactions after it;
    ValueError, in words, when refused. Nothing is delivered: the instance reads it under that message the next time
    it reads the conversation (_dialogue), and no one is woken or notified (reactions)."""
    from . import messages, reactions
    if file:
        row = next((m for m in messages.history() if m.get("file") == file and (
            (m.get("from") == name and m.get("to") == "operator")
            or (m.get("from") == "operator" and m.get("to") == name and m.get("via") == messages.BACKGROUND))), None)
        if not row:
            raise ValueError("That message is not in this instance's chat.")
        target = {"kind": "message", "file": file}
    else:
        chat = from_chat(name) if cid == FROM else load(cid) if cid else None
        if not chat or chat.get("instance") != name or type(k) is not int or not 0 <= k < len(chat.get("turns") or []):
            raise ValueError("That message is not in this instance's chat.")
        t = chat["turns"][k]
        if t.get("hidden") or t.get("retried") or t.get("reaction_only") or not (t.get("content") or t["role"] == "user"):
            raise ValueError("That message cannot hold a reaction.")
        target = {"kind": "chat", "chat": chat["id"], "k": k}
    if emoji and not reactions.valid_emoji(emoji):
        raise ValueError("A reaction is one emoji.")
    return reactions.put(name, reactions.OPERATOR, target, emoji, login)


def reaction_only(chat: dict, reply: dict, answer: str) -> str | None:
    """The emoji, when this reply's answer is only the reaction it put on an operator message of the reply (the react
    tool): its final words are that emoji, "[reacted]" or nothing. Such a reply shows as the reaction alone — no answer
    in the feed, no notification, no unread mark."""
    from . import reactions
    words = answer.strip()
    if len(words) > reactions.EMOJI_MAX and not REACTED_WORDS.fullmatch(words):
        return None
    reacted = reactions.by_target(chat["instance"])
    previous = max((k for k, t in enumerate(chat["turns"]) if t["role"] == "assistant"), default=-1)
    # what this reply answers: the turns since the last answer, and those a follow-up was started for (`asked`: an
    # interjection sent too late for the reply before, which sits before that reply's answer)
    answers = sorted({*range(previous + 1, len(chat["turns"])),
                      *(k for k in reply.get("asked") or [] if isinstance(k, int) and 0 <= k < len(chat["turns"]))})
    for k in answers:
        if chat["turns"][k]["role"] != "user":
            continue
        mine = reacted.get(reactions.key({"kind": "chat", "chat": chat["id"], "k": k}), {}).get(reactions.INSTANCE)
        if mine and mine["ts"] >= (reply.get("started") or "") and (
                not words or words == mine["emoji"] or REACTED_WORDS.fullmatch(words)):
            return mine["emoji"]
    return None


def _remove_files(name: str, rels: list[str]) -> None:
    """Delete files of the instance's folder. One already gone is fine; one that cannot go is logged, never raised."""
    from .core import instance_root, unlink_beneath
    for rel in rels:
        try:
            unlink_beneath(instance_root(name), rel)
        except OSError as e:
            log(f"{name}: could not delete {rel}: {e}")


def _finish(relay: Relay, answer: str, activity: list, error: str | None, heard: int | None, *,
            status: int | None = None, posted: bool = True, exc: BaseException | None = None,
            tools: bool | None = None, timing: dict | None = None, marked: str = "",
            error_kind: str | None = None) -> list[str]:
    """`marked`: the answer with its tone marks, when it had any, for the next spoken reply's request (_dialogue)."""
    docs_to_sync = []
    cid = relay.cid
    with _lock(cid):
        chat = load(cid)
        # an old relay finishing twice, or after a newer one took the chat over, changes nothing (#70)
        if not chat or chat["state"] != "replying" or _relays.get(cid) not in (None, relay):
            return docs_to_sync
        reply = chat["reply"]
        talk_closed = reply.get("talk_closed")
        renew_talk = not talk_closed and spoken(chat)
        sent = reply.get("interjections", 0)
        # A refused one sent before the relay read the chat for its request (relay.upto) is in that request: its
        # answer covers it, though the API refused it as an interjection (409, the reply not registered yet; Codex
        # review of #16). An accepted one is the API's heard count's, wherever it sits.
        interjected = [t for k, t in enumerate(chat["turns"]) if k >= reply.get("turn_start", len(chat["turns"]))
                       and t["role"] == "user" and t.get("interjected")
                       and not (t.get("refused") and k < (relay.upto or 0))]
        # The API's heard count covers only the interjections it accepted, in the order sent: one it refused (409) is
        # never heard, whatever came after it (#16: a 409 then a 202 heard took the refused one as heard)
        accepted = [t for t in interjected if not t.get("refused")]
        heard_ids = reply.get("comment_ids", []) + _comment_ids(accepted[:max(0, heard or 0)])
        started_by = None if sent else reply.get("started_by")
        assistant_index = len(chat["turns"])
        note = ("stopped by you" if relay.stopped else f"error: {error}" if error else "")
        cause = {}
        if note:
            kind, retry = classify_reply(stopped=relay.stopped, status=status if status and status != 200 else None,
                                         exc=exc, text=error or "", posted=posted, tools=tools, error_kind=error_kind)
            # Interjections and attachment-only requests cannot be faithfully retried by prefilling one message.
            request, original, asked = _retry_request(chat["turns"], reply, assistant_index)
            # retry_text: what Retry sends again; note_retry: that it is safe to (no tools ran), else Retry asks first.
            # The opening (hidden) has no text of the operator's to send again: Retry asks for it again (_reopen).
            cause = {"note_kind": kind, "note_retry": retry and not sent and bool(request or original.get("hidden")),
                     "retry_text": request if not sent else "",
                     **({"asked": asked} if asked else {})}
        from . import docs
        made = [] if reply.get("waiting") else docs.changed(reply.get("docs_before") or {}, _docs_now(chat["instance"]))
        built = [] if reply.get("waiting") else _artifacts_made(chat["instance"], reply.get("artifacts_before"))
        # A reply stopped or failed mid-call never heard what that call wrote: every change, as before.
        if not reply.get("waiting") and not relay.stopped and not error:
            made, built = _own_cards(chat["instance"], relay.wrote, made, built)
        seen = [] if reply.get("waiting") else _screens_made(chat["instance"], reply.get("screens_before"))
        # What this reply answered: the user turns since the previous answer. Only one the operator wrote counts as
        # their reply to the welcome (_first_reply) — never the opening alone.
        previous = max((i for i, t in enumerate(chat["turns"]) if t["role"] == "assistant"), default=-1)
        relay.answered_operator = not note and any(t["role"] == "user" and not t.get("hidden") and not t.get("retried")
                                                   for t in chat["turns"][previous + 1:])
        spent = _spent(timing, reply.get("started"))
        how, tag, written = None, "", ""
        voiced = spoken(chat) if relay.voiced is None else relay.voiced     # a message typed meanwhile changes nothing
        if chat.get("cowork"):
            whole = answer.strip()
            parts = delivery_tags.split(whole)
            answer = parts.shown.strip()
            tag = delivery_tags.leading_prefix(whole)
            if whole != tag + answer:
                written = whole
            if voiced:
                relay.aloud = _aloud(parts, answer, failed=bool(note))
                at_mac = in_cowork(chat, _reply_surface(chat)) if relay.in_cowork is None else relay.in_cowork
                if not note and at_mac:             # elsewhere the whole answer is said, as in any Talk
                    how = _delivery_kind(parts)
        from . import maps
        boxes = [] if reply.get("waiting") else maps.shown(chat["instance"], cid, reply.get("maps_started") or reply.get("started"))
        quiet = not boxes and not note and reaction_only(chat, reply, answer)
        chat["turns"].append({"role": "assistant", "content": answer.strip(), "ts": _now(), "reply_id": relay.id,
                              "talk_closed": "before" if talk_closed else "",
                              **({"delivery": how} if how else {}),
                              **({"aloud": relay.aloud} if relay.aloud is not None else {}),
                              **({"written": written} if written else {}),
                              **({"tag": tag} if tag else {}), **({"marked": marked.strip()} if marked else {}),
                              **({"reaction_only": True} if quiet else {}),
                              "activity": activity[-ACTIVITY_KEPT:], "note": note, **cause,
                              **({"model": {**reply["model"], **({"fallback": relay.fallback} if relay.fallback and answer.strip() else {})}}
                                 if reply.get("model") else {}),
                              **({"timing": spent} if spent else {}),
                              **({"docs": made} if made else {}), **({"artifacts": built} if built else {}),
                              **({"attachments": seen} if seen else {}), **({"maps": boxes} if boxes else {})})
        turn = chat["turns"][assistant_index]
        if relay.position is not None:
            _apply_voice_position(turn, relay.position)
            quiet = turn.get("reaction_only", False)
        chat["state"], chat["reply"] = "idle", None
        # An API older than the web UI does not say what it heard: then no second reply, rather than one per message.
        # A refused one is unheard even then: the API never passed it on.
        ended_well = not relay.stopped and not error
        missed = accepted[max(0, heard):] if heard is not None and ended_well else []
        late = [t for t in interjected if (ended_well and t.get("refused")) or any(t is m for m in missed)]
        unheard = len(late)
        # Exclude late turns and interjections that the API did not hear before an error or stop.
        during = chat["turns"][reply.get("turn_start", assistant_index):assistant_index]
        if relay.watch_mids or _watch_mids(during):
            excluded = {id(t) for t in late + (accepted[max(0, heard or 0):] if not ended_well else [])}
            covered = [t for t in interjected if not t.get("refused") and id(t) not in excluded]
            covered += [t for t in during if t.get("refused")
                        and all(t is not other for other in interjected)]
            chat["turns"][assistant_index]["watch_mids"] = relay.watch_mids + _watch_mids(covered)
        posted_turns = [chat["turns"][k] for k in reply.get("asked", []) if k < assistant_index]
        undelivered = [*posted_turns, *interjected] if not ended_well and tools is not True else []
        if not ended_well:
            undelivered.extend(t for t in interjected if t.get("refused") or any(t is m for m in accepted[heard or 0:]))
        for t in reversed([*posted_turns, *interjected]):
            if any(t is later for later in late):
                continue
            if any(t is missed for missed in undelivered):
                try:
                    _return_deck_notices(chat["instance"], t)
                except OSError as e:
                    log(f"{chat['instance']}: could not put back deck notices: {e}")
            else:
                t.pop("deck_notices", None)
                t.pop("deck_notice_block", None)
        for t in late:
            t["after"] = assistant_index          # read after this answer, by the reply that answers it (_dialogue)
        # The pictures of what this answer covers, earlier turns whose reply failed included. A stopped or failed
        # reply keeps its own, and so does one that ran out of steps, or a message this answer did not read, or may
        # not have (no heard count, or folded by Retry: the turn that sent it again has them).
        unread = late + (accepted if heard is None else [])
        answered = ended_well and answer.strip() and not answer.strip().startswith(UNANSWERED) and not reply.get("waiting")
        seen_pictures = [p for t in chat["turns"][:assistant_index]
                         if not t.get("retried") and not any(t is u for u in unread)
                         for p in t.get("pictures", [])] if answered else []
        # A cancelled message's files, when the server stopped before they went: deleted before the save forgets them.
        _remove_files(chat["instance"], chat.pop("cancelled_files", []))
        queued = _flush_queue(chat, beside=late)
        if note or unheard or queued or (heard is None and accepted):
            relay.closes_talk = False
        if relay.closes_talk:
            turn["closes_talk"] = True            # for the watch, whose reply is read from the feed
        if unheard or queued:                     # sent too late for this reply: answered by one of their own
            asked = ([i for i, t in enumerate(chat["turns"]) if any(t is x for x in late)]
                     + ([len(chat["turns"]) - 1] if queued else []))
            chat["state"], chat["reply"] = "replying", {"started": _now(), "activity": [], "answer": "",
                                                        "interjections": 0, "followup": unheard,
                                                        **({"talk_closed": True} if talk_closed else {}),
                                                        **_before(chat["instance"]),
                                                        **_reply_comments(late), "asked": asked,
                                                        **_on_model([chat["turns"][i] for i in asked]),
                                                        "turn_start": len(chat["turns"])}
        _save_after_queue(chat, queued)
        _remove_files(chat["instance"], seen_pictures)
        if renew_talk:
            _renew_talk(cid)
        if relay.position is not None:
            _warm_after_position(chat, turn, relay.position["warm_request"])
    # after the save: a client that reads the feed on `end` sees it. A reaction-only reply has no answer to show.
    relay.close_stream("" if quiet else turn["content"], note or None)
    if not note:
        from . import doc_comments
        try:
            result = doc_comments.parse_answer(chat["instance"], answer.strip(), heard_ids, started_by,
                                               f"{cid}#{assistant_index}")
            with _lock(cid):
                chat = load(cid)
                for key in ("answered", "opened"):
                    if result[key]:
                        chat["turns"][assistant_index][key] = result[key]
                save(chat)
            docs_to_sync = [item["doc"] for items in result.values() for item in items]
        except (Exception, SystemExit) as e:
            log(f"web: could not attach {cid}'s comments: {type(e).__name__}: {e}")
    if _relays.get(cid) is relay:                  # never a newer relay of the same chat
        del _relays[cid]
    if not unheard and not queued and not relay.stopped and not quiet:   # a reaction is never notified (reactions)
        from . import webpush                       # each device not looking is told
        webpush.notify(reply_event(chat), skip=watchers(chat["instance"], chat["id"]))
    log(f"web: chat {cid} with {chat['instance']}: reply {'stopped' if relay.stopped else 'failed' if error else 'done'}"
        + (f" ({unheard} interjection(s) answered next)" if unheard else ""))
    if unheard or queued:
        _start(cid)
    return docs_to_sync


# -- what the page does ----------------------------------------------------------------------------------------------
# -- the operator's edits to its documents ---------------------------------------------------
EDIT_DIFF_MAX = 12000                  # a diff longer than this is summarised: the instance reads the file itself


def _fence(text: str) -> str:
    """A code fence longer than any run of backticks in the text: a document's own ``` must not close it."""
    return "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", text)), default=0))


def edit_diff(path: str, old: str | None, new: str | None) -> str:
    """What the operator changed in a document, as the instance is told it."""
    import difflib
    rel = f"notes/docs/{path}"
    if new is None:
        return f"[The operator deleted {rel}.]"
    if old is None:
        body = new if len(new) <= EDIT_DIFF_MAX else new[:EDIT_DIFF_MAX] + "\n…(cut: read the file)"
        f = _fence(body)
        return f"[The operator created {rel}:]\n{f}markdown\n{body}\n{f}"
    diff = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{rel}", f"b/{rel}", lineterm="", n=2))
    if not diff:
        return f"[The operator saved {rel} unchanged.]"
    if len(diff) > EDIT_DIFF_MAX:
        added = sum(l.startswith("+") for l in diff.splitlines()[2:])
        dropped = sum(l.startswith("-") for l in diff.splitlines()[2:])
        return f"[The operator edited {rel}: +{added} −{dropped} lines, too long to show here — read the file.]"
    f = _fence(diff)
    return f"[The operator edited {rel}:]\n{f}diff\n{diff}\n{f}"


def doc_saved(name: str, login: str, path: str, old: str | None, new: str | None, sha: str, cid: str = "",
              *, autosave: bool = False) -> str:
    """After the operator saved a document: the instance hears of it — at once (an interjection) while it replies, else
    with their next message; several saves before then are one diff (from what it last saw). The chat also keeps their
    version, so the panel can say when a later write of the instance dropped lines they wrote. Autosaves interject
    at most once per 20 seconds per document in this chat. (what to tell them)"""
    with _inst_lock(name):
        return _doc_saved(name, login, path, old, new, sha, cid=cid, autosave=autosave)


def _doc_saved(name: str, login: str, path: str, old: str | None, new: str | None, sha: str, cid: str = "",
               *, autosave: bool = False) -> str:
    chat = target(name, cid, login)
    with _lock(chat["id"]):
        chat = load(chat["id"])
        pend = chat.setdefault("pending_edits", {})
        # Folded into one diff only while nobody else wrote it in between: if the instance wrote over their last save,
        # it knows its own version, and the diff starts there (folding from the first save called its text theirs).
        prev = pend.get(path)
        first = prev["old"] if prev and prev["new"] == old else old
        pend[path] = {"old": first, "new": new}
        if new is None:
            chat.setdefault("saved_docs", {}).pop(path, None)
        else:
            added = sorted({l.strip() for l in new.splitlines() if l.strip()} - {l.strip() for l in (old or "").splitlines()})
            chat.setdefault("saved_docs", {})[path] = {"sha": sha, "text": new, "ts": _now(), "added": added[:400]}
        interject = chat["state"] == "replying"
        if interject and autosave:
            told = chat.setdefault("autosave_told", {})
            now = time.time()
            last = told.get(path)
            interject = last is None or now - last >= 20
            if interject:
                told[path] = now
        save(chat)
    verb = "deleted" if new is None else "saved"
    if interject:
        _, said = send(name, login, "", [], cid=chat["id"])
        return f"{verb} · {said}"
    return f"{verb} · {name} gets the change with your next message"


def forget_saved_doc(name: str, login: str, path: str, cid: str = "") -> None:
    """Dismiss the saved version for this document in the selected conversation."""
    chat = target(name, cid, login, writing=False)
    if chat is None:
        return
    with _lock(chat["id"]):
        chat = load(chat["id"])
        if chat and chat.get("saved_docs", {}).pop(path, None) is not None:
            save(chat)


def _take_edits(chat: dict) -> tuple[str, list[str], list[str]]:
    """The pending edits as the message's extra text, the paths edited and the paths deleted; cleared from the chat (the
    caller saves it)."""
    pend = chat.pop("pending_edits", None) or {}
    blocks = [edit_diff(p, e["old"], e["new"]) for p, e in sorted(pend.items())]
    return ("\n\n".join(blocks), sorted(p for p, e in pend.items() if e["new"] is not None),
            sorted(p for p, e in pend.items() if e["new"] is None))


MIDS_KEPT = 50                       # the last message ids a chat remembers


def _sync_copies(name: str, docs: list[str]) -> None:
    """The CLI owns writes into the instance; an unavailable verb must not fail a chat."""
    from . import actions
    for doc in sorted(set(docs)):
        try:
            ok, last = actions.run_now(["docs", name, "comments", doc, "--sync"], who="web")
            if not ok:
                log(f"web: could not sync {name}'s comments on {doc}: {last}")
        except (Exception, SystemExit) as e:
            log(f"web: could not sync {name}'s comments on {doc}: {type(e).__name__}: {e}")


_first_reply_locks: dict[str, threading.Lock] = {}


def _first_reply(name: str) -> None:
    """A reply to something the operator wrote has just ended well (_finish: answered_operator). A new instance made
    paused until then (`shaft new --paused-until-first-reply`) left `.supervisor/first-reply-<name>`: with "resume" it
    is resumed now (`shaft resume`), and the marker goes only when that worked — a failed resume is tried again after
    the next reply; with "stay" only the marker goes. One at a time per instance: two replies ending together resume
    it once. The marker is read, acted on and removed under `core.first_reply_lock`, which `shaft first-reply` takes to
    rewrite it: a choice changed meanwhile is the one applied, and never removed unread. Never fails a reply."""
    path = SUP_DIR / f"first-reply-{name}"
    if not path.exists():
        return
    with _locks_lock:
        lock = _first_reply_locks.setdefault(name, threading.Lock())
    with lock:
        try:
            from . import core
            with core.first_reply_lock(name):
                _apply_first_reply(name, path)
        except (OSError, ValueError) as e:          # the lock file: the marker stays for the next reply
            log(f"web: could not lock {name}'s first-reply marker ({type(e).__name__}: {e}): tried again after the "
                "next reply")


def _apply_first_reply(name: str, path) -> None:
    """_first_reply's work, under the marker's lock."""
    from . import actions
    try:
        then = json.loads(path.read_text()).get("then")
    except FileNotFoundError:                 # the other reply took it meanwhile
        return
    except (OSError, ValueError, AttributeError) as e:
        log(f"web: {name}'s first-reply marker is unreadable ({type(e).__name__}: {e}): it stays, and so does the "
            f"pause (shaft resume {name})")
        return
    if then == "resume":
        try:
            ok, last = actions.run_now(["resume", name], who="first reply")
        except (Exception, SystemExit) as e:  # noqa: BLE001 — the reply is saved: this must not undo it
            ok, last = False, f"{type(e).__name__}: {e}"
        if not ok:
            log(f"web: could not resume {name} after the operator's first reply ({last}): tried again after the "
                "next one")
            return
        log(f"web: {name} resumed after the operator's first reply")
    elif then != "stay":
        log(f"web: {name}'s first-reply marker says then={then!r}, neither resume nor stay: it stays as it is")
        return
    path.unlink(missing_ok=True)


def _comment_ids(turns: list[dict]) -> list[str]:
    return [c["id"] for t in turns for c in t.get("comments", [])]


def _reply_comments(turns: list[dict]) -> dict:
    only = turns[0] if len(turns) == 1 else {}
    ids = _comment_ids(turns)
    sole = (len(only.get("comments", [])) == 1 and not only.get("shown")
            and not only.get("attachments") and not only.get("edits"))
    return {"comment_ids": ids, "started_by": ids[0] if sole else None}


def send_comment(name: str, login: str, pid: str, cid: str = "", *, surface: dict | None = None) -> tuple[dict, str]:
    """Send a stored post once; its post id also deduplicates retries before mark_sent succeeds."""
    from . import doc_comments, messages
    with _inst_lock(name):
        try:
            post = doc_comments.get_post(name, pid)
            artifact = doc_comments.ARTIFACT.fullmatch(post["doc"])
            if cid and not artifact:
                thread_of(name, cid)
            if post.get("seen"):
                return load(post["seen"].split("#", 1)[0]) or {}, f"{name} already answered it"
            if post.get("sent") or post.get("turn"):
                cid = (post.get("sent") or post["turn"]).split("#", 1)[0]
                return load(cid) or {}, f"already sent to {name}"
            # Sent before, but mark_sent failed and the chat has ended since: its mid is no longer on the open chat, so
            # send() would not catch the retry. The turn that carried it says it went (Grok review, 2026-10-20).
            for c in chats(name):
                index = next((i for i, t in enumerate(c["turns"]) if t.get("mid") == pid), None)
                if index is not None:
                    doc_comments.mark_sent(name, pid, f"{c['id']}#{index}")
                    return c, f"already sent to {name}"
            # Delivered for its next cycle, but mark_sent failed: not a second time, and no artifact thread made for it
            if row := messages.sent_mid(name, pid):
                doc_comments.mark_sent(name, pid, f"inbox/{row['file']}")
                return load(row.get("thread") or "") or {}, f"already sent to {name}"
            block = doc_comments.block(name, post["thread"], pid)
            if artifact:
                cid = artifact_thread(name, login, artifact[1])["id"]
            chat, said = send(name, login, "", [], mid=pid, comment_block=block,
                              comments=[{"id": post["thread"], "doc": post["doc"]}], cid=cid, surface=surface)
            index = next(i for i, t in enumerate(chat["turns"]) if t.get("mid") == pid)
            doc_comments.mark_sent(name, pid, f"{chat['id']}#{index}")
        except (Exception, SystemExit) as e:
            raise Refused(str(e)) from e
    _sync_copies(name, [post["doc"]])
    return chat, said


class Stale(Refused):
    """The page, or what he chose in it, is not what he saw when it proposed its message."""


def send_page_message(name: str, login: str, slug: str, version: str, rev: str, text: str, *, mid: str,
                      edited: bool = False, surface: dict | None = None) -> tuple[dict, str]:
    """Send what an artifact's page proposed, once the operator pressed Send on its text (page_message.py), to the
    artifact's own conversation. `version` and `rev`: the page and its saved state when he was asked."""
    from . import artifacts, page_message
    text = page_message.clean(text)
    if not text:
        raise Refused("an empty message is not sent")
    if len(text) > page_message.LIMIT:
        raise Refused(f"a page's message is at most {page_message.LIMIT} characters ({len(text)})")
    with _inst_lock(name):
        for c in chats(name):                          # sent (or cancelled since), and its answer was lost: whatever the
            if _in_chat(c, mid) or _sent_in(c, mid):   # page is now, it is not sent again
                return c, f"already sent to {name}"
        try:
            now = artifacts.summary(name, slug)
            if now is None:
                raise Refused(f"the artifact {slug} is gone")
            if now["kind"] != "page" or "word" in now:
                raise Refused("only an artifact's own page proposes messages")
            if now["version"] != version or artifacts.state_digest(artifacts.state(name, slug)) != rev:
                raise Stale("the page changed: press its button again")
        except artifacts.Refused as e:
            raise Refused(str(e)) from None
        page = {"slug": slug, "title": now.get("title") or slug, "version": version, "text": text, "edited": edited}
        return _send(name, login, "", [], comment_block=page_message.block(page), page=page, mid=mid, queued=True,
                     cid=artifact_thread(name, login, slug)["id"], surface=surface)


def _in_chat(chat: dict | None, mid: str) -> bool:
    """The page's message id is already in this chat: sent as a turn, or queued for after the reply."""
    return bool(mid and chat and (mid in (chat.get("mids") or []) or any(t.get("mid") == mid for t in chat.get("queued", []))))


def operator_attachment(name: str, mid: str, index: int) -> str | None:
    """The stored path of one operator send's attachment, if the message and index are unambiguous."""
    from . import messages

    matches = [row.get("attachments", []) for row in messages.conversation(name)
               if row["from"] == "operator" and row["to"] == name and row.get("mid") == mid]
    for chat in _all_chats(name):
        for turn in chat.get("turns", []) + chat.get("queued", []):
            if turn.get("role") != "user":
                continue
            attachments = turn.get("attachments", [])
            if mid in turn.get("mids", []):
                span = turn.get("attachment_ranges", {}).get(mid)
                matches.append(attachments[slice(*span)] if span is not None else [])
            elif mid in _turn_mids(turn):
                matches.append(attachments if not turn.get("mids") else [])
    paths = {found[index]["path"] if index < len(found) else None for found in matches}
    return paths.pop() if len(paths) == 1 else None


def background(name: str, login: str, text: str, files: list[tuple[str, bytes]], mid: str = "", *,
               comment_block: str = "", comments: list[dict] | None = None, cid: str = "",
               in_reply_to: str | None = None, quoted: bool = True, looking=None,
               codes: dict[int, list[tuple[str, str, bool]]] | None = None) -> tuple[str, str]:
    """Next cycle: the message goes to the instance's inbox now and is read in
    its next cycle — no chat turn, no reply, nothing holds the instance. Its answer, if any, is a send_message: a card
    in the chat. Files and a quoted question as send()'s. (inbox file, what to say). `cid`: the thread it was written
    in — while that thread is open the note shows there (not in From) and names it, so the cycle answers there too;
    "current": the thread the plain chat page follows (current); "from": the From conversation; none or an ended one:
    From, outside any conversation. `in_reply_to`: the question it answers, named by its file (a choice card's answer);
    else the open question its quote matches, if any. `quoted=False`: its quote closes no question (a choice card's
    answer closes its own, by file)."""
    from . import autonomy, deck, messages
    text = text.replace("\r\n", "\n").strip()        # a browser form's line ends: the inbox file is the instance's
    if not text and not files and not comment_block:
        raise Refused("an empty message is not sent")
    if len(text) > MAX_TEXT:
        raise Refused(f"a message is at most {MAX_TEXT} characters ({len(text)})")
    with _inst_lock(name):
        if (row := messages.sent_mid(name, mid)):
            return row["file"], f"already sent to {name}"
        if any(_in_chat(c, mid) for c in open_chats(name)):        # sent now (or queued) before its answer was lost: not twice
            return "", f"already sent to {name} in the chat"
        atts, lines = [], ""
        if files:
            try:
                atts, lines = messages.from_operator(name, files, "web", codes=codes)
            except ValueError as e:
                raise Refused(str(e)) from None
        asked = messages.quoted_questions(name, text)
        _, context = deck.looking(name, looking)
        body = "\n\n".join(x for x in (context, (text + lines).strip(), comment_block) if x)
        chat = target(name, cid, login) if not cid or cid in (FROM, "current") else load(cid)
        # Main is named for the instance reading the note: its main conversation with the operator
        thread = ((chat["id"], "main conversation" if is_from(chat) else title(chat))
                  if chat and chat.get("instance") == name and chat.get("state") != "ended"
                  else None)
        try:
            path = messages.deliver_background(name, body, shown=text, attachments=atts, mid=mid, comments=comments,
                                               in_reply_to=in_reply_to or (asked[0]["path"].name if asked else None),
                                               thread=thread)
        except (OSError, UnsafePath) as e:            # its inbox/ is its own folder: say what stopped it, not a 500
            raise Refused(f"could not put it in {name}'s inbox: {e}") from None
    said = autonomy.next_cycle(name)
    if quoted and (answered := messages.answer_quoted(name, text)):
        log(f"web: {name}'s question {', '.join(answered)} answered by a message for its next cycle")
        said += " · answers its question"
    log(f"web: {login or 'operator'} -> {name}: for its next cycle ({path.name})")
    return path.name, said


def send_comment_background(name: str, login: str, pid: str, cid: str = "") -> str:
    """A stored comment, sent for the instance's next cycle: its block goes to the inbox (background), the post is
    marked sent there (frozen, and a retry is refused), and the answer comes as a send_message with a "### c<n>"
    section (broker: doc_comments.parse_answer)."""
    from . import doc_comments, messages
    with _inst_lock(name):
        try:
            post = doc_comments.get_post(name, pid)
            if post.get("sent") or post.get("turn"):
                return f"already sent to {name}"
            # Sent now before, but mark_sent failed: the turn that carried it says it went, also in an ended chat
            # (an artifact's thread closed since would otherwise get a replacement holding it a second time).
            for c in chats(name):
                index = next((i for i, t in enumerate(c["turns"]) if t.get("mid") == pid), None)
                if index is not None:
                    doc_comments.mark_sent(name, pid, f"{c['id']}#{index}")
                    return f"already sent to {name}"
            block = doc_comments.block(name, post["thread"], pid, cycle=True)
            # A note whose mark_sent failed already has a destination; background deduplicates it by mid.
            if (artifact := doc_comments.ARTIFACT.fullmatch(post["doc"])) and not messages.sent_mid(name, pid):
                cid = artifact_thread(name, login, artifact[1])["id"]
            file, said = background(name, login, "", [], mid=pid, comment_block=block,
                                    comments=[{"id": post["thread"], "doc": post["doc"]}], cid=cid)
            if not file:                          # it went in the chat already (send_comment): not to the inbox too
                return said
            doc_comments.mark_sent(name, pid, f"inbox/{file}")
        except Refused:
            raise
        except (Exception, SystemExit) as e:
            raise Refused(str(e)) from e
    _sync_copies(name, [post["doc"]])
    return said


def send(name: str, login: str, text: str, files: list[tuple[str, bytes]], mid: str = "", *,
         comment_block: str = "", comments: list[dict] | None = None, retry_of: str = "",
         voice: bool = False, cid: str = "", quoted: bool = True, looking=None,
         manner: dict | None = None, surface: dict | None = None, unsure: bool = False,
         codes: dict[int, list[tuple[str, str, bool]]] | None = None,
         pictures: list[tuple[str, Path]] | None = None, attachment_note: str = "") -> tuple[dict, str]:
    """A message from the operator: a new reply if none is running, an interjection otherwise. (chat, what to say)
    `mid`: the page's id for this message — sent again after an answer that never arrived, it is not sent twice.
    `retry_of`: the index of the failed reply this sends again (Retry): it and its question fold (mark_retried).
    `voice`: spoken and transcribed on the device: the turn is `via: voice`, and the API is told. `quoted=False`: its
    quote closes no question (a choice card's answer closes its own, by file). `unsure`: the speech model was unsure of
    its words, which the instance is told."""
    from . import messages
    with _inst_lock(name):
        # A message sent again (its answer was lost) is found in whichever thread it landed in, before the thread
        # named is checked: that one may have ended since.
        if found := next((t for t in open_chats(name) if _in_chat(t, mid)), None):
            return found, f"already sent to {name}"
        if mid.startswith("watch-"):
            # The bounded recent mids list can drop an old id. Closed chats keep their turns.
            if found := next((c for c in _all_chats(name) if c["state"] == "ended"
                              and (_in_chat(c, mid) or any(mid in _turn_mids(t) for t in c["turns"]))), None):
                return found, f"already sent to {name}"
        c = target(name, cid, login)
        if messages.sent_mid(name, mid):          # the same message, sent for its next cycle before its answer was lost
            return c or {}, f"already sent to {name} for its next cycle"
        reopened = folded = False
        resent, began = None, ""
        again = _failed_pick(c, text)
        if retry_of.isdigit() and c and c.get("state") != "replying" and not files:
            with _lock(c["id"]):
                c = load(c["id"])
                if _turn_cleared(c, int(retry_of)):    # its Retry was drawn before the clear: sent as typed
                    retry_of = ""
                if not retry_of:
                    pass
                elif reopened := _reopen(c, int(retry_of), text, mid):
                    save(c)
                elif folded := mark_retried(c, int(retry_of), text):
                    save(c)
                    k = int(retry_of)                  # the words sent again are as unsure as they were
                    resent = _files_of([c["turns"][i] for i in c["turns"][k].get("asked") or [k - 1]])
                    began = next((g["began"] for i in c["turns"][k].get("asked") or [k - 1]
                                  if (g := c["turns"][i].get("went_on"))), "")
                    unsure = unsure or any(UNSURE_NOTE in c["turns"][i].get("content", "").split("\n")   # not in a photo's code
                                           for i in c["turns"][k].get("asked") or [k - 1])
        if reopened:                              # the welcome asked for again: no message of the operator's
            _start(c["id"])
            log(f"web: {login or 'operator'} asked {name} for its welcome again")
            return c, f"sent to {name}"
        try:
            chat, said = _send(name, login, text, files, comment_block=comment_block, comments=comments, mid=mid,
                               voice=voice, cid=cid, looking=looking, manner=manner, surface=surface, unsure=unsure,
                               codes=codes,
                               **({"pictures": pictures, "attachment_note": attachment_note}
                                  if pictures or attachment_note else {}),
                               **({"resent": resent} if resent and resent["attachments"] else {}),
                               **({"began": began} if began else {}),
                               **({"again": again} if again else {}))
        except BaseException:
            if folded:                            # the message was not sent: what Retry folded stays in the thread
                with _lock(c["id"]):
                    c = load(c["id"])
                    if c.get("state") != "replying":  # else the send was saved before what raised: it stands
                        mark_retried(c, int(retry_of), text, undo=True)
                        save(c)
            raise
    # a question it quotes is answered, as a Telegram reply answers it
    if quoted and (answered := messages.answer_quoted(name, text)):
        log(f"web: {name}'s question {', '.join(answered)} answered in the web chat")
        said += " · answers its question"
    return chat, said


def queue(name: str, login: str, text: str, files: list[tuple[str, bytes]], mid: str = "",
          voice: bool = False, cid: str = "", *, looking=None, manner: dict | None = None,
          surface: dict | None = None, unsure: bool = False,
          codes: dict[int, list[tuple[str, str, bool]]] | None = None, attachment_note: str = "") -> tuple[dict, str]:
    """Keep a message for the next reply; an idle chat sends it now."""
    from . import messages
    with _inst_lock(name):
        chat = target(name, cid, login)
        if not chat or chat["state"] != "replying":
            return send(name, login, text, files, mid=mid, voice=voice, cid=cid, manner=manner,
                        surface=surface, unsure=unsure, codes=codes,
                        **({"attachment_note": attachment_note} if attachment_note else {}),
                        **({"looking": looking} if looking is not None else {}))
        if messages.sent_mid(name, mid):
            return chat, f"already sent to {name} for its next cycle"
        if found := next((t for t in open_chats(name) if _in_chat(t, mid)), None):
            return found, f"already sent to {name}"
        return _send(name, login, text, files, mid=mid or secrets.token_hex(16), queued=True, voice=voice, cid=chat["id"],
                     looking=looking, manner=manner, surface=surface, unsure=unsure, codes=codes,
                     **({"attachment_note": attachment_note} if attachment_note else {}))


def takes_back(row: dict) -> bool:
    """A next-cycle note Cancel can take back whole: one the operator wrote, that did nothing when it was sent. One
    that answered a quoted question (kind "reply") closed it, a comment's marked the comment sent, a rating's (kind
    "feedback") is the feedback's delivery, and the supervisor's own (`settled`: a calendar or voice decision) reports
    something already decided: taking the note back would undo none of that (Grok review)."""
    return row.get("kind") == "message" and not row.get("comments") and not row.get("settled")


def _cycle_alive(name: str) -> bool:
    """A cycle of `name` is running, paused or not: its pausable marker names a live process. A paused cycle has
    given the run lock to a reply, but it read its inbox when it started (Grok review)."""
    from .core import instance_root
    for p in (instance_root(name) / ".tmp").glob("pausable-*"):
        try:
            os.kill(int(p.name.removeprefix("pausable-")), 0)
        except (ValueError, ProcessLookupError):
            continue
        except PermissionError:
            return True
        return True
    return False


def uncycle(name: str, login: str, mid: str = "", file: str = "") -> str:
    """Take back a next-cycle note no run has read: its inbox file goes, its logged row is marked cancelled. Refused
    while a run of the instance holds its lock or a cycle is alive (a paused one read its inbox already), and for a
    note that did something when it was sent (takes_back)."""
    return _uncycle(name, login, mid, file)


def _uncycle(name: str, login: str, mid: str, file: str = "", *, delivery_feedback: bool = False) -> str:
    from . import messages, runner
    from .core import instance_root, unlink_beneath
    if file and (Path(file).name != file or file in (".", "..")):
        raise Refused("invalid inbox file")
    with _inst_lock(name):
        try:
            with runner.run_lock(name, wait=False):
                row = next((m for m in messages.history() if m.get("from") == "operator" and m.get("to") == name
                            and m.get("via") == messages.BACKGROUND
                            and ((mid and m.get("mid") == mid) if mid else (file and m.get("file") == file))), None)
                if not row:
                    raise Refused("next-cycle note not found")
                if row.get("cancelled"):
                    return "already cancelled"
                if not takes_back(row) and not (delivery_feedback and mid and row.get("kind") == "feedback"):
                    raise Refused("this note did something when it was sent (an answer, a comment, a rating or a "
                                  "decision): it can't be taken back")
                if _cycle_alive(name):
                    raise Refused(f"a cycle of {name} is running (paused for a reply) and has read it: it can't be "
                                  "cancelled now")
                file = row["file"]
                if Path(file).name != file or file in (".", ".."):
                    raise Refused("invalid inbox file")
                if not unlink_beneath(instance_root(name), f"inbox/{file}"):
                    raise Refused("already read in a cycle: it can't be cancelled")
                messages.cancel(name, file)
        except runner.Busy:
            raise Refused(f"a cycle or reply of {name} is running and may have read it: it can't be cancelled now") from None
    log(f"web: {login or 'operator'} cancelled {name}'s next-cycle note ({file})")
    return "next-cycle note cancelled"


def withdraw_delivery_feedback(name: str, login: str, item: dict) -> str:
    """Undo an inbox note for the current delivery rating, under the instance lock."""
    from . import feedback, messages
    fid = item["id"]
    row = messages.sent_mid(name, fid)
    if not row:
        return ""
    correction = f"withdraw-{fid}"
    if messages.sent_mid(name, correction):
        return " A correction was sent to its inbox."
    try:
        if not row.get("cancelled"):
            _uncycle(name, login, fid, delivery_feedback=True)
    except Refused:
        # A run could already have the note. Use a stable id if the request has to retry.
        target = item["target"]
        where = f"web chat {target['chat']}, turn {target['k']}" if target["kind"] == "chat" else f"message {target['file']}"
        messages.deliver_feedback(name, f"The operator took back the “{feedback.DELIVERY_REASON}” feedback about "
                                  f"your reply of {item['reply_ts'][:16].replace('T', ' ')} ({where}).",
                                  shown=f"{feedback.DELIVERY_REASON} feedback taken back", mid=correction)
        return " A correction was sent to its inbox."
    return " The note was withdrawn before it was read."


def _replace_inbox(root: Path, file: str, text: str, name: str) -> None:
    """inbox/<file> replaced whole by `text`: written to a hidden sibling (not a .md the instance reads) and renamed
    over it through the folder's descriptor, never following a link."""
    from .core import safe_write, set_aside, unlink_beneath
    tmp = f".{file}.edit"
    try:
        safe_write(root, f"inbox/{tmp}", text)
        set_aside(root, f"inbox/{tmp}", file)
    except (OSError, UnsafePath) as e:
        unlink_beneath(root, f"inbox/{tmp}")
        raise Refused(f"could not rewrite it in {name}'s inbox: {e}") from None


def recycle(name: str, login: str, text: str, mid: str = "", file: str = "") -> str:
    """Edit a next-cycle note no run has read: its inbox file gets the new words (its header and files kept) and its
    logged row is updated. Under the same checks as uncycle — the instance's run lock held (no cycle or reply can read
    its inbox meanwhile), no cycle alive (a paused one read its inbox when it started), the file still in the inbox —
    so the instance reads either the new words or, refused, the old ones it already had; never half of each."""
    from . import messages, runner
    from .core import instance_root, safe_read
    if file and (Path(file).name != file or file in (".", "..")):
        raise Refused("invalid inbox file")
    with _inst_lock(name):
        try:
            with runner.run_lock(name, wait=False):
                row = next((m for m in messages.history() if m.get("from") == "operator" and m.get("to") == name
                            and m.get("via") == messages.BACKGROUND
                            and ((mid and m.get("mid") == mid) if mid else (file and m.get("file") == file))), None)
                if not row:
                    raise Refused("next-cycle note not found")
                if row.get("cancelled"):
                    raise Refused("this note was cancelled")
                if not takes_back(row):
                    raise Refused("this note did something when it was sent (an answer, a comment, a rating or a "
                                  "decision): it can't be edited")
                new = _edited_text(text, row.get("attachments"))
                shown = row.get("shown", row["text"])
                if _cycle_alive(name):
                    raise Refused(f"a cycle of {name} is running (paused for a reply) and has read it: it can't be "
                                  "edited now")
                file = row["file"]
                if Path(file).name != file or file in (".", ".."):
                    raise Refused("invalid inbox file")
                root = instance_root(name)
                try:
                    old = safe_read(root, f"inbox/{file}")
                except (OSError, UnsafePath, ValueError):   # gone (read in a cycle), or not its plain file
                    raise Refused("already read in a cycle: it can't be edited") from None
                head, sep, body = old.partition("\n\n")
                content = _rebody(row["text"], shown, new) if sep and body.strip() == row["text"].strip() else None
                if content is None:
                    raise Refused("this note can't be edited: cancel it and write it again")
                if new == shown:                       # checked once it is known unread: never "unchanged" after
                    return "next-cycle note unchanged"
                # Atomic: the new file is written beside it and renamed over it, so a failed write leaves the old
                # note whole; and the log row follows, or the old note is put back (Codex review).
                _replace_inbox(root, file, f"{head}\n\n{content.strip()}\n", name)
                try:
                    messages.edit(name, file, content, new)
                except OSError as e:
                    _replace_inbox(root, file, old, name)
                    raise Refused(f"could not record the edit, so the note stays as it was: {e}") from None
        except runner.Busy:
            raise Refused(f"a cycle or reply of {name} is running and may have read it: it can't be edited now") from None
    log(f"web: {login or 'operator'} edited {name}'s next-cycle note ({file})")
    return "next-cycle note edited"


ATTACHED_MARK = "[The operator attached, saved in my folder:]"


def _rebody(body: str, shown: str, text: str) -> str | None:
    """`body` with the operator's own words (`shown`) replaced by `text`: what an edit of a message still waiting sends.
    A waiting message's body is [what the operator was looking at]\\n\\n + his words + \\n\\n + the attachments' lines
    (_send's queued turn, background()'s note); the parts around his words are kept as they are. None when the body
    is not of that shape (an older message, or words it cannot place for sure): such a message is not edited."""
    for k in range(len(body) - len(shown) + 1):     # the first place that fits: his words come before the files'
        # lines, which repeat them only if he typed the lines themselves (Codex review)
        if not body.startswith(shown, k) or (k and not body[:k].endswith("\n\n")):
            continue
        rest = body[k + len(shown):].lstrip("\n")
        if rest and not rest.startswith(ATTACHED_MARK) or (not shown and not rest):
            continue
        return body[:k] + "\n\n".join(x for x in (text, rest) if x)
    return None


def _edited_text(text: str, attachments: list | None) -> str:
    text = text.replace("\r\n", "\n").strip()
    if not text and not attachments:
        raise Refused("an empty message is not sent: Cancel takes it back")
    if len(text) > MAX_TEXT:
        raise Refused(f"a message is at most {MAX_TEXT} characters ({len(text)})")
    return text


def _sent_in(chat: dict, mid: str) -> bool:
    """A queued message with this id has gone: the reply ended and it became (part of) a turn."""
    return bool(mid) and any(mid in _turn_mids(t) or mid in (t.get("mids") or []) for t in chat.get("turns", []))


def sent_chat(name: str, mid: str) -> dict | None:
    """Find a send even after the chat ends or its recent mids list rolls over."""
    return next((c for c in _all_chats(name) if _in_chat(c, mid) or _sent_in(c, mid)), None)


def _queued_of(name: str, mid: str, cid: str) -> tuple[dict | None, dict | None]:
    """(chat, its queued turn with `mid`) under the chat's lock, which the caller holds; the turn None once gone."""
    chat = target(name, cid, writing=False)
    if not chat:
        return None, None
    chat = load(chat["id"])
    return chat, next((t for t in chat.get("queued", []) if t.get("mid") == mid), None)


def requeue(name: str, mid: str, text: str, cid: str = "") -> str:
    """Edit a message queued for after the reply: its words change, its files stay. Under the instance's and the chat's
    locks, which the end of the reply (_flush_queue) takes too: either the edit lands before the queue is sent, or it is
    refused saying the message went — never an edit the instance does not get."""
    if not mid:
        raise Refused("no message named")
    with _inst_lock(name):
        chat = target(name, cid, writing=False)
        if not chat:
            raise Refused("queued message not found")
        with _lock(chat["id"]):
            chat, turn = _queued_of(name, mid, chat["id"])
            if turn is None:
                if _sent_in(chat, mid):
                    raise Refused(f"already sent: {name} has it now, so it can't be edited")
                raise Refused("this message is no longer queued (cancelled)")
            if turn.get("page"):          # its words would read as his
                raise Refused("a page wrote this message: cancel it and press the page's button again")
            new = _edited_text(text, turn.get("attachments"))
            if new == turn.get("shown", ""):
                return "queued message unchanged"
            # Words he corrected himself are no longer the speech model's guess.
            content = _rebody(turn["content"].replace("\n\n" + UNSURE_NOTE, ""), turn.get("shown", ""), new)
            if content is None:
                raise Refused("this queued message can't be edited: cancel it and write it again")
            turn.update(content=content, shown=new, edited=_now())
            save(chat)
    log(f"web: the operator edited a message queued for {name} ({mid})")
    return "queued message edited"


def unqueue(name: str, mid: str, cid: str = "") -> str:
    """Cancel a message queued for after the reply. Refused, saying so, when it has gone already (the reply ended).
    A file request it answered waits again (file_card.reopen)."""
    from . import file_card, questions
    with questions.lock(), _inst_lock(name):
        chat = target(name, cid, writing=False)
        if chat:
            with _lock(chat["id"]):
                chat, turn = _queued_of(name, mid, chat["id"])
                if turn is None:
                    if _sent_in(chat, mid):
                        raise Refused(f"already sent: {name} has it now, so it can't be cancelled")
                    return "already cancelled"
                chat["queued"] = [t for t in chat["queued"] if t.get("mid") != mid]
                if file_card.reopen(name, mid):           # the same file may be sent again, under the same id
                    chat["mids"] = [m for m in chat.get("mids") or [] if m != mid]
                if pictures := turn.get("pictures"):       # a marked PDF, perhaps signed: nothing was sent, nothing stays
                    folder = Path(pictures[0]).parent
                    chat["cancelled_files"] = [*chat.get("cancelled_files", []), *pictures,
                                               *(str(folder / a["name"]) for a in turn["attachments"])]
                save(chat)
                _remove_files(name, chat.get("cancelled_files", []))      # listed until the next reply ends (_finish)
    return "queued message cancelled"


def _send(name: str, login: str, text: str, files: list[tuple[str, bytes]], *,
          comment_block: str = "", comments: list[dict] | None = None, mid: str = "", queued: bool = False,
          voice: bool = False, cid: str = "", looking=None, again: dict | None = None,
          manner: dict | None = None, surface: dict | None = None, unsure: bool = False,
          codes: dict[int, list[tuple[str, str, bool]]] | None = None,
          pictures: list[tuple[str, Path]] | None = None, attachment_note: str = "",
          resent: dict | None = None, page: dict | None = None, began: str = "") -> tuple[dict, str]:
    """`began`: when the message a Retry sends again, whole, was begun, if it was said in pieces (_goes_on). `again`: the one-message pick of the message a Retry sends again, unless the chat has a pick now. `resent`: the
    files that message brought (_files_of). `page`: what a page proposed (send_page_message)."""
    from . import chatmodel, deck, deck_history, manner as spoken_manner, messages, doc_comments, voices
    text = text.strip()
    chat = target(name, cid, login)
    if not text and not files and not comment_block and not (chat or {}).get("pending_edits"):
        raise Refused("an empty message is not sent")
    if len(text) > MAX_TEXT:
        raise Refused(f"a message is at most {MAX_TEXT} characters ({len(text)})")
    cid = chat["id"]
    atts, lines = ([], "")
    if files:
        try:
            atts, lines = messages.from_operator(name, files, "web", codes=codes,
                                                 **({"pictures": pictures} if pictures else {}),
                                                 **({"note": attachment_note} if attachment_note else {}))
        except ValueError as e:
            raise Refused(str(e)) from None
    if resent:
        lines = resent["file_lines"]
    turn = {"role": "user", "content": (text + lines).strip(), "shown": text, "ts": _now(),
            "surface": surface or dict(screens.UNKNOWN),
            **(resent or {"attachments": [{k: a[k] for k in ("name", "path", "bytes")} for a in atts],
                          **({"file_lines": lines} if lines else {})})}
    if pictures:                                  # beside the file; they go once answered (_finish) or cancelled
        turn["pictures"] = [str(Path(atts[0]["rel"]).with_name(n)) for n, _ in pictures]
    if unsure:
        turn["content"] += "\n\n" + UNSURE_NOTE
    context, block = deck.looking(name, looking)
    if context:
        turn["looking"] = context
        turn["content"] = block + "\n\n" + turn["content"]
    if comment_block:
        turn["content"] = (turn["content"] + "\n\n" + comment_block).strip()
    if comments:
        turn["comments"] = comments
    if page:
        turn["page"] = page
    if mid:
        turn["mid"] = mid
    if voice:
        turn["via"] = "voice"
        if isinstance(manner, dict) and (manner.get("phrases") or manner.get("turn") or manner.get("parts")):
            turn["manner"] = manner
    # A message sent while the reply is being stopped (Stop, or a voice turn that talked over it) is never an
    # interjection: the stopped reply would not answer it, and a stopped reply's unheard interjections get no reply of
    # their own (_finish). It waits for the stop and is answered by the next reply, as a queued one is. A document
    # comment's send is not: its caller finds its turn by mid at once, and a queued turn keeps no comment link.
    stopping = bool((relay := _relays.get(cid)) and relay.stopped) and not comment_block and not comments
    # A reply keeps the model it started with: a message sent for another waits for a reply of its own. A document
    # comment or a saved document (no words, no files) is never "the next message" of a one-message pick, and joins the
    # reply running, whatever its model.
    # What he writes while it answers a page waits too: heard by that reply, his words would stand for the page's.
    comment = bool(comment_block or comments) or not (text or files)
    with _lock(cid):
        chat = load(cid)
        picked = (None if comment else chat.get("model_once") or again) or chat.get("model")
        other = (not comment and chat["state"] == "replying"
                 and chatmodel.key(picked) != chatmodel.key(chat["reply"].get("model")))
        behind_page = not comment and _answers_page(chat)
    if queued or stopping or other or behind_page:                  # #70: kept raw; edits and notices go with it when it is sent
        with _lock(cid):
            chat = load(cid)
            if chat["state"] == "replying":
                if picked:
                    turn["model"] = picked
                if not comment:
                    chat.pop("model_once", None)
                if mid:
                    chat["mids"] = ((chat.get("mids") or []) + [mid])[-MIDS_KEPT:]
                chat.setdefault("queued", []).append(turn)
                save(chat)
                if voice:
                    _renew_talk(cid)
                return chat, (f"{name} answers this once its reply stops" if stopping and not queued
                              else f"queued — {chatmodel.shown(picked)['name'] if picked else 'its own model'} answers "
                                   "it when this reply ends" if other
                              else "queued — sent when this reply ends")
    # Beside what a page proposed goes nothing of the operator's: his edits, comments and feedback wait for his message.
    notices = [] if page else doc_comments.take_notices(name)
    deck_notices, taken = [], {}
    try:
        if not page:
            deck_notices, taken = deck_history.take_notices(name)
        waiting = "" if page else doc_comments.waiting(name, exclude=mid)
        with _lock(cid):                               # the relay's last save takes it too: the chat's state is the truth
            chat = load(cid)
            chat["login"] = login
            if mid:
                chat["mids"] = ((chat.get("mids") or []) + [mid])[-MIDS_KEPT:]
            edits, paths, deleted = ("", [], []) if page else _take_edits(chat)
            if edits:
                turn["content"] = (turn["content"] + "\n\n" + edits).strip()
                if paths:
                    turn["edits"] = paths
                if deleted:
                    turn["deleted"] = deleted
            if notices:
                turn["content"] += "\n\n" + "\n\n".join(notices)
            _deck_notices(turn, deck_notices, taken)
            if waiting:
                turn["content"] += "\n\n" + waiting
            if not any(t["role"] == "user" for t in chat["turns"]):
                turn["content"] += "\n\n" + DOCS_NOTE
            if went_on := ({"said": "", "began": began} if began else _goes_on(chat, turn)):
                turn["went_on"] = went_on
            if chat["state"] == "replying":
                turn.update(_on_model([chat["reply"]]))      # the running reply's: it answers this too
                manner_note = (spoken_manner.lines(turn["manner"])
                               if voice and turn.get("manner") and voices.hears_manner(name) else "")
                status, body = _post(chat, "interject", {"model": name, "messages": _api_messages(chat) + [
                    {"role": "user", "content": turn["content"]}],
                    "surface": turn["surface"],
                    **({"voice": True} if voice else {}),
                    **({"manner": manner_note} if manner_note else {})})
                if status not in (202, 409):
                    raise Refused(body.get("error", {}).get("message") or f"API HTTP {status}")
                turn["interjected"] = True
                if status == 409:
                    # Refused (the reply was ending, or the API had not registered it yet): the reply never hears it, and
                    # the API's heard count never covers it — _finish keeps it apart from the accepted ones (#16)
                    turn["refused"] = True
                elif voice:
                    chat["reply"]["voiced"] = True       # a typed reply that hears speech: asked_aloud
                chat["turns"].append(turn)
                if not comment:
                    chat.pop("model_once", None)             # the same model as the reply's, or it had waited for its own
                # Counted as sent either way: one the API took but the reply did not hear in time, or one it refused, is
                # answered by a reply of its own when this one ends.
                chat["reply"]["interjections"] = chat["reply"].get("interjections", 0) + 1
                save(chat)
                if voice:
                    _renew_talk(cid)
                return chat, (f"{name} reads it at its next step" if status == 202 else
                              f"{name} was just finishing: it answers this next")
            if picked:
                turn["model"] = picked
            if not comment:
                chat.pop("model_once", None)
            if not page:
                _take_feedback(chat, turn)
            chat["turns"].append(turn)
            last_answer = max((i for i, t in enumerate(chat["turns"]) if t["role"] == "assistant"), default=-1)
            asked = [k for k in range(last_answer + 1, len(chat["turns"]))
                     if chat["turns"][k]["role"] == "user" and not chat["turns"][k].get("interjected")
                     and not chat["turns"][k].get("retried")]
            chat["state"], chat["reply"] = "replying", {"started": _now(), "activity": [], "answer": "", "interjections": 0,
                                                        **_before(name),
                                                        **_reply_comments([chat["turns"][k] for k in asked]),
                                                        "asked": asked,     # what Retry sends again if it fails (#16)
                                                        **({"model": picked} if picked else {}),
                                                        "turn_start": len(chat["turns"])}
            save(chat)
            if voice:
                _renew_talk(cid)
        _start(cid)
        return chat, f"sent to {name}"
    except BaseException:
        doc_comments.put_back_notices(name, notices)
        deck_history.put_back_notices(name, taken)
        raise


class AlreadyOpened(Exception):
    """opening() asked again once the opening was sent: nothing is asked twice; `chat` is Main, with that opening."""

    def __init__(self, chat: dict):
        super().__init__(f"{chat['instance']} was asked for its welcome already")
        self.chat = chat


class AlreadyAnswered(AlreadyOpened):
    """opening() asked again once the operator has written in Main after the opening: the welcome is in the chat."""

    def __init__(self, chat: dict):
        super().__init__(chat)
        self.args = (f"{chat['instance']}'s welcome is already in your chat, and you have answered it",)


def opening(name: str, login: str, text: str) -> dict:
    """A new instance's opening: setup asks it for its welcome in Main (from_chat), as a user turn the operator never
    sees (`hidden`: no feed, title, excerpt or count shows it; the instance reads it as any message, with the docs
    note of a conversation's first message). Its reply is the first thing in Main. Asked again once its opening was
    sent: AlreadyOpened (never a second opening) while the operator has not written since, AlreadyAnswered once they
    have; refused when Main has a conversation that did not start with the opening: only a new instance opens.
    Returns the chat."""
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise Refused("an empty opening is not sent")
    if len(text) > MAX_TEXT:
        raise Refused(f"an opening is at most {MAX_TEXT} characters ({len(text)})")
    with _inst_lock(name):
        chat = from_chat(name, login, create=True)
        with _lock(chat["id"]):
            chat = load(chat["id"])
            if chat["turns"] and chat["turns"][0].get("role") == "user" and chat["turns"][0].get("hidden"):
                if any(t.get("role") == "user" and not t.get("hidden") for t in chat["turns"]) or chat.get("queued"):
                    raise AlreadyAnswered(chat)    # the operator has written in it since: the welcome is behind them
                raise AlreadyOpened(chat)          # asked before (the app's Try again after it lost the answer)
            if chat["turns"] or chat.get("queued") or chat["state"] == "replying":
                raise Refused(f"{name} has a conversation already: the opening is only for a new instance")
            chat["login"] = login
            _ask_opening(chat, text + "\n\n" + DOCS_NOTE)
            save(chat)
        _start(chat["id"])
    log(f"web: {login or 'operator'} opened {name}'s conversation (its welcome)")
    return chat


def _ask_opening(chat: dict, content: str) -> None:
    """The hidden opening turn, and the chat replying to it (the caller saves it, then starts the relay)."""
    chat["turns"].append({"role": "user", "content": content, "shown": "", "hidden": True, "ts": _now()})
    chat["state"], chat["reply"] = "replying", {"started": _now(), "activity": [], "answer": "", "interjections": 0,
                                                **_before(chat["instance"]), **_reply_comments([]),
                                                **({"model": chat["model"]} if chat.get("model") else {}),
                                                "turn_start": len(chat["turns"])}


def _failed_opening(turns: list[dict], k: int) -> bool:
    """Turn `k` is a failed reply to the hidden opening, not stopped and not already retried."""
    if not 0 < k < len(turns):
        return False
    failed_try, asked = turns[k], turns[k - 1]
    return (failed_try.get("role") == "assistant" and bool(failed_try.get("note")) and not failed_try.get("retried")
            and failed_try.get("note_kind") != "stopped" and asked.get("role") == "user" and bool(asked.get("hidden"))
            and not asked.get("retried"))


def _reopen(chat: dict, k: int, text: str, mid: str = "") -> bool:
    """Retry on a failed reply to the opening — only on its explicit intent: `retry_of` naming that failure, with the
    text failure() offered (OPENING_RETRY). The opening is asked again, hidden. As mark_retried, the failed try and the
    opening fold (retried) only when nothing ran (note_retry); when actions may have run, failure() made the client
    ask first (confirm), and the failed try stays, in view and in the conversation. False when `k` names no failed
    opening: the message is sent as typed, as any other. Refused for an earlier failure's Retry, once the operator or
    a later turn has come since."""
    turns = chat.get("turns") or []
    if text.strip() != OPENING_RETRY or not _failed_opening(turns, k):
        return False
    if k != len(turns) - 1:
        raise Refused("you have written to it since: the welcome is not asked for again")
    if turns[k].get("note_retry"):
        turns[k]["retried"] = turns[k - 1]["retried"] = True
    if mid:                                       # the client's "sending" copy has arrived (sent_mids)
        chat["mids"] = ((chat.get("mids") or []) + [mid])[-MIDS_KEPT:]
    _ask_opening(chat, turns[k - 1]["content"])
    return True


def stop(cid: str) -> str:
    return stop_reply(cid)[0]


def stop_reply(cid: str) -> tuple[str, str]:
    """Stop the running reply: (what to say, the reply's id as its stream events name it). A voice session that stops
    a reply it has not heard a word of yet learns from the id which stream to leave unspoken."""
    relay = _relays.get(cid)
    if not relay:
        raise Refused("no reply is running")
    relay.stop()
    return "stopping the reply", relay.id


def end(cid: str, if_empty: bool = False, why: str = "") -> str:
    """Archive the thread: it leaves the open ones, its write-up is requested, and it stays readable (reopen).
    `if_empty`: only while it is still empty (NotEmpty otherwise): a client that skipped its confirmation because the
    thread looked empty never ends a conversation that began since it looked. `why`: what archived it when the
    operator did not ("meeting", "reminder"), said on its page."""
    chat = load(cid)
    if not chat:
        raise Refused("this chat is already over")
    if is_from(chat):            # From is not a topic that closes: its talks are written up when idle, as any
        raise Refused("From never ends")
    with _inst_lock(chat["instance"]):
        return _end(cid, if_empty, why)


def reopen(name: str, cid: str) -> str:
    """Take an archived thread back among the open ones, to go on with it: every message is still its own, so its next
    reply reads the whole conversation, as after any quiet spell. What archived it by itself does not again: those
    remember the threads they closed (event_threads, reminder_threads)."""
    with _cowork_lock, _inst_lock(name):
        chat = load(cid)
        if not chat or chat.get("instance") != name:
            raise Refused("no such thread")
        for field, what in (("cowork", "that day's Co-work"), ("artifact", "that artifact")):
            if chat.get(field) and (now := next((c for c in _all_chats(name) if c.get(field) == chat[field]
                                                 and c["id"] != cid and c.get("state") != "ended"), None)):
                raise Refused(f"{what} goes on in «{title(now)}»: archive that thread first")
        with _lock(cid):
            chat = load(cid)
            if chat.get("state") != "ended":
                return "already open"
            chat["state"], chat["reopened"] = "idle", _now()
            chat.setdefault("first_ended", chat.get("ended"))      # what bounds its legacy rows (sent_during)
            chat.pop("ended", None)
            chat.pop("ended_why", None)
            save(chat)
    log(f"web: chat {cid} with {name} reopened by the operator")
    return "reopened: go on where you left off"


def _end_at_api(chat: dict) -> tuple[int, dict]:
    # A thread without a login has never opened a conversation at the API.
    if not chat.get("login"):
        return 404, {"error": {"type": "not_found"}}
    return _post(chat, "end", {"model": chat["instance"]})


def _end(cid: str, if_empty: bool = False, why: str = "") -> str:
    chat = load(cid)                                # again, under the lock: a message may have come meanwhile
    if not chat or chat.get("state") == "ended":
        raise Refused("this chat is already over")
    if if_empty and not empty(chat["instance"], chat):
        raise NotEmpty("this thread has messages now: close it again to confirm")
    if replying(cid) or chat.get("state") == "replying":
        raise Refused("it is still replying: stop the reply first")
    status, body = _end_at_api(chat)
    err = body.get("error") or {}
    if status == 404 and err.get("type") != "not_found":   # "no route": an API older than the web UI
        raise Refused("the running API is older than the web UI and cannot end a conversation: restart it "
                      "(shaft api on); until then it is written up after SHAFT_IDLE_MINUTES of silence")
    if status not in (202, 404):                    # 404 not_found: idle already closed it and scheduled a write-up
        raise Refused(err.get("message") or f"API HTTP {status}")
    with _lock(cid):
        chat = load(cid)
        if chat.get("state") == "replying":         # a reply of its own began meanwhile (a message heard too late)
            raise Refused("a reply began meanwhile: it is written up when that reply ends and the chat is quiet")
        _deliver_pending_feedback(chat)
        with _locks_lock:
            _warm_requests[chat["id"]] = (object(), (_warm_requests.get(chat["id"]) or (None, False))[1])
        chat["state"], chat["ended"] = "ended", _now()
        if why:
            chat["ended_why"] = why
        save(chat)
    log(f"web: chat {cid} with {chat['instance']} archived by " + (f"its {why}" if why else "the operator"))
    return "archived: journal write-up requested" if status == 202 else "archived"


def clear(name: str, cid: str) -> str:
    """Clear a conversation — Main ("from") or an open thread — so it starts fresh where it is: the conversation so far
    is over for the instance (ended at the API, which requests its journal write-up), the next reply's request carries
    only what comes after (_dialogue's `fresh`), and its feed starts at a "cleared" line, what came before behind "Show
    the N earlier messages". Active cards close. Earlier messages remain in read_thread and the transcripts.
    Clear requires an idle chat with messages since the last clear or an active card."""
    from . import pinned_cards
    with _inst_lock(name):
        chat = thread_of(name, cid, writing=False)
        if chat.get("state") == "ended":
            raise Refused("that thread has ended: reopen it from Archived threads first")
        if replying(chat["id"]) or chat.get("state") == "replying":
            raise Refused("it is still replying: stop the reply first")
        model = build(name, chat, sent_during(name, chat), whole=True)
        if not model["can_clear"]:
            raise Refused("there is nothing to clear")
        status, body = _end_at_api(chat)
        err = body.get("error") or {}
        if status == 404 and err.get("type") != "not_found":   # "no route": an API older than the web UI
            raise Refused("the running API is older than the web UI and cannot end a conversation: restart it "
                          "(shaft api on)")
        if status not in (202, 404):                # 404 not_found: no conversation open at the API (idle wrote it up)
            raise Refused(err.get("message") or f"API HTTP {status}")
        with _lock(chat["id"]):
            c = load(chat["id"])
            if c.get("state") == "replying":        # a reply began meanwhile (a message heard too late)
                raise Refused("a reply began meanwhile: clear it once that reply ends")
            pinned_cards.close_all(name, c["id"], "clear")
            _deliver_pending_feedback(c)
            at = _now()
            same = [m["file"] for m in sent_during(name, c) if m.get("ts") == at and m.get("file")]
            with _locks_lock:
                _warm_requests[c["id"]] = (object(), (_warm_requests.get(c["id"]) or (None, False))[1])
            c.setdefault("clears", []).append({"at": at, "turn": len(c.get("turns") or []),
                                               **({"same": same} if same else {})})
            save(c)
    log(f"web: chat {chat['id']} with {name} cleared by the operator")
    return "cleared" + (": journal write-up requested" if status == 202 else "") + \
        " · it starts fresh; what came before is under Show earlier messages"


def parse_multipart(content_type: str, body: bytes, *, keep_empty: bool = False) -> tuple[dict, list[tuple[str, bytes]]]:
    """(text fields, [(file name, bytes)]) of a multipart/form-data body."""
    fields, files, _ = multipart_parts(content_type, body, keep_empty=keep_empty)
    return fields, files


def multipart_parts(content_type: str, body: bytes, *, keep_empty: bool = False,
                    ) -> tuple[dict, list[tuple[str, bytes]], dict[int, int]]:
    """Also map original file part indices to stored indices. Empty files have no stored index."""
    from email.parser import BytesParser
    from email.policy import HTTP
    msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
    if not msg.is_multipart():
        raise Refused("expected a multipart form")
    fields, files, indices = {}, [], {}
    index = 0
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        data = part.get_payload(decode=True) or b""
        if filename or (keep_empty and filename is not None):
            if data or keep_empty:
                indices[index] = len(files)
                files.append((filename, data))
            index += 1
        elif name:
            fields[name] = data.decode(errors="replace")
    return fields, files, indices

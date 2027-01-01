"""Telegram: talk with each instance from your phone, and get its messages to you there.

One bot per instance (its token in .env as TELEGRAM_TOKEN_<NAME>, `shaft telegram token <name>`), and ONE paired
Telegram account for all of them: `shaft telegram pair` prints a one-time code, you send `/pair <code>` to any
of the bots from your account, and from then on every bot answers that account only — anyone else is ignored
and logged; pairing again needs `shaft telegram unpair` in your terminal.

- You → instance: a message to its bot is a turn of a live conversation, through SHAFT's own API (the same path
  as any API client: a running cycle is paused only while the reply is written, the conversation is written up
  into the journal after SHAFT_IDLE_MINUTES). Replying to one of its messages quotes it — and answers it, if it
  was a question. A message sent while it is still replying joins that reply at its next step (/v1/chat/interject);
  one that arrives too late for it (the answer was already being written) is answered straight after. /new starts a new conversation, /wake starts a cycle now, /status says what it is doing.
- Instance → you: a message an instance sends the operator (send_message to "operator") that is routed to Telegram
  (channel.py: an open Telegram conversation, the instance's setting, or where you last wrote to it) arrives from its
  bot, read from the supervisor's message log (.supervisor/messages.jsonl, `alert`). No daily limit (the operator).
- Full text both ways (the operator accepted that Telegram's servers see it: bot chats are not end-to-end encrypted).
- Nothing listens for Telegram: the service long-polls getUpdates, so no port is opened and no webhook, tunnel
  or Funnel is needed. Tokens stay in the supervisor's .env and never reach an instance or a log line.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import http.client
import html
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path

from . import core
from .core import IDLE_MINUTES, NETWORK_ERRORS, SUP_DIR, instance_names, knob, log, secrets_env, set_secret_env
from .core import say as core_say

API_BASE, _ = knob(   # tests point it at a fake
    "SHAFT_TELEGRAM_API", "https://api.telegram.org", str, "the Telegram Bot API endpoint", group="Ports and paths",
    services=("telegram",), web=False)
POLL_S = 30                      # long-poll timeout
STATE = "telegram.json"          # pairing, update offsets, updates not handled yet, the outbound cursor, questions
BACKUP = STATE + ".bak"
READ_RETRY_S = (0.05, 0.2, 0.5)
PAIR_MINUTES = 10
MAX_TEXT = 4000                  # Telegram's limit is 4,096 characters per message, after formatting
CHUNK = 3000                     # Markdown per message, before formatting (tags and escapes add some)
_lock = threading.RLock()
_edit_depth = 0


# -- state ------------------------------------------------------------------------------------------------
def _path() -> Path:
    return SUP_DIR / STATE


class StateUnreadable(OSError):
    """Telegram state cannot be read safely now."""


def _state_log(message: str) -> None:
    try:
        log(message)
    except OSError:     # an exhausted descriptor table can also stop the log from opening
        with contextlib.suppress(OSError):
            print(message, file=sys.stderr)


@contextlib.contextmanager
def editing_lock():
    """Serialize state edits across processes, including nested load recovery and save inside update."""
    global _edit_depth
    with _lock:
        with contextlib.ExitStack() as stack:
            if not _edit_depth:
                SUP_DIR.mkdir(exist_ok=True)
                lock = stack.enter_context((SUP_DIR / "telegram.lock").open("a"))
                fcntl.flock(lock, fcntl.LOCK_EX)
            _edit_depth += 1
            try:
                yield
            finally:
                _edit_depth -= 1


def _read(path: Path, waits: tuple = ()) -> bytes:
    for delay in (*waits, None):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError as e:
            if delay is None:
                raise StateUnreadable(f"{path}: {e}") from e
            time.sleep(delay)


def _object(data: bytes) -> dict:
    st = json.loads(data.decode("utf-8"))
    if not isinstance(st, dict):
        raise ValueError("state is not a JSON object")
    return st


def load() -> dict:
    with _lock:
        try:
            return _object(_read(_path(), READ_RETRY_S))
        except FileNotFoundError:
            try:
                (SUP_DIR / BACKUP).stat()
            except FileNotFoundError:
                return {}
            except OSError as e:
                raise StateUnreadable(f"{SUP_DIR / BACKUP}: {e}") from e
        except ValueError:
            pass
        return _recover()


@contextlib.contextmanager
def _written(data: bytes, path: Path):
    """Yield a complete private file on the same filesystem, ready to publish."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        yield name
    finally:
        Path(name).unlink(missing_ok=True)


def save(st: dict) -> None:
    data = json.dumps(st, indent=1).encode("utf-8")
    with editing_lock():
        # Publish the backup first so recovery cannot roll back a completed save.
        for path in (SUP_DIR / BACKUP, _path()):
            with _written(data, path) as tmp:
                os.replace(tmp, path)


def _keep_damaged(data: bytes, path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        with _written(data, path) as tmp:
            for attempt in count():
                suffix = f"-{attempt}" if attempt else ""
                kept = path.with_name(f"{path.name}.damaged-{stamp}{suffix}")
                try:
                    os.link(tmp, kept)    # publish without overwriting an earlier copy
                except FileExistsError:
                    continue
                return kept
    except OSError as e:
        raise StateUnreadable(f"{path}: could not keep a damaged copy: {e}") from e


def _recover() -> dict:
    with editing_lock():
        path, backup = _path(), SUP_DIR / BACKUP
        damaged = damaged_backup = None
        try:
            damaged = _read(path)
            return _object(damaged)      # another process may have repaired it while we waited for the lock
        except (FileNotFoundError, ValueError) as e:
            why = str(e)
        try:
            damaged_backup = _read(backup)
            st = _object(damaged_backup)
            damaged_backup = None
            result = "restored from its last save"
        except (FileNotFoundError, ValueError) as e:
            if damaged is None and isinstance(e, FileNotFoundError):
                return {}
            st = {}
            result = f"could not use {backup} ({e}), started empty. "
            result += "Messages not answered yet are only in what is kept. The bots answer nobody until " \
                      "`shaft telegram pair`"
        kept = " and ".join(str(_keep_damaged(data, p)) for data, p in ((damaged, path), (damaged_backup, backup))
                            if data is not None)
        save(st)
        _state_log(f"telegram: FAILED to read {path} ({why}); {result}"
                   + (f"; damaged, kept as {kept}" if kept else ""))
        return st


def update(fn) -> dict:
    with editing_lock():
        st = load()
        fn(st)
        save(st)
        return st


def token_key(name: str) -> str:
    return "TELEGRAM_TOKEN_" + name.upper().replace("-", "_")


def tokens() -> dict[str, str]:
    """{instance: bot token} for the instances that have a bot."""
    env = secrets_env()
    return {n: env[token_key(n)] for n in instance_names() if env.get(token_key(n))}


# -- the Bot API ----------------------------------------------------------------------------------------------
class TelegramError(Exception):
    code: int | None = None   # Telegram's HTTP status, when it answered one
    sent: tuple = ()          # the parts of a long text already out when this one failed (send)


# A message Telegram would not take now (a network error, 429, 5xx) is tried again after each of these waits, then left
# pending for the next start; one it refuses for good (400 chat not found, 403 the bot was blocked) is not.
SEND_RETRY_S = (2, 10, 60, 300)
RESTART_RETRY_S = 3
RESTART_RETRY_LIMIT_S = 180


def permanent(e: TelegramError) -> bool:
    return e.code in (400, 403)


def _multipart(fields: dict, files: dict[str, tuple[str, bytes]]) -> tuple[bytes, str]:
    boundary = "shaft" + secrets.token_hex(12)
    out = []
    for k, v in fields.items():
        v = v if isinstance(v, str) else json.dumps(v)
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (name, data) in files.items():
        safe = name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{safe}"\r\n'
                   f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def call(token: str, method: str, http_timeout: float = 15, files: dict | None = None, **params) -> object:
    """One Bot API call (with `files`, an upload). Errors never carry the token (it is part of the URL)."""
    if files:
        data, ctype = _multipart(params, files)
    else:
        data, ctype = json.dumps(params).encode(), "application/json"
    req = urllib.request.Request(f"{API_BASE}/bot{token}/{method}", data=data, headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=http_timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            desc = json.load(e).get("description", "")
        except ValueError:
            desc = ""
        err = TelegramError(f"{method}: HTTP {e.code} {desc}".strip())
        err.code = e.code
        raise err from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise TelegramError(f"{method}: {type(e).__name__}: {str(e).replace(token, '<token>')}") from None
    if not data.get("ok"):
        raise TelegramError(f"{method}: {data.get('description', 'not ok')}")
    return data.get("result")


def send(token: str, chat_id: int, text: str, reply_to: int | None = None) -> list[int]:
    """Send Markdown as Telegram's HTML formatting, split into messages first (so no tag is ever cut); a part
    Telegram refuses to parse is sent again as plain text rather than lost. Returns the message ids."""
    ids = []

    def deliver(**params) -> None:
        try:
            ids.append(call(token, "sendMessage", **params)["message_id"])
        except (TelegramError, *NETWORK_ERRORS) as e:
            e.sent = tuple(ids)
            raise

    for k, part in enumerate(split_markdown(text.strip() or "(empty)")):
        params = {"chat_id": chat_id}
        if reply_to and k == 0:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        try:
            try:
                formatted = to_html(part)
            except Exception as e:   # a text it cannot format still goes out, or it would be tried again for ever
                raise TelegramError(f"could not parse its Markdown ({type(e).__name__}: {e})") from e
            if len(formatted) > MAX_TEXT:
                raise TelegramError("formatted text too long")
            deliver(text=formatted, parse_mode="HTML", link_preview_options={"is_disabled": True}, **params)
        except TelegramError as e:
            if "parse" not in str(e).lower() and "too long" not in str(e):
                raise
            _state_log(f"telegram: sent as plain text ({e})")
            deliver(text=part[:MAX_TEXT], **params)
    return ids


PHOTO_TYPES = {".jpg", ".jpeg", ".png", ".webp"}
PHOTO_MAX = 10 * 1024 * 1024


def send_file(token: str, chat_id: int, name: str, data: bytes, reply_to: int | None = None) -> int:
    """An attachment: a picture as a photo (shown inline), anything else as a document."""
    photo = Path(name).suffix.lower() in PHOTO_TYPES and len(data) <= PHOTO_MAX
    params = {"chat_id": chat_id}
    if reply_to:
        params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    field, method = ("photo", "sendPhoto") if photo else ("document", "sendDocument")
    return call(token, method, http_timeout=120, files={field: (name, data)}, **params)["message_id"]


def download(token: str, file_id: str) -> bytes:
    """A file the operator sent: getFile, then the file itself (Telegram lets a bot download up to 20 MB)."""
    from .messages import ATTACH_MAX_BYTES
    path = call(token, "getFile", file_id=file_id)["file_path"]
    try:
        with urllib.request.urlopen(f"{API_BASE}/file/bot{token}/{path}", timeout=120) as r:
            return r.read(ATTACH_MAX_BYTES + 1)          # one byte over the limit is enough to refuse it
    except NETWORK_ERRORS as e:
        raise TelegramError(f"download: {type(e).__name__}: {str(e).replace(token, '<token>')}") from None


def incoming_files(msg: dict) -> list[tuple[str, str]]:
    """(file_id, file name) of what a Telegram message carries: a document, the largest size of a photo, audio,
    a voice note, a video."""
    out = []
    mid = msg.get("message_id")
    if msg.get("document"):
        d = msg["document"]
        out.append((d["file_id"], d.get("file_name") or f"document-{mid}"))
    if msg.get("photo"):
        out.append((msg["photo"][-1]["file_id"], f"photo-{mid}.jpg"))
    for kind, ext in (("audio", ".mp3"), ("voice", ".ogg"), ("video", ".mp4"), ("animation", ".mp4")):
        if msg.get(kind):
            f = msg[kind]
            out.append((f["file_id"], f.get("file_name") or f"{kind}-{mid}{ext}"))
    return out


# -- Markdown → Telegram HTML ----------------------------------------------------------------------------------
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([^\s`~]*)(?:[ \t]+[^\r\n]*)?[ \t]*$")
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_INLINE_LITERAL = re.compile(r"\\([!-/:-@\[-`{-~])|(?<!`)(`+)(.+?)(?<!`)\2(?!`)")


def _closes(line: str, fence: str) -> bool:
    close = line.strip(" \t")
    return len(close) >= len(fence) and not close.strip(fence[0])


def split_markdown(md: str, limit: int = CHUNK) -> list[str]:
    """Close and reopen the same code block when a message ends inside it."""
    parts, cur, size, text = [], [], 0, False
    fence = opening = ""
    for line in md.replace("\r\n", "\n").split("\n"):
        if fence and _closes(line, fence):
            cur.append(line)
            fence = opening = ""
            continue
        if not fence and (start := FENCE.match(line)):
            fence, opening = start[1], start[1] + start[2]
            cur.append(line)
            continue
        # Fences are not part of Telegram's displayed text, even when the delimiter is very long.
        for piece in [line[i:i + limit] for i in range(0, len(line), limit)] or [""]:
            # A part of blank lines alone would be an empty message: they go with the text that follows.
            if text and size + len(piece) > limit:
                if fence:
                    cur.append(fence)
                parts.append("\n".join(cur).strip("\n"))
                cur, size, text = ([opening] if fence else []), 0, False
            cur.append(piece)
            text = text or bool(piece.strip())
            size += len(piece) + 1
    if cur:
        parts.append("\n".join(cur).strip("\n"))
    return [p for p in parts if p.strip()] or ["(empty)"]


def _inline(text: str) -> str:
    """One line's Markdown, with escapes taking precedence outside code spans."""
    kept = []
    mark = "\x00"
    while mark in text:
        mark += "\x00"

    def literal(m):
        fragment = html.escape(m[1] if m[1] is not None else m[3], quote=False)
        kept.append(fragment if m[1] is not None else f"<code>{fragment}</code>")
        return f"{mark}{len(kept) - 1}{mark}"

    s = html.escape(_INLINE_LITERAL.sub(literal, text), quote=False)
    s = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s\x00]+)\)",
               lambda m: f'<a href="{m.group(2).replace(chr(34), "%22")}">{m.group(1)}</a>', s)
    s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<b>\1</b>", s)
    s = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", s)
    s = re.sub(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])", r"<i>\1</i>", s)
    s = re.sub(r"(?<![\w])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w])", r"<i>\1</i>", s)
    return re.sub(re.escape(mark) + r"(\d+)" + re.escape(mark), lambda m: kept[int(m[1])], s)


def _table(rows: list[str]) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows if not TABLE_SEP.match(r)]
    if not cells:                                     # separators alone: nothing to align
        return html.escape("\n".join(rows), quote=False)
    widths = [max(len(r[i]) if i < len(r) else 0 for r in cells) for i in range(max(map(len, cells)))]
    lines = ["  ".join((r[i] if i < len(r) else "").ljust(widths[i]) for i in range(len(widths))).rstrip()
             for r in cells]
    return "<pre>" + html.escape("\n".join(lines), quote=False) + "</pre>"


def to_html(md: str) -> str:
    """Markdown as Telegram's HTML subset: headings bold, lists with bullets, quotes, code blocks, tables
    as aligned monospace. Anything else passes through as escaped text."""
    out, lines, i = [], md.replace("\r\n", "\n").split("\n"), 0
    while i < len(lines):
        line = lines[i]
        if (m := FENCE.match(line)):
            lang, body, i = m.group(2), [], i + 1
            while i < len(lines) and not _closes(lines[i], m[1]):
                body.append(lines[i])
                i += 1
            i += 1                                    # the closing fence (or the end)
            cls = f' class="language-{html.escape(lang)}"' if lang and lang != "literal" else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(body), quote=False)}</code></pre>")
            continue
        if line.lstrip().startswith("|") and i + 1 < len(lines) and TABLE_SEP.match(lines[i + 1]):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.append(_table(rows))
            continue
        if line.lstrip().startswith(">"):
            quote = []
            while i < len(lines) and lines[i].lstrip().startswith(">"):
                quote.append(_inline(lines[i].lstrip()[1:].lstrip()))
                i += 1
            out.append("<blockquote>" + "\n".join(quote) + "</blockquote>")
            continue
        if (m := re.match(r"^#{1,6}\s+(.*)$", line)):
            out.append(f"<b>{_inline(m.group(1).strip().rstrip('#').strip())}</b>")
        elif re.match(r"^\s*([-*_])(\s*\1){2,}\s*$", line):
            out.append("──────────")
        elif (m := re.match(r"^(\s*)[-*+]\s+(\[[ xX]\]\s+)?(.*)$", line)):
            box = {"[ ]": "☐ ", "[x]": "☑ "}.get((m.group(2) or "").strip().lower(), "")
            out.append(f"{'  ' * (len(m.group(1)) // 2)}• {box}{_inline(m.group(3))}")
        else:
            out.append(_inline(line))
        i += 1
    return "\n".join(out)


# -- pairing ----------------------------------------------------------------------------------------------------
def _digest(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def new_pairing_code() -> str:
    st = load()
    if st.get("paired"):
        who = st['paired'].get('username') or st['paired']['user_id']
        raise TelegramError(core_say(f"already paired with {who}; `shaft telegram unpair` first",
                                     f"Telegram is already paired with {who}: every SHAFT bot answers that account."))
    code = secrets.token_hex(4).upper()
    update(lambda s: s.update(pairing={"digest": _digest(code),
                                       "until": (datetime.now() + timedelta(minutes=PAIR_MINUTES)).isoformat()}))
    log("telegram: pairing code issued")
    return code


def try_pair(user: dict, code: str) -> str:
    """/pair <code> from a private chat: pairs this account if no account is paired and the code is right."""
    st = load()
    if st.get("paired"):
        return ""                                   # never says anything to an unpaired account
    p = st.get("pairing") or {}
    if not p or datetime.fromisoformat(p["until"]) < datetime.now() or \
            not secrets.compare_digest(p["digest"], _digest(code)):
        log(f"telegram: wrong or expired pairing code from user {user.get('id')}")
        return ""
    update(lambda s: (s.update(paired={"user_id": user["id"], "username": user.get("username", ""),
                                       "paired_at": datetime.now().isoformat(timespec="seconds")}),
                      s.pop("pairing", None)))
    log(f"telegram: paired with user {user['id']} ({user.get('username', '')})")
    return "Paired. From now on only this account can talk to SHAFT's bots."


def paired_id() -> int | None:
    return (load().get("paired") or {}).get("user_id")


def reachable(name: str) -> str:
    """'@its_bot' when the operator can be reached on Telegram through this instance's bot: a token, a known bot name,
    a paired account and the service running; '' otherwise. Instances are told this in send_message."""
    from .version import service
    st = load()
    bot = (st.get("bots") or {}).get(name, "")
    if not (bot and st.get("paired") and token_key(name) in secrets_env() and service("telegram", stale=False)):
        return ""
    return f"@{bot}"


def remember_bot(name: str, username: str) -> None:
    update(lambda s: s.setdefault("bots", {}).__setitem__(name, username))


# -- you → instance ---------------------------------------------------------------------------------------------
class _APIConnectionError(TelegramError):
    """The API connection was refused or dropped before returning an answer."""


def _restart_refusal(error: TelegramError, retrying: bool) -> bool:
    if core.RESTARTING_SAID in str(error):
        return True
    if isinstance(error, _APIConnectionError):
        if retrying:
            return True
        try:
            with core.admitting():
                pass
        except core.Restarting:
            return True
    return False


class Chat:
    """One instance's conversation over its bot: the history the API needs, and its message ids."""

    def __init__(self, name: str, token: str):
        self.name, self.token = name, token
        self.history: list[dict] = []
        self.stop = threading.Event()               # the bot stopping, separate from the typing indicator
        self.placed = threading.Event()             # the dispatched update has its place in the conversation
        self.last = 0.0
        self.mu = threading.Lock()                   # the history and the in-flight list; never held for a reply
        self.inflight: list[str] | None = None       # while a reply runs (one at a time): messages sent to it, in order
        self.inflight_ids: list[int | None] = []     # their updates: done once a reply heard or answered them (_ack)
        self.submitted = 0                           # prefix of inflight submitted to the current API attempt
        self.accepting = False                       # only while an attempt can take interjections in order
        self.key: int | None = None                  # the update whose request is running (its request id)
        self.owner: object | None = None             # the worker that owns inflight and key: only it clears them

    def reset_if_idle(self) -> None:
        if self.history and time.time() - self.last > IDLE_MINUTES * 60:
            self.history = []                        # the API has written that conversation up: a new one starts

    def handle(self, msg: dict, update_id: int | None = None) -> str | None:
        """Answer one message. "joined" when it joined the reply already running (that reply's thread marks its update
        done once the message is heard or answered), "pending" when its answer could not be delivered yet (it stays
        pending: the next start delivers it); None when it is done."""
        chat_id = msg["chat"]["id"]
        text = (msg.get("text") or msg.get("caption") or "").strip()
        files = incoming_files(msg)
        if not text and not files:
            send(self.token, chat_id, "I can take text and files, not this kind of message.", msg["message_id"])
            return
        if files:
            try:
                text = (text or "(no text, only files)") + self.receive(files)
            except TelegramError as e:
                send(self.token, chat_id, f"(could not receive your file: {e})", msg["message_id"])
                return
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        if cmd in ("/start", "/help"):
            send(self.token, chat_id, f"I am {self.name}. Write to me and I answer. /new starts a new conversation, "
                                      "/wake starts a cycle now, /status says what I am doing.")
            return
        if cmd == "/status":
            from .dashboard import instance_state
            i = instance_state(self.name)
            line = f"{i['state']}{' since ' + i['since'] if i['since'] else ''}"
            for k in ("doing", "goal"):
                if i.get(k):
                    line += f"\n{k}: {i[k]}"
            wake = "no timed wakes" if i["next_wake"] == "never" else f"next wake {i['next_wake']}"
            line += f"\n{wake} · today {i['calls_today']} model calls, ${i['usd_today']:.2f}"
            send(self.token, chat_id, line)
            return
        if cmd == "/wake":
            from .autonomy import start_wake
            try:
                send(self.token, chat_id, start_wake(self.name))
            except RuntimeError as e:
                send(self.token, chat_id, f"Not started: {e}")
            return
        if cmd == "/new":
            with self.mu:
                running = self.inflight is not None
                if not running:
                    self.history = []
            send(self.token, chat_id, "I am still replying: send /new once I have answered." if running
                 else "New conversation.")
            return
        if cmd == "/pair":
            return                                   # already paired (an unpaired account never gets here)
        quoted = msg.get("reply_to_message") or {}
        from . import reply_links
        state = load()
        reply_key = f"{self.name}:{quoted.get('message_id')}"
        target = (state.get("replies") or {}).get(reply_key) or (state.get("questions") or {}).get(reply_key)
        reply_links.record(self.name, target, f"telegram:{msg['message_id']}", client="telegram")
        if quoted.get("text"):
            text = "> " + "\n> ".join(quoted["text"].splitlines()) + "\n\n" + text
            answer_question(self.name, quoted.get("message_id"))
        with self.mu:
            if self.inflight is not None:            # a reply is running: this message joins it
                self.inflight.append(text)
                self.inflight_ids.append(update_id)
                if update_id is not None and self.key is not None:
                    _record_join(self.name, self.key, update_id)   # kept with the request it joined: a restart knows
                if not self.accepting:
                    return "joined"
                # Counted before it is sent: the API may take it and its answer be lost. One it never took is the
                # last submitted, so the API's `heard` count stops before it.
                self.submitted += 1
                if update_id is not None and self.key is not None:
                    _record_submission(self.name, self.key, update_id)
                try:                                 # under mu: it can never reach two replies
                    if not interject_api(self.name, [self.history[0], {"role": "user", "content": text}]):
                        self.accepting = False
                        log(f"telegram: {self.name}'s reply had ended; the message is answered next")
                except TelegramError as e:
                    self.accepting = False
                    log(f"telegram: could not add a message to {self.name}'s reply ({e}); it is answered next")
                return "joined"
            self.reset_if_idle()
            self.history.append({"role": "user", "content": text})
            self.last = time.time()
            self.inflight, self.inflight_ids = [], []
            self.key, self.accepting = update_id, False
            token = self.owner = object()
        self.placed.set()
        try:
            delivered = self._converse(chat_id, msg["message_id"], update_id, token)
        except BaseException:
            with self.mu:                            # still ours (not a newer worker's): a message would have joined it
                left = []
                if self.owner is token:
                    left, self.inflight, self.inflight_ids, self.key, self.owner = self.inflight_ids, None, [], None, None
            if any(i is not None for i in left):     # pending still: the next start answers them
                log(f"telegram: {self.name}: the reply FAILED; {len(left)} message(s) sent meanwhile are kept for "
                    "the next start")
            raise
        return None if delivered else "pending"

    def _ack(self, update_ids) -> None:
        for update_id in update_ids:
            if update_id is not None:
                _done(self.name, update_id)

    def _request_id(self, update_id: int | None) -> str:
        """The API's idempotency key for the reply to this update: a replay after a restart is answered from the
        reply the API already gave (api.Answered), never run twice."""
        return f"telegram-{self.name}-{update_id}" if update_id is not None else ""

    def _deliver(self, chat_id: int, text: str, reply_to: int | None = None) -> bool:
        """Send `text`; on a failure Telegram may get over (network, 429, 5xx) again after each SEND_RETRY_S. True when
        sent — or refused for good (400, 403), logged: nothing would deliver it later. False when it is still not
        delivered: the caller keeps its updates pending, and the next start delivers the API's kept answer."""
        for wait in (0, *SEND_RETRY_S):
            time.sleep(wait)
            try:
                send(self.token, chat_id, text, reply_to)
                return True
            except TelegramError as e:
                if permanent(e):
                    log(f"telegram: {self.name}: FAILED to deliver an answer, for good ({e}); not tried again")
                    return True
                why = e
        log(f"telegram: {self.name}: FAILED to deliver an answer ({why}); kept for the next start")
        return False

    def _converse(self, chat_id: int, message_id: int, update_id: int | None = None, token: object = None) -> bool:
        """Reply to the history's last message, and to every message sent meanwhile: those the reply heard go before
        it in the history; the others (too late for it, or an instance whose code does not read them yet) get one
        reply straight after. Only this thread changes the history while the reply runs. Each update is done only once
        it is durably answered — a heard one when the reply that heard it has come back, the others once their own
        reply is sent — never on a failure to deliver (Codex, final review of the integration). Each request carries
        the id of the first update it answers, so the API gives a replay its kept answer, never a second run; the
        updates a request answers and those that joined it are kept with it in the pending state (_requests), so a
        replay marks done exactly the ones its kept answer heard. Returns False when an answer is still to deliver."""
        stop = threading.Event()
        threading.Thread(target=self._typing, args=(chat_id, stop), daemon=True).start()
        batch, mine = [update_id], set()           # the updates the next reply answers; the requests made here
        try:
            while True:
                key = batch[0]
                record = _request(self.name, key) if key is not None else None
                if record and key not in mine:       # a replay after a restart: the request as it was, all of it
                    batch = record["batch"]
                    if record.get("payload"):
                        with self.mu:
                            self.history = [dict(m) for m in record["payload"]]
                with self.mu:                        # sent while the last answer was being delivered: in this one
                    extra, extra_ids = self.inflight or [], self.inflight_ids
                    if extra and key in mine:
                        self.history[-1] = {"role": "user", "content": "\n\n".join(
                            [self.history[-1]["content"], *extra])}
                        batch = batch + [i for i in extra_ids if i is not None]
                        self.inflight, self.inflight_ids = [], []
                    payload = [dict(m) for m in self.history]
                    self.key = key
                    if key is not None:
                        _record_request(self.name, batch, payload)   # the exact request: a replay sends the same
                        mine.add(key)
                try:
                    deadline = None
                    while True:
                        with self.mu:
                            record = _request(self.name, key) if key is not None else None
                            before = list(record["joined"]) if record else []
                            submitted_before = list(record.get("submitted", before)) if record else []
                            waiting = set(map(int, _pending(load(), self.name)))
                            # A kept answer may have heard the previous submissions. A new attempt starts empty,
                            # and must not accept later messages ahead of those still queued for the follow-up.
                            self.submitted = 0
                            self.accepting = not before and not self.inflight
                        try:
                            got_back = ask_api(self.name, payload, request_id=self._request_id(key))
                            break
                        except TelegramError as e:
                            with self.mu:
                                self.accepting = False
                            if not _restart_refusal(e, deadline is not None):
                                raise
                            if self.stop.is_set():
                                return False
                            if deadline is None:
                                deadline = time.monotonic() + RESTART_RETRY_LIMIT_S
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise
                            if self.stop.wait(min(RESTART_RETRY_S, remaining)):
                                return False        # the request and its updates stay pending
                            if time.monotonic() >= deadline:
                                raise
                    reply, heard, replayed = got_back[0], got_back[1], len(got_back) > 2 and bool(got_back[2])
                except TelegramError as e:
                    with self.mu:
                        self.history.pop()
                        lost_ids = self.inflight_ids
                        lost = len(batch) - 1 + len(self.inflight or []) + len(   # all that _ack ends below: the rest
                            [i for i in before if i in waiting and i not in lost_ids])   # of a follow-up, earlier joins
                        self.inflight, self.inflight_ids, self.key, self.owner = None, [], None, None
                    said = self._deliver(chat_id, f"(no answer: {e}" + (f" — nor to the {lost} message(s) you sent "
                                                                          f"meanwhile" if lost else "") + ")",
                                         message_id)
                    if said:                         # said: not answered again after a restart
                        self._ack(batch + lost_ids + before)
                        _drop_request(self.name, key)
                    return said
                with self.mu:
                    self.accepting = False
                    got, ids = self.inflight or [], self.inflight_ids
                    if replayed:                     # the kept answer heard those that joined before the restart
                        heard_ids = submitted_before[:heard]
                        late = [i for i in before if i not in heard_ids and i in waiting and i not in ids]
                        unheard = [(t, i) for t, i in zip(got, ids) if i not in heard_ids]
                        heard_texts = [got[ids.index(i)] if i in ids else _text_of(self.name, i) for i in heard_ids]
                    else:
                        heard = min(heard, self.submitted)
                        late = [i for i in before if i in waiting and i not in ids]   # joined a run never back
                        heard_ids, unheard = ids[:heard], list(zip(got, ids))[heard:]
                        heard_texts = got[:heard]
                    if late:                         # in the order sent, whichever start they joined it in
                        unheard = sorted([(_text_of(self.name, i), i) for i in late] + unheard,
                                         key=lambda m: float("inf") if m[1] is None else m[1])
                    rest, rest_ids = [t for t, _ in unheard], [i for _, i in unheard]
                    self.history += [{"role": "user", "content": t} for t in heard_texts]
                    self.history.append({"role": "assistant", "content": reply})
                    self.last = time.time()
                    if rest:
                        self.history.append({"role": "user", "content": "\n\n".join(rest)})
                    self.inflight = [] if rest else None   # decided with the list: nothing falls between
                    self.inflight_ids = []
                    if not rest:
                        self.owner = None            # let go: a message now starts a new worker
                    follow = [i for i in rest_ids if i is not None]
                    self.key = follow[0] if follow else None   # sent during the delivery: kept with the follow-up
                self._ack(heard_ids)                 # in a reply that came back: a replay of `batch` brings it again
                if follow:                           # before the batch it follows is done: nothing between
                    _record_request(self.name, follow, [dict(m) for m in self.history])
                    mine.add(follow[0])
                if not self._deliver(chat_id, reply):
                    return False                     # pending, with its request: the next start delivers it
                self._ack(batch)
                _drop_request(self.name, key)
                if not rest:
                    return True
                batch = rest_ids
        finally:
            stop.set()
            with self.mu:                            # however it ends, it owns the conversation no more — if it still
                if self.owner is token:              # does: a newer worker's state is the newer worker's (Codex on
                    self.inflight, self.inflight_ids, self.key, self.owner = None, [], None, None   # 8c84f11)
                    self.accepting = False

    def receive(self, files: list[tuple[str, str]]) -> str:
        """Save the operator's files in the instance's attachments/ folder; returns the lines that tell it where."""
        from . import messages
        got = []
        for file_id, name in files:
            data = download(self.token, file_id)
            if len(data) > messages.ATTACH_MAX_BYTES:
                raise TelegramError(f"{name} is larger than {messages.size_text(messages.ATTACH_MAX_BYTES)}")
            got.append((name, data))
        try:
            return messages.from_operator(self.name, got, "telegram")[1]   # the same as the web UI's uploads
        except ValueError as e:
            raise TelegramError(str(e)) from None

    def _typing(self, chat_id: int, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                call(self.token, "sendChatAction", chat_id=chat_id, action="typing")
            except TelegramError:
                pass
            stop.wait(4.5)


def _api(route: str, name: str, messages: list[dict], timeout: float, request_id: str = "") -> dict:
    """POST to SHAFT's own API as the paired operator; its error message is raised as a TelegramError."""
    from . import api
    env = secrets_env()
    key, logins = env.get("SHAFT_API_KEY"), sorted(api.allowed_logins())
    if not key or not logins:
        raise TelegramError("the API is not set up (shaft api on)")
    req = urllib.request.Request(f"http://127.0.0.1:{api.PORT}/v1/chat/{route}",
                                 data=json.dumps({"model": name, "messages": messages}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                                          "Tailscale-User-Login": logins[0], "X-Shaft-Channel": "telegram",
                                          "User-Agent": "Telegram",
                                          **({"X-Shaft-Request-Id": request_id} if request_id else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = TelegramError(json.load(e)["error"]["message"])
        except (ValueError, KeyError):
            err = TelegramError(f"API HTTP {e.code}")
        err.code = e.code
        raise err from None
    except NETWORK_ERRORS as e:
        why = e.reason if isinstance(e, urllib.error.URLError) else e
        error = _APIConnectionError if isinstance(why, (ConnectionError, http.client.IncompleteRead)) else TelegramError
        raise error(f"the API is not reachable ({e}); is it on? shaft api status") from None


def _planned(name: str, detail: str) -> None:
    """Announce a reply plan while the non-streaming Telegram request is still waiting."""
    try:
        owner, token = paired_id(), tokens().get(name)
        if owner is not None and token:
            send(token, owner, f"planned · {detail}")
    except (OSError, TelegramError) as e:
        _state_log(f"telegram: could not announce {name}'s reply plan: {e}")


class Interim:
    """The lines an instance writes before its tools run (api.INTERIM_NOTE), shown while it works: one quiet message
    (no notification), in italics, edited as each line comes, and deleted once the reply ended, CLOSE_AFTER_S later so
    the answer — a message of its own, sent by the bot's worker — is there first. The Bot API calls run on a thread
    of their own, in order: the API's reply never waits on Telegram, and a failed call only costs these lines.
    Closed, it sends and edits nothing more (lines still queued are dropped: never a working line after the answer).
    It writes only to the account paired when it began, and only while that account is still the paired one."""
    CLOSE_AFTER_S = 3.0
    DELETE_TRIES = 3               # a delete Telegram failed is tried again, RETRY_S apart
    RETRY_S = 2.0
    KEEP = 4                       # the newest lines shown, each cut at LINE characters
    LINE = 300

    def __init__(self, name: str):
        import queue
        self.name, self.lines, self.mid, self.closed = name, [], None, threading.Event()
        try:
            self.owner, self.token = paired_id(), tokens().get(name)
        except (OSError, ValueError) as e:
            log(f"telegram: {name}'s working lines not shown: {e}")
            self.owner, self.token = None, None
        self.todo: queue.Queue = queue.Queue()
        threading.Thread(target=self._work, daemon=True, name=f"telegram-interim-{name}").start()

    def add(self, line: str) -> None:
        if not self.closed.is_set():
            self.todo.put(("add", " ".join(line.split())[:self.LINE]))

    def close(self) -> None:
        self.closed.set()
        self.todo.put(("close", ""))

    def _still_paired(self) -> bool:
        try:
            return paired_id() == self.owner
        except (OSError, ValueError):
            return False

    def _work(self) -> None:
        while True:
            op, line = self.todo.get()
            if op == "close":
                return self._delete()
            if self.owner is None or not self.token or self.closed.is_set() or not self._still_paired():
                continue
            self.lines = [*self.lines, line][-self.KEEP:]
            text = "\n".join(f"<i>{html.escape(x, quote=False)}</i>" for x in self.lines)
            try:
                if self.mid is None:
                    self.mid = call(self.token, "sendMessage", chat_id=self.owner, text=text, parse_mode="HTML",
                                    disable_notification=True,
                                    link_preview_options={"is_disabled": True})["message_id"]
                else:
                    call(self.token, "editMessageText", chat_id=self.owner, message_id=self.mid, text=text,
                         parse_mode="HTML", link_preview_options={"is_disabled": True})
            except (TelegramError, KeyError, TypeError) as e:
                log(f"telegram: {self.name}'s working line not shown: {e}")

    def _delete(self) -> None:
        if self.mid is None:
            return
        time.sleep(self.CLOSE_AFTER_S)
        for attempt in range(self.DELETE_TRIES):
            try:
                call(self.token, "deleteMessage", chat_id=self.owner, message_id=self.mid)
                return
            except TelegramError as e:
                if "not found" in str(e).lower():          # gone already (the operator deleted it)
                    return
                if attempt == self.DELETE_TRIES - 1 or (e.code is not None and e.code < 500 and e.code != 429):
                    log(f"telegram: {self.name}'s working lines left in the chat: {e}")
                    return
                time.sleep(self.RETRY_S)


def ask_api(name: str, history: list[dict], request_id: str = "") -> tuple[str, int, bool]:
    """One reply through SHAFT's own API: a sandboxed run, pausing a running cycle only while it replies.
    Returns the reply, how many messages sent to it meanwhile (interject_api) it heard, oldest first, and whether it
    is the answer the API kept for this request id (a replay: no run).
    `request_id`: the API's idempotency key (X-Shaft-Request-Id): asked again, the API gives the same answer."""
    data = _api("completions", name, history, 3600, request_id)
    reply = (data["choices"][0]["message"].get("content") or "").strip() or "(empty answer)"
    return reply, int(data.get("interjections_heard") or 0), bool(data.get("replayed"))


def interject_api(name: str, messages: list[dict]) -> bool:
    """Add the last message to the reply running in this conversation (its first user message says which).
    False when no reply is running there any more."""
    try:
        _api("interject", name, messages, 15)
    except TelegramError as e:
        if getattr(e, "code", None) == 409:
            return False
        raise
    return True


def answer_question(name: str, message_id: int | None) -> None:
    """A reply to the bot message that carried an instance's question answers it in the operator inbox too.
    Not a request for a file: words never answer one."""
    from . import messages
    q = (load().get("questions") or {}).get(f"{name}:{message_id}")
    if not q or messages._asks_file(name, q):
        return
    path = messages.OPERATOR_INBOX / q
    if path.exists():
        messages._archive(path)
        log(f"telegram: {name}'s question {q} answered in Telegram")


def handle_update(name: str, token: str, chat: Chat, upd: dict) -> None:
    msg = upd.get("message")
    if not msg:
        return
    user = msg.get("from") or {}
    if (msg.get("chat") or {}).get("type") != "private":
        log(f"telegram: {name}'s bot ignored a message from a {msg.get('chat', {}).get('type')} chat")
        return
    text = (msg.get("text") or "").strip()
    owner = paired_id()
    if owner is None:
        if text.lower().startswith("/pair "):
            if (said := try_pair(user, text.split(None, 1)[1])):
                send(token, msg["chat"]["id"], said)
        return
    if user.get("id") != owner:
        log(f"telegram: {name}'s bot ignored user {user.get('id')} ({user.get('username', '')}): not the paired account")
        return
    return chat.handle(msg, upd.get("update_id"))


def _replay(name: str, token: str, chat: Chat) -> None:
    _quarantine(name)
    st = load()
    waiting = _pending(st, name)
    for key in [k for k in _requests(st, name) if k not in waiting]:   # delivered just before the stop: over
        _drop_request(name, int(key))
    replays = sorted(waiting.values(), key=lambda u: u["update_id"])
    covered = _covered(st, name)
    # A request that is not the first thing to replay: each replay ends before the next one, and before new messages are
    # taken. Beside an earlier replay that request would join it: its kept answer unused, and the messages kept with it
    # answered after newer ones, or left for the next start.
    one_by_one = any(int(k) != replays[0]["update_id"] for k in _requests(st, name) if k in waiting)
    for upd in replays:
        if one_by_one:                       # what the replay before it answered, or gave up on, is known by now
            # The other reads are before dispatch. Retry this one in place: an earlier replay has ended,
            # but it may have left its update pending for the next service start.
            while not chat.stop.is_set():
                try:
                    now = load()
                    break
                except OSError as e:
                    _state_log(f"telegram: {name}'s bot: {e}")
                    chat.stop.wait(30)
            else:
                return
            if str(upd["update_id"]) not in _pending(now, name):
                continue
            covered = _covered(now, name)
        if upd["update_id"] in covered:
            continue
        _state_log(f"telegram: {name}: update {upd['update_id']} was taken but not answered before the service stopped — "
                   "answering it now")
        worker = _dispatch(name, token, chat, upd)
        if one_by_one:
            worker.join()


def poll(name: str, token: str, stop: threading.Event) -> None:
    chat = Chat(name, token)
    chat.stop = stop
    while not stop.is_set():
        try:
            _replay(name, token, chat)
            break
        except OSError as e:
            _state_log(f"telegram: {name}'s bot: {e}")
            stop.wait(30)
    while not stop.is_set():
        try:
            if name not in instance_names():   # deleted while the service runs: its bot answers no more
                log(f"telegram: {name} no longer exists — its bot stops")
                update(lambda s: [(s.get(k) or {}).pop(name, None) for k in ("pending", "requests", "failures")])
                return
            st = load()
            offset = (st.get("offsets") or {}).get(name, 0)
            updates = call(token, "getUpdates", http_timeout=POLL_S + 15, offset=offset, timeout=POLL_S,
                           allowed_updates=["message"])
            if name not in instance_names():
                continue   # left at the top of the loop, without recording an offset for a deleted instance
            for upd in updates or []:
                if upd["update_id"] < offset or str(upd["update_id"]) in _pending(st, name):
                    continue                             # had already: never handled twice
                _take(name, upd)
                _dispatch(name, token, chat, upd)
        except TelegramError as e:
            log(f"telegram: {name}'s bot: {e}")
            stop.wait(30)
        except OSError as e:
            # An update whose take failed is fetched again because its offset did not move.
            _state_log(f"telegram: {name}'s bot: {e}")
            stop.wait(30)


# An update is taken (the offset that tells Telegram not to send it again moves past it) in the same state write that
# keeps it as pending, and it stays pending until its handler has finished. The offset was saved before a daemon thread
# handled the message, so a restart in between lost it (B11, review of 2026-10-24); now a restart handles it then.
# Handlers stay one thread per update so messages can join a running reply. Poll hands them over in order,
# waiting for each to take its place or finish before dispatching the next.
def _pending(st: dict, name: str) -> dict[str, dict]:
    return (st.get("pending") or {}).get(name) or {}


def _take(name: str, upd: dict) -> None:
    def fn(s: dict) -> None:
        s.setdefault("pending", {}).setdefault(name, {})[str(upd["update_id"])] = upd
        s.setdefault("offsets", {})[name] = upd["update_id"] + 1
    update(fn)


def _done(name: str, update_id: int) -> None:
    def fn(s: dict) -> None:
        mine = (s.get("pending") or {}).get(name)
        if mine is not None:
            mine.pop(str(update_id), None)
            if not mine:
                s["pending"].pop(name)
    update(fn)


# A request's record (Chat._converse): the updates it answers ("batch", its id first) and those that joined it while
# it ran ("joined", in order, and "submitted", the ones accepted by the API), kept until its answer is delivered.
# After a restart only a request's first update is answered again (the API gives its kept answer); the others are
# done or answered with it.
def _requests(st: dict, name: str) -> dict[str, dict]:
    return (st.get("requests") or {}).get(name) or {}


def _covered(st: dict, name: str) -> set[int]:
    """The updates answered with a request whose first update is still pending: not to be replayed on their own."""
    waiting = _pending(st, name)
    return {u for k, r in _requests(st, name).items() if k in waiting for u in r["batch"][1:] + r["joined"]}


def _request(name: str, key: int) -> dict | None:
    return _requests(load(), name).get(str(key))


def _record_request(name: str, batch: list, payload: list[dict] | None = None) -> None:
    """Keep (or update) the request answering `batch`: its updates, and the exact messages sent for it (`payload`:
    the conversation, the combined messages and their attachment lines), so a replay after a restart sends the same
    request — a follow-up for [B, C] was rebuilt from B's update alone (Codex on de2191f). What joined it is kept."""
    ids = [u for u in batch if u is not None]
    if not ids:
        return

    def fn(s: dict) -> None:
        r = s.setdefault("requests", {}).setdefault(name, {}).setdefault(
            str(ids[0]), {"batch": ids, "joined": [], "submitted": []})
        r["batch"] = ids
        r["submitted"] = [u for u in r.get("submitted", r["joined"]) if u not in ids]
        r["joined"] = [u for u in r["joined"] if u not in ids]   # merged into it: now part of what it answers
        if payload is not None:
            r["payload"] = payload
    update(fn)


def _record_join(name: str, key: int, update_id: int) -> None:
    def fn(s: dict) -> None:
        r = s.setdefault("requests", {}).setdefault(name, {}).setdefault(
            str(key), {"batch": [key], "joined": [], "submitted": []})
        r.setdefault("submitted", list(r["joined"]))
        if update_id not in r["joined"]:
            r["joined"].append(update_id)
    update(fn)


def _record_submission(name: str, key: int, update_id: int) -> None:
    def fn(s: dict) -> None:
        submitted = _requests(s, name)[str(key)]["submitted"]
        if update_id not in submitted:
            submitted.append(update_id)
    update(fn)


def _drop_request(name: str, key: int | None) -> None:
    def fn(s: dict) -> None:
        mine = (s.get("requests") or {}).get(name)
        if mine is not None:
            mine.pop(str(key), None)
            if not mine:
                s["requests"].pop(name)
    if key is not None:
        update(fn)


def _text_of(name: str, update_id: int) -> str:
    """The text of a pending update, for a reply that answers it after a restart (its files were saved already)."""
    msg = (_pending(load(), name).get(str(update_id)) or {}).get("message") or {}
    return (msg.get("text") or msg.get("caption") or "(a message)").strip()


FAILED = object()
QUARANTINE_AFTER = 3   # failed starts after which an update is set aside, not handled again


def _failed(name: str, update_id: int) -> None:
    def fn(s: dict) -> None:
        mine = s.setdefault("failures", {}).setdefault(name, {})
        mine[str(update_id)] = mine.get(str(update_id), 0) + 1
    update(fn)


def _quarantine(name: str) -> None:
    """At start, before anything is handled again: an update whose handler failed QUARANTINE_AFTER times (one try per
    start) is moved to telegram.json's "quarantined", logged as FAILED (an alert on the panel), and never retried —
    it was retried at every start, forever (Codex on de2191f). Its request, if it was one, goes too, so the messages
    that joined it are answered on their own."""
    gone = []

    def fn(s: dict) -> None:
        counts = (s.get("failures") or {}).get(name) or {}
        mine = (s.get("pending") or {}).get(name) or {}
        for uid, n in list(counts.items()):
            if n >= QUARANTINE_AFTER and uid in mine:
                s.setdefault("quarantined", {}).setdefault(name, {})[uid] = {
                    "update": mine.pop(uid), "failures": n, "at": datetime.now().isoformat(timespec="seconds")}
                (s.get("requests") or {}).get(name, {}).pop(uid, None)
                gone.append((uid, n))
            if uid not in mine:
                counts.pop(uid)
        if not mine:
            (s.get("pending") or {}).pop(name, None)
    update(fn)
    for uid, n in gone:
        log(f"telegram: {name}: update {uid} FAILED {n} times, one start each: quarantined, not handled again "
            "(kept in .supervisor/telegram.json, \"quarantined\")")


def _dispatch(name: str, token: str, chat: Chat, upd: dict) -> threading.Thread:
    """Handle an update on a thread of its own, returned once it has joined a reply, begun one or ended: only then does
    poll hand over the next, so messages keep the order they were sent in. Network calls before that point have their
    own timeouts; the reply itself runs on in the thread."""
    placed = chat.placed = threading.Event()

    def handle() -> None:
        try:
            got = _safe(handle_update, name, token, chat, upd)
            if got is None and str(upd["update_id"]) in _pending(load(), name):  # commands: replies already acked
                _done(name, upd["update_id"])
            elif got is FAILED:          # the next start tries it again, up to QUARANTINE_AFTER times
                _failed(name, upd["update_id"])
            # "joined": the reply it joined marks it done; "pending": the next start delivers it
        except OSError as e:
            _state_log(f"telegram: FAILED, kept for the next start: {type(e).__name__}: {e}")
        finally:
            placed.set()

    worker = threading.Thread(target=handle, daemon=True)
    worker.start()
    placed.wait()
    return worker


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:                       # one bad update must not stop the bot; say what went wrong
        _state_log(f"telegram: FAILED, kept for the next start: {type(e).__name__}: {e}")
        return FAILED


# -- instance → you ---------------------------------------------------------------------------------------------
def forward_new(toks: dict[str, str] | None = None) -> int:
    """Send the instances' messages to the operator that arrived since the last call, each from its own bot.
    Starts from 'now' the first time (no backlog). Returns how many were sent."""
    return _forward_new(tokens() if toks is None else toks)


def _forward_new(toks: dict[str, str], *, refresh_mac_tokens: bool = False) -> int:
    from . import messages, pushes
    owner = paired_id()
    st = load()
    if owner is None or not toks:
        return 0
    rows, end = messages.appended(_sent_offset(st))   # in the order logged (messages.appended: never by timestamp)
    sent = 0
    for m, after in rows:
        if m.get("to") != "operator":
            update(lambda s: s.__setitem__("sent_offset", after))
            continue
        tok = toks.get(m["from"]) if m.get("alert") == "telegram" else None   # routed elsewhere: channel.py
        if tok and not pushes.held(m):
            try:
                _forward_message(tok, owner, m)
            except TelegramError as e:
                log(f"telegram: could not forward {m['file']}: {e}")
                break                              # try again from here next time
            sent += 1
        update(lambda s: s.__setitem__("sent_offset", after))
    else:
        update(lambda s: s.__setitem__("sent_offset", end))
        sent += pushes.digest(lambda event: send(next(iter(toks.values())), owner,
                                                event["title"] + "\n\n" + event["body"]))
    current = None if refresh_mac_tokens else toks

    def eligible(row):
        nonlocal current
        if current is None:  # only read tokens again if a waiting row could be claimed
            current = tokens()
        return bool(current.get(row["from"]))

    def send_waiting(deliver, *args):
        try:
            return deliver(*args)
        except (TelegramError, *NETWORK_ERRORS) as e:
            if getattr(e, "sent", ()):   # he was notified: sending it all again, here or on the web, would repeat what arrived
                _state_log(f"telegram: a waiting notification went out in part: {e}")
                return list(e.sent)
            if getattr(e, "code", None) in (400, 401, 403, 404):
                raise pushes.MacAlertRefused(str(e)) from e
            raise

    def one(row):
        return send_waiting(_forward_message, current[row["from"]], owner, row)

    def many(event):
        return send_waiting(send, current[event["_sender"]], owner, event["title"] + "\n\n" + event["body"])

    def fits(event):
        return len(split_markdown(event["title"] + "\n\n" + event["body"])) == 1

    return sent + pushes.release_at_mac("telegram", one, many, eligible=eligible, fits=fits)


def _forward_message(token: str, owner: int, row: dict) -> list[int]:
    """Send from the sender's bot, so no "from <name>", and keep the reply and question mappings. Only the text can
    fail it: once that is out, an attachment that fails is said, never a reason to send the message again."""
    from . import messages

    text = messages.text_without_attachments(row) or "(a file)"
    body = f"❓ **Question**\n\n{text}" if row.get("kind") == "question" else text
    try:
        ids = send(token, owner, body)
    except (TelegramError, *NETWORK_ERRORS) as e:
        _map_replies(row, getattr(e, "sent", ()))   # a reply to the part that arrived is a reply to the message
        raise
    for attachment in row.get("attachments") or []:
        from .core import PROJECT
        try:
            send_file(token, owner, attachment["name"], (PROJECT / attachment["path"]).read_bytes(), ids[0])
        except (TelegramError, *NETWORK_ERRORS) as e:   # an answer cut short is an HTTPException, no OSError
            _state_log(f"telegram: could not send {attachment['path']}: {e}")
            try:
                send(token, owner, f"(could not send the attachment {attachment['name']}: {e})", ids[0])
            except (TelegramError, *NETWORK_ERRORS):
                pass
    _map_replies(row, ids)
    return ids


def _map_replies(row: dict, ids) -> None:
    """The message is out: a mapping that cannot be kept is said, never a reason to send it again."""
    try:
        for message_id in ids:
            update(lambda s: s.setdefault("replies", {}).__setitem__(f"{row['from']}:{message_id}", row["file"]))
        if ids and row.get("kind") == "question":
            update(lambda s: s.setdefault("questions", {}).__setitem__(f"{row['from']}:{ids[0]}", row["file"]))
    except Exception as e:                            # the state unwritable, or its maps damaged
        _state_log(f"telegram: a reply to {row['file']} will not be linked to it: {type(e).__name__}: {e}")


def _sent_offset(st: dict) -> int | None:
    """Where forwarding resumes in the message log: its byte offset — or, from a state that kept the older cursor (the
    last forwarded row's "ts|file"), the start of the first row logged after it, so nothing is skipped or sent twice."""
    if isinstance(st.get("sent_offset"), int):
        return st["sent_offset"]
    old = st.get("sent_cursor")
    if old is None:
        return None
    from . import messages
    rows, end = messages.appended(0)
    start = 0
    for m, after in rows:
        if m.get("ts", "") + "|" + m.get("file", "") > old:
            break
        start = after
    else:
        start = end
    update(lambda s: (s.__setitem__("sent_offset", start), s.pop("sent_cursor", None)))
    return start


def serve() -> int:
    toks = tokens()
    if not toks:
        print("no bot tokens: shaft telegram token <instance>")
        return 2
    from .version import record_service
    for name, token in toks.items():                 # the bots' names, for the instances' send_message tool
        try:
            remember_bot(name, call(token, "getMe").get("username", ""))
        except (OSError, TelegramError) as e:
            _state_log(f"telegram: {name}'s bot: {e}")
    settings = {"bots": sorted(toks)}
    status = "pairing unknown"
    try:
        settings["paired"] = paired_id() is not None
        status = "paired" if settings["paired"] else "NOT paired yet"
    except OSError as e:
        _state_log(f"telegram: could not read pairing: {e}")
    record_service("telegram", settings)
    stop = threading.Event()
    for name, token in toks.items():
        threading.Thread(target=poll, args=(name, token, stop), daemon=True).start()
    _state_log(f"telegram: serving bots for {', '.join(sorted(toks))} ({status})")
    print(f"telegram: bots for {', '.join(sorted(toks))}")
    while True:
        try:
            _forward_new(toks, refresh_mac_tokens=True)
        except Exception as e:
            _state_log(f"telegram: forwarding: {type(e).__name__}: {e}")
        time.sleep(5)


# -- operator commands -------------------------------------------------------------------------------------------
def command(action: str, name: str | None = None, as_json: bool = False, force: bool = False) -> int:
    try:
        return _command(action, name, as_json, force)
    except StateUnreadable as e:
        print(json.dumps({"ok": False, "error": str(e)}) if action == "pair" and as_json else e)
        return 1


def _command(action: str, name: str | None, as_json: bool, force: bool) -> int:
    from . import autonomy
    if force and action not in ("on", "restart"):
        print(f"--force goes with on or restart, not {action}", file=sys.stderr)
        return 2
    if as_json and action != "pair":
        print(f"shaft telegram {action} has no --json", file=sys.stderr)
        return 2
    if action == "serve":
        return serve()
    if action == "token":
        if not name or name not in instance_names():
            print(f"usage: shaft telegram token <instance> ({', '.join(instance_names())})")
            return 2
        import getpass
        tok = getpass.getpass(f"bot token for {name} from @BotFather (not echoed): ").strip() if sys.stdin.isatty() \
            else sys.stdin.readline().strip()
        try:
            me = call(tok, "getMe")
        except TelegramError as e:
            print(f"not saved: Telegram refused the token ({e})")
            return 1
        set_secret_env(token_key(name), tok)
        remember_bot(name, me.get("username", ""))
        log(f"telegram: bot @{me.get('username')} set for {name}")
        print(core_say(f"{name} now talks through @{me.get('username')} — restart the service: shaft telegram on",
                       f"{name} now talks through @{me.get('username')}"))
        return 0
    if action == "pair":
        try:
            code = new_pairing_code()
        except TelegramError as e:
            print(json.dumps({"ok": False, "error": str(e)}) if as_json else e)
            return 1
        if as_json:           # the Mac app's setup: it shows the code and waits for the pairing (docs/app-api.md §18.5)
            print(json.dumps({"ok": True, "code": code, "minutes": PAIR_MINUTES}))
            return 0
        bots = ", ".join(sorted(tokens())) or "(no bots yet: shaft telegram token <instance>)"
        print(f"Send this to any of the bots ({bots}) from your Telegram account, within {PAIR_MINUTES} minutes:\n\n"
              f"    /pair {code}\n\nOnly that account will be able to talk to them.")
        return 0
    if action == "unpair":
        update(lambda s: (s.pop("paired", None), s.pop("pairing", None)))
        log("telegram: unpaired by the operator")
        print("unpaired: the bots answer nobody until `shaft telegram pair`")
        return 0
    if action in ("on", "restart"):
        if not tokens():
            print(core_say("no bot tokens yet: shaft telegram token <instance>",
                           "No Telegram bot is saved yet: save a bot's token first."))
            return 2
        if action == "restart" and not autonomy.installed("telegram"):
            print(core_say("the telegram service is not installed: run shaft telegram on first",
                           "Telegram's service is not installed on this Mac, so there is nothing to restart."))
            return 1
        # A running service restarts, which cuts a Telegram reply still being written: as `api on` and `web on`, under
        # the restart barrier, refused while an instance is replying unless forced (api.service_on).
        from .api import service_on
        return service_on("telegram", force)
    if action == "off":
        return autonomy.service("telegram", "off")
    autonomy.service("telegram", "status")
    st = load()
    p = st.get("paired")
    print(f"bots: {', '.join(f'{n}' for n in sorted(tokens())) or 'none'} · "
          f"paired: {(p.get('username') or p['user_id']) if p else 'no (shaft telegram pair)'}")
    return 0

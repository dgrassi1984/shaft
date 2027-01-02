"""The native chat apps' JSON API, /app/v1 on the web service (docs/app-api.md).
Stdlib only.

It shows a chat exactly as the PWA's chat page shows it: both draw from web_chat.build (the HTML renders it, this
serialises it with to_json), and every action goes through the function the web route calls — web_chat.send, queue,
background, stop, end, clear; web.feedback_action, save_doc, delete_doc, comment_action; web._serve_attachment.

Who may use it (§1.2): web._route has checked the tailnet login (SHAFT_API_LOGINS) and the Host before it hands a path
under /app/v1/ here, and never reads a cookie for it; here every route but /pair needs `Authorization: Bearer
<device>.<secret>`, the pair a paired browser's cookie holds, checked against devices.json by the cookie's own check
(web.paired_device). A header sent only by the app carries no ambient credential, so there is no CSRF token: a page
of another site can neither send it nor read an answer (no route sends CORS headers).

On loopback (SHAFT_WEB_LOCAL on, Host 127.0.0.1 or localhost at the web port: web.local_hosts, and none of the headers
tailscale serve's proxy adds: web.PROXY_HEADERS) web._route checks no login and marks the request local: the bearer
is then the only credential, the identity is the device's recorded login (_login), never a header, and /pair is
refused (local_pair) — such a device is made by `shaft web pair --local`.

The long-poll (§4): GET /app/v1/chat/<n>?since=&live=&wait= holds the request — one thread of the web server's
LocalServer — until either revision of the feed moves (web_chat.build: `version`, `live`), woken by every
web_chat.save() and looking again every LOOK_S, or `wait` seconds pass (304). A look compares the stamps of what the
feed is made from (web_chat.inputs) and builds it again only when one moved, or every REBUILD_S. Held for the current chat, it marks the
device as watching it (web_chat.watching). Only a poll with `at` refreshes that mark during the hold, so a later
away cannot be undone by a held poll without `at`.

The stream (§6.1): GET /app/v1/chat/<n>/stream?after= is Server-Sent Events of the running reply, from the relay's own
memory (web_chat.Relay.events), on its own thread of the same server for as long as the reply runs (web.Handler._pour).
Held, it counts as watching the chat.
POST /app/v1/chat/<n>/prepare prepares the typed process without receiving a draft (§6.1a).
POST /app/v1/chat/<n>/voice/warm prepares the conversation's voice process in the background (§6.2).
POST /app/v1/chat/<n>/voice/heard keeps how long a spoken turn took to be answered aloud (§6.4).
POST /app/v1/chat/<n>/voice/position keeps where a spoken answer was interrupted (§6.5).
POST /app/v1/chat/<n>/voice/results reports what Talk said and returns cycle results to read aloud (§6.7).
POST /app/v1/chat/<n>/voice/log keeps device audio observations (§6.6).
GET /app/v1/ux gives the interaction logging default. POST /app/v1/ux accepts event batches (§30).
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import re
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import apns, core, group_context, meetings, order, page_seen, screen, speakers, tabs, thread_groups, ux_log, web
from .core import NAME_RE, log
from .web import Request, Response
from .watch import CONFIG_KEYS, MODES

PREFIX = "/app/v1"
API_VERSION = 1                     # GET /app/v1/version's `api`: bumped on every breaking change to /app/v1 (an app
#                                     refuses a server below the version it needs: docs/app-api.md §19)
WAIT_MAX = 25                       # a long-poll is held at most this long (s): under URLSession's 60 s timeout
LOOK_S = 0.5                        # a held long-poll looks at the feed again this often, saved or not
REBUILD_S = 5.0                     # and builds it again at least this often, whatever its inputs' stamps say
WATCH_EVERY_S = 2.0                 # and marks its device watching again this often (web_chat.WATCH_S is 6)
KEEPALIVE_S = 2.0                   # a held stream (§6.1) writes a comment this often with nothing else to send: its
#                                     client's leaving is noticed and its watching refreshed even while the reply is quiet
MID = re.compile(r"[A-Za-z0-9_-]{1,64}")
PLATFORMS = ("ios", "macos")
PAIR_PLATFORMS = ("ios", "macos", "android")


class Refusal(Exception):
    """A request answered with an error (§1.5): raised anywhere below a route, answered by route()."""

    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.response = error(status, code, message, **extra)


# -- answers ----------------------------------------------------------------------------------------------------------
def _json(status: int, data: dict, headers: dict | None = None) -> Response:
    return Response(status, json.dumps(data, ensure_ascii=False).encode(),
                    {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", **(headers or {})})


def error(status: int, code: str, message: str, **extra) -> Response:
    """{"error": {code, message, …}} (§1.5): `message` in words for the screen, never empty."""
    return _json(status, {"error": {"code": code, "message": message or code, **extra}})


def fix_of(e: BaseException) -> dict:
    """An operator-account refusal's way out (google.AccountError.fix) as the error's `fix` field (§1.5), or nothing."""
    fix = getattr(e, "fix", None)
    return {"fix": fix} if isinstance(fix, dict) else {}


def stamp(ts: str | float | None) -> str | None:
    """A stored time with the server's UTC offset in effect at that moment, at second precision (§1.6): the supervisor
    stores local times without one (2026-11-03T14:02:11 → 2026-11-03T14:02:11+01:00), a document its mtime as epoch
    seconds. None when there is none."""
    if ts is None or ts == "":
        return None
    try:
        dt = datetime.fromtimestamp(ts) if isinstance(ts, (int, float)) else datetime.fromisoformat(ts)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    return dt.astimezone().isoformat(timespec="seconds")


def file_url(path: str) -> str:
    """Where the apps fetch a feed item's file (web_chat.build's `path`): /app/v1/file/chat/<cid>/<k>/<j>, or
    /app/v1/file/message/<file>/<j> with the message's file name URL-encoded."""
    kind, _, rest = path.partition("/")
    if kind == "message":
        file, _, j = rest.rpartition("/")
        rest = f"{urllib.parse.quote(file, safe='')}/{j}"
    return f"{PREFIX}/file/{kind}/{rest}"


def _attachment_json(attachment: dict) -> dict:
    return {**{k: v for k, v in attachment.items() if k != "path"}, "url": file_url(attachment["path"])}


def _reply(reply: dict | None) -> dict | None:
    return reply and {**reply, "started": stamp(reply["started"])}


def _card_json(card: dict) -> dict:
    out = {**card, **{key: stamp(card[key]) for key in ("created", "updated", "closed_at")}}
    out.pop("artifact", None)                    # the store's own mark; `open` is what a client needs
    return out


def to_json(model: dict) -> dict:
    """A chat's model (web_chat.build) as the apps get it (§4.2): its times stamped (stamp), each file's `path` made
    its URL (file_url)."""
    out = json.loads(json.dumps(model))           # a copy: the model is the HTML's too
    out.pop("last_count", None)                  # server-only unread tie-breaker
    out["reply"] = _reply(out["reply"])
    out["last"] = stamp(out["last"])
    if out["chat"]:
        out["chat"].update(created=stamp(out["chat"]["created"]), ended=stamp(out["chat"]["ended"]),
                           cleared=stamp(out["chat"]["cleared"]))
    if "cards" in out:
        out["cards"] = [_card_json(card) for card in out["cards"]]
    for it in out["items"]:
        it["ts"] = stamp(it["ts"])
        if it.get("answer"):
            it["answer"]["ts"] = stamp(it["answer"]["ts"])
        if it.get("cancelled"):             # a next-cycle note taken back: a time like any other (§1.6)
            it["cancelled"] = stamp(it["cancelled"])
        if it.get("edited"):                # a next-cycle note's last edit
            it["edited"] = stamp(it["edited"])
        if "attachments" in it:
            it["attachments"] = [_attachment_json(a) for a in it["attachments"]]
        if (r := it.get("rating")) and r["sent"]:
            r["sent"]["ts"] = stamp(r["sent"]["ts"])
    for p in out["pending_feedback"]:
        p["reply_ts"] = stamp(p["reply_ts"])
    for t in out.get("queued", []):
        if t.get("edited"):                 # a queued message's last edit
            t["edited"] = stamp(t["edited"])
    return out


def partial(model: dict) -> dict:
    """Only `live` moved (§4.2): the running reply alone, not the whole feed again each second."""
    return {"instance": model["instance"], "partial": True, "version": model["version"], "live": model["live"],
            "reply": _reply(model["reply"])}


# -- the entry point --------------------------------------------------------------------------------------------------
def device(req: Request) -> str | None:
    """The paired device of the request's bearer (web.paired_device: the cookie's own check, last_seen refreshed the
    same way), or None."""
    scheme, _, cred = (req.headers.get("authorization") or "").partition(" ")
    dev, dot, secret = cred.strip().partition(".")
    if scheme.lower() != "bearer" or not dot or not dev or not secret:
        return None
    return dev if web.paired_device(dev, secret) else None


def route(req: Request) -> Response:
    """Every path under /app/v1/, once web._route has checked the login and the host. Never an empty body: what broke
    is said (500 internal) and logged."""
    try:
        return _route(req)
    except Refusal as e:
        return e.response
    except core.ToolSettingsError as e:
        return error(409, "refused", str(e))
    except (Exception, SystemExit) as e:          # SystemExit: core.instance_root's way to say an instance is gone
        log(f"app api: {req.method} {req.path} failed: {type(e).__name__}: {e}")
        return error(500, "internal", f"{req.path} failed: {type(e).__name__}: {e}")


N, CID = r"(?P<n>[A-Za-z0-9_-]+)", r"(?P<cid>web-[A-Za-z0-9]+)"


def _route(req: Request) -> Response:
    path = req.path.removeprefix(PREFIX)
    if path == "/local":
        return _local_identity(req)
    if path == "/pair":
        if req.local:                               # a loopback request has no tailnet login to pair as
            log(f"app api refused a loopback pairing ({req.method} {req.path})")
            raise Refusal(403, "local_pair", "This Mac's app pairs with the server on this Mac directly, not with a "
                                             "link: open SHAFT on this Mac and it pairs itself.")
        if req.method != "POST":
            raise Refusal(405, "method", f"{req.method} is not supported here: POST")
        return _pair(req)
    dev = device(req)
    if not dev:
        log(f"app api refused a request without a paired bearer ({req.method} {req.path}{', loopback' * req.local})")
        raise _unpaired(req)
    req.device = dev
    for pattern, methods in ROUTES:
        if m := re.fullmatch(pattern, path):
            if req.method not in methods:
                raise Refusal(405, "method", f"{req.method} is not supported here: {', '.join(methods)}")
            args = m.groupdict()
            if "n" in args and args["n"] not in web._names():
                raise Refusal(404, "not_found", f"No instance named {args['n']}.")
            return methods[req.method](req, **args)
    raise Refusal(404, "not_found", f"Nothing at {req.path}.")


def _body(req: Request) -> dict:
    try:
        data = json.loads(req.body or b"{}")
    except ValueError as e:
        raise Refusal(400, "bad_request", f"The body is not JSON: {e}") from None
    if not isinstance(data, dict):
        raise Refusal(400, "bad_request", "The body must be a JSON object.")
    return data


def _str(data: dict, key: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise Refusal(400, "bad_request", f"{key} must be a string.")
    return value


def _unpaired(req: Request) -> Refusal:
    """Only the apps read /app/v1, and an app has no terminal: what to do is said in the apps' own terms."""
    return Refusal(401, "unpaired", "This app is no longer paired with the server on this Mac: pair it again on the "
                                    "screen SHAFT shows." if req.local else
                                    "This device is not paired: pair it again with a new link from SHAFT on your Mac "
                                    "(Settings, Server, Use SHAFT from iPhone, iPad or Android).")


def _login(req: Request) -> str:
    """Who acts: the tailnet login web._route checked, or on loopback (req.local) the paired device's recorded login —
    never a header there, which any local process could send. A device unpaired since its bearer was checked (or a
    record without a login) is refused as unpaired, not acted for."""
    if req.local:
        login = (web.devices().get(req.device) or {}).get("login")
        if not isinstance(login, str) or not login:
            log(f"app api refused a loopback request: device {req.device} has no record now ({req.method} {req.path})")
            raise _unpaired(req)
        return login.lower()
    return (req.headers.get("tailscale-user-login") or "").lower()


def _chat_of(name: str, cid: str) -> dict:
    from . import web_chat
    # "from": the From conversation (none until its first message)
    chat = (web_chat.from_chat(name) if cid == web_chat.FROM else web_chat.load(cid)) if isinstance(cid, str) else None
    if not chat or chat.get("instance") != name:
        raise Refusal(404, "not_found", f"{name} has no chat {cid}.")
    return chat


def _said(said: str, **more) -> Response:
    return _json(200, {"said": said, **more})


# -- pairing (§2) -----------------------------------------------------------------------------------------------------
def _pair(req: Request) -> Response:
    data = _body(req)
    platform = data.get("platform")
    if platform not in PAIR_PLATFORMS:
        raise Refusal(400, "bad_request", f"platform must be one of {', '.join(PAIR_PLATFORMS)}.")
    token = _str(data, "token", "") or web._token_from_link(_str(data, "link", ""))
    if not token:
        raise Refusal(400, "bad_request", "Send the pairing link (link) or its token (token).")
    got = web._use_pairing(token, _login(req), platform)
    if not got:
        raise Refusal(403, "pair_expired", "This pairing link is used, unknown or older than "
                                           f"{web.PAIR_MINUTES} minutes: make a new one in SHAFT on your Mac "
                                           "(Settings, Server, Use SHAFT from iPhone, iPad or Android).")
    dev, secret = got
    return _json(200, {"device": dev, "secret": secret, "name": web.devices()[dev]["name"], "login": _login(req)})


def _unpair(req: Request) -> Response:
    web.unpair(req.device)
    return _said("This device is unpaired.")


def _mailbox_key(req: Request) -> Response:
    """§23: the current mailbox key, for paired native devices only."""
    if (key := _read_mailbox(req)) is None:
        raise Refusal(404, "off", "Apple Watch without iPhone is off.")
    return _json(200, key)


def _read_mailbox(req: Request) -> dict[str, str] | None:
    try:
        return web.mailbox_key(req.device, PLATFORMS)
    except web.MailboxUnpaired:
        raise _unpaired(req) from None


def _mailbox_status(req: Request) -> Response:
    return _json(200, {"on": _read_mailbox(req) is not None})


def _set_mailbox(req: Request) -> Response:
    on = _body(req).get("on")
    if not isinstance(on, bool):
        raise Refusal(400, "bad_request", "on must be true or false.")
    try:
        web.set_mailbox(req.device, PLATFORMS, on)
    except web.MailboxUnpaired:
        raise _unpaired(req) from None
    return _json(200, {"on": on})


# -- the chat list (§3) -----------------------------------------------------------------------------------------------
def _instances(req: Request) -> Response:
    from . import core, dashboard, messages, opconfig, waiting, web_chat, web_seen, web_views
    history = messages.history()
    names, paused_names = web._instance_lists(web._names())
    paused = []
    for n in paused_names:
        flag = core.SUP_DIR / f"paused-{n}"
        try:
            try:
                since = stamp(flag.read_text().strip())
            except (OSError, UnicodeError):
                since = None
            since = since or stamp(flag.stat().st_mtime)
        except OSError:
            since = None
        paused.append({"name": n, "since": since})
    summaries = {n: web_chat.summary(n, history) for n in names}
    conversations = {n: web_seen.unread_conversations(req.device, n) for n in names}
    unread = {n: any(marks.values()) for n, marks in conversations.items()}
    rows = []
    for n in names:
        page_seen.baseline(n)
        live, s = dashboard.live_state(n), summaries[n]
        state = live.get("state") or "?"
        threads = web_chat.threads(n)
        replying = any(c.get("state") == "replying" for c in web_chat.open_chats(n))
        rows.append({"name": n, "state": state, "since": live.get("since") or "",
                     "busy_note": None if replying else web_views.busy_note(n, state),
                     "model": live.get("model") or "", "usd_today": live.get("usd_today") or 0,
                     "brief": _brief(n, live),
                     "line": s.get("line") or "", "last": stamp(s.get("last")), "replying": replying,
                     "threads": len(threads), "threads_rev": _threads_rev(n, threads), "unread": unread.get(n, False),
                     "unread_main": conversations[n].get("from", False),
                     "unread_threads": sum(v for cid, v in conversations[n].items() if cid != "from"),
                     "next_cycle": web._next_cycle(n),
                     "voice_mode": opconfig.voice_mode(core.instance_config(n))})
    from . import calendar_proposals, reminders
    side = order.sidebar(names)
    tool_settings = {n: core._tool_settings(n) for n in set(names + paused_names)}
    waiting_items = waiting._items(names + paused_names, history=history, tool_settings=tool_settings)
    reminders_enabled = any(tool_settings[n].get("reminders") is True for n in names)
    meeting_counts = meetings.counts()
    # Use the same snapshot for the count and the rows if a meeting changed between the two reads.
    meeting_counts["waiting"] = sum(item["kind"] == "meeting" for item in waiting_items)
    return _etagged(req, {"instances": rows, "paused": paused, "instances_rev": order.instance_rev(),
                          "badge": sum(unread.values()), "pins": order.artifact_pins(side), "sidebar_pins": side,
                          "reminders": {**reminders.counts(), "enabled": reminders_enabled},
                          "meetings": meeting_counts, "approvals": calendar_proposals.counts(),
                          "waiting": waiting.count_items(waiting_items), "archive": True})


def _etagged(req: Request, data: dict) -> Response:
    body = json.dumps(data, ensure_ascii=False).encode()
    tag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
    if req.headers.get("if-none-match") == tag:
        return Response(304, b"", {"ETag": tag, "Cache-Control": "no-store"})
    return Response(200, body, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store",
                                "ETag": tag})


def _waiting(req: Request) -> Response:
    from . import waiting, work

    names, paused_names = web._instance_lists(web._names())
    for name in names + paused_names:
        work.refresh_later(name)
    items = waiting.items(names + paused_names)
    return _etagged(req, {"items": items, **waiting.count_items(items)})


def _unread_text(item: dict) -> str:
    text = item.get("text", item.get("content", ""))
    if text.strip() or item.get("attachments") or item.get("maps"):
        return text
    failure = item.get("failure")
    if failure and failure["kind"] != "stopped":
        return failure["why"]
    lines = []
    for doc in item.get("docs") or []:
        path = doc["path"]
        label = path.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        url = urllib.parse.quote(path)
        lines.append(f"[{label}](notes/docs/{url}) — {'created' if doc.get('created') else 'changed'}")
    for artifact in item.get("artifacts") or []:
        lines.append(f"{artifact['title']} — {'created' if artifact.get('created') else 'changed'}")
    return "  \n".join(lines) or "(no answer)"


def _unread(req: Request) -> Response:
    from . import reminder_threads, web_chat, web_seen

    names, _ = web._instance_lists(web._names())
    conversations = []
    for name in names:
        chats = {c["id"]: c for c in web_seen.conversation_chats(name)}
        # Whole feeds only for what is unread by the sidebar's own rule (the list polls every few seconds).
        unread = [cid for cid, on in web_seen.unread_conversations(req.device, name).items() if on]
        feeds = {cid: (web_chat.from_feed(name, whole=True) if cid == web_chat.FROM
                       else web_chat.feed(name, cid, whole=True)) for cid in unread}
        feeds = {cid: model for cid, model in feeds.items() if model is not None}
        reminder_ids = reminder_threads.thread_ids(name)
        for cid, items in web_seen.unread_items(req.device, name, feeds).items():
            # Listed even with no reply to read (a failed answer's placeholder made it unread): the sidebar counts it,
            # and opening its chat is what clears it.
            chat = chats.get(cid)
            conversations.append({
                "instance": name, "cid": cid, "title": web_chat.title(chat) if chat else None,
                "kind": _thread_kind(cid, bool(chat.get("event")), reminder_ids) if chat else "main",
                "last": stamp(items[-1]["ts"] if items else feeds[cid]["last"]),
                **({"mail_access": access} if (access := web_chat.mail_access(name)) else {}),
                "replies": [{"key": i["key"], "ts": stamp(i["ts"]), "text": _unread_text(i),
                             "attachments": [_attachment_json(a) for a in i.get("attachments", [])],
                             **({"maps": i["maps"]} if i.get("maps") else {})}
                            for i in items[-20:]],
                "more": max(0, len(items) - 20),
            })
    conversations.sort(key=lambda c: c["last"] or "", reverse=True)
    return _etagged(req, {"conversations": conversations, "count": len(conversations),
                          "replies": sum(len(c["replies"]) + c["more"] for c in conversations)})


def _unread_read(req: Request) -> Response:
    from . import web_chat, web_seen

    data = _body(req)
    rows = data.get("conversations")
    if set(data) != {"conversations"} or not isinstance(rows, list) or not all(
        isinstance(row, dict) and set(row) == {"instance", "cid", "last"}
        and all(isinstance(value, str) for value in row.values()) for row in rows
    ):
        raise Refusal(400, "bad_request", "Send a conversations list with instance, cid and last strings.")
    names, _ = web._instance_lists(web._names())
    skipped = []
    marked = 0
    for row in rows:
        name, cid = row["instance"], row["cid"]
        if name in names:
            try:
                at = datetime.fromisoformat(row["last"])
                if at.tzinfo is not None:
                    at = at.astimezone().replace(tzinfo=None)
                last = at.isoformat(timespec="seconds")
                if cid != web_chat.FROM:  # Main can hold cycle messages before it has a chat record.
                    _chat_of(name, cid)
            except (Refusal, ValueError, OverflowError, OSError):
                pass
            else:
                if web_seen.seen_until(req.device, name, cid, last):
                    marked += 1
                    continue
        skipped.append(f"{name}/{cid}")
    return _json(200, {"marked": marked, "skipped": skipped, "badge": web_seen.badge(req.device)})


def _waiting_ignore(req: Request) -> Response:
    from . import waiting

    data = _body(req)
    if set(data) == {"items"}:
        ids = data["items"]
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise Refusal(400, "bad_request", "items must be a list of item ids.")
        from . import work
        try:
            ignored, skipped = waiting.ignore_items(web._names(), ids)
        except work.Refused as e:
            raise Refusal(409, "refused", str(e)) from None
        if ignored:
            apns.refresh_widgets()
        return _json(200, {"ignored": ignored, "skipped": skipped})
    if set(data) == {"questions"}:
        keys = data["questions"]
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise Refusal(400, "bad_request", "questions must be a list of question keys.")
        days = None
    elif set(data) == {"older_than_days"}:
        days = data["older_than_days"]
        if type(days) is not int or days < 0:
            raise Refusal(400, "bad_request", "older_than_days must be a whole number, 0 or more.")
        keys = None
    else:
        raise Refusal(400, "bad_request", "Send questions, items or older_than_days.")
    who = _who(req)
    names, paused_names = web._instance_lists(web._names())
    ignored, skipped = waiting.ignore(names + paused_names, keys=keys, older_than_days=days)
    if ignored:
        apns.refresh_widgets()
    target = f"{len(keys)} question(s)" if keys is not None else f"questions older than {days}d"
    log(f"{who}: operator ignored {ignored} waiting question(s) ({target}, skipped {len(skipped)})")
    return _json(200, {"ignored": ignored, "skipped": skipped})


def _heartbeat(req: Request) -> Response:
    from . import heartbeat
    names, _ = web._instance_lists(web._names())
    return _etagged(req, heartbeat.summary(names))


# -- cycles -----------------------------------------------------------------------------------------------------------
def _due_stamp(value: str | None) -> str | None:
    """Keep a valid plain date; offset a timestamp; leave unparseable text out of date fields."""
    parsed = stamp(value)
    if parsed and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T23:59:59\.999999)?", value):
        return value[:10]
    return parsed


def _brief(n: str, live: dict) -> dict:
    """cycles.brief with its last cycle's time stamped (§2): the header's one-line answers."""
    from . import cycles
    out = cycles.brief(n, live)
    if out["last"] is not None:
        last = dict(out["last"])
        last["at"] = stamp(last.pop("ts"))
        out["last"] = last
    return out


def _plan(req: Request, n: str) -> Response:
    from . import cycles, dashboard
    out = cycles.plan(n, dashboard.live_state(n))
    since = out["now"]["since"]
    if since and re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", since):
        out["now"]["since"] = stamp(since)
    for key in ("next_step", "improvement"):
        if out[key] is not None:
            out[key]["at"] = stamp(out[key].pop("ts"))
    for item in out["commitments"]:
        item["due"] = _due_stamp(item["due"])
    for row in out["projects"]["rows"]:
        for key in ("opened_at", "deadline", "closed_at"):
            if row[key]:
                row[key] = stamp(row[key])
    for row in out["queue"]["rows"]:
        due = row["due_at"]
        row["due_at"] = _due_stamp(due)
        if due is not None and row["due_at"] is None:
            row["due_at_text"] = due
    return _etagged(req, out)


def _commitments(req: Request, n: str) -> Response:
    """The Commitments page (web_commitments.load, the web page's own read) with every time stamped (§1.6)."""
    from . import web_commitments
    out = web_commitments.load(n)
    for job in out["jobs"]:
        for key in ("last_run", "last_ok", "next_run", "running_since"):
            job[key] = stamp(job[key])
        for run in job["runs"]:
            run["at"] = stamp(run["at"])
    for item in out["commitments"]:
        item["due"] = _due_stamp(item["due"])
    return _etagged(req, out)


def _work_stamps(value):
    if isinstance(value, dict):
        return {k: _due_stamp(v) if k == "due" else stamp(v) if k in ("at", "since", "delivered_at", "last_cycle")
                else {**v, "at": _due_stamp(v["at"])} if k == "next" and v is not None
                else _work_stamps(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_work_stamps(v) for v in value]
    return value


def _work(req: Request, n: str, wid: str | None = None) -> Response:
    from . import work

    if wid is not None:
        wid = urllib.parse.unquote(wid)
    try:
        if req.method == "POST":
            data = _body(req)
            action = _str(data, "action")
            fields = {"seen_all": {"action", "at"}} if wid is None else {
                "seen": {"action", "at"}, "merge": {"action", "into"}, "stop": {"action"}, "follow": {"action"},
                "done": {"action"}, "reopen": {"action"}}
            if action not in fields or set(data) != fields[action]:
                raise Refusal(400, "bad_request", "Invalid work action or fields.")
            at = _str(data, "at") if "at" in data else None
            if at is not None and stamp(at) is None:
                raise Refusal(400, "bad_request", "at must be a timestamp.")
            into = _str(data, "into") if "into" in data else None
            work.change(n, wid, action, into=into, at=at)
            return _json(200, {"ok": True})
        out = (work.listing(n, all_rows=req.query.get("all") == "1", background=True)
               if wid is None else work.detail(n, wid))
        if wid is None:
            out.update(_waits(n, out["error"]))
        return _etagged(req, _work_stamps(out))
    except work.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except work.Refused as e:
        raise Refusal(409, "refused", str(e)) from None


def _waits(n: str, error: str) -> dict:
    """What the instance waits for from others, beside its works; a store that cannot be read shows in `error`."""
    from . import waits
    try:
        return {"waits": [{"id": w["id"], "what": w["what"], "source": w["source"], "person": w["person"],
                           "since": w["since"], "due": w["until"], "cid": w["talk"] or None} for w in waits.listing(n)]}
    except RuntimeError as e:
        return {"waits": [], "error": "\n".join(filter(None, (error, str(e))))}


def _wait_close(req: Request, n: str) -> Response:
    from . import waits
    data = _body(req)
    wid = _str(data, "id")
    if set(data) != {"id"} or not waits.ID.fullmatch(wid):
        raise Refusal(400, "bad_request", "A valid wait id is required.")
    try:
        waits.close(n, wid, "operator")
    except waits.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except waits.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    except RuntimeError as e:           # not a 409: the apps read that as closed already
        core.log(f"app: {e}")
        raise Refusal(503, "unavailable", "The waits could not be read, so this one was not closed.") from None
    return _json(200, {"ok": True})


def _work_group(req: Request, n: str) -> Response:
    from . import work_groups
    data = _body(req)
    key = _str(data, "work")
    gid = data.get("group_id")
    if "group_id" not in data or (gid is not None and not isinstance(gid, str)):
        raise Refusal(400, "bad_request", "group_id must be a string or null.")
    try:
        linked = work_groups.link(n, key, gid, "operator")
    except work_groups.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except (work_groups.Refused, OSError, thread_groups.Refused) as e:
        raise Refusal(409, "refused", str(e)) from None
    return _json(200, {"work": key, **work_groups.fields(linked)})


def _cycles(req: Request, n: str) -> Response:
    from . import cycles, feedback
    filt, before = req.query.get("filter", ""), req.query.get("before")
    if filt not in cycles.FILTERS:
        raise Refusal(400, "bad_request", 'filter must be "", "yours", "short" or "delivered".')
    if before:
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", before):
                raise ValueError
            datetime.fromisoformat(before)
        except ValueError:
            raise Refusal(400, "bad_request", "before must be a valid date in YYYY-MM-DD form.") from None
    out = cycles.days(n, before=before, filt=filt)
    ratings = feedback.by_target(n)
    for day in out["days"]:
        for row in day["rows"]:
            row["at"] = stamp(row.pop("ts"))
            row.update(rateable=True, rating=_cycle_rating(ratings.get(f"cycle:{row['id']}")))
    return _etagged(req, out)


def _cycle(req: Request, n: str, ts: str) -> Response:
    from . import cycles, feedback
    out = cycles.cycle(n, ts)
    if out is None:
        raise Refusal(404, "not_found", f"{n} has no cycle {ts}.")
    out.pop("where")
    out["at"] = stamp(out.pop("ts"))
    out.update(rateable=True, rating=_cycle_rating(feedback.by_target(n).get(f"cycle:{ts}")))
    if (planned := out["planned"]) is not None:
        predictions = planned["predictions"]
        planned["predictions"] = [p for p in predictions if isinstance(p, str)] if isinstance(predictions, list) else []
        planned["attention"] = cycles.note_lines(planned["attention"], ("source", "why"))
    if (result := out["result"]) is not None:
        result["surprises"] = cycles.note_lines(result["surprises"], ("expected", "observed", "so_what"))
        result["doubts"] = cycles.note_lines(result["doubts"], ("step", "what"))
    return _etagged(req, out)


def _cycle_rating(item: dict | None) -> dict | None:
    from . import web_chat
    rating = web_chat._rating(item, set())
    if rating and (sent := rating["sent"]):
        rating["sent"] = {**sent, "ts": stamp(sent["ts"])}
    return rating


# -- the feed (§4), From (§4.10) and earlier chats (§5) ----------------------------------------------------------------
def _poll(req: Request, n: str, build, watch_cid, cid: str | None = None) -> Response:
    """One long-poll (§4), shared by a thread's feed and From: parse and validate since/live/wait (the same 400s), mark
    the device watching, and hold the request until either revision of the feed moves (`version`, `live`) or `wait`
    seconds pass (304). `build` makes the model each look (web_chat.feed or web_chat.from_feed, `whole` passed); `watch_cid`
    is the conversation watched — a callable over the model (a thread's chat id) or a literal ("from"); `cid` names it
    in a 404 (From never 404s: web_chat.from_feed always builds)."""
    from . import web_chat
    settle_files(n)
    # blank values kept: `live=` is the revision of no reply running (web.Request.query drops them)
    qs = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query,
                                                     keep_blank_values=True).items()}
    try:
        wait = int(qs.get("wait", "0"))
    except ValueError:
        wait = -1
    if not 0 <= wait <= WAIT_MAX:
        raise Refusal(400, "bad_request", f"wait is a number of seconds from 0 to {WAIT_MAX}.")
    since, live = qs.get("since"), qs.get("live")
    if (since is None) != (live is None):
        raise Refusal(400, "bad_request", "Send since and live together, from the same answer, or neither.")
    whole, at = qs.get("all") == "1", web._page_ms(qs.get("at"))
    inputs, built = web_chat.inputs(n, cid), time.monotonic()       # before the build: what moves meanwhile is seen
    model = web_chat.with_mail_access(n, build(whole))
    if model is None:
        raise Refusal(404, "not_found", f"{n} has no chat {cid}.")
    watch = not model["archived"] and qs.get("watch") != "0"
    wcid = watch_cid(model) if callable(watch_cid) else watch_cid
    (web_chat.watching if watch else web_chat.unwatch)(n, req.device, at, cid=wcid)
    if since is None:
        return _json(200, to_json(model))
    end = marked = time.monotonic()
    end += wait
    while True:
        if model["version"] != since:
            return _json(200, to_json(model))
        if model["live"] != live:
            return _json(200, partial(model))
        left = end - time.monotonic()
        if left <= 0:
            return Response(304, b"", {"Cache-Control": "no-store"})
        if watch and at is not None and time.monotonic() - marked >= WATCH_EVERY_S:
            web_chat.watching(n, req.device, at, cid=wcid)  # not after the app said it went away (`at` older than its away)
            marked = time.monotonic()
        web_chat.wait_change(min(LOOK_S, left))
        now, moment = web_chat.inputs(n, cid), time.monotonic()
        if now == inputs and moment - built < REBUILD_S and moment < end:
            continue
        inputs, built = now, moment
        model = web_chat.with_mail_access(n, build(whole))
        if model is None:                         # cannot happen to a chat that existed: chats are never deleted
            raise Refusal(404, "not_found", f"{n} has no chat {cid}.")


def _feed(req: Request, n: str, cid: str | None = None) -> Response:
    from . import web_chat
    return _poll(req, n, lambda whole: web_chat.feed(n, cid, whole),
                 lambda model: (model.get("chat") or {}).get("id"), cid)


def _thread_kind(cid: str, is_meeting: bool, reminder_ids: set[str]) -> str:
    if is_meeting:
        return "meeting"
    if cid in reminder_ids:
        return "reminder"
    return "topic"


def _threads_rev(n: str, chats: list[dict], context=None) -> str:
    """Refetch rows when titles, kinds, lifecycle, waiting state, pins, a thread's last update (its time and place) or
    its calendar event (and whether it is still upcoming, which moves it), Co-work day or custom groups change."""
    from . import event_threads, reminder_threads, web_chat
    reminder_ids = reminder_threads.thread_ids(n)
    rows = [(c["id"], web_chat.title(c), _thread_kind(c["id"], bool(c.get("event")), reminder_ids),
             c.get("pinned", False), c.get("movable", False), c.get("updated"), c.get("event"),
             event_threads.upcoming(c.get("event")),
             "waiting" if c["state"] == "replying" and (c.get("reply") or {}).get("waiting") else c["state"],
             web_chat.failed(c), c.get("artifact"), c.get("group_id")) for c in chats]
    state = [order.thread_pins_rev(n), order.thread_order_rev(n), thread_groups.rev(n), rows,
             web_chat.failed(web_chat.from_chat(n))]
    state.append(group_context.snapshot(n) if context is None else context)
    if cowork := [(c["id"], c["cowork"]) for c in chats if c.get("cowork")]:
        state.append(cowork)
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()[:16]


def _move(req: Request) -> Response:
    data = _body(req)
    after = None if data.get("after") is None else _str(data, "after")
    try:
        moved = order.move_instance(_str(data, "name"), after)
    except order.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _json(200, moved)


def _thread_pin(req: Request, n: str) -> Response:
    """§3.1: pin one open thread to the top of its instance's threads (`pinned` true) or unpin it, for every device; the
    answer is the instance's threads as `GET /app/v1/threads/<n>` lists them."""
    data = _body(req)
    on = data.get("pinned", True)
    if type(on) is not bool:
        raise Refusal(400, "bad_request", "pinned is true or false.")
    try:
        order.set_thread_pin(n, _str(data, "id"), on)
    except order.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except order.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _threads(req, n)


def _thread_move(req: Request, n: str) -> Response:
    """§3.1: move one unpinned thread right below `after` (null: to the top of the unpinned ones), for every device; the
    answer is the instance's threads as `GET /app/v1/threads/<n>` lists them."""
    data = _body(req)
    after = None if data.get("after") is None else _str(data, "after")
    try:
        order.move_thread(n, _str(data, "id"), after)
    except order.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except order.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _threads(req, n)


def _thread_sort(req: Request, n: str) -> Response:
    """§3.1: forget the hand order, the unpinned threads by last update again; the answer is the threads."""
    _body(req)
    order.sort_threads_by_update(n)
    return _threads(req, n)


def _thread_group(req: Request, n: str, op: str) -> Response:
    """§3.2: create, rename, move, delete or assign custom groups; answer the threads, with the new group on create."""
    data = _body(req)
    group = None
    try:
        if op == "create":
            cid = _str(data, "cid") if "cid" in data else None
            group = thread_groups.create(n, _str(data, "name"), cid)
        elif op == "rename":
            thread_groups.rename(n, _str(data, "id"), _str(data, "name"))
        elif op == "delete":
            thread_groups.delete(n, _str(data, "id"))
        elif op == "move":
            after = None if "after" in data and data["after"] is None else _str(data, "after")
            thread_groups.move(n, _str(data, "id"), after)
        else:
            gid = None if "group_id" in data and data["group_id"] is None else _str(data, "group_id")
            thread_groups.assign(n, _str(data, "cid"), gid)
    except thread_groups.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except thread_groups.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _threads(req, n, group=group)


def _group_context(req: Request, n: str, gid: str, op: str | None = None) -> Response:
    from . import web_chat
    try:
        if op == "file":
            try:
                _, files = web_chat.parse_multipart(req.headers.get("content-type", ""), req.body)
            except web_chat.Refused as e:
                raise Refusal(400, "bad_request", str(e)) from None
            if len(files) != 1:
                raise Refusal(400, "bad_request", "Upload exactly one file.")
            group_context.add_file(n, gid, *files[0])
        elif op is not None:
            data = _body(req)
            if op == "instructions":
                rev = data.get("rev")
                if type(rev) is not int or rev < 0:
                    raise Refusal(400, "bad_request", "rev must be a non-negative integer.")
                group_context.set_instructions(n, gid, _str(data, "text"), rev)
            elif op == "source":
                group_context.add_source(n, gid, _str(data, "kind"), _str(data, "ref"), _str(data, "title", ""))
            elif op == "source-remove":
                group_context.remove_source(n, gid, _str(data, "id"))
            elif op in ("decision", "person", "question"):
                cid = _str(data, "cid") if "cid" in data else None
                if op == "decision":
                    about = _str(data, "about") if "about" in data else None
                    group_context.add_decision(n, gid, _str(data, "text"), cid, about)
                elif op == "person":
                    group_context.add_person(n, gid, _str(data, "name"), _str(data, "note", ""), cid)
                else:
                    group_context.add_question(n, gid, _str(data, "text"), cid)
            elif op == "decision-edit":
                group_context.edit_decision(n, gid, _str(data, "id"), _str(data, "text"))
            elif op == "decision-remove":
                group_context.remove_decision(n, gid, _str(data, "id"))
            elif op == "person-edit":
                group_context.edit_person(n, gid, _str(data, "id"), _str(data, "name"), _str(data, "note", ""))
            elif op == "person-remove":
                group_context.remove_person(n, gid, _str(data, "id"))
            elif op == "question-edit":
                group_context.edit_question(n, gid, _str(data, "id"), _str(data, "text"))
            elif op == "question-remove":
                group_context.remove_question(n, gid, _str(data, "id"))
            elif op == "replaced-remove":
                group_context.remove_replaced(n, gid, _str(data, "id"))
            elif op == "proposal-accept":
                text = _str(data, "text") if "text" in data else None
                person = _str(data, "name") if "name" in data else None
                group_context.accept_proposal(n, gid, _str(data, "id"), text, person)
            elif op == "proposal-dismiss":
                group_context.dismiss_proposal(n, gid, _str(data, "id"))
        context = group_context.get(n, gid)
        for key, fields in (("sources", ("added",)), ("decisions", ("confirmed",)), ("people", ("added",)),
                            ("questions", ("asked",)), ("replaced", ("confirmed", "replaced")),
                            ("proposals", ("proposed",))):
            for item in context[key]:
                for field in fields:
                    item[field] = stamp(item[field])
        return _json(200, context)
    except group_context.Stale as e:
        raise Refusal(409, "stale", str(e), rev=e.rev) from None
    except group_context.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except group_context.Refused as e:
        raise Refusal(409, "refused", str(e)) from None


def _threads(req: Request, n: str, group: dict | None = None) -> Response:
    """§3.1: the flat list of open threads, their custom groups and Main."""
    from . import reminder_threads, web_chat, web_seen
    from .web_md import first_line
    # No instance lock: ending a thread holds it while the API answers. A change that lands in between leaves the older
    # revision with the answer, so the next poll reads again.
    chats = web_chat.threads(n)
    context = group_context.snapshot(n)
    revision = _threads_rev(n, chats, context)
    groups = [{**g, "context": context[1].get(g["id"])} for g in thread_groups.groups(n)]
    reminder_ids = reminder_threads.thread_ids(n)
    feeds = {c["id"]: web_chat.feed(n, c["id"]) for c in chats}
    feeds["from"] = web_chat.from_feed(n)
    unread = web_seen.unread_feeds(req.device, n, feeds)

    def preview(cid):
        model = feeds[cid]
        item = next((i for i in reversed(model["items"]) if i.get("text") or i.get("content") or i.get("attachments") or i.get("maps")), {})
        line = first_line(item.get("text", item.get("content", "")))
        return {"line": (line or ("(a file)" if item.get("attachments") else "(a map)" if item.get("maps") else ""))[:80],
                "last": stamp(model["last"]),
                "unread": unread[cid]}

    return _json(200, {"threads_rev": revision, "order": "hand" if order.hand_ordered(n) else "updated",
                       "groups": groups, **({"group": group} if group is not None else {}), "threads": [
        {"id": c["id"], "title": web_chat.title(c),
         "kind": _thread_kind(c["id"], bool(c.get("event")), reminder_ids),
         "artifact": c.get("artifact"), "group_id": c["group_id"],
         **({"cowork": c["cowork"]} if c.get("cowork") else {}),
         "created": stamp(c.get("created")), "pinned": c["pinned"],
         "movable": c["movable"],
         "updated": stamp(c["updated"]),
         "state": c["state"], "waiting": (c.get("reply") or {}).get("waiting") or None,
         **preview(c["id"]), "failed": web_chat.failed(c),
         "empty": web_chat.empty(n, c, feeds[c["id"]]), "event": _event_row(c.get("event"))} for c in chats],
        "from": {**preview("from"), "failed": web_chat.failed(web_chat.from_chat(n)), "state": (web_chat.from_chat(n) or {}).get("state") or "idle",
                 "waiting": ((web_chat.from_chat(n) or {}).get("reply") or {}).get("waiting") or None}})


def _event_row(event: dict | None) -> dict | None:
    """A calendar event's thread (event_threads): when it starts and ends, whether it was cancelled, its video link."""
    if not event:
        return None
    return {"start": stamp(event["start"]), "end": stamp(event["end"]), "cancelled": bool(event.get("cancelled")),
            "link": event.get("link") or None}


def _notes(req: Request, n: str) -> Response:
    from . import web_chat
    return _json(200, {"notes": [{**row, "ts": stamp(row["ts"])} for row in web_chat.pending_notes(n)]})


def _from(req: Request, n: str) -> Response:
    from . import web_chat
    return _poll(req, n, lambda whole: web_chat.from_feed(n, whole), "from", "from")


def _chats(req: Request, n: str) -> Response:
    from . import event_threads, reminder_threads, web_chat
    meeting_ids = event_threads.thread_ids(n)
    reminder_ids = reminder_threads.thread_ids(n)
    out = []
    for c in web_chat.archived_chats(n):
        line, count = web_chat.excerpt(c)
        out.append({"id": c["id"], "title": web_chat.title(c),
                    "kind": _thread_kind(c["id"], c["id"] in meeting_ids, reminder_ids),
                    "created": stamp(c.get("created")), "ended": stamp(c.get("ended")),
                    "updated": stamp(web_chat.updated(n, c)),
                    "excerpt": line, "messages": count,
                    **({"why": c["ended_why"]} if c.get("ended_why") else {})})
    return _json(200, {"chats": out})


def _chat_models(req: Request, n: str) -> Response:
    """The models and efforts the chat's model menu offers (chatmodel.menu)."""
    from . import chatmodel
    return _json(200, chatmodel.menu(n))


# -- sending (§6) and the chat's actions (§7) -------------------------------------------------------------------------
def _card_action(name: str, data: dict) -> dict:
    from . import pinned_cards, web_chat
    cid, card_id, op = (_str(data, key) for key in ("cid", "id", "op"))
    if not cid or not pinned_cards.ID.fullmatch(card_id) or op not in ("close", "reopen", "artifact"):
        raise Refusal(400, "bad_request", "Send a chat cid, a card id and op close, reopen or artifact.")
    with web_chat._inst_lock(name):
        chat = _chat_of(name, cid)
        with web_chat._lock(chat["id"]):
            chat = _chat_of(name, chat["id"])
            if chat["state"] == "ended":
                raise Refusal(409, "refused", "That thread has ended.")
            try:
                card = (pinned_cards.close(name, chat["id"], card_id, "operator") if op == "close"
                        else pinned_cards.reopen(name, chat["id"], card_id) if op == "reopen"
                        else pinned_cards.to_artifact(name, chat["id"], card_id))
            except pinned_cards.Refused as e:
                if str(e).startswith("no card with id "):
                    raise Refusal(404, "not_found", str(e)) from None
                raise Refusal(409, "refused", str(e)) from None
    if op == "artifact":
        apns.refresh_widgets()
        log(f"{name}: card {card_id} became {card['open']}, by the operator")
    with web_chat.chat_saved:
        web_chat.chat_saved.notify_all()
    return card


def _map_usual(req: Request, n: str) -> Response:
    from . import maps
    data = _body(req)
    road = data.get("road")
    if type(road) is not int:
        raise Refusal(400, "bad_request", "road must be an integer.")
    try:
        return _json(200, {"map": maps.save_usual(n, _str(data, "map"), road)})
    except maps.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except maps.Refused as e:
        raise Refusal(409, "refused", str(e)) from None


def _map_list(req: Request, n: str) -> Response:
    from . import maps
    return _json(200, {"usual": maps.usual(n)})


def _map_forget(req: Request, n: str) -> Response:
    from . import maps
    try:
        return _json(200, {"usual": maps.forget(n, _str(_body(req), "name"))})
    except maps.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None


def _card(req: Request, n: str) -> Response:
    return _json(200, {"card": _card_json(_card_action(n, _body(req)))})


def quote_text(text: str, quotes: list[dict]) -> str:
    """The ↩ Reply cards made into the message, exactly as the web's composer writes them (web.js quoteText and
    takeQuote), so both clients send the same text: each quote's lines as "> " lines (with where it is from first, when
    quoted from a document or a pinned card), its answer after it; when any is answered the text goes first, else
    last; the non-empty pieces joined by a blank line."""
    if not quotes:
        return text
    pairs, answered = [], False
    for q in quotes:
        quoted = _quote_lines(q)
        answer = q["answer"].strip()
        pairs.append(f"{quoted}\n\n{answer}" if answer else quoted)
        answered = answered or bool(answer)
    rest = text.strip()
    return "\n\n".join(p for p in ([rest, *pairs] if answered else [*pairs, rest]) if p)


def _quote_lines(q: dict) -> str:
    source = q.get("source") or (f"from notes/docs/{q['doc']}" if q.get("doc") and not q.get("card") else "")
    return (f"> ({source})\n" if source else "") + "\n".join(
        f"> {line}".rstrip() for line in re.split(r"\r?\n", q["quote"].strip()))


def _quotes(raw: str) -> list[dict]:
    try:
        quotes = json.loads(raw or "[]")
    except ValueError:
        quotes = None
    if not isinstance(quotes, list) or not all(
            isinstance(q, dict) and all(isinstance(q.get(k, ""), str) for k in ("quote", "answer", "doc", "card"))
            and isinstance(q.get("quote"), str) for q in quotes):
        raise Refusal(400, "bad_request", "quotes is a JSON list of {quote, answer, doc, card}.")
    return [{key: q.get(key, "") for key in ("quote", "answer", "doc", "card")} for q in quotes]


def _resolve_card_quotes(name: str, cid: str, quotes: list[dict]) -> None:
    ids = {q["card"] for q in quotes if q.get("card")}
    sources = _card_quote_sources(name, cid, ids)
    for q in quotes:
        if q.get("card"):
            q["source"] = sources.get(q["card"], "")


def _card_quote_sources(name: str, cid: str, ids: set[str]) -> dict[str, str]:
    from . import pinned_cards, web_chat
    if not ids:
        return {}
    try:
        chat = web_chat.target(name, cid, writing=False)
        if not chat:
            return {}
        rows = pinned_cards.active(name, chat["id"]) + pinned_cards.closed(name, chat["id"])
    except (OSError, ValueError, web_chat.Refused):
        return {}
    return {row["id"]: f"from the card «{' '.join(row['title'].splitlines())}», {row['id']}"
            for row in rows if row["id"] in ids}


def _platform(req: Request) -> str:
    return web.devices().get(req.device, {}).get("platform") or ""


def _receipts(req: Request, n: str) -> Response:
    from . import receipts

    events = _body(req).get("events")
    try:
        recorded = receipts.submit(n, events, _platform(req))
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"ok": True, "recorded": recorded})


def _photo_codes(raw: str, indices: dict[int, int]) -> dict[int, list[tuple[str, str, bool]]]:
    if len(raw) > 400_000:             # 32 entries even if each Unicode character is a JSON surrogate pair
        raise ValueError("field too long")
    entries = json.loads(raw)
    if not isinstance(entries, list) or len(entries) > 32:
        raise ValueError("expected an array of at most 32 entries")
    codes = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() - {"cut"} != {"j", "type", "value"}:
            raise ValueError("expected j, type and value")
        if type(cut := entry.get("cut", False)) is not bool:
            raise ValueError("invalid cut")
        j, kind, value = entry["j"], entry["type"], entry["value"]
        if type(j) is not int or j not in indices:
            raise ValueError("invalid file index")
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,39}", kind):
            raise ValueError("invalid code type")
        if not isinstance(value, str) or not 1 <= len(value) <= 1000:
            raise ValueError("invalid code value")
        codes.setdefault(indices[j], []).append((kind, value, cut))
    return codes


def _send(req: Request, n: str) -> Response:
    """The web's /chat/<n>/send path: web_chat.send (a new reply, or an interjection while one runs), queue (after the
    running reply) or background (its next cycle). The same `mid` again is not sent twice (web_chat)."""
    from . import dictation, file_card, manner, receipts, reply_links, surface, vision, voices, web_chat
    try:
        fields, files, indices = web_chat.multipart_parts(req.headers.get("content-type", ""), req.body)
    except web_chat.Refused as e:
        raise Refusal(400, "bad_request", f"The body must be multipart/form-data: {e}") from None
    mid, mode, retry_of = fields.get("mid", ""), fields.get("mode") or "now", fields.get("retry_of", "")
    if not MID.fullmatch(mid):
        raise Refusal(400, "bad_request", "mid is required: 1–64 letters, digits, - or _ (a UUID).")
    if mode not in ("now", "queue", "background"):
        raise Refusal(400, "bad_request", "mode is now, queue or background.")
    if retry_of and (mode != "now" or not retry_of.isdigit()):
        raise Refusal(400, "bad_request", "retry_of is a reply's k, sent with mode now.")
    voice = fields.get("voice", "0")
    if voice not in ("0", "1", ""):
        raise Refusal(400, "bad_request", 'voice is "1" (spoken) or "0" (typed).')
    voice = voice == "1"
    if voice and mode == "background":
        raise Refusal(400, "bad_request", "voice is for a chat message (mode now or queue), not for its next cycle.")
    raw_manner = fields.get("manner", "")
    if raw_manner and not voice:
        raise Refusal(400, "bad_request", "manner is only for spoken messages (voice=1).")
    parsed_manner = None
    if raw_manner and voices.hears_manner(n):
        try:
            parsed_manner = manner.parse(raw_manner, fields.get("text", ""))
        except ValueError as e:
            log(f"{n}: ignored spoken manner ({e})")
    key_id = fields.get("mailbox_key_id")
    if key_id is not None and (mode != "now" or not mid.startswith("watch-")):
        raise Refusal(400, "bad_request", "A mailbox key id is for a Watch send.")
    quotes = _quotes(fields.get("quotes", ""))
    _resolve_card_quotes(n, fields.get("cid", ""), quotes)
    text = quote_text(fields.get("text", ""), quotes)
    login = _login(req)
    target = receipts.reply_target(fields.get("in_reply_to"))
    context = {"looking": fields["looking"]} if "looking" in fields else {}
    if "codes" in fields:
        try:
            if codes := _photo_codes(fields["codes"], indices):
                context["codes"] = codes
        except (ValueError, RecursionError):
            log(f"{n}: ignored malformed photo codes")
    try:
        if mode == "background":
            file, said = web_chat.background(n, login, text, files, mid=mid, cid=fields.get("cid", ""), **context)
            if "file" in target:
                reply_links.record(n, target["file"], f"send:{n}:{mid}", client="app")
            if target:
                receipts.note(n, target, receipts.device_source(_platform(req)), "reply")
            return _said(said, chat=None, file=file or None)
        context["surface"] = surface.parse(fields.get("surface"))
        if voice and dictation.was_unsure(n, fields.get("text", ""), mid):
            context["unsure"] = True
        sender = web_chat.queue if mode == "queue" else web_chat.send
        kwargs = dict(mid=mid, voice=voice, cid=fields.get("cid", ""), manner=parsed_manner, **context)
        if mode == "now":
            kwargs["retry_of"] = retry_of
        mailbox = (web.mailbox_send(req.device, PLATFORMS, key_id) if key_id is not None
                   else contextlib.nullcontext(True))
        with mailbox as current:
            if not current:
                raise Refusal(409, "off", "This Watch mailbox key is no longer active.")
            if isinstance(file := target.get("file"), str) and file and files and all(vision.sniff(data) for _, data in files):
                draft = None
                with contextlib.suppress(Refusal):  # an unknown or foreign reply identity is an ordinary send
                    question = _question(n, file)
                    draft = file_card.of_message(n, question)
                if draft and draft["want"]["kind"] == "photo":
                    def deliver(told):
                        chat = web_chat.load(kwargs["cid"]) if kwargs["cid"] not in ("", web_chat.FROM) else None
                        to = {"cid": web_chat.FROM} if chat and chat["instance"] == n and chat["state"] == "ended" else {}
                        return sender(n, login, text, files, attachment_note=told, **{**kwargs, **to})

                    if answer := _file_answer(n, question, mid, receipts.device_source(_platform(req)),
                                              photo=True, send=deliver):
                        return answer
            chat, said = sender(n, login, text, files, **kwargs)
    except web.MailboxUnpaired:
        raise _unpaired(req) from None
    except web_chat.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    if "file" in target:
        reply_links.record(n, target["file"], f"send:{n}:{mid}", client="app")
    if target:
        receipts.note(n, target, receipts.device_source(_platform(req)), "reply")
    return _said(said, chat=web_chat.public_id(n, (chat or {}).get("id")), file=None)


def _photo_original(req: Request, n: str) -> Response:
    from . import messages, photo_originals, vision, web_chat

    mid, index = req.query.get("mid", ""), req.query.get("j", "")
    if not MID.fullmatch(mid) or not re.fullmatch(r"[0-9]{1,20}", index):
        raise Refusal(400, "bad_request", "A valid mid and a zero-based file index j are required.")
    if len(req.body) > messages.ATTACH_MAX_BYTES:
        raise Refusal(413, "too_large", "The original is too large.")
    if not vision.sniff(req.body):
        raise Refusal(400, "bad_request", "The original must be a JPEG, PNG, WebP or GIF image.")
    path = web_chat.operator_attachment(n, mid, int(index))
    if path is None:
        raise Refusal(404, "not_found", "No such attachment in this instance's messages.")
    try:
        photo_originals.store(n, path, req.body)
    except (FileNotFoundError, core.UnsafePath, core.TooBig):
        raise Refusal(404, "not_found", "The attachment is unavailable.") from None
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"stored": True})


def _marked_source(n: str, url: str) -> tuple[str, str, bytes]:
    from . import web_chat

    invalid = Refusal(400, "bad_request", "Send the server-relative URL of the PDF you opened.")
    missing = Refusal(404, "not_found", "No such file in this instance.")
    if re.search(r"%(?![0-9a-fA-F]{2})|[\s\x00-\x1f\x7f#]", url):
        raise invalid
    r = None
    source_path = ""
    indices = r"/([0-9]{1,10})/([0-9]{1,10})"
    if m := re.fullmatch(rf"{PREFIX}/file/chat/{CID}{indices}", url):
        row = web_chat.load(m["cid"])
        if row and row.get("instance") == n:
            r = web._chat_file(m["cid"], int(m[2]), int(m[3]))
    elif m := re.fullmatch(rf"{PREFIX}/file/message/([^/?]+)/([0-9]{{1,10}})", url):
        try:
            file = urllib.parse.unquote(m[1], errors="strict")
        except UnicodeError:
            raise invalid from None
        if file in (".", "..") or re.search(r"[/\\\x00-\x1f\x7f]", file):
            raise invalid
        row = web._message(file)
        if row and n in (row.get("from"), row.get("to")):
            r = web._file(file, int(m[2]))
    elif m := re.fullmatch(rf"{PREFIX}/file/instance/{N}\?path=([^&]+)", url):
        try:
            source_path = urllib.parse.unquote_plus(m[2], errors="strict")
        except UnicodeError:
            raise invalid from None
        if (source_path.startswith("/") or re.search(r"[\\\x00-\x1f\x7f]", source_path)
                or ".." in source_path.split("/")):
            raise invalid
        if m["n"] == n:
            try:
                r = web._instance_file(n, source_path)
            except SystemExit:
                raise missing from None
    else:
        raise invalid
    if r is None or r.status != 200:
        if r is not None and r.status == 413:
            raise Refusal(413, "too_large", r.body.decode())
        raise missing
    filename = urllib.parse.unquote(r.headers["Content-Disposition"].split("''", 1)[1])
    return filename, source_path or filename, r.body


def _file_question(n: str, file: str) -> dict:
    from . import file_card
    question = _question(n, file)
    draft = file_card.of_message(n, question)
    if not draft or draft["want"]["kind"] != "marks":
        raise Refusal(404, "not_found", "No such PDF request from this instance.")
    return question


def _delivered(n: str, mid: str) -> bool:
    from . import messages, web_chat
    return bool(web_chat.sent_chat(n, mid) or messages.sent_mid(n, mid))


def _file_settled(n: str, question: dict, draft: dict, stored: dict, client: str, source: str) -> tuple[dict, dict | None]:
    """(the request, its kept answer), after finishing what a crash cut short: a return or a decline that reached the
    instance settles, one that never did is dropped and the card still waits; a closed request leaves the operator's
    inbox. The caller holds questions.lock."""
    from . import file_card, messages, questions, web_chat
    file = question["file"]
    old, attempt = stored.get(file), draft.get("return_attempt")
    if draft["state"] == "pending" and attempt:
        if web_chat.sent_chat(n, attempt["mid"]):
            draft = file_card.settle(n, draft, "returned", returned=attempt["answer"]["ts"], signed=attempt["signed"],
                                     marked=attempt["marked"])
        else:
            draft = file_card.settle(n, draft, "pending", return_attempt=None)
    elif draft["state"] == "pending" and old:
        if not _delivered(n, old["mid"]):
            del stored[file]
            questions.save_answers(stored)
            return draft, None
        draft = file_card.settle(n, draft, "declined")
    if draft["state"] == "returned" and not old:
        old = {"mid": attempt["mid"], "said": "", "answer": attempt["answer"]}
    if old and draft["state"] in ("returned", "declined") and (
            file not in stored or (messages.OPERATOR_INBOX / file).exists()):
        _finish_answer(n, file, old["mid"], old["answer"], old["said"] or f"already sent to {n}", stored, client, source,
                       missing_ok=True)
    elif draft["state"] != "pending":                  # replaced by a newer request, or never shown
        with contextlib.suppress(FileNotFoundError):
            messages._archive(messages.OPERATOR_INBOX / file, "reply")
    return draft, stored.get(file)


def settle_files(n: str) -> None:
    """Settle the file requests whose answer a crash left half recorded, whoever looks first. It waits only while one is
    being answered."""
    from . import messages, outbox, questions
    def cut(d):
        if not (card := d.get("card")):
            return False
        answered = card in questions.answers()
        if d["state"] == "pending":
            return d.get("return_attempt") or answered
        return (messages.OPERATOR_INBOX / card).exists() or d["state"] == "returned" and not answered
    if not any(map(cut, outbox.files(n))):
        return
    try:
        with questions.lock():
            for d in list(filter(cut, outbox.files(n))):
                _file_settled(n, _question(n, d["card"]), d, dict(questions.answers()), "app", "")
    except (OSError, Refusal, outbox.Refused) as e:            # the chat still opens; the next look tries again
        log(f"{n}: a file request's answer could not be settled: {e}")


def _file_answer(n: str, question: dict, mid: str, receipt_source: str, *, photo: bool = False, signed: bool = False,
                 copy: dict | None = None, extra: dict | None = None, send=None) -> Response | None:
    """Answer a file request with the file that comes back, whatever its kind and the route it came by.

    `send(told)` delivers or queues it and returns (chat, said). `copy` is the marked file's {name, sha256}.
    `extra` goes back to the app. Without `send` it only checks a marks request. For a photo, None means to send it
    as a normal message. The same mid settles a delivery that a crash left unsettled."""
    from . import file_card, messages, outbox, questions, web_chat

    file = question["file"]
    with questions.lock(), web_chat._inst_lock(n):
        draft = file_card.of_message(n, question)
        if not draft or draft["want"]["kind"] != ("photo" if photo else "marks"):
            if photo:
                return None
            raise Refusal(404, "not_found", "No such file request from this instance.")
        if signed and draft["want"]["purpose"] != "signature":
            raise Refusal(400, "bad_request", "Only a signature request accepts signed.")
        stored = dict(questions.answers())
        draft, old = _file_settled(n, question, draft, stored, "app", receipt_source)
        attempt = draft.get("return_attempt") or {}
        if draft["state"] == "returned" and old and attempt.get("mid") == mid and attempt["signed"] == signed:
            sent = web_chat.sent_chat(n, mid)
            return _said(old["said"], chat=web_chat.public_id(n, sent["id"]) if sent else None, file=None,
                         **attempt["extra"], answer={**old["answer"], "ts": stamp(old["answer"]["ts"])})
        if draft["state"] != "pending" or old or file not in messages._unread("operator"):
            if photo:
                return None
            raise Refusal(409, "closed", "This request was already answered or closed.")
        if _delivered(n, mid):
            if photo:
                return None
            raise Refusal(409, "closed", "This message id was already used.")
        if send is None:
            return None
        attempt = {"mid": mid, "signed": signed, "marked": copy, "extra": extra or {},
                   "answer": questions.validate_answer(question["choices"], {"picked": [0]})}
        # Keep the delivered bytes' identity across a crash between send and settlement.
        outbox.update(n, draft["id"], return_attempt=attempt)
        try:
            sent, said = send(file_card.told(draft, signed))
        except BaseException:
            if not web_chat.sent_chat(n, mid):
                outbox.update(n, draft["id"], return_attempt=None)
            raise
        answer = attempt["answer"]
        file_card.settle(n, draft, "returned", returned=answer["ts"], signed=signed, marked=attempt["marked"])
        result = _finish_answer(n, file, mid, answer, said, stored, "app", receipt_source, missing_ok=True)
        return _said(said, chat=web_chat.public_id(n, sent["id"]), file=None, **attempt["extra"],
                     answer=result["answer"])


def _marked(req: Request, n: str) -> Response:
    from . import messages, pdfmarks, surface, web_chat

    ctype = req.headers.get("content-type", "")
    try:
        if ctype.split(";", 1)[0].strip().lower() != "multipart/form-data":
            raise web_chat.Refused("expected a multipart form")
        fields, files = web_chat.parse_multipart(ctype, req.body, keep_empty=True)
    except web_chat.Refused as e:
        raise Refusal(400, "bad_request", f"The body must be multipart/form-data: {e}") from None
    mid = fields.get("mid", "")
    if not MID.fullmatch(mid):
        raise Refusal(400, "bad_request", "mid is required: 1–64 letters, digits, - or _ (a UUID).")
    cid = fields.get("cid", "")
    login = _login(req)
    card = fields.get("card", "")
    signed = fields.get("signed", "")
    if signed not in ("", "1") or signed and not card:
        raise Refusal(400, "bad_request", "Send signed=1 only with a signature request card.")
    question = _file_question(n, card) if card else None
    device = ""
    if question:
        from . import receipts
        if fields.get("source") != file_url(f"message/{card}/0"):
            raise Refusal(400, "bad_request", "Send the URL of this request's PDF.")
        device = receipts.device_source(_platform(req))
        if sent := _file_answer(n, question, mid, device, signed=signed == "1"):
            return sent

    def already_sent():
        if chat := web_chat.sent_chat(n, mid):
            return _said(f"already sent to {n}", chat=web_chat.public_id(n, chat["id"]), file=None)
        if messages.sent_mid(n, mid):
            return _said(f"already sent to {n} for its next cycle", chat=None, file=None)
        return None

    if not question:
        with web_chat._inst_lock(n):
            if sent := already_sent():
                return sent
    digest, count = fields.get("sha256", ""), fields.get("page_count", "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Refusal(400, "bad_request", "sha256 must be 64 lowercase hexadecimal digits.")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", count):
        raise Refusal(400, "bad_marks", "page_count must be a positive whole number.")
    filename, source, original = _marked_source(n, fields.get("source", ""))
    if question:
        from . import file_card
        want = file_card.of_message(n, question)["want"]
        if int(count) != want["page_count"]:
            raise Refusal(400, "bad_marks", "page_count must match the request's PDF.")
        if digest != want["sha256"]:
            raise Refusal(409, "changed", "The PDF changed since it was opened. Nothing was sent.")
    if hashlib.sha256(original).hexdigest() != digest:
        raise Refusal(409, "changed", "The PDF changed since it was opened. Nothing was sent.")
    stem = Path(filename).stem
    stem = "".join(c if c.isprintable() and c != "\\" else "_" for c in stem)
    if not stem.endswith("(marked)"):
        stem += " (marked)"
    base = stem.removesuffix("(marked)").encode()

    def marked_name(end: str) -> str:
        suffix = "(marked)" + end
        return base[:255 - len(suffix)].decode(errors="ignore") + suffix

    try:
        marks = pdfmarks.pages(files, int(count))
        with pdfmarks.compose(original, int(count), marks) as (pdf, previews, save):
            pictures = [(marked_name(f"-page-{page:03d}.png"), path) for page, path in previews]
            pages = ", ".join(str(page) for page in sorted(marks))
            label = "page" if len(marks) == 1 else "pages"
            note = (f"This is the operator's marked copy of {json.dumps(source, ensure_ascii=False)}. "
                    f"The operator wrote on {label} {pages} of {count}. These pictures show the marked pages. "
                    "Handwriting can be misread. Check figures and dates with the operator. "
                    "Look at them before you answer: they are deleted after your answer, and the marked PDF stays.")
            if question:
                name = marked_name(".pdf")

                def deliver(told):
                    to = cid or "from"
                    if to != "from" and ((chat := _chat_of(n, to))["state"] == "ended" or web_chat.is_from(chat)):
                        to = "from"
                    return web_chat.send(n, login, fields.get("text", ""), [(name, pdf)], mid=mid, cid=to, quoted=False,
                                         surface=surface.parse(fields.get("surface")), pictures=pictures,
                                         attachment_note=f"{note} {told}")

                return _file_answer(n, question, mid, device, signed=signed == "1", extra={"save": save}, send=deliver,
                                    copy={"name": name, "sha256": hashlib.sha256(pdf).hexdigest()})
            note += " The marks alone do not declare the document signed or finished."
            with web_chat._inst_lock(n):
                if sent := already_sent():
                    return sent
                chat, said = web_chat.send(n, login, fields.get("text", ""), [(marked_name(".pdf"), pdf)], mid=mid,
                                          cid=cid, surface=surface.parse(fields.get("surface")), pictures=pictures,
                                          attachment_note=note)
    except pdfmarks.BadMarks as e:
        raise Refusal(400, "bad_marks", str(e)) from None
    except (pdfmarks.Unreadable, web_chat.Refused) as e:
        raise Refusal(409, "refused", str(e)) from None
    except pdfmarks.TooLarge as e:
        raise Refusal(413, "too_large", str(e)) from None
    except pdfmarks.Unavailable as e:
        raise Refusal(503, "unavailable", str(e)) from None
    return _said(said, chat=web_chat.public_id(n, (chat or {}).get("id")), file=None, save=save)


def _answer(req: Request, n: str) -> Response:
    from . import receipts, surface
    data = _body(req)
    return _json(200, _answer_question(n, _login(req), data, client="app",
                                       source=receipts.device_source(_platform(req)),
                                       surface=surface.parse(data.get("surface"))))


def answer_question(n: str, login: str, data: dict) -> dict:
    """Answer a choice card through the ordinary Reply delivery path, once per question."""
    return _answer_question(n, login, data, client="app")


def _question(n: str, file: str) -> dict:
    from . import messages
    question = next((m for m in messages.history() if m["file"] == file and m["from"] == n
                     and m["to"] == "operator" and m["kind"] == "question"), None)
    if question is None:
        raise Refusal(404, "not_found", "No such question from this instance.")
    return question


def _finish_answer(n: str, file: str, mid: str, answer: dict, said: str, stored: dict, client: str, source: str,
                   *, missing_ok: bool = False) -> dict:
    from . import messages, questions, receipts, reply_links
    try:
        messages._archive(messages.OPERATOR_INBOX / file, "reply")
    except FileNotFoundError:
        if not missing_ok:
            raise
    reply_links.record(n, file, f"send:{n}:{mid}", client=client)
    stored[file] = {"mid": mid, "said": said, "answer": answer}
    questions.save_answers(stored)
    receipts.note(n, {"file": file}, source, "answer")
    apns.refresh_widgets()
    return {"said": said, "mid": mid, "answer": {**answer, "ts": stamp(answer["ts"])}}


def _answer_question(n: str, login: str, data: dict, *, client: str, source: str = "",
                     surface: dict | None = None) -> dict:
    from . import action_ticket, docs_card, file_card, mail_card, messages, outbox, questions, web_chat
    mid, cid, file = (data.get(k) for k in ("mid", "cid", "file"))
    if not isinstance(mid, str) or not MID.fullmatch(mid):
        raise Refusal(400, "bad_answer", "mid is required: 1–64 letters, digits, - or _.")
    if not isinstance(cid, str) or not cid:
        raise Refusal(400, "bad_answer", "cid is required: a thread id or from.")
    if data.get("voice") is not None and not isinstance(data["voice"], bool):        # 1 == True, and would be ignored
        raise Refusal(400, "bad_answer", "voice must be true or false.")
    question = _question(n, file)
    with questions.lock():
        stored = dict(questions.answers())
        draft = outbox.of_card(n, file) or outbox.mail_of(n, question) or outbox.browser_of(n, question) \
            or docs_card.of_message(n, question) or outbox.ticket_of(n, question) or file_card.of_message(n, question)
        if draft and draft.get("app") not in ("gchat", "gmail", "browser", "gdoc", "ssh", "confirm", "file"):
            draft = None
        if data.get("mail") is not None and not (draft and draft["app"] == "gmail"):
            raise Refusal(400, "bad_answer", "mail is only accepted on an email draft.")
        if data.get("text") is not None and not (draft and draft["app"] == "gchat"):
            raise Refusal(400, "bad_answer", "text is only accepted on a Google Chat draft.")
        if draft and draft["app"] == "browser" and data.get("picked") == [0] and data.get("other"):
            raise Refusal(400, "bad_answer", "Do it cannot include extra text.")
        if draft and draft["app"] == "gdoc" and data.get("picked") == [0] and data.get("other"):
            raise Refusal(400, "bad_answer", "Apply cannot include extra text.")
        if draft and draft["app"] in ("ssh", "confirm") and data.get("other") \
                and action_ticket.choice(draft, data.get("picked")) != "decline":
            label = question["choices"]["options"][data["picked"][0]]["label"]
            raise Refusal(400, "bad_answer", f"{label} cannot include extra text.")
        old = stored.get(file)
        file_request = draft and draft["app"] == "file"
        if file_request:
            draft, old = _file_settled(n, question, draft, stored, client, source)
        if file_request and (draft["state"] != "pending" or old):
            if old and old["mid"] == mid and draft["state"] == "declined":
                return {"said": old["said"], "answer": {**old["answer"], "ts": stamp(old["answer"]["ts"])}}
            raise Refusal(409, "closed", "This request was already answered or closed.")
        if old and (old["mid"] == mid or draft and draft["app"] == "browser"):
            return {"said": old["said"], "mid": old["mid"], "answer": {**old["answer"], "ts": stamp(old["answer"]["ts"])}}
        if draft and draft["app"] == "gmail" and draft["state"] == "gone" and draft.get("attempt") \
                and data.get("picked") in ([0], [1]):
            raise Refusal(409, "not_sent", f"This draft was {mail_card.ended(draft)}.")
        if old:
            # An "answered" Send shows as sent: not when it carries changes that did not go out (another device's, or
            # made after an answer lost on its way back).
            if draft and draft["app"] == "gmail" and draft["state"] == "sent" and data.get("picked") == [0]:
                _mail_answered(n, draft, {"picked": [0]}, data.get("mail"))
            raise Refusal(409, "answered", "This question was already answered.",
                          answer={**old["answer"], "ts": stamp(old["answer"]["ts"])})
        # A late card adds nothing, except to acknowledge a Chat draft already sent in words.
        if file not in messages._unread("operator") and not (
                draft and draft["state"] == "sent" and data.get("picked") == [0]):
            raise Refusal(409, "closed", "This question was already answered or closed.")
        try:
            answer = questions.validate_answer(question.get("choices"), data)
        except ValueError as e:
            raise Refusal(400, "bad_answer", str(e)) from None
        if file_request and answer["picked"] == [0]:
            action = "take the photo" if draft["want"]["kind"] == "photo" else "write on the PDF"
            raise Refusal(409, "not_sent", f"Open this card in an updated SHAFT app on iPhone or iPad to {action}.")
        chat = None
        if cid != "from":
            chat = web_chat.load(cid)
            if not chat or chat.get("instance") != n:
                raise Refusal(404, "not_found", "No such thread from this instance.")
        # A Chat draft's card: Send sends it now, as the operator, before the answer is kept — a send that fails
        # keeps nothing, and the card stays to try again.
        # Quote only the first line of cards that carry their own detail.
        asked = {**question, "text": question["text"].split("\n", 1)[0]} \
            if draft and draft["app"] in ("browser", "gchat", "gdoc", "ssh", "confirm", "file") else question
        text = questions.reply_text(asked, answer) + (
            _mail_answered(n, draft, answer, data.get("mail")) if draft and draft["app"] == "gmail"
            else _doc_answered(n, draft, answer) if draft and draft["app"] == "gdoc"
            else _ticket_answered(n, draft, answer) if draft and draft["app"] in ("ssh", "confirm")
            else "\n\n" + file_card.told(draft, None) if file_request
            else _draft_answered(n, draft, answer, data.get("text")))
        # Recorded before it is delivered: a store that cannot be written stops the delivery, so a second device can
        # never deliver a different answer because the first one's was not kept. A refused delivery takes it back.
        stored[file] = {"mid": mid, "said": "", "answer": answer}
        questions.save_answers(stored)
        try:
            # From and ended threads use the next-cycle Reply path specified by the card contract; answered in Talk, From
            # gets a reply now, as what is said there does (#689). quoted=False: the
            # answer closes its own question only, never another whose text its quote happens to match
            aloud = data.get("voice") is True
            if chat and chat.get("state") == "ended" or not aloud and (cid == "from" or web_chat.is_from(chat)):
                _, said = web_chat.background(n, login, text, [], mid=mid, cid=cid, in_reply_to=file, quoted=False)
            else:
                _, said = web_chat.send(n, login, text, [], mid=mid, cid=cid, quoted=False, surface=surface,
                                        **({"voice": True} if aloud else {}))
        except BaseException as e:
            if isinstance(e, Exception) and draft and draft["app"] == "gmail" and answer["picked"] in ([0], [1]):
                settled = outbox.get(n, draft["id"])
                if settled["state"] == "sent":
                    done = "The email was sent."
                elif settled["state"] == "gone" and settled.get("attempt"):
                    done = f"This draft was {mail_card.ended(settled)}."
                elif settled.get("attempt"):
                    done = "Nothing more was sent from the card."
                else:
                    done = "Nothing was sent from the card."
                said = f"{done} {n} was not told: {e}"   # nothing is left to press: the card closes
            elif isinstance(e, Exception) and draft and draft["app"] == "gdoc" and answer["picked"] == [0]:
                said = f"{docs_card.said(outbox.get(n, draft['id']))} {n} was not told: {e}"
            elif isinstance(e, web_chat.Refused) and draft and draft["app"] == "browser":
                said = outbox.get(n, draft["id"])["outcome"] + f" The instance was not told: {e}"
            else:
                if draft and draft["app"] in ("ssh", "confirm"):
                    action_ticket.take_back(draft["app"], n, draft["id"])
                stored.pop(file)
                questions.save_answers(stored)
                if isinstance(e, web_chat.Refused):
                    raise Refusal(409, "refused", str(e)) from None
                raise
        if file_request:
            file_card.settle(n, draft, "declined")
        if draft and draft["app"] == "browser":
            outcome = outbox.get(n, draft["id"]).get("outcome", "")
            if outcome and not said.startswith(outcome):
                said = outcome
        if draft and draft["app"] == "gdoc" and answer["picked"] == [0]:
            outcome = docs_card.said(outbox.get(n, draft["id"]))
            if not said.startswith(outcome):
                said = outcome
        missing_ok = bool(draft and (outbox.get(n, draft["id"])["state"] in ("sent", "gone", "replaced")
                                     or draft["app"] in ("browser", "file")))
        return _finish_answer(n, file, mid, answer, said, stored, client, source, missing_ok=missing_ok)


def _draft_answered(n: str, draft: dict | None, answer: dict, text=None) -> str:
    """What a draft's card answer did (outbox.py), said to the instance after the answer: Send posts the Chat draft as
    the operator (grant and scope checked again), Don't send discards it. Other words alone leave it waiting. A send
    Google refuses is the answer's refusal: nothing is kept."""
    from . import google, outbox
    from .core import gchat_grants, secrets_env
    from .dashboard import clean
    if not draft:
        return ""
    if draft["app"] == "browser":
        from . import browser_act
        return "\n\n" + browser_act.execute(n, draft, answer["picked"], answer["other"])

    def edited_note(sent: dict) -> str:
        if note := outbox.edited_note(n, sent):
            if answer["picked"] == [0]:
                answer["text"] = sent["text"]
            return "\n\n" + note
        return ""

    def already_sent(sent: dict) -> str:
        if text is not None and text != sent["text"]:
            raise Refusal(409, "not_sent", "This draft was already sent and these changes were not.")
        return f"\n\n(Already sent to {sent['label']}.)" + edited_note(sent)

    picked = answer["picked"]
    if picked == [1]:   # under the lock a send holds: one sent meanwhile is said as sent, never as discarded
        settled = outbox.discard(n, draft["id"], answer["ts"])
        state = settled["state"]
        if state == "discarded" and draft["state"] == "pending":
            return "\n\n(Draft discarded: nothing was sent.)"
        return f"\n\n(This draft was {state} already.)" + edited_note(settled)
    if picked != [0]:
        return ""
    if text is not None:
        if not isinstance(text, str):
            raise Refusal(400, "bad_answer", "text must be a string.")
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not 1 <= len(text) <= outbox.TEXT_MAX:
            raise Refusal(400, "bad_answer", f"text must be 1–{outbox.TEXT_MAX} characters.")
        if text == clean(draft["text"]).strip():   # the web page shows tabs as spaces: not an edit
            text = draft["text"]
    if draft["state"] == "sent":
        return already_sent(draft)
    if draft["state"] != "pending":
        raise Refusal(409, "not_sent", f"This draft was {draft['state']}: nothing was sent.")
    if not any(g["account"] == draft["account"] and g.get("send") for g in gchat_grants(n)):
        raise Refusal(409, "not_sent", f"Not sent: {n} no longer has Google Chat drafts on {draft['account']}.")
    try:
        acct = google.Account(draft["account"], secrets_env()).require(google.CHAT_SEND)
        sent = outbox.send_gchat(n, draft, acct, "card", text=text)
    except outbox.Refused as e:
        if (now := outbox.get(n, draft["id"]))["state"] == "sent":   # sent meanwhile, in words: done, not refused
            return already_sent(now)
        raise Refusal(409, "not_sent", f"Not sent: {e}") from None
    except Exception as e:   # Google's refusal or a network failure: said as it is, so he can retry or log in again
        raise Refusal(502, "not_sent", f"Not sent: {type(e).__name__}: {e}") from None
    return edited_note(sent) or f"\n\n(Sent to {sent['label']} in Google Chat as the operator, at {sent['sent'][11:16]}.)"


def _mail_answered(n: str, draft: dict, answer: dict, value) -> str:
    """What an email draft's card answer did (mail_card.py), said to the instance after the answer: Send sends the Gmail
    draft as the card shows it; Don't send leaves it in Gmail's Drafts, saving any edits when `mail` is supplied. A
    client that does not show the email whole (an older app, a notification's button) carries no `mail`: it cannot send."""
    from . import google, mail_card, outbox
    picked = answer["picked"]
    if picked not in ([0], [1]):
        return ""
    sending = picked == [0]
    if draft.get("attempt"):
        no = "Nothing more was sent" if sending else "Could not complete Don't send"
    else:
        no = "Not sent" if sending else "Not saved"
    if sending and value is None:
        advice = ("check Gmail's Sent folder and open this email in an updated SHAFT app."
                  if draft.get("attempt") else "open this email in an updated SHAFT app, or send it from Gmail.")
        raise Refusal(409, "not_sent", f"{no}: {advice}")
    try:
        wanted = None if value is None else mail_card.validate(value)
    except ValueError as e:
        raise Refusal(400, "bad_answer", str(e)) from None
    if sending and draft["state"] == "sent":   # an earlier Send went out and its answer was not kept
        if mail_card.differs(draft, wanted):
            raise Refusal(409, "not_sent", "This email was already sent and these changes were not.")
        return "\n\n" + mail_card.sent_note(draft, draft["mail"]["text"])
    try:
        settled, text = (mail_card.send(n, draft["id"], wanted) if sending
                         else mail_card.keep(n, draft["id"], wanted, answer["ts"]))
    except mail_card.Changed as e:
        raise Refusal(409, "changed", str(e)) from None
    except outbox.Refused as e:
        raise Refusal(409, "not_sent", f"{no}: {e}") from None
    except google.ForbiddenWrite:
        raise
    except mail_card.Unknown as e:
        retry = ("The email may have gone out. Press Send again to check Gmail first." if sending
                 else "Your changes may have been saved. Press Don't send again: it checks first.")
        raise Refusal(502, "not_sent", f"{e} {retry}") from None
    except ValueError as e:
        raise Refusal(400, "bad_answer", str(e)) from None
    except Exception as e:   # Google's refusal or a network failure: said as it is, so he can retry or log in again
        what = str(e) if isinstance(e, google.ApiError) else f"{type(e).__name__}: {e}"
        if draft.get("attempt"):
            what += f" {mail_card.CHECK_SENT_NOTE}"
        raise Refusal(502, "not_sent", f"{no}: {what}", **fix_of(e)) from None
    if sending:
        return "\n\n" + mail_card.sent_note(settled, text)
    state = settled["state"]
    if state == "discarded" and draft["state"] == "pending":
        note = mail_card.STAYS_NOTE if settled.get("attempt") else mail_card.KEPT_NOTE
        if mail_card.has_draft_grant(n, settled["account"]):
            note = mail_card.kept_note(settled, text)
        return "\n\n" + note
    return f"\n\n(This draft was {mail_card.ended(settled)}.)"


def _doc_answered(n: str, draft: dict, answer: dict) -> str:
    """What a Google Doc card's answer did (docs_card.py), said to the instance after the answer. Any answer but Apply
    closes the proposal with the document as it is."""
    from . import docs_card, google, outbox
    if answer["picked"] != [0]:
        return "\n\n" + docs_card.told(docs_card.decline(n, draft["id"], answer["ts"]))
    # after a press whose answer was lost, "not applied" would be more than SHAFT knows
    no = "Nothing more was written" if draft.get("attempt") else "Not applied"
    try:
        return "\n\n" + docs_card.told(docs_card.apply(n, draft["id"]))
    except outbox.Refused as e:
        raise Refusal(409, "not_applied", f"{no}: {e}") from None
    except google.ForbiddenWrite:
        raise
    except docs_card.Unknown as e:
        raise Refusal(502, "not_applied", f"{e} The change may be in the document. Press Apply again: it checks first, "
                                          "and never makes it twice.") from None
    except Exception as e:   # Google's refusal or a network failure: said as it is, so he can retry or log in again
        what = str(e) if isinstance(e, (google.ApiError, google.AccountError)) else f"{type(e).__name__}: {e}"
        raise Refusal(502, "not_applied", f"{no}: {what}", **fix_of(e)) from None


def _ticket_answered(n: str, draft: dict, answer: dict) -> str:
    """Approve or decline a ticket and tell the instance. Its next tool call can redeem the approval."""
    from . import action_ticket, ssh_card
    picked = action_ticket.choice(draft, answer["picked"])
    settle = {"run": action_ticket.approve, "allow": action_ticket.allow, "decline": action_ticket.decline}[picked]
    app, id = draft["app"], draft["id"]
    if picked == "allow" and (why := action_ticket.cannot_allow(n, draft)):
        raise Refusal(409, "not_run", why)
    settled = settle(app, n, id, answer["ts"])
    if picked != "decline" and settled["state"] != {"run": "approved", "allow": "allowed"}[picked]:
        raise Refusal(409, "not_run", action_ticket.said(settled))
    if app == "ssh":
        return "\n\n" + ssh_card.told(settled)
    if settled["state"] == "approved":
        return f"\n\n(Action request {id}: approved. Call action_approved(id='{id}') now to carry it out, once.)"
    if settled["state"] == "allowed":
        return (f"\n\n(Action request {id}: {action_ticket.said(settled)} Call action_approved(id='{id}') now to carry it "
                "out. After that make the same call again whenever you need it: it runs at once.)")
    return f"\n\n(Action request {id}: {action_ticket.said(settled)})"


def _mail_draft(req: Request, n: str) -> Response:
    """An email draft's card opens: it takes what Gmail has now. The feed carries the result."""
    from . import google, mail_card, outbox
    draft = outbox.of_card(n, _str(_body(req), "file"))
    if not draft or draft["app"] != "gmail":
        raise Refusal(404, "not_found", "No such email draft from this instance.")
    try:
        draft = mail_card.refresh(n, draft["id"])
    except outbox.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    except google.ForbiddenWrite:
        raise
    except Exception as e:
        raise Refusal(502, "unavailable", f"Gmail could not be checked: {type(e).__name__}: {e}", **fix_of(e)) from None
    return _json(200, {"mail_draft": mail_card.shown(n, draft)})


def _mail_preview(req: Request, n: str) -> Response:
    from . import google, mail, mail_preview
    data = _body(req)
    brief = data.get("brief", False)
    if not isinstance(brief, bool):
        raise Refusal(400, "bad_request", "brief must be a boolean.")
    try:
        preview = mail_preview.preview(n, data.get("url"), brief)
    except mail_preview.BadLink as e:
        raise Refusal(400, "bad_link", str(e)) from None
    except (mail_preview.NotGranted, google.AccountError) as e:
        raise Refusal(409, "refused", str(e), **fix_of(e)) from None
    except mail.NotVisible:
        raise Refusal(404, "not_found", "No such email is visible to this instance.") from None
    except mail_preview._GOOGLE_FAILURES:
        raise Refusal(502, "unavailable", "Gmail could not be checked.") from None
    return _json(200, {"mail_preview": preview})


def _action(req: Request, n: str, act: str) -> Response:
    from . import web_chat, web_seen
    data = _body(req)
    try:
        if act == "new":
            title = _str(data, "title", "")
            group = None if data.get("group_id") is None else _str(data, "group_id")
            if "fork" in data:
                fork = data["fork"]
                if not isinstance(fork, dict):
                    raise Refusal(400, "bad_request", "fork must be an object with cid and key.")
                cid, key = _str(fork, "cid"), _str(fork, "key")
                if cid != web_chat.FROM and web_chat.is_from(_chat_of(n, cid)):
                    cid = web_chat.FROM
                chat = web_chat.fork_thread(n, _login(req), cid, key, title=title, group=group)
            else:
                chat = web_chat.new_thread(n, _login(req), title=title, group=group)
            return _said("thread created", chat={"id": chat["id"], "title": web_chat.title(chat)})
        if act == "cowork":   # the Mac's Co-work mode: today's thread, made on the day's first request
            chat = web_chat.cowork_thread(n, _login(req))
            return _said("today's Co-work thread", chat={"id": chat["id"], "title": web_chat.title(chat)})
        if act == "uncycle":
            return _said(web_chat.uncycle(n, _login(req), mid=_str(data, "mid", ""), file=_str(data, "file", "")))
        if act == "unqueue":
            cid = _str(data, "cid", "")
            if cid:
                _chat_of(n, cid)
            return _said(web_chat.unqueue(n, _str(data, "mid"), cid=cid))
        if act == "requeue":    # edit a message queued for after the reply (docs/app-api.md)
            cid = _str(data, "cid", "")
            if cid:
                _chat_of(n, cid)
            return _said(web_chat.requeue(n, _str(data, "mid"), _str(data, "text", ""), cid=cid))
        if act == "recycle":    # edit a next-cycle note no run has read
            return _said(web_chat.recycle(n, _login(req), _str(data, "text", ""), mid=_str(data, "mid", ""),
                                          file=_str(data, "file", "")))
        if act in ("seen", "away"):
            cid = _str(data, "cid", "") or None
            if cid and cid != "from":
                _chat_of(n, cid)
        if act == "seen":
            version = web_chat.feed_version(_str(data, "version"))
            if not web_seen.seen(req.device, n, version, cid):
                now = web_chat.with_mail_access(n, web_chat.from_feed(n) if cid == "from" else web_chat.feed(n, cid))
                raise Refusal(409, "stale_version", "The chat moved since it was drawn: mark it seen once the new "
                                                    "version is on screen.", version=now["version"])
            return _json(200, {"unread": False, "badge": web_seen.badge(req.device)})
        if act == "away":
            at = data.get("at")
            if at is not None and not isinstance(at, (int, float)):
                raise Refusal(400, "bad_request", "at is the device's clock in Unix ms.")
            web_chat.unwatch(n, req.device, at, cid=cid)
            return _json(200, {"ok": True})
        if act == "model":                # Main may not exist yet: set_model makes it, as a first message does
            if type(once := data.get("once", False)) is not bool:
                raise Refusal(400, "bad_request", "once is true (the next message only) or false (the conversation).")
            return _said(web_chat.set_model(n, _login(req), _str(data, "cid", ""), _str(data, "model", ""),
                                            _str(data, "effort", "") or None, once))
        cid = _str(data, "cid")
        chat = _chat_of(n, cid)
        if act == "reopen":
            return _said(web_chat.reopen(n, chat["id"]))
        if act == "rename":
            return _said(web_chat.rename(n, cid, _str(data, "title")))
        if act == "stop":                 # its relay is under the chat's id: "from" names the From conversation's
            said, reply = web_chat.stop_reply(chat["id"])
            return _said(said, reply=reply)
        if act == "end":
            return _said(web_chat.end(chat["id"], if_empty=data.get("if_empty") is True))
        return _said(web_chat.clear(n, cid))
    except web_chat.NotEmpty as e:
        raise Refusal(409, "not_empty", str(e)) from None
    except web_chat.Refused as e:
        raise Refusal(409, "refused", str(e)) from None


# -- the reply as it streams (§6.1) -------------------------------------------------------------------------------------
_held: dict[str, int] = {}                  # streams being held now, per instance
_held_lock = threading.Lock()


def held(n: str) -> int:
    """How many clients hold `n`'s stream now."""
    return _held.get(n, 0)


def sse(event: dict) -> bytes:
    """One event as Server-Sent Events: its seq as the `id` (a reconnect may send it back as Last-Event-ID), the
    event as one line of JSON."""
    return f"id: {event['seq']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


def _stream(req: Request, n: str) -> Response:
    """The running reply's events, in order, from the relay's memory (web_chat.Relay): no chat-file write, no poll
    between the API's chunk and the app. Replays those after `after`, then follows live; ends after `end`."""
    from . import web_chat
    qs = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query,
                                                     keep_blank_values=True).items()}
    raw = qs.get("after", req.headers.get("last-event-id", "0")) or "0"
    if not raw.isdigit():
        raise Refusal(400, "bad_request", "after is the seq of the last event the app has, 0 for none.")
    after, reply, at = int(raw), qs.get("reply"), web._page_ms(qs.get("at"))
    chat = _chat_of(n, qs["cid"]) if qs.get("cid") else web_chat.target(n, "", writing=False)   # none: Main
    relay = web_chat.stream_of(chat["id"]) if chat else None
    if relay is not None and reply is not None and reply != relay.id:
        if qs.get("exact_reply") == "1":
            raise Refusal(409, "not_replying", "This reply is no longer available to stream.")
        after = 0                                  # a newer reply than the app's: all of it
    if relay is None or (relay.ended is not None and len(relay.events) <= after):
        raise Refusal(409, "not_replying", f"{n} is not replying: nothing to stream.")
    dev = req.device
    # Listening to it: no push for this chat reaches this device. `watch=0`: the device follows the reply for someone
    # else (the iPhone relaying it to the Apple Watch) and still wants its push, as a feed read with `watch=0` does.
    watch = qs.get("watch", "1") != "0"
    if watch:
        web_chat.watching(n, dev, at, cid=chat["id"])

    def pour():
        sent, marked = after, time.monotonic()
        with _held_lock:
            _held[n] = _held.get(n, 0) + 1
        try:
            yield f": reply {relay.id}\n\n".encode()
            while True:
                events = relay.events_after(sent, KEEPALIVE_S)
                if watch and time.monotonic() - marked >= WATCH_EVERY_S:
                    web_chat.watching(n, dev, at, cid=chat["id"])
                    marked = time.monotonic()
                if not events:
                    yield b": keepalive\n\n"
                    continue
                yield b"".join(sse(e) for e in events)
                sent = events[-1]["seq"]
                if events[-1]["type"] == "end":
                    return
        except Exception as e:                    # noqa: BLE001 — past route(): say what broke, end the stream
            log(f"app api: {n}'s stream failed: {type(e).__name__}: {e}")
        finally:                                  # the reply ended, or the client left (web.Handler._pour closes it)
            with _held_lock:
                _held[n] -= 1
    return Response(200, b"", {"Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store"},
                    stream=pour())


def _prepare(req: Request, n: str) -> Response:
    from . import api, surface, web_chat
    body = _body(req)
    if set(body) - {"cid"}:
        raise Refusal(400, "bad_request", "Only cid is accepted.")
    cid = _str(body, "cid", "")
    if not api.PREPARE_TYPED or api.TYPED_SESSION_IDLE_S <= 0:
        return _json(200, {"warming": False, "why": "typed preparation is off"})
    try:
        chat = web_chat.target(n, cid, writing=False)
    except web_chat.Refused:
        chat = None
    if not chat or chat.get("state") == "ended":
        return _json(200, {"warming": False, "why": "there is no open chat"})
    if chat.get("reply"):
        return _json(200, {"warming": False, "why": "the conversation has a reply"})
    threading.Thread(target=web_chat.prepare_typed, args=(chat, surface.of_platform(_platform(req))), daemon=True).start()
    return _json(202, {"warming": True})


VOICE_WARM_CHARS = 4000


def _voice_warm(req: Request, n: str) -> Response:
    from . import core, opconfig, speech, surface, voices, web_chat
    body = _body(req)
    cid, text, over = _str(body, "cid", ""), _str(body, "text", "").strip(), body.get("over", False)
    if not isinstance(over, bool):
        raise Refusal(400, "bad_request", "over is true when voice mode was closed.")
    if len(text) > VOICE_WARM_CHARS:
        raise Refusal(400, "bad_request", f"text is at most {VOICE_WARM_CHARS} characters.")
    try:
        chat = web_chat.target(n, cid, writing=False)
    except web_chat.Refused:
        chat = None
    # Co-work is switched on in the Mac app, whatever the instance's voice mode says
    if opconfig.voice_mode(core.instance_config(n)) != "on" and not (chat and chat.get("cowork")):
        log(f"{n}: voice session not warmed (voice mode is off)")
        raise Refusal(409, "refused", "Voice mode is off for this instance.")
    if not text and not over:    # while the operator speaks, the engine is already up: it was warmed when Talk opened
        for voice in voices.get(n).values():
            if voice and voice["identifier"].startswith("server:"):
                speech.warm(voice["identifier"])
    if not chat or chat.get("state") == "ended":
        why = "there is no open chat"
        log(f"{n}: voice session not warmed ({why})")
        return _json(200, {"warming": False, "why": why})
    web_chat.schedule_voice_warm(chat, text, over, surface.of_platform(_platform(req)))
    return _json(202, {"warming": not over})


def _voice_heard(req: Request, n: str) -> Response:
    """How long a spoken turn took, as the device that said the answer measured it (web_chat.voice_heard)."""
    from . import web_chat
    body = _body(req)
    cid, mid = _str(body, "cid"), _str(body, "mid")
    spent = [body.get(k) for k in ("turn_end_s", "total_s")]
    if any(isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 <= s <= 3600 for s in spent):
        raise Refusal(400, "bad_request", "turn_end_s and total_s are seconds, 0 to 3600.")
    if spent[0] > spent[1]:
        raise Refusal(400, "bad_request", "turn_end_s is a part of total_s.")
    marks = body.get("marks") or {}
    if not isinstance(marks, dict) or any(k not in web_chat.VOICE_MARKS or isinstance(s, bool)
                                          or not isinstance(s, (int, float)) or not 0 <= s <= 3600
                                          for k, s in marks.items()):
        raise Refusal(400, "bad_request", "marks are seconds, 0 to 3600, by name: " + ", ".join(web_chat.VOICE_MARKS))
    try:
        chat = web_chat.target(n, cid, writing=False)
    except web_chat.Refused:
        chat = None
    if not chat or not web_chat.voice_heard(n, chat["id"], mid, *map(float, spent), marks=marks):
        raise Refusal(404, "not_found", "There is no such spoken message in this chat.")
    return _json(200, {"kept": True})


def _voice_position(req: Request, n: str) -> Response:
    from . import web_chat
    body = _body(req)
    position = {k: _str(body, k) for k in ("cid", "reply", "before", "heard", "cut", "cut_heard", "why")}
    if any(len(s) > 100000 for s in position.values()):
        raise Refusal(400, "bad_request", "Voice position strings are at most 100000 characters each.")
    for value in position.values():
        _voice_utf8(value)
    if position["why"] not in ("speech", "stop", "end", "sound"):
        raise Refusal(400, "bad_request", "why is speech, stop, end or sound.")
    try:
        chat = web_chat.target(n, position["cid"], writing=False)
    except web_chat.Refused:
        chat = None
    if not chat or not web_chat.voice_position(n, chat["id"], position):
        raise Refusal(404, "not_found", "There is no such reply in this chat.")
    return _json(200, {"kept": True})


def _voice_results(req: Request, n: str) -> Response:
    from . import opconfig, talk_results, web_chat
    body = _body(req)
    cid, session = _str(body, "cid", ""), _str(body, "session")
    said, over = body.get("said", []), body.get("over", False)
    if not talk_results.SESSION.fullmatch(session):
        raise Refusal(400, "bad_request", "session is 1 to 64 ASCII letters, digits or hyphens.")
    if not isinstance(said, list) or len(said) > 50 or any(not isinstance(file, str) for file in said):
        raise Refusal(400, "bad_request", "said is a list of at most 50 file names.")
    if not isinstance(over, bool):
        raise Refusal(400, "bad_request", "over is true when voice mode was closed.")
    try:
        chat = web_chat.target(n, cid, writing=False)
    except web_chat.Refused:
        chat = None
    if opconfig.voice_mode(core.instance_config(n)) != "on" and not (chat and chat.get("cowork")):
        raise Refusal(409, "refused", "Voice mode is off for this instance.")
    results = talk_results.poll(n, chat["id"], session, said, over, _platform(req),
                                ended=chat.get("state") == "ended",
                                cleared=(chat.get("clears") or [{}])[-1].get("at") or "") if chat else []
    return _json(200, {"results": results})


def _voice_utf8(value: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Refusal(400, "bad_request", "Voice strings must be valid UTF-8.") from None


VOICE_LOG_KINDS = ("barge", "echo", "stop", "add", "resume", "audio")
VOICE_LOG_FIELDS = ("kind", "state", "heard", "playing", "route", "words", "matched", "lag_s", "held_s", "confidence", "sound",
                    "sound_sure", "decided", "level_db", "volume", "at_s",
                    # The audio's own state, on every row; the last line on "audio" rows only.
                    "app", "cancelling", "agc", "mode", "mic_mode", "restarts", "repairs", "playing_s", "resumed_s",
                    "echo_share", "echo_db", "echo_lag_s", "play_db",
                    "why", "looks", "echo_max", "step", "of", "waited", "clicks")
# The strings an "audio" row may hold: labels. It is about the sound alone, and keeps no words.
VOICE_AUDIO_LABELS = ("kind", "why", "step", "route", "app", "mode", "mic_mode")


def _voice_log(req: Request, n: str) -> Response:
    from . import web_chat
    body = _body(req)
    cid, rows = _str(body, "cid"), body.get("rows")
    _voice_utf8(cid)
    try:
        chat = web_chat.target(n, cid, writing=False)
    except web_chat.Refused:
        chat = None
    if not chat and cid != web_chat.FROM:            # Main may not be written to yet: the log is the audio's, not the chat's
        raise Refusal(404, "not_found", "There is no such chat.")
    if not isinstance(rows, list) or len(rows) > 50:
        raise Refusal(400, "bad_request", "rows is a list of at most 50 audio observations.")
    kept = []
    for row in rows:
        if not isinstance(row, dict) or row.get("kind") not in VOICE_LOG_KINDS:
            raise Refusal(400, "bad_request", "Each row needs a kind: barge, echo, stop, add, resume or audio.")
        clean = {}
        for k in VOICE_LOG_FIELDS:
            if k not in row:
                continue
            value = row[k]
            if row["kind"] == "audio" and (k in ("heard", "playing")
                                           or isinstance(value, str) and k not in VOICE_AUDIO_LABELS):
                continue
            if isinstance(value, str):
                _voice_utf8(value)
                value = value[:300]
            elif isinstance(value, float) and not math.isfinite(value):
                raise Refusal(400, "bad_request", "Audio observation numbers must be finite.")
            elif value is not None and not isinstance(value, (int, float, bool)):
                raise Refusal(400, "bad_request", "Audio observation fields must be scalar values.")
            clean[k] = value
        kept.append(clean)
    web_chat.voice_log(n, chat["id"] if chat else web_chat.FROM, kept)
    return _json(200, {"kept": len(kept)})


def _speech(req: Request) -> Response:
    from . import speech, voices

    data = _body(req)
    if set(data) != {"voice", "text"}:
        raise Refusal(400, "bad_request", "Send voice and text.")
    voice, text = _str(data, "voice"), _str(data, "text")
    if not voice or not 1 <= len(text) <= 2000:
        raise Refusal(400, "bad_request", "Send a voice identifier and 1 to 2000 characters of text.")
    try:
        stream = speech.stream(voice, text, req.client_gone or (lambda: False), voices.said_as(voice, text))
        rate = next(stream)  # wait for the first audio before committing to a 200
    except speech.Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None
    except speech.Unavailable as exc:
        raise Refusal(503, "unavailable", str(exc)) from None
    except speech.Disconnected:
        return error(400, "bad_request", "The client disconnected.")
    return Response(200, b"", {"Content-Type": "audio/pcm", "X-Shaft-Sample-Rate": str(rate)}, stream=stream)


# -- files (§8) -------------------------------------------------------------------------------------------------------
def _preview_size(req: Request) -> int | None:
    # Request.query drops blanks, but an explicitly empty preview is invalid.
    values = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True).get("preview")
    if values is None:
        return None
    digits = values[0].lstrip("0")
    if len(values) != 1 or not re.fullmatch(r"[0-9]+", digits):
        raise Refusal(400, "bad_request", "Preview must be a positive integer.")
    return max(64, min(1600, int(digits))) if len(digits) <= 4 else 1600


def _attachment_response(r: Response | None, pixels: int | None) -> Response:
    if r is None:
        raise Refusal(404, "not_found", "No such file (any more).")
    if pixels is not None:
        from .vision import attachment_preview

        if preview := attachment_preview(r.body, pixels):
            media, data = preview
            return Response(200, data, {"Content-Type": media, "Content-Disposition": "inline"})
    return r


def _chat_file(req: Request, cid: str, k: str, j: str) -> Response:
    pixels = _preview_size(req)
    return _attachment_response(web._chat_file(cid, int(k), int(j)), pixels)


def _message_file(req: Request, file: str, j: str) -> Response:
    pixels = _preview_size(req)
    return _attachment_response(web._file(urllib.parse.unquote(file), int(j)), pixels)


def _instance_file(req: Request, n: str) -> Response:
    try:
        r = web._instance_file(n, req.query.get("path", ""))
    except SystemExit:
        raise Refusal(404, "not_found", f"No instance named {n}.") from None
    if r.status != 200:
        raise Refusal(r.status, "too_big" if r.status == 413 else "forbidden", r.body.decode())
    r.headers["Cache-Control"] = "no-store"
    return r


# -- feedback (§9) ----------------------------------------------------------------------------------------------------
def _feedback(req: Request, n: str) -> Response:
    from . import feedback, receipts
    data = _body(req)
    op = data.get("op")
    if op not in ("rate", "clear", "send", "unpend"):
        raise Refusal(400, "bad_request", "op is rate, clear, send or unpend.")
    # web.feedback_action reads a form: every field a string, as a browser posts it
    form = {k: str(v) for k, v in data.items() if isinstance(v, (str, int)) and not isinstance(v, bool)}
    if op == "rate" and "about" in data and not isinstance(data["about"], str):
        raise Refusal(409, "refused", "About must be a string.")
    try:
        said, item = web.feedback_action(n, _login(req), form)
    except ValueError as e:
        raise Refusal(409, "refused", str(e)) from None
    if op == "rate" and item:
        receipts.note(n, receipts.target_of(item["target"]), receipts.device_source(_platform(req)), "thumb")
    out = {"id": item["id"] if item and op != "clear" else None}
    if item and item["target"]["kind"] == "cycle":     # no feed carries it: the app shows this one
        out["rating"] = _cycle_rating(feedback.by_target(n).get(feedback.key(item["target"])))
    return _said(said, **out)


def _react(req: Request, n: str) -> Response:
    """The operator's emoji reaction on a message of a chat (docs/app-api.md §7.10): {cid, k} for a turn, {file} for a
    logged message; emoji "" takes it back. Never notified, never delivered (reactions)."""
    from . import receipts, web_chat
    data = _body(req)
    emoji, cid, k, file = data.get("emoji"), data.get("cid"), data.get("k"), data.get("file")
    if not isinstance(emoji, str) or not (isinstance(file, str) and file or isinstance(cid, str) and type(k) is int):
        raise Refusal(400, "bad_request", "Send emoji with cid and k, or with file.")
    try:
        held = web_chat.operator_react(n, _login(req), emoji.strip(), cid=cid or "", k=k,
                                       file=file if isinstance(file, str) else "")
    except ValueError as e:
        raise Refusal(409, "refused", str(e)) from None
    if emoji.strip():
        target = {"file": file} if isinstance(file, str) and file else {"cid": cid, "k": k}
        receipts.note(n, target, receipts.device_source(_platform(req)), "reaction")
    return _json(200, {"ok": True, "reactions": held})


# -- documents and comments (§10) -------------------------------------------------------------------------------------
def _doc_chat(req: Request, n: str) -> dict | None:
    from . import web_chat
    cid = req.query.get("cid")
    return _chat_of(n, cid) if cid else web_chat.target(n, "", writing=False)        # none: Main


def _docs(req: Request, n: str) -> Response:
    from . import doc_comments, doc_favorites, docs, web_views
    marked = web_views.in_chat(_doc_chat(req, n))
    try:
        listing = page_seen.listing(n, "docs", docs.listing(n))
    except (Exception, SystemExit) as e:          # the documents never take the chat down with them: say what failed
        log(f"app api: {n}'s documents: {type(e).__name__}: {e}")
        raise Refusal(500, "internal", f"documents not readable: {e}") from None
    try:
        counts, revs = doc_comments.open_counts(n), doc_comments.revisions(n)
    except (Exception, SystemExit) as e:          # comments never take the documents down with them
        log(f"app api: {n}'s comments: {type(e).__name__}: {e}")
        counts, revs = {}, {}
    starred, pinned = set(doc_favorites.favorites(n)), order.pinned_docs(n)
    from . import archive, archive_access
    try:
        kept = {"docs": archive.ids(n), "folders": archive.folders(n), "readers": archive_access.sees_new(n)}
    except (Exception, SystemExit) as e:          # nor the archive
        log(f"app api: the archive: {type(e).__name__}: {e}")
        kept = None
    return _json(200, {"dir": docs.DIR, "max_bytes": docs.MAX_BYTES, "can_rename": True, "archive": kept, "docs": [
        {"path": d["path"], "title": d["title"], "bytes": d["bytes"], "mtime": stamp(d["mtime"]), "sha": d["sha"],
         "changed": d["changed"], "too_big": d["sha"] == "too-big", "open_comments": counts.get(d["path"], 0), "in_chat": d["path"] in marked,
         "comments_rev": revs.get(d["path"], ""), "favorite": d["path"] in starred, "pinned": d["path"] in pinned}
        for d in listing]})


def _search_docs(req: Request) -> Response:
    from . import doc_search
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    q = query.get("q", [""])[0].strip()
    if not 2 <= len(q) <= 200:
        raise Refusal(400, "bad_request", "q must have 2 to 200 characters.")
    value = query.get("limit", ["50"])[0].lstrip("0")
    if not re.fullmatch(r"[0-9]{1,3}", value) or not 1 <= int(value) <= 100:
        raise Refusal(400, "bad_request", "limit must be an integer from 1 to 100.")
    instance = query.get("instance", [""])[0]
    if instance and instance not in core.instance_names():
        raise Refusal(404, "no_instance", f"There is no instance {instance}.")
    archived = query.get("archive", ["0"])[0] == "1"      # only an app that can open one asks
    answer = doc_search.search(q, int(value), instance, archived)
    for row in answer["results"]:
        row["mtime"] = stamp(row["mtime"])
    return _json(200, answer)


def _favorite(req: Request, n: str) -> Response:
    """§10.5.1: star one document as a favorite (`favorite` true) or take its star off, for every device."""
    from . import doc_favorites, docs
    data = _body(req)
    on = data.get("favorite", True)
    if type(on) is not bool:
        raise Refusal(400, "bad_request", "favorite is true or false.")
    rel = _doc_path(_str(data, "path", ""))
    try:
        starred = doc_favorites.set_favorite(n, rel, on)
    except doc_favorites.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except docs.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _json(200, {"path": rel, "favorite": starred})


def _doc_path(path: str) -> str:
    from . import docs
    if not path:
        raise Refusal(400, "bad_request", "Name the document: ?path=<path in notes/docs/>.")
    try:
        return docs._rel(path)
    except docs.Refused as e:
        raise Refusal(409, "refused", str(e)) from None


def _read_doc(n: str, rel: str) -> tuple[str, str]:
    from . import docs
    try:
        text, sha = docs.read(n, rel)
    except docs.Refused as e:
        if any(d["path"] == rel and d["sha"] == "too-big" for d in docs.listing(n)):
            raise Refusal(409, "too_big", f"{e}: download it instead (/app/v1/docs/{n}/raw).") from None
        raise Refusal(409, "refused", str(e)) from None
    if text is None:
        raise Refusal(404, "not_found", f"notes/docs/{rel} is not there (any more).")
    return text, sha


def _doc(req: Request, n: str) -> Response:
    from . import doc_comments, doc_history, docs, web_views
    page_seen.baseline(n)
    chat, rel = _doc_chat(req, n), _doc_path(req.query.get("path", ""))
    text, sha = _read_doc(n, rel)
    doc_history.observe(n, {rel: sha})                # a version they saw is one they can go back to
    doc_comments.settle(n, rel)
    over = web_views.overwritten(((chat or {}).get("saved_docs") or {}).get(rel), sha, text)
    return _json(200, {"path": rel, "title": docs.shown_title(n, rel), "text": text, "sha": sha,
                       "in_chat": rel in web_views.in_chat(chat),
                       "overwritten": over and {**over, "ts": stamp(over["ts"])}, "history": True,
                       "threads": [_thread(t, sha, text) for t in doc_comments.threads(n, rel)]})


def _ignore_overwritten(req: Request, n: str) -> Response:
    from . import web_chat
    data = _body(req)
    path, cid = _doc_path(_str(data, "path", "")), _str(data, "cid", "")
    try:
        web_chat.forget_saved_doc(n, _login(req), path, cid)
    except web_chat.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _said("ignored")


def _doc_versions(req: Request, n: str) -> Response:
    from . import doc_history, docs
    try:
        return _json(200, {"versions": doc_history.versions(n, _doc_path(req.query.get("path", "")))})
    except (docs.Refused, OSError, ValueError) as e:
        raise Refusal(409, "refused", str(e)) from None


def _doc_version(req: Request, n: str) -> Response:
    from . import doc_history, docs
    vid = req.query.get("id", "")
    if not re.fullmatch(r"[0-9]{1,9}", vid):
        raise Refusal(400, "bad_request", "Name the version: &id=<id>.")
    try:
        return _json(200, doc_history.version(n, _doc_path(req.query.get("path", "")), int(vid)))
    except (docs.Refused, OSError, ValueError) as e:
        raise Refusal(409, "refused", str(e)) from None


@contextlib.contextmanager
def _archive_refusals():
    from . import archive, archive_access, doc_lead, docs
    try:
        yield
    except (doc_lead.Changed, archive_access.Stale) as e:
        raise Refusal(409, "changed", str(e)) from None
    except archive.Unavailable as e:
        raise Refusal(503, "archive_unavailable", str(e)) from None
    except archive.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except (archive.Refused, docs.Refused) as e:
        raise Refusal(409, "refused", str(e)) from None
    except UnicodeEncodeError:                                   # half of a character, which JSON can have
        raise Refusal(400, "bad_request", "That is no valid text.") from None


def _archived(d: dict) -> dict:
    return {**d, **{k: d[k] and stamp(d[k]) for k in ("added", "at", "trashed")}}


def _archive(req: Request) -> Response:
    """§10.15: everything in the document archive."""
    from . import archive, archive_access, doc_lead
    with _archive_refusals():
        found, led, held = archive.listing(), doc_lead.states(), archive_access.everyone()
    for section in found["sections"]:
        section["readers"] = archive_access.readers(held, section["id"])
    at, plain = found["backup"]["at"], {"leads": False, "waiting": []}
    return _json(200, {**found, "can_lead": True, "can_share": True, "can_label": True,
                       # those that see all of it, and every section made later
                       "readers": [{"instance": n, "level": mine["*"]} for n, mine in held.items() if "*" in mine],
                       "documents": [{**_archived(d), **_led(led.get(d["id"], plain), d, held)} for d in found["documents"]],
                       "backup": {**found["backup"], "at": at and stamp(at)}})


def _led(state: dict, d: dict, held: dict) -> dict:
    from .archive_access import may_read
    return {**state, "waiting": [{**w, "at": stamp(w["at"]), "by_can_read": may_read(held, w["by"], d["instance"], d["section"])}
                                 for w in state["waiting"]]}


def _archive_waiting(req: Request) -> Response:
    """A text the instance wrote that waits for the operator, beside the document as it is now."""
    from . import doc_lead, docs
    pid = req.query.get("waiting", "")
    with _archive_refusals():
        name, rel = doc_lead.place(req.query.get("id", ""))
        one = next((p for p in doc_lead.proposals(name) if p["id"] == pid and p["doc"] == req.query["id"]), None)
        if one is None:
            raise Refusal(404, "not_found", "That text no longer waits for you.")
        data, readable = doc_lead.proposal_text(name, pid), True
        try:
            text, sha = docs.read(name, rel)
        except docs.Refused:                                     # its file grew too long, say: the text can still be discarded
            text, sha, readable = None, "", False
        try:
            merged = None if not readable or doc_lead._unfit(data) else doc_lead.taken(name, one, data.decode(), text)[0]
        except docs.TooMuch:                                     # read or discarded only
            merged = None
        if merged is not None and doc_lead._unfit(merged.encode()):      # the two together are too long, say
            merged = None
        return _json(200, {"id": pid, "at": stamp(one["at"]), "why": one["why"], "reason": one["reason"], "by": one["by"],
                           "text": data[:docs.MAX_BYTES].decode(errors="replace"), "cut": len(data) > docs.MAX_BYTES,
                           "can_accept": merged is not None, "now": text or "",
                           "sha": doc_lead.seen(sha, merged or ""), "taken": merged})


def _archive_zip_pieces(resources, file):
    try:
        yield  # Start the generator before handing it off, so close() always releases the resources.
        while piece := file.read(64 * 1024):
            yield piece
    finally:
        resources.close()


def _archive_export(req: Request) -> Response:
    """All of it in clear: for a paired device's bearer only, as every route here, and noted in the log."""
    from . import archive
    who = _who(req)
    with contextlib.ExitStack() as resources, _archive_refusals():
        try:
            filename, file, length = resources.enter_context(archive.export_zip())
        except archive.Busy as e:
            raise Refusal(409, "busy", str(e)) from None
        headers = {"Content-Type": "application/zip", "Content-Disposition": f'attachment; filename="{filename}"',
                   "Content-Length": str(length)}
        stream = _archive_zip_pieces(resources.pop_all(), file)
        next(stream)
        log(f"app api: {who} downloads the whole document archive ({length} bytes)")
        return Response(200, b"", headers, stream=stream, stall_s=120)


def _archive_doc(req: Request) -> Response:
    from . import archive, archive_access, doc_lead
    with _archive_refusals():
        d = archive.read(req.query.get("id", ""))
        led = _led(doc_lead.states().get(d["id"], {"leads": False, "waiting": []}), d, archive_access.everyone())
    links = [{**one, "at": stamp(one["at"])} for one in d["links"]]
    return _json(200, {**_archived(d), **led, "links": links, "can_lead": True, "can_label": True, "threads": [_thread(t, d["sha"], d["text"]) for t in d["threads"]]})


def _archive_versions(req: Request) -> Response:
    from . import archive
    with _archive_refusals():
        return _json(200, {"versions": archive.versions(req.query.get("id", ""))})


def _archive_version(req: Request) -> Response:
    from . import archive
    n = req.query.get("n", "")
    if not re.fullmatch(r"[0-9]{1,9}", n):
        raise Refusal(400, "bad_request", "Name the version: &n=<version id>.")
    with _archive_refusals():
        return _json(200, archive.version(req.query.get("id", ""), int(n)))


def _archive_instance(data: dict) -> str:
    n = _str(data, "instance", "")
    if n not in core.instance_names():
        raise Refusal(404, "no_instance", f"There is no instance {n}.")
    return n


def _archive_add(req: Request) -> Response:
    from . import archive
    data = _body(req)
    n = _archive_instance(data)
    with _archive_refusals():
        return _json(200, {"id": archive.add(n, _doc_path(_str(data, "path", "")))})


def _archive_folder(req: Request) -> Response:
    from . import archive
    data = _body(req)
    n, keep = _archive_instance(data), data.get("keep")
    if type(keep) is not bool:
        raise Refusal(400, "bad_request", "keep is true or false.")
    with _archive_refusals():
        added = archive.keep_folder(n, _str(data, "folder", ""), keep)
        return _json(200, {"added": added, "folders": archive.folders(n)})


def _archive_section(req: Request) -> Response:
    """POST: a new section (title), another name for one (id, title), or one without documents away (id, delete: true)."""
    from . import archive_access
    data = _body(req)
    with _archive_refusals():
        if data.get("delete") is True:
            archive_access.delete_section(_str(data, "id", ""))
            return _said("The section is gone.")
        if ident := _str(data, "id", ""):
            archive_access.rename_section(ident, _str(data, "title", ""))
            return _json(200, {"id": ident})
        return _json(200, {"id": archive_access.create_section(_str(data, "title", ""))})


def _archive_move(req: Request) -> Response:
    """GET: who would gain and lose a document in another section. POST, with the token of that: move it."""
    from . import archive_access
    with _archive_refusals():
        if req.method == "GET":
            return _json(200, archive_access.move_preview(req.query.get("id", ""), req.query.get("section", "")))
        data = _body(req)
        archive_access.move(_str(data, "id", ""), _str(data, "section", ""), _str(data, "token", ""))
        return _said("Moved.")


def _archive_find(req: Request) -> Response:
    from . import archive_about
    q = req.query.get("q", "").strip()
    if not q or len(q) > 200:
        raise Refusal(400, "bad_request", "q has 1 to 200 characters.")
    with _archive_refusals():
        return _json(200, {"q": q, "results": archive_about.find(q)})


def _archive_label(req: Request) -> Response:
    """POST: labels to put on a document and to take off it."""
    from . import archive_about
    data = _body(req)
    asked = {}
    for key in ("add", "remove"):
        rows = data.get(key) or []
        if not isinstance(rows, list) or len(rows) > 200 or not all(
                isinstance(r, dict) and isinstance(r.get("kind"), str) and isinstance(r.get("name"), str) for r in rows):
            raise Refusal(400, "bad_request", f"{key} is a list of {{kind, name}}.")
        asked[key] = [(r["kind"], r["name"]) for r in rows]
    with _archive_refusals():
        return _json(200, {"labels": archive_about.change_labels(_str(data, "id", ""), **asked)})


def _archive_label_rename(req: Request) -> Response:
    """POST: another name for a label on every document that has it; `to` null takes it off them all."""
    from . import archive_about
    data = _body(req)
    if "to" not in data:
        raise Refusal(400, "bad_request", "to is the new name, or null to take the label off every document.")
    to = None if data["to"] is None else _str(data, "to", "")
    with _archive_refusals():
        return _json(200, {"changed": archive_about.rename(_str(data, "kind", ""), _str(data, "name", ""), to)})


def _archive_link(req: Request) -> Response:
    """POST: a link from a document (id) to another (to). A citation has the words (anchor) and the version they are in (sha)."""
    from . import archive_about
    data = _body(req)
    kind, given = _str(data, "kind", ""), data.get("anchor")
    if given is not None and not isinstance(given, dict) or (kind == "cites") != (given is not None):
        raise Refusal(400, "bad_request", "A citation has an anchor, and only a citation.")
    with _archive_refusals():
        return _json(200, {"id": archive_about.link(_str(data, "id", ""), _str(data, "to", ""), kind,
                                                    _seen_sha(data) if given is not None else "", given)})


def _archive_unlink(req: Request) -> Response:
    from . import archive_about
    with _archive_refusals():
        archive_about.unlink(_str(_body(req), "link", ""))
        return _said("The link is gone.")


def _archive_citation(req: Request) -> Response:
    from . import archive_about
    with _archive_refusals():
        one = archive_about.cited(req.query.get("link", ""))
    return _json(200, {**one, "version": {**one["version"], "at": stamp(one["version"]["at"])}})


def _seen_sha(data: dict) -> str:
    """The version the operator had before them: what they decide is about that one."""
    sha = _str(data, "sha", "")
    if not re.fullmatch(r"[0-9a-f]{64}|none", sha):
        raise Refusal(400, "bad_request", "sha is the version you were looking at.")
    return sha


def _archive_change(req: Request) -> Response:
    from . import archive, doc_lead
    data = _body(req)
    doc, action = _str(data, "id", ""), _str(data, "action", "")
    with _archive_refusals():
        if action in ("lead", "release"):
            name, rel = doc_lead.place(doc)
            if action == "lead":
                doc_lead.lead(name, rel, doc, _seen_sha(data))
            else:
                doc_lead.release(name, rel)
            return _said("This version counts now. The instance works on a copy." if action == "lead"
                         else "It follows the instance's file again.")
        if action in ("accept", "discard"):
            name, rel = doc_lead.place(doc)
            pid = _str(data, "waiting", "")
            if not any(p["id"] == pid and p["doc"] == doc for p in doc_lead.proposals(name)):
                raise Refusal(404, "not_found", "That text no longer waits for you.")
            if action == "discard":
                doc_lead.discard(name, pid)
                return _said("Discarded.")
            n = doc_lead.accept(name, pid, _seen_sha(data))
            return _said("It is the document's last version now." + (
                f" It replaced {n} passage{'s' if n > 1 else ''} written since; the version before has them." if n else ""))
        if action in ("trash", "untrash"):
            archive.trash(doc, action == "trash")
            return _said("Moved to the trash." if action == "trash" else "Out of the trash.")
        if action == "delete":
            archive.purge(doc)
            return _said("Deleted for good.")
        if action == "moved":
            archive.moved(doc, _doc_path(_str(data, "path", "")))
            return _said("It follows that file now.")
    raise Refusal(400, "bad_request", "action is trash, untrash, delete, moved, lead, release, accept or discard.")


def _thread(t: dict, sha: str, text: str | None = None) -> dict:
    from . import doc_comments
    return {"id": t["id"], "doc": t["doc"], "by": t.get("by", "operator"), "state": t["state"],
            "created": stamp(t.get("created")), "anchor": t.get("anchor"), "doc_changed": t.get("sha") != sha,
            **doc_comments.shown_place(t, sha),
            "unsectioned": list(t.get("unsectioned") or []),
            "posts": [{"pid": p["pid"], "by": p["by"], "text": p["text"], "ts": stamp(p.get("ts")),
                       "unsent": not doc_comments.delivered(p), "sent": p.get("sent") or None,
                       "turn": p.get("turn") or None, "seen": p.get("seen") or None,
                       "suggestions": doc_comments.shown_suggestions(p, text)} for p in t["posts"]]}


def _artifacts(req: Request, n: str) -> Response:
    """§10.7: the instance's artifacts, the last changed first; `version` moves whenever what one shows does."""
    from . import artifacts
    try:
        listing = page_seen.listing(n, "artifacts", artifacts.listing(n))
    except (Exception, SystemExit) as e:          # never an empty list for one that could not be read: say what failed
        log(f"app api: {n}'s artifacts: {type(e).__name__}: {e}")
        raise Refusal(500, "internal", f"artifacts not readable: {e}") from None
    from . import doc_comments
    try:
        counts, revs = doc_comments.open_counts(n), doc_comments.revisions(n)
    except (Exception, SystemExit) as e:          # comments never take the artifacts down with them
        log(f"app api: {n}'s comments: {type(e).__name__}: {e}")
        counts, revs = {}, {}
    pins = order.pinned(n)
    return _json(200, {"dir": artifacts.DIR, "can_delete": True, "can_rename": True, "artifacts": [
        {"slug": a["slug"], "title": a["title"], "mtime": stamp(a["mtime"]), "bytes": a["bytes"],
         "version": a["version"], "changed": a["changed"], "problems": a["problems"], "kind": a["kind"],
         **({"word": a["word"]} if "word" in a else {}),
         "state_rev": artifacts.state_revision(n, a["slug"]) if a["kind"] == "page" and "word" not in a else "",
         "open_comments": counts.get(f"{artifacts.DIR}/{a['slug']}/", 0),
         "comments_rev": revs.get(f"{artifacts.DIR}/{a['slug']}/", ""), "pinned": a["slug"] in pins} for a in listing]})


def _visible_names() -> list[str]:
    """The instances the sidebar lists: every one but those paused on their own (`_instances`)."""
    from . import core
    return [x for x in web._names() if not core.paused_alone(x)]


def page_seen_route(req: Request, n: str, kind: str) -> Response:
    from . import docs
    try:
        data = _body(req)
        key, field = ("slug", "version") if kind == "artifacts" else ("path", "sha")
        item, version = _str(data, key), _str(data, field)
        if not item or not version:
            raise Refusal(400, "bad_request", f"{key} and {field} are required.")
        return _json(200, {"seen": page_seen.mark(n, kind, item, version)})
    except Refusal as e:
        return e.response
    except page_seen.Missing as e:
        return error(404, "not_found", str(e))
    except order.Refused as e:
        return error(400 if kind == "artifacts" else 409,
                     "bad_request" if kind == "artifacts" else "refused", str(e))
    except (docs.Refused, OSError) as e:
        return error(409, "refused", str(e))


def _pin(req: Request, n: str) -> Response:
    """§10.9: pin one artifact to the sidebar (`pinned` true) or unpin it; the answer is the sidebar's pins as
    `GET /app/v1/instances` lists them."""
    data = _body(req)
    on = data.get("pinned", True)
    if type(on) is not bool:
        raise Refusal(400, "bad_request", "pinned is true or false.")
    try:
        order.set_pin(n, _str(data, "slug"), on)
    except order.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except order.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _pins_now()


def _pins_now() -> Response:
    """The sidebar's pins as `GET /app/v1/instances` lists them: every pin (`sidebar_pins`), and the artifacts alone
    for apps before document pins (`pins`)."""
    side = order.sidebar(_visible_names())
    return _json(200, {"pins": order.artifact_pins(side), "sidebar_pins": side})


def _doc_pin(req: Request, n: str) -> Response:
    """§10.5.2: pin one document to the sidebar (`pinned` true) or unpin it; the answer is the sidebar's pins."""
    data = _body(req)
    on = data.get("pinned", True)
    if type(on) is not bool:
        raise Refusal(400, "bad_request", "pinned is true or false.")
    try:
        path = _str(data, "path", "")
        if not path:
            raise Refusal(400, "bad_request", "Name the document: path, inside notes/docs/.")
        order.set_doc_pin(n, path, on)                  # as listed (§10.1): inside notes/docs/ already
    except order.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except order.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _pins_now()


def _rename_doc(req: Request, n: str) -> Response:
    """§10.5.3: name a document as the operator wants it shown everywhere ("" gives back its file name)."""
    from . import artifacts, docs
    data = _body(req)
    path, title = _str(data, "path", ""), data.get("title")
    if not path.strip():
        raise Refusal(400, "bad_request", "Name the document: path, inside notes/docs/.")
    try:
        done = docs.rename(n, path, title)
    except docs.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except docs.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    except artifacts.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    if done["title"] != done["old"]:
        log(f"{_who(req)}: operator renamed {n}'s document {done['path']}")
    side = order.sidebar(_visible_names())
    return _json(200, {"said": f"Renamed to {done['title']}.", "path": done["path"], "title": done["title"],
                       "pins": order.artifact_pins(side), "sidebar_pins": side})


def _delete_artifact(req: Request, n: str) -> Response:
    """§10.9.1: delete one artifact and return the sidebar's pins."""
    from . import artifacts
    slug = _str(_body(req), "slug")
    if not artifacts.SLUG.fullmatch(slug):
        raise Refusal(400, "bad_request", "Invalid artifact name: use one folder in notes/artifacts/.")
    who = _who(req)
    try:
        deleted = artifacts.delete(n, slug)
    except artifacts.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except artifacts.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    log(f"{who}: operator deleted {n}'s artifact {slug}")
    side = order.sidebar(_visible_names())
    return _json(200, {"said": f"{deleted['title']} deleted.", "pins": order.artifact_pins(side), "sidebar_pins": side})


def _rename_artifact(req: Request, n: str) -> Response:
    """§10.9.2: name an artifact as the operator wants it shown everywhere ("" gives it back its own title); the answer
    is its title now and the sidebar's pins."""
    from . import artifacts
    data = _body(req)
    slug, title = _str(data, "slug"), data.get("title")
    if not artifacts.SLUG.fullmatch(slug):
        raise Refusal(400, "bad_request", "Invalid artifact name: use one folder in notes/artifacts/.")
    try:
        done = artifacts.rename(n, slug, title)
    except artifacts.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except artifacts.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    if done["title"] != done["old"]:
        log(f"{_who(req)}: operator renamed {n}'s artifact {slug}")
    side = order.sidebar(_visible_names())
    return _json(200, {"said": f"Renamed to {done['title']}.", "slug": slug, "title": done["title"],
                       "pins": order.artifact_pins(side), "sidebar_pins": side})


def _artifact_page(req: Request, n: str) -> Response:
    """§10.8: one artifact as a single document, for a web view that loads it as a string (never from this address,
    never with the bearer: artifacts.py). JSON, so it is never rendered as a page of this origin."""
    from . import artifacts
    s = req.query.get("slug", "")
    if not s:
        raise Refusal(400, "bad_request", "Name the artifact: ?slug=<folder in notes/artifacts/>.")
    page_seen.baseline(n)
    try:
        page = artifacts.page(n, s)
    except artifacts.Refused as e:
        if artifacts.SLUG.match(s) and artifacts.summary(n, s) is None:
            raise Refusal(404, "not_found", str(e)) from None
        raise Refusal(409, "refused", str(e)) from None
    page.pop("source", None)                          # for the web frame's policy; the document is whole either way
    from . import doc_comments
    # Its comment threads (on the whole artifact: doc_comments.is_artifact), with "doc_changed" against this version
    target = f"{artifacts.DIR}/{page['slug']}/"
    try:
        threads, rev = doc_comments.threads(n, target), doc_comments.revisions(n).get(target, "")
    except (Exception, SystemExit) as e:          # an unreadable comment store never keeps the page from opening
        log(f"app api: {n}'s comments on {target}: {type(e).__name__}: {e}")
        threads, rev = [], ""
    return _json(200, {**page, "target": target, "comments_rev": rev,
                       "threads": [_thread(t, page["version"]) for t in threads]})


def _artifact_places(req: Request, n: str) -> Response:
    """§10.8.0: the app tells the text a page shows, and is told where the comments on its text are in it."""
    from . import artifacts, doc_comments, page_places
    data = _body(req)
    s, version = _str(data, "slug"), _str(data, "version")
    if not artifacts.SLUG.fullmatch(s):
        raise Refusal(400, "bad_request", "Name the artifact: slug=<folder in notes/artifacts/>.")
    now = artifacts.summary(n, s)
    if now is None:
        raise Refusal(404, "not_found", f"{artifacts.DIR}/{s}/ is not there (any more).")
    if now["kind"] != "page":
        raise Refusal(400, "bad_request", "A deck's comments are on its slides and objects.")
    if now["version"] != version:                     # what an older version shows says nothing of this one
        raise Refusal(409, "stale", "The page changed: load it again.")
    try:
        places = page_places.follow(n, f"{artifacts.DIR}/{s}/", version, data.get("text"), data.get("marks"),
                                    lambda: (artifacts.summary(n, s) or {}).get("version") == version)
    except doc_comments.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"slug": s, "version": version, "places": places})


def _word_attachment(url: str, n: str) -> dict:
    """Only a canonical file URL of a chat or message belonging to this instance."""
    from . import web_chat
    chat = re.fullmatch(rf"{PREFIX}/file/chat/{CID}/([0-9]+)/([0-9]+)", url)
    message = re.fullmatch(rf"{PREFIX}/file/message/([^/?#\s]+)/([0-9]+)", url)
    match = chat or message
    if match is None:
        raise Refusal(400, "bad_request", "Send a chat or message attachment URL.")
    try:
        indices = tuple(map(int, match.groups()[1:]))
    except ValueError:
        raise Refusal(404, "not_found", "No such file (any more).") from None
    if chat:
        row = web_chat.load(chat["cid"])
        a = web._chat_attachment(row, *indices) if row and row.get("instance") == n else None
    else:
        if re.search(r"%(?![0-9a-fA-F]{2})", message[1]):
            raise Refusal(400, "bad_request", "Invalid attachment URL.")
        try:
            file = urllib.parse.unquote(message[1], errors="strict")
        except UnicodeError:
            raise Refusal(400, "bad_request", "Invalid attachment URL.") from None
        if file in (".", "..") or any(c in "/\\" or ord(c) < 32 or ord(c) == 127 for c in file):
            raise Refusal(400, "bad_request", "Invalid attachment URL.")
        row = web._message(file)
        a = web._message_attachment(row, *indices) if row and n in (row.get("from"), row.get("to")) else None
    if a is None:
        raise Refusal(404, "not_found", "No such file (any more).")
    return a


def _artifact_word(req: Request, n: str) -> Response:
    from . import artifacts, core, doc_comments, docexport, wordfile
    if req.method == "POST":
        a = _word_attachment(_str(_body(req), "attachment"), n)
        try:
            found = web._read_attachment(a, "Word artifact", wordfile.MAX_FILE)
            if found is None:
                raise Refusal(404, "not_found", "No such file (any more).")
            file, data = found
            page_seen.baseline(n)
            s, created = artifacts._create_word(n, file, data)
            if created:
                page_seen.operator_saved(n, "artifacts", s, artifacts._word_version(data))
                apns.refresh_widgets()
            opened = artifacts.summary(n, s)
            if opened is None:
                raise Refusal(404, "not_found", "The Word artifact is not there (any more).")
            return _json(200, {"slug": s, "title": opened["title"]})
        except (core.TooBig, artifacts.Refused) as e:
            raise Refusal(409, "refused", str(e)) from None
    s = req.query.get("slug", "")
    comments = req.query.get("comments", "")
    if not artifacts.SLUG.fullmatch(s) or comments not in ("", "1"):
        raise Refusal(400, "bad_request", "Send an artifact slug and optional comments=1.")
    try:
        file, data = artifacts.word_data(n, s)
        headers = {}
        if comments == "1":
            operator = core.instance_config(n).get("OPERATOR_NAME", "").strip() or "Operator"
            threads = [{"anchor": t["anchor"], "posts": [
                {"by": operator if p["by"] == "operator" else p["by"],
                 "text": p["text"] + "".join("\n\n" + doc_comments._suggestion_fence(one)
                                              for one in p.get("suggestions") or []), "ts": p["ts"]}
                for p in t["posts"]]} for t in doc_comments.threads(n, f"{artifacts.DIR}/{s}/") if t["state"] == "open"]
            data, unplaced = wordfile.annotate(data, threads)
            file = file.rsplit(".", 1)[0] + " (comments).docx"
            headers["X-Shaft-Unplaced"] = str(unplaced)
    except artifacts.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except (artifacts.Refused, doc_comments.Refused, wordfile.Refused) as e:
        raise Refusal(409, "refused", str(e)) from None
    headers.update({"Content-Type": docexport.DOCX, "Content-Disposition":
                    "attachment; filename*=UTF-8''" + urllib.parse.quote(file, safe="")})
    return Response(200, data, headers)


def artifact_state(n: str, method: str, query: dict, data: dict) -> dict:
    """§10.8.1: what a page kept with SHAFT.state (artifacts.STATE_JS). GET ?slug= answers it; POST {slug, op: "set",
    key, json} keeps the JSON text `json` under `key`, {slug, op: "remove", key} drops it. Either way the answer is
    {slug, json, rev}: the whole state as JSON text, which the host hands the page as it is, and its digest. Shared with the web UI's frame
    parent (web.py)."""
    from . import artifacts
    s = (query.get("slug", "") if method == "GET" else data.get("slug", "")) or ""
    if not isinstance(s, str) or not artifacts.SLUG.fullmatch(s):
        raise Refusal(400, "bad_request", "Name the artifact: slug=<folder in notes/artifacts/>.")
    try:
        if method == "GET":
            text = artifacts.state(n, s)
        else:
            op = data.get("op")
            if op not in ("set", "remove"):
                raise Refusal(400, "bad_request", 'op is "set" or "remove".')
            key = data.get("key")
            if key == artifacts.WIDGET_KEY:
                text, changed = artifacts.set_widget(n, s, data.get("json"), remove=op == "remove")
                if changed:
                    apns.refresh_widgets()
            else:
                text = artifacts.set_state(n, s, key, data.get("json"), remove=op == "remove")
                if artifacts.widget_reads(n, s):
                    apns.refresh_widgets()
    except artifacts.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except artifacts.Invalid as e:
        raise Refusal(400, "bad_request", str(e)) from None
    except artifacts.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return {"slug": s, "json": text, "rev": artifacts.state_digest(text)}


def _widget(req: Request, instance: str) -> Response:
    from . import artifacts, docs, page_draw, web_md
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    if len(query) != 1 or not query.keys() <= {"slug", "path"} or len(next(iter(query.values()))) != 1:
        raise Refusal(400, "bad_request", "Send exactly one slug or path.")
    field, (target,) = next(iter(query.items()))
    if field == "slug":
        if not artifacts.SLUG.fullmatch(target):
            raise Refusal(400, "bad_request", "Invalid artifact slug.")
    else:
        try:
            target = docs._rel(target)
        except docs.Refused as e:
            raise Refusal(400, "bad_request", str(e)) from None
    gone = f"{target} is not there (any more)."
    if instance not in web._names():
        raise Refusal(404, "gone", gone)
    if field == "slug":
        kind = "artifact"
        found = artifacts.summary(instance, target)
        if found is None:
            raise Refusal(404, "gone", gone)
        title = found["title"]
        try:
            summary, mtime, problem, reason = artifacts.widget(instance, target, found)
        except page_draw.NotDrawn as e:
            core.log(f"[{instance}] widget: {target} could not be read: {e}")
            raise Refusal(503, "not_drawn", f"The page could not be read: {e}.") from None
        except artifacts.Refused as e:
            raise Refusal(409, "refused", str(e)) from None
    else:
        kind = "document"
        for again in (True, False):
            try:
                info, source, digest = docs.sharing_source(instance, target)
                break
            except (docs.Refused, OSError) as e:        # saved while it was read: it is whole a moment later
                if not again:
                    raise Refusal(409, "refused", str(e)) from None
        if info is None:
            raise Refusal(404, "gone", gone)
        title, mtime = docs.shown_title(instance, target), info[2] / 1e9
        summary = web_md.widget_summary(source) if source is not None else {}
        problem = "The document is too big to show." if digest == "too-big" else ""
        reason = "" if problem or summary.get("text") or "items" in summary else "empty"
    items = summary.get("items")
    open_items = [item["text"] for item in items or [] if not item.get("done", False)]
    done_items = [item["text"] for item in items or [] if item.get("done", False)]
    return _json(200, {"kind": kind, "title": title, "text": summary.get("text", ""), "items": open_items[:12],
                       "done_items": done_items[:12], "open": len(open_items) if items is not None else None,
                       "done": len(done_items) if items is not None else None,
                       "updated": stamp(mtime), "problem": problem, "reason": reason})


def artifact_message(n: str, login: str, data: dict, surface: dict) -> dict:
    """§10.8.1a: the operator pressed Send on what a page proposed. Shared with the web UI (web.py)."""
    from . import artifacts, web_chat
    s, mid = _str(data, "slug"), _str(data, "mid")
    if not artifacts.SLUG.fullmatch(s):
        raise Refusal(400, "bad_request", "Name the artifact: slug=<folder in notes/artifacts/>.")
    if not MID.fullmatch(mid):
        raise Refusal(400, "bad_request", "mid is required: 1–64 letters, digits, - or _ (a UUID).")
    try:
        chat, said = web_chat.send_page_message(n, login, s, _str(data, "version"), _str(data, "rev"), _str(data, "text"),
                                                mid=mid, edited=data.get("edited") is True, surface=surface)
    except web_chat.Stale as e:
        raise Refusal(409, "stale", str(e)) from None
    except web_chat.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return {"said": said, "chat": web_chat.public_id(n, chat["id"]), "title": web_chat.title(chat)}


def _artifact_message(req: Request, n: str) -> Response:
    from . import surface
    data = _body(req)
    return _json(200, artifact_message(n, _login(req), data, surface.parse(data.get("surface"))))


def _artifact_state(req: Request, n: str) -> Response:
    return _json(200, artifact_state(n, req.method, req.query, _body(req) if req.method == "POST" else {}))


def deck_data(n: str, query: dict, *, image: bool = False) -> Response:
    """The paired web host and the app both get JSON, including when a requested deck file is refused."""
    from . import deck
    s, path = query.get("slug", ""), query.get("path", "")
    if not s:
        return error(400, "bad_request", "Name a deck with ?slug=<artifact folder>.")
    if image and not deck.image_path(path):
        return error(400, "bad_request", "Name an image with path=images/<plain image filename>.")
    try:
        return _json(200, deck.image(n, s, path) if image else deck.artifacts._named(n, deck.state(n, s)))
    except deck.Missing as e:
        return error(404, "not_found", str(e))
    except (deck.Refused, OSError) as e:
        return error(409, "refused", str(e))


def deck_route(req: Request, n: str, action: str = "") -> Response:
    """Shared JSON handlers for the paired app and the same-origin web deck host."""
    import base64
    from . import deck, deck_history, google, gslides

    if req.method == "GET" and action == "google":
        return _json(200, {"accounts": gslides.accounts()})
    if req.method == "GET" and action in ("", "image"):
        return deck_data(n, req.query, image=action == "image")
    if req.method == "POST" and len(req.body) > gslides.BODY_LIMIT:
        return error(413, "too_large", "Too large: at most 100 MB can be sent at once.")
    try:
        try:
            data = _body(req) if req.method == "POST" else req.query
            slug = _str(data, "slug")
        except Refusal as e:
            return e.response
        if slug != deck.artifacts.slug(slug):
            return error(400, "bad_request", "Invalid deck slug.")
        if req.method == "GET":
            if action == "versions":
                return _json(200, {"versions": deck_history.versions(n, slug)})
            return _json(200, deck_history.version(n, slug, data.get("version")))
        if action == "restore":
            if (data.keys() - {"slug", "version", "slide", "live"}
                    or any(key in data and not isinstance(data[key], str) for key in ("slide", "live"))):
                return error(400, "bad_request", "Restore needs slug, version and optionally slide and live.")
            page_seen.baseline(n)
            state = deck_history.restore(n, slug, data.get("version"), data.get("slide"), live=data.get("live"))
            page_seen.operator_saved(n, "artifacts", slug, state["version"])
            apns.refresh_widgets()
            return _json(200, deck.artifacts._named(n, state))
        if action == "google":
            if data.keys() != {"slug", "account", "title", "data"} or any(not isinstance(value, str) for value in data.values()):
                return error(400, "bad_request", "Export needs slug, account, title and base64 data.")
            deck.state(n, slug)
            pptx = base64.b64decode(data["data"], validate=True)
            return _json(200, {"url": gslides.export(data["account"], data["title"], pptx)["url"]})
        page_seen.baseline(n)
        state = deck.edit(n, slug, {k: v for k, v in data.items() if k != "slug"})
        page_seen.operator_saved(n, "artifacts", slug, state["version"])
        apns.refresh_widgets()
        return _json(200, state)
    except deck.Changed as e:
        return error(409, "changed", str(e), state=e.state)
    except deck.Missing as e:
        return error(404, "not_found", str(e))
    except (deck.Refused, OSError, google.AccountError) as e:
        return error(409, "refused", str(e), **fix_of(e))
    except (ValueError, RecursionError) as e:
        return error(400, "bad_request", str(e))
    except google.ApiError as e:
        return error(502, "google", str(e))


def _raw(req: Request, n: str) -> Response:
    from . import docs
    rel = _doc_path(req.query.get("path", ""))
    data = docs.raw(n, rel)
    if data is None:
        raise Refusal(404, "not_found", f"notes/docs/{rel} is not there (any more).")
    return Response(200, data, {"Content-Type": "text/markdown; charset=utf-8", "Content-Disposition":
                                "attachment; filename*=UTF-8''" + urllib.parse.quote(rel.rpartition("/")[2], safe="")})


def doc_export_route(req: Request, n: str, action: str) -> Response:
    """Document exports for the paired app and web UI."""
    from . import docexport, gdocs, google

    if action == "google" and req.method == "GET":
        return _json(200, {"accounts": gdocs.accounts()})
    try:
        data = _body(req) if req.method == "POST" else req.query
        if action == "google":
            if data.keys() != {"path", "account"}:
                return error(400, "bad_request", "Export needs path and account.")
            account = _str(data, "account")
        rel = _doc_path(_str(data, "path", ""))
        title = rel.rpartition("/")[2].removesuffix(".md")
        text, _ = _read_doc(n, rel)
        document = docexport.docx(text, title)
        if action == "google":
            return _json(200, {"url": gdocs.export(account, title, document)["url"]})
        filename = title + ".docx"
        fallback = re.sub(r'[^A-Za-z0-9 ._-]', "_", filename)
        disposition = f'filename="{fallback}"; ' + "filename*=UTF-8''" + urllib.parse.quote(filename, safe="")
        return Response(200, document, {"Content-Type": docexport.DOCX,
                                        "Content-Disposition": "attachment; " + disposition})
    except Refusal as e:
        return e.response
    except docexport.ConversionError as e:
        return error(500, "internal", str(e))
    except google.AccountError as e:
        return error(409, "refused", str(e), **fix_of(e))
    except google.ApiError as e:
        return error(502, "google", str(e))
    except (ValueError, RecursionError) as e:
        return error(400, "bad_request", str(e))


def _save(req: Request, n: str) -> Response:
    data = _body(req)
    autosave = isinstance(data.get("base"), str)
    keys = ("path", "text", "dir", "cid", "save_id") if autosave else ("path", "text", "sha", "dir", "cid")
    form = {k: _str(data, k, "") for k in keys}
    if autosave:
        form["base"] = data["base"]
        return _write_doc(form, lambda: web.autosave_doc(n, _login(req), form))
    return _write_doc(form, lambda: web.save_doc(n, _login(req), form))


def _doc_restore(req: Request, n: str) -> Response:
    data = _body(req)
    form = {k: _str(data, k, "") for k in ("path", "sha", "cid")}
    if type(data.get("id")) is not int:
        raise Refusal(400, "bad_request", "id is a version's number.")
    form["id"] = data["id"]
    return _write_doc(form, lambda: web.restore_doc(n, _login(req), form))


def _suggestion(req: Request, n: str) -> Response:
    from . import doc_comments, docs, web_chat
    data = _body(req)
    doc, action, cid = (_str(data, k, "") for k in ("doc", "action", "cid"))
    try:
        said, threads = web.suggestion_action(n, _login(req), action, doc, data.get("items"), cid)
    except web.DocStale as e:
        raise Refusal(409, "stale" if e.changed else "refused", str(e)) from None
    except (doc_comments.Refused, docs.Refused, web_chat.Refused) as e:
        raise Refusal(409, "refused", f"refused: {e}") from None
    return _said(said, threads=threads)


def doc_suggest_route(req: Request, n: str) -> Response:
    """Create unsent suggestions from the paired app or the same-origin web editor."""
    from . import doc_comments, web_chat
    try:
        data = _body(req)
        path, sha = (_str(data, k) for k in ("path", "sha"))
        _str(data, "cid", "")  # like an unsent comment, available from any conversation
        items = data.get("suggestions")
        if not isinstance(items, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("old"), str)
                or not isinstance(item.get("new"), str)
                or (item.get("anchor") is not None and not isinstance(item["anchor"], dict)) for item in items):
            raise Refusal(400, "bad_request", "suggestions must be a list of {old, new, anchor}.")
        threads = doc_comments.add_suggestions(n, path, sha, items)
    except Refusal as e:
        return e.response
    except doc_comments.Stale as e:
        return error(409, "stale", str(e))
    except doc_comments.Refused as e:
        return error(409, "refused", f"refused: {e}")
    web_chat._sync_copies(n, [doc_comments._rel(path)])
    return _said(f"kept, not sent: {n} sees the suggestions in notes/comments/", threads=threads)


def _write_doc(form: dict, write) -> Response:
    """A save or a restore: what it says, or why not, as §10.4."""
    from . import docs
    try:
        result = write()
    except docs.Refused as e:
        raise Refusal(409, "refused", f"refused: {e}") from None
    except web.DocStale as e:
        if not e.changed:
            raise Refusal(409, "refused", str(e)) from None
        creating = "base" not in form and form["sha"] == "none"
        raise Refusal(409, "stale", str(e), sha=None if creating or e.sha == "none" else e.sha,
                      diff=None if creating else e.diff or None) from None
    if "base" in form:
        said, rel, sha, written, dropped = result
        return _said(said, path=rel, sha=sha, text=written, conflicts=len(dropped), dropped=dropped[:20],
                     **{k: form[k] for k in ("known",) if k in form})
    said, rel, sha = result
    return _said(said, path=rel, sha=sha)


def _delete(req: Request, n: str) -> Response:
    from . import docs
    data = _body(req)
    try:
        said = web.delete_doc(n, _login(req), {k: _str(data, k, "") for k in ("path", "sha")})
    except web.DocStale as e:
        raise Refusal(409, "stale", f"refused: {e}", sha=None if e.sha == "none" else e.sha, diff=None) from None
    except docs.Refused as e:
        raise Refusal(409, "refused", f"refused: {e}") from None
    except web.DocRefused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _said(said)


SEND_WHEN = {"": "", "now": "1", "cycle": "cycle"}        # the apps' words for the web form's


def _comment(req: Request, n: str, act: str | None = None) -> Response:
    from . import doc_comments, surface, web_chat
    data = _body(req)
    form = {k: _str(data, k, "") for k in ("pid", "text", "thread", "doc", "sha", "state", "when")}
    if act in (None, "send") and (cid := _str(data, "cid", "")):
        form["cid"] = cid
    if act is None:
        if data.get("send", "") not in SEND_WHEN:
            raise Refusal(400, "bad_request", 'send is "", "now" or "cycle".')
        form["send"] = SEND_WHEN[data.get("send", "")]
        anchor = data.get("anchor")
        if anchor is not None and not isinstance(anchor, dict):
            raise Refusal(400, "bad_request", "anchor is null (the whole document) or {exact, prefix, suffix, start}.")
        form["anchor"] = json.dumps(anchor) if anchor is not None else ""
    elif act == "send" and form["when"] not in ("now", "cycle"):
        raise Refusal(400, "bad_request", 'when is "now" or "cycle".')
    try:
        said, tid, chat = web.comment_action(n, _login(req), act, form, surface=surface.parse(data.get("surface")))
    except (doc_comments.Refused, web_chat.Refused) as e:
        raise Refusal(409, "refused", f"refused: {e}") from None
    return _said(said, thread=tid, chat=chat)


# -- push (§11) -------------------------------------------------------------------------------------------------------
def _register(req: Request) -> Response:
    data = _body(req)
    if "time_sensitive" in data and data["time_sensitive"] not in ("enabled", "disabled", "unsupported"):
        raise Refusal(400, "bad_request", "Invalid time_sensitive setting.")
    if problem := apns.configured():
        raise Refusal(503, "push_off", problem)
    try:
        apns.register(req.device, *(_str(data, k) for k in ("token", "env", "topic", "platform")),
                      time_sensitive=data.get("time_sensitive", "unknown"))
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"push": apns.status(req.device)})


def _unregister(req: Request) -> Response:
    return _json(200, {"removed": bool(apns.unregister(req.device))})


def _register_widgets(req: Request) -> Response:
    data = _body(req)
    if problem := apns.configured():
        raise Refusal(503, "push_off", problem)
    try:
        apns.register_widgets(req.device, *(_str(data, k) for k in ("token", "env", "topic")))
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"on": True})


def _unregister_widgets(req: Request) -> Response:
    return _json(200, {"removed": apns.unregister_widgets(req.device)})


def _push_status(req: Request) -> Response:
    return _json(200, {**apns.status(req.device), "problem": apns.configured()})


def _latest(req: Request) -> Response:
    """What the notification shows: the events queued for this device (webpush.take), with the chat each opens."""
    from . import calendar_proposals, receipts, web_alerts, web_seen, webpush
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    instance = query.get("instance", [None])[0]
    if instance is not None and not NAME_RE.fullmatch(instance):
        raise Refusal(400, "bad_request", "instance must be an instance name.")
    meeting = query.get("meeting", [None])[0]
    if meeting is not None and not re.fullmatch(webpush.MEETING_ID, meeting):
        raise Refusal(400, "bad_request", "meeting must be a meeting id.")
    from .reminders import ID as REMINDER_ID, reminder_of
    reminder = query.get("reminder", [None])[0]
    if reminder is not None and not REMINDER_ID.fullmatch(reminder):
        raise Refusal(400, "bad_request", "reminder must be a reminder id.")
    approval = query.get("approval", [None])[0]
    if approval is not None and not calendar_proposals.ID.fullmatch(approval):
        raise Refusal(400, "bad_request", "approval must be an approval id.")
    event = query.get("event", [None])[0]
    if event is not None and not re.fullmatch(webpush.EVENT_ID, event):
        raise Refusal(400, "bad_request", "event must be a push event id.")
    taken = webpush.take(req.device, instance=instance, meeting=meeting, reminder=reminder, approval=approval,
                         event=event)
    events = [{**e, "instance": m[1] if (m := re.fullmatch(r"/i/([A-Za-z0-9_-]+)/(?:chat|from)",
                                                       urllib.parse.urlsplit(e.get("url", "")).path)) else None,
               **({"meeting": mid} if (mid := webpush.meeting_of(e)) else {}),
               **({"reminder": rid, "reminder_at": e.get("reminder_at")} if (rid := reminder_of(e)) else {}),
               **({"approval": pid} if (pid := calendar_proposals.approval_of(e)) else {})}
              for e in web_alerts.delivered(taken, receipts.device_source(_platform(req)))]
    return _json(200, {"events": events, "badge": web_seen.badge(req.device)})


# -- contacts ---------------------------------------------------------------------------------------------------------
def _contacts_json(result=None, *, invitation=None):
    from . import contacts

    data = contacts.listing()
    data["contacts"] = [_contact_row(value) for value in data["contacts"]]
    if result is not None:
        data["contact"] = _contact_row(result)
    if invitation is not None:
        data["invitation"] = invitation
    return data


def _contact_row(value):
    return {**value, **{key: stamp(value[key]) for key in ("created_at", "expires_at", "last_at")},
            "topics": [{**topic, "documents": [{**doc, "shared_at": stamp(doc["shared_at"])}
                                              for doc in topic["documents"]]} for topic in value["topics"]]}


def _contact_messages(req: Request, ident: str, act: str | None = None, mid: str | None = None) -> Response:
    from . import contacts, contacts_messages

    body = _body(req) if act else {}
    try:
        if act:
            contacts_messages.action(ident, act, body, mid)
        data = contacts_messages.listing(ident, req.query.get("before") if not act else None)
    except contacts_messages.Conflict as exc:
        raise Refusal(409, exc.code, str(exc), **exc.extra) from None
    except contacts.Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None
    except Exception:
        raise Refusal(500, "internal", "Could not read or update Contacts messages.") from None
    data["contact"] = _contact_row(data["contact"])
    for row in data["messages"]:
        row["at"] = stamp(row["at"])
    return _json(200, data) if act else _etagged(req, data)


def _contacts(req: Request) -> Response:
    from . import contacts
    try:
        data = _contacts_json()
    except contacts.Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None
    if not data["stopped"] and any(row["state"] in contacts.PAIRING for row in data["contacts"]):
        contacts.tick(interactive=True)
    return _etagged(req, data)


def _contact_action(req: Request, act: str, ident: str | None = None) -> Response:
    from . import contacts
    data = _body(req)
    result = invitation = None
    try:
        if act == "setup":
            contacts.setup()
        elif act == "invite":
            result = contacts.invite(data)
        elif act == "reinvite":
            result = contacts.reinvite(ident, data)
        elif act == "open":
            invitation = contacts.open_invitation(data.get("link"))
        elif act == "accept":
            result = contacts.accept(data)
        elif act == "stop":
            contacts.stop(data.get("stopped"))
        elif act == "confirm":
            result = contacts.confirm(ident, data.get("same"))
        elif act == "edit":
            result = contacts.edit(ident, data)
        elif act in ("block", "unblock"):
            result = contacts.block(ident, act == "block")
        elif act == "remove":
            result = contacts.remove(ident)
    except contacts.Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None
    except contacts.MailboxError as exc:
        raise Refusal(502, "mailbox", str(exc)) from None
    return _json(200, _contacts_json(result, invitation=invitation))


def _contact_topic(req: Request, ident: str, tid: str | None = None, op: str | None = None) -> Response:
    from . import contacts, contacts_messages, contacts_topics

    try:
        if op == "document":
            document = contacts_topics.document(ident, tid, req.query.get("path"))
            return _json(200, {**document, "shared_at": stamp(document["shared_at"])})
        body = _body(req)
        if op == "share":
            result = contacts_topics.share(ident, tid, body.get("path"), body.get("sha"))
        elif op == "remove":
            result = contacts_topics.remove(ident, tid)
        elif tid is not None:
            result = contacts_topics.change(ident, tid, body)
        else:
            result = contacts_topics.add(ident, body)
    except contacts_topics.Changed as exc:
        raise Refusal(409, "changed", str(exc)) from None
    except contacts.Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None
    return _json(200, _contacts_json(result))


# -- the operator's location (location.py) ----------------------------------------------------------------------------
def _location(req: Request) -> Response:
    """The last report kept, the instances that see it and the days kept (the apps' Settings › Location)."""
    from . import location
    return _json(200, location.state(web._names()))


def _remarkable(req: Request) -> Response:
    """The operator's reMarkable (remarkable.py): {installed, paired, problem, connect_url, client, instances: {name:
    on}} — Settings → reMarkable and the setup wizard's step."""
    from . import remarkable
    from .core import remarkable_enabled
    return _json(200, {**remarkable.status(), "instances": {n: remarkable_enabled(n) for n in web._names()}})


REMARKABLE_PAIR_S = 300   # a first pairing installs the client and the reading environment first


def _remarkable_pair(req: Request) -> Response:
    """`remarkable pair --json`, the one-time code on its stdin (never on a command line, which is logged). Loopback
    only: the pairing holds the tokens of the operator's reMarkable account. 409 with the cloud's words on a refused
    code."""
    from . import actions
    _local_only(req)
    data = _body(req)
    code = data.get("code")
    if set(data) != {"code"} or not isinstance(code, str) or not code.strip() or "\n" in code or "\r" in code:
        raise Refusal(400, "bad_request", "code is the one-time code, 8 letters.")
    rc, rows = actions.run_json(["remarkable", "pair", "--json"], timeout=REMARKABLE_PAIR_S, who=_who(req),
                                input=code.strip() + "\n")
    if rc != 0 or not rows[-1].get("ok"):
        raise Refusal(409, "refused", _verb_said(rows))
    return _json(200, {k: v for k, v in rows[-1].items() if k != "ok"})


def _remarkable_unpair(req: Request) -> Response:
    from . import actions
    _local_only(req)
    rc, rows = actions.run_json(["remarkable", "unpair", "--json"], who=_who(req))
    if rc != 0 or not rows[-1].get("ok"):
        raise Refusal(409, "refused", _verb_said(rows))
    return _json(200, {k: v for k, v in rows[-1].items() if k != "ok"})


def _report_location(req: Request) -> Response:
    """One report from the iPhone or Mac app: a place arrived at or left, or a larger move, reverse-geocoded on the
    device."""
    from . import location
    who = _who(req)
    platform = (web.devices().get(req.device) or {}).get("platform") or ""
    try:
        location.record(_body(req), who.removeprefix("app "), platform)
    except location.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, location.state(web._names()))


def _report_location_background(req: Request) -> Response:
    from . import location
    who = _who(req)
    if (web.devices().get(req.device) or {}).get("platform") != "ios":
        raise Refusal(400, "bad_request", "Only a device paired as iOS can report iPhone background sharing.")
    data = _body(req)
    if data.keys() != {"state"}:
        raise Refusal(400, "bad_request", "Send only the state field.")
    try:
        location.set_background(data["state"], who.removeprefix("app "))
    except location.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, location.state(web._names()))


def _report_location_car(req: Request) -> Response:
    from . import location
    who = _who(req)
    if (web.devices().get(req.device) or {}).get("platform") != "ios":
        raise Refusal(400, "bad_request", "Only a device paired as iOS can report a car connection.")
    data = _body(req)
    if data.keys() != {"at"}:
        raise Refusal(400, "bad_request", "Send only the at field.")
    try:
        location.set_car(data["at"], who.removeprefix("app "))
    except location.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    except (OSError, RuntimeError, ValueError) as e:   # the phone sends it again
        log(f"location: car reminders not checked: {type(e).__name__}")
        raise Refusal(503, "unavailable", "The reminders could not be read. Try again.") from None
    return _location(req)


def _forget_location(req: Request) -> Response:
    """Delete every report kept (an app's sharing switched off)."""
    from . import location
    log(f"{_who(req)}: operator deleted the location reports")
    forgotten = location.forget()
    return _json(200, {"forgotten": forgotten, **location.state(web._names())})


# -- the operator's open browser tabs (tabs.py) -----------------------------------------------------------------------
def _browser(req: Request) -> Response:
    return _json(200, {"browsers": tabs.browsers()})


def _browser_link(req: Request) -> Response:
    data = _body(req)
    try:
        tabs.link(_str(data, "host"), _str(data, "browser"), _str(data, "version"), data.get("all_sites"))
    except tabs.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"ok": True})


def _browser_work(req: Request) -> Response:
    wait = req.query.get("wait", "0")
    if not re.fullmatch(r"[0-9]{1,2}", wait) or int(wait) > WAIT_MAX:
        raise Refusal(400, "bad_request", f"wait must be a whole number from 0 to {WAIT_MAX}.")
    try:
        request = tabs.work(_str(req.query, "host"), int(wait))
    except tabs.Conflict as e:
        raise Refusal(409, "conflict", str(e)) from None
    except tabs.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"request": request})


def _browser_answer(req: Request) -> Response:
    if len(req.body) > tabs.BODY_LIMIT:
        raise Refusal(413, "too_large", "Too large: at most 30 MB can be sent at once.")
    data = _body(req)
    ok = data.get("ok")
    if ok is True and isinstance(data.get("result"), dict):
        payload = {"ok": True, "result": data["result"]}
    elif ok is False:
        payload = {"ok": False, "error": _str(data, "error"), "message": _str(data, "message")}
    else:
        raise Refusal(400, "bad_request", "An answer needs ok and a result object or error and message strings.")
    try:
        tabs.answer(_str(data, "host"), _str(data, "id"), payload)
    except tabs.Conflict as e:
        raise Refusal(409, "conflict", str(e)) from None
    except tabs.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"ok": True})


# -- the operator's Mac screen (screen.py) ----------------------------------------------------------------------------
def _screen(req: Request) -> Response:
    return _json(200, {"macs": screen.macs()})


def _screen_link(req: Request) -> Response:
    data = _body(req)
    try:
        screen.link(_str(data, "host"), _str(data, "device"), _str(data, "version"), data.get("permission"),
                    data.get("sharing"), paired_device=req.device)
    except screen.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"ok": True, "sharing": True})   # sharing: this server knows about shared windows


def _screen_work(req: Request) -> Response:
    wait = req.query.get("wait", "0")
    if not re.fullmatch(r"[0-9]{1,2}", wait) or int(wait) > WAIT_MAX:
        raise Refusal(400, "bad_request", f"wait must be a whole number from 0 to {WAIT_MAX}.")
    try:
        idle = req.query.get("idle")
        if idle is not None and not re.fullmatch(r"[0-9]{1,9}", idle):
            raise Refusal(400, "bad_request", "idle is whole seconds since the operator last used this Mac.")
        request = screen.work(_str(req.query, "host"), int(wait), None if idle is None else int(idle), device=req.device)
    except screen.Conflict as e:
        raise Refusal(409, "conflict", str(e)) from None
    except screen.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"request": request})


def _screen_answer(req: Request) -> Response:
    if len(req.body) > screen.BODY_LIMIT:
        raise Refusal(413, "too_large", "Too large: at most 30 MB can be sent at once.")
    data = _body(req)
    ok = data.get("ok")
    if ok is True and isinstance(data.get("result"), dict):
        payload = {"ok": True, "result": data["result"]}
    elif ok is False:
        payload = {"ok": False, "error": _str(data, "error"), "message": _str(data, "message")}
    else:
        raise Refusal(400, "bad_request", "An answer needs ok and a result object or error and message strings.")
    try:
        screen.answer(_str(data, "host"), _str(data, "id"), payload)
    except screen.Conflict as e:
        raise Refusal(409, "conflict", str(e)) from None
    except screen.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"ok": True})


# -- dictation refined on this Mac (dictation.py) ----------------------------------------------------------------------
TRANSCRIBE_LIMIT = 5_000_000   # two minutes of 16 kHz mono 16-bit WAV (3.84 MB) and the form around it


def _transcribe(req: Request) -> Response:
    """A dictated clip transcribed again by Listen's Whisper here: multipart, one WAV file (16 kHz mono), `language`
    (it|en), optional `instance` (its name and the others' are hints). Never kept, never logged."""
    from . import dictation, web_chat
    if len(req.body) > TRANSCRIBE_LIMIT:
        raise Refusal(413, "too_large", "Too large: a dictated clip is at most two minutes.")
    try:
        fields, files = web_chat.parse_multipart(req.headers.get("content-type", ""), req.body)
    except web_chat.Refused as e:
        raise Refusal(400, "bad_request", f"The body must be multipart/form-data: {e}") from None
    if len(files) != 1:
        raise Refusal(400, "bad_request", "Send the clip as one WAV file part.")
    clip = files[0][1]
    instance = fields.get("instance", "")
    if instance and not NAME_RE.fullmatch(instance):
        raise Refusal(400, "bad_request", "instance is an instance's name.")
    try:
        text = dictation.transcribe(clip, fields.get("language", ""), instance)
    except dictation.Refused as e:
        raise Refusal(422 if "Listen" not in str(e) else 503, "refused", str(e)) from None
    return _json(200, {"text": text, "engine": "whisper-large-v3-turbo"})


def _transcribe_warm(req: Request) -> Response:
    """Dictation began: load the speech model now, in the background (202)."""
    from . import dictation
    dictation.warm()
    return _json(202, {"warming": True})


# -- approvals --------------------------------------------------------------------------------------------------------

def _approvals(req: Request) -> Response:
    from . import calendar_proposals
    pending, recent = calendar_proposals.review_rows(calendar_proposals.listing())
    return _etagged(req, {"approvals": [calendar_proposals.view(row) for row in pending + recent],
                          "pending": len(pending)})


def _approval_action(req: Request, pid: str, act: str) -> Response:
    from . import calendar_proposals
    _body(req)
    try:
        if act == "overreach":
            row = calendar_proposals.reject(pid, 'over-reach')
        else:
            row = calendar_proposals.decide(pid, act == "approve")
    except calendar_proposals.Missing as e:
        raise Refusal(404, "not_found", str(e)) from None
    except ValueError as e:
        raise Refusal(409, "refused", str(e)) from None
    if row["state"] == "expired":
        raise Refusal(409, "refused", row["outcome"])
    log(f"{_who(req)}: operator {act} approval {pid}: {row['state']}")
    return _json(200, {"approval": calendar_proposals.view(row)})


# -- calendar (§28) ---------------------------------------------------------------------------------------------------

def _calendar_call(fn, *args, **kw):
    from . import calendar_view, google
    try:
        return fn(*args, **kw)
    except calendar_view.Invalid as e:
        raise Refusal(400, "bad_request", str(e)) from None
    except calendar_view.Gone as e:
        raise Refusal(404, "not_found", str(e)) from None
    except (google.AccountError, google.ApiError) as e:
        raise Refusal(409, "refused", str(e), **fix_of(e)) from None
    except OSError as e:                          # Google not reached (no network, a timeout): say so, not a 500
        raise Refusal(409, "refused", f"Google Calendar could not be reached: {e}") from None


def _calendar(req: Request, n: str) -> Response:
    from . import calendar_view
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query)
    start, end = query.get("from", [None])[0], query.get("to", [None])[0]
    fresh = query.get("fresh", ["0"])[0] == "1"
    return _json(200, _calendar_call(calendar_view.listing, n, start, end, fresh=fresh))


def _calendar_event_args(data: dict) -> tuple[str, str, str]:
    return tuple(data.get(k) if isinstance(data.get(k), str) else "" for k in ("account", "calendar_id", "event_id"))


def _calendar_thread(req: Request, n: str) -> Response:
    from . import calendar_view
    data = _body(req)
    prepare = data.get("prepare", False)
    if not isinstance(prepare, bool):
        raise Refusal(400, "bad_request", "prepare must be true or false.")
    out = _calendar_call(calendar_view.open_thread, n, *_calendar_event_args(data), prepare)
    log(f"{_who(req)}: calendar thread for {n}: {out['thread_id']} (opened {out['opened']}, prepare {prepare})")
    return _json(200, out)


def _calendar_mute(req: Request, n: str) -> Response:
    from . import calendar_view
    data = _body(req)
    muted = data.get("muted")
    if not isinstance(muted, bool):
        raise Refusal(400, "bad_request", "muted must be true or false.")
    return _json(200, _calendar_call(calendar_view.mute, n, *_calendar_event_args(data), muted))


# -- reminders --------------------------------------------------------------------------------------------------------
RID = r"(?P<rid>r-[0-9]{8}-[0-9a-f]{8})"


def _reminders(req: Request) -> Response:
    """List dated and undated reminders, with counts and the instances that may set them."""
    from . import core, reminders, thread_groups, work_groups
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query)
    instance = query.get("instance", [None])[0]
    if instance is not None and not NAME_RE.fullmatch(instance):
        raise Refusal(400, "bad_request", "instance must be an instance name.")
    try:
        rows = reminders.listing(instance, query.get("status", ["all"])[0], limit=sys.maxsize)
    except reminders.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None
    work_groups.reminder_fields(rows)
    # Released apps require dates in every row of "reminders".
    return _etagged(req, {"reminders": [r for r in rows if r["due_at"] is not None][:200],
                          "undated": [r for r in rows if r["due_at"] is None], **reminders.counts(instance),
                          "enabled": [n for n in web._names() if core.reminders_enabled(n)], "can_open_thread": True,
                          "groups": {n: thread_groups.groups(n) for n in web._names()}})


def _reminder_refused(e: Exception):
    from . import reminders
    if isinstance(e, reminders.Refused):
        raise Refusal(409, "refused", str(e)) from None
    raise e


def _create_reminder(req: Request) -> Response:
    """The operator's own reminder: {title, due_at?, timezone?, body?, instance?}."""
    from . import reminders, work_groups
    data = _body(req)
    instance = data.get("instance")
    if instance is not None and (not isinstance(instance, str) or instance not in web._names()):
        raise Refusal(400, "bad_request", "instance must be one of your instances, or null.")
    for k in ("title", "due_at", "timezone", "body"):
        if k == "due_at" and data.get(k) is None:
            continue
        if k in data and not isinstance(data[k], str):
            raise Refusal(400, "bad_request", f"{k} must be a string.")
    try:
        row = reminders.create(instance, data.get("title"), data.get("due_at"), body=data.get("body", ""),
                               tz=data.get("timezone") or None, by="operator", source={"app": req.device})
    except Exception as e:
        _reminder_refused(e)
    log(f"{_who(req)}: operator set reminder {row['id']}" + (f" for {instance}" if instance else ""))
    return _json(200, {"reminder": work_groups.reminder_fields([row])[0]})


def _reminder_action(req: Request, rid: str, act: str) -> Response:
    """complete | cancel | reopen |
    snooze {preset: 3d|tomorrow|evening|1h|3h|15m|saturday|monday|1w | until, timezone?} |
    update {title?, body?, due_at?, timezone?}; each takes expect_rev (409 when it changed)."""
    from . import reminders, work_groups
    data = _body(req)
    rev = data.get("expect_rev")
    if rev is not None and type(rev) is not int:
        raise Refusal(400, "bad_request", "expect_rev must be an integer.")
    fired = data.get("fired_for")   # a notification's button: the firing it showed (moved since: refused)
    if fired is not None and not isinstance(fired, str):
        raise Refusal(400, "bad_request", "fired_for must be the fire time the notification showed.")
    try:
        if act in ("complete", "cancel"):
            row = reminders.finish(rid, "done" if act == "complete" else "cancelled", by="operator", expect_rev=rev,
                                   fired_for=fired)
        elif act == "reopen":
            row = reminders.reopen(rid, by="operator", expect_rev=rev)
        elif act == "snooze":
            row = reminders.snooze(rid, by="operator", preset=data.get("preset"), until=data.get("until"),
                                   tz=data.get("timezone") or None, expect_rev=rev, fired_for=fired)
        else:
            if "notify_operator" in data:
                raise Refusal(400, "bad_request", "notify_operator is read-only.")
            due_at = data.get("due_at")
            if "due_at" in data and due_at is None:
                due_at = ""
            row = reminders.update(rid, by="operator", expect_rev=rev, title=data.get("title"),
                                   body=data.get("body"), due_at=due_at,
                                   tz=data.get("timezone") or None)
    except Refusal:
        raise
    except Exception as e:
        _reminder_refused(e)
    log(f"{_who(req)}: operator {act} reminder {rid}")
    return _json(200, {"reminder": work_groups.reminder_fields([row])[0]})


def _reminder_thread(req: Request, rid: str) -> Response:
    from . import reminder_threads, work_groups

    data = _body(req)
    instance = data.get("instance")
    if "instance" in data and (not isinstance(instance, str) or not NAME_RE.fullmatch(instance)
                               or instance not in web._names()):
        raise Refusal(400, "bad_request", "instance must be one of your instances.")
    try:
        row, opened = reminder_threads.open_for(rid, instance)
    except reminder_threads.InstanceRequired as e:
        raise Refusal(400, "bad_request", str(e)) from None
    except Exception as e:
        _reminder_refused(e)
    log(f"{_who(req)}: operator opened thread for reminder {rid} (new={opened})")
    return _json(200, {"reminder": work_groups.reminder_fields([row])[0], "opened": opened})


# -- instance settings and services (§15) -----------------------------------------------------------------------------
CONFIG_FIELDS = {"model": "LLM_MODEL", "effort": "LLM_REASONING_EFFORT",
                 "wake_interval": "WAKE_INTERVAL_MINUTES", "operator_name": "OPERATOR_NAME",
                 "voice_mode": "VOICE_MODE", "voice_effort": "VOICE_REASONING_EFFORT",
                 "reading_progress": "READING_PROGRESS",
                 **{f"watch_{kind}": key for kind, key in CONFIG_KEYS.items()}}


def _who(req: Request) -> str:
    """The paired device acting, for the log and the CLI's `who`. A device unpaired since its bearer was checked is
    refused as unpaired (401), not answered with a crash."""
    record = web.devices().get(req.device) or {}
    if not isinstance(record.get("name"), str) or not record["name"]:
        log(f"app api refused a request: device {req.device} has no record now ({req.method} {req.path})")
        raise _unpaired(req)
    return f"app {record['name']}"


def model_menu(model: str) -> tuple[list[dict], list[dict]]:
    """(choices, backends): every model an instance may run on, and `model` though it is no longer listed, each with its
    backend and the name to show; the backends in the order to show them, plans first."""
    from . import opconfig, planchannel
    choices = [{"model": c["model"], "label": c["label"], "backend": c["backend"]} for c in opconfig.model_choices()]
    if model not in [c["model"] for c in choices]:
        choices.append({"model": model, "label": model, "backend": opconfig.backend(model)})
    backends = {}
    for c in choices:                   # in the order of their first model
        backends.setdefault(c["backend"], {"id": c["backend"], "label": opconfig.backend_label(c["backend"])})
    order = (*planchannel.PROVIDERS, "openrouter", "claude", "custom", "selfhosted", "local")   # plans first
    rank = lambda b: order.index(b) if b in order else len(order)
    for c in choices:
        c["name"] = planchannel.unprefix(c["model"]) if c["backend"] in planchannel.PROVIDERS else c["model"]
    return choices, sorted(backends.values(), key=lambda b: rank(b["id"]))


def _settings(n: str, cfg: dict | None = None) -> dict:
    from . import autonomy, channel, cloudllm, core, opconfig
    cfg = core.instance_config(n) if cfg is None else cfg
    model = cfg.get("LLM_MODEL", "")
    choices, backends = model_menu(model)
    efforts = opconfig.effort_choices(core.instance_root(n), model)
    raw = cfg.get("WAKE_INTERVAL_MINUTES", "")
    try:
        minutes = int(raw) if raw else autonomy.WAKE_DEFAULT_MIN
    except ValueError:
        minutes = autonomy.WAKE_DEFAULT_MIN
    interval = autonomy.wake_interval(n, cfg)
    cap = core._tool_settings(n).get("cloud_daily_usd")
    return {"instance": n, "paused": core.paused(n),
            "model": {"value": model, "choices": choices, "backend": next(c["backend"] for c in choices if c["model"] == model),
                      "backends": backends},
            **{f"watch_{kind}": {"value": cfg.get(key, "off"), "choices": list(MODES)}
               for kind, key in CONFIG_KEYS.items()},
            "effort": {"value": cfg.get("LLM_REASONING_EFFORT"), "choices": list(efforts) if efforts is not None else None},
            "wake_interval": {"value": minutes,
                              "effective": int(interval.total_seconds() // 60) if interval else 0},
            "wake_on_messages": {"value": core.wake_on_messages(n), "min_minutes": autonomy.MESSAGE_WAKE_MIN,
                                 "per_day": autonomy.MESSAGE_WAKES_PER_DAY},
            "cloud_cap": {"value": float(cap) if cap is not None else None, "spent_today": cloudllm.spent_today(n)},
            "channel": {"value": channel.preference(n), "choices": ["auto", "web", "telegram"]},
            "operator_name": {"value": cfg.get("OPERATOR_NAME", "")},
            # As config.env has them (the defaults when it does not), so `expect` compares what was shown
            "voice_mode": {"value": cfg.get("VOICE_MODE", opconfig.VOICE_DEFAULTS["VOICE_MODE"]),
                           "choices": list(opconfig.VOICE_MODES)},
            "reading_progress": {"value": cfg.get("READING_PROGRESS", opconfig.VOICE_DEFAULTS["READING_PROGRESS"]),
                                 "choices": list(opconfig.VOICE_MODES)},
            "voice_effort": {"value": cfg.get("VOICE_REASONING_EFFORT", opconfig.VOICE_DEFAULTS["VOICE_REASONING_EFFORT"]),
                             "choices": [""] + list(efforts) if efforts is not None else None}}


def _get_settings(req: Request, n: str) -> Response:
    return _json(200, _settings(n))


def _usage(req: Request, n: str) -> Response:
    """What the instance's model consumed (today, 7 and 30 days) and what its provider says is left (usage.py)."""
    from . import usage
    return _json(200, usage.summary(n))


def _setting_shape(field: str, value) -> bool:
    if field == "wake_interval":
        return type(value) is int
    if field == "wake_on_messages":
        return type(value) is bool
    if field == "cloud_cap":
        return value is None or (type(value) in (int, float) and math.isfinite(value))
    if field == "effort":
        return value is None or isinstance(value, str)
    return isinstance(value, str)


def _stale(n: str, settings: dict) -> None:
    raise Refusal(409, "stale", f"{n}'s settings changed: reload before saving.", settings=settings)


def _set_settings(req: Request, n: str) -> Response:
    from . import core, opconfig
    data = _body(req)
    field = data.get("field")
    if (set(data) != {"field", "value", "expect"} or not isinstance(field, str)
            or field not in (*CONFIG_FIELDS, "cloud_cap", "channel", "wake_on_messages")
            or not all(_setting_shape(field, data[k]) for k in ("value", "expect"))):
        raise Refusal(400, "bad_request", "Send one field, its value and its expect value, with the setting's type.")
    if field not in CONFIG_FIELDS:
        core._read_tool_settings(n)
    cfg = core.instance_config(n)
    current = _settings(n, cfg)
    if current[field]["value"] != data["expect"]:
        _stale(n, current)
    who = _who(req)
    log(f"{who}: operator setting {field} for {n}")
    notes = []
    try:
        if field in CONFIG_FIELDS:
            key = CONFIG_FIELDS[field]
            value = data["value"]
            notes = opconfig.set_values(n, {key: str(value) if value is not None else None}, {key: cfg.get(key)})["notes"]
        elif field == "cloud_cap":
            value = "off" if data["value"] is None else str(data["value"])
            core._update_tool_settings(n, expect={"cloud_daily_usd": data["expect"]},
                                       cloud_daily_usd=core.limit_value("cloud-cap", value))
            log(f"{n}: cloud-cap set to {value} by the operator ({who})")
        elif field == "wake_on_messages":
            core._update_tool_settings(n, expect={"wake_on_messages": True if data["expect"] else None},
                                       wake_on_messages=True if data["value"] else None)
            log(f"{n}: wake-on-messages set to {'on' if data['value'] else 'off'} by the operator ({who})")
        else:
            from . import channel
            channel.set_preference(n, data["value"], expect=data["expect"])
            log(f"{n}: channel set to {data['value']} by the operator ({who})")
    except core.StaleSetting:
        _stale(n, _settings(n))
    except opconfig.Refused as e:
        fresh = _settings(n)
        if fresh[field]["value"] != data["expect"]:
            _stale(n, fresh)
        raise Refusal(409, "refused", str(e)) from None
    except ValueError as e:
        raise Refusal(409, "refused", str(e)) from None
    return _json(200, {"settings": _settings(n),
                       "notes": notes,
                       "applies": "next run" if field in ("model", "effort", "operator_name", "voice_effort") else "now"})


# -- voices (§17) -----------------------------------------------------------------------------------------------------
# supervisor.voices keeps them; imported in each route, as every route here imports what it uses.
VOICE_FIELDS = ("identifier", "name", "language", "quality")


def _voices_of(n: str) -> dict:
    from . import voices

    def stamped(row: dict | None) -> dict | None:
        return row and {**row, **({"ts": stamp(row["ts"]) or row["ts"]} if row.get("ts") else {})}
    return {"voices": {lang: stamped(v) for lang, v in voices.get(n).items()},
            "proposals": [stamped(p) for p in voices.proposals(n)], "available": voices.available(),
            "speed": voices.speed(n), "emotion": voices.emotion(n), "hears_manner": voices.hears_manner(n)}


def _voices(req: Request, n: str) -> Response:
    return _json(200, _voices_of(n))


def _refused_voice(e: Exception) -> Refusal:
    return Refusal(409, "refused", str(e) or type(e).__name__)


def _set_voice(req: Request, n: str) -> Response:
    """The operator picks a voice for a language ({language, identifier}), clears it ({language, clear: true}),
    sets the playback speed ({speed}), switches emotion ({emotion}), or switches spoken-manner notes
    ({hears_manner})."""
    from . import voices
    data = _body(req)
    if set(data) == {"speed"}:
        speed = data["speed"]
        if isinstance(speed, bool) or not isinstance(speed, (int, float)):
            raise Refusal(400, "bad_request", "speed must be a number.")
        act = lambda: voices.set_speed(n, speed)                                   # noqa: E731
        what = f"speed for {n}: {speed}"
    elif set(data) == {"emotion"}:
        on = data["emotion"]
        if not isinstance(on, bool):
            raise Refusal(400, "bad_request", "emotion must be true or false.")
        act = lambda: voices.set_emotion(n, on)                                    # noqa: E731
        what = f"emotion for {n}: {'on' if on else 'off'}"
    elif set(data) == {"hears_manner"}:
        on = data["hears_manner"]
        if not isinstance(on, bool):
            raise Refusal(400, "bad_request", "hears_manner must be true or false.")
        act = lambda: voices.set_hears_manner(n, on)                               # noqa: E731
        what = f"hears_manner for {n}: {'on' if on else 'off'}"
    else:
        language = _str(data, "language")
        if data.get("clear") is True and set(data) == {"language", "clear"}:
            act = lambda: voices.clear(n, language)                                # noqa: E731
        elif set(data) == {"language", "identifier"}:
            identifier = _str(data, "identifier")
            act = lambda: voices.assign(n, language, identifier, "operator")       # noqa: E731
        else:
            raise Refusal(400, "bad_request",
                          "Send {language, identifier} to pick a voice, {language, clear: true}, {speed}, {emotion} "
                          "or {hears_manner}.")
        what = f"{language} for {n}: {data.get('identifier') or 'cleared'}"
    log(f"{_who(req)}: operator voice {what}")
    try:
        act()
    except voices.Refused as e:
        raise _refused_voice(e) from None
    return _json(200, _voices_of(n))


def _decide_voice(req: Request, n: str, pid: str) -> Response:
    """The operator accepts or rejects the instance's proposal; the instance hears either way (voices.decide)."""
    from . import voices
    data = _body(req)
    if not isinstance(data.get("accept"), bool) or not isinstance(data.get("reason", ""), str):
        raise Refusal(400, "bad_request", "Send {accept: true|false, reason: str}.")
    log(f"{_who(req)}: operator {'accepted' if data['accept'] else 'rejected'} {n}'s voice proposal {pid}")
    try:
        voices.decide(n, pid, data["accept"], data.get("reason", ""))
    except voices.Refused as e:
        raise _refused_voice(e) from None
    return _json(200, _voices_of(n))


def _report_voices(req: Request) -> Response:
    """The device's installed voices (AVSpeechSynthesisVoice.speechVoices()), replacing its platform's list: what the
    instance may propose from and the operator may pick from."""
    from . import voices
    data = _body(req)
    platform, rows = data.get("platform"), data.get("voices")
    if platform not in PLATFORMS:
        raise Refusal(400, "bad_request", f"platform must be one of {', '.join(PLATFORMS)}.")
    if not isinstance(rows, list) or not all(isinstance(v, dict) and all(isinstance(v.get(k), str) for k in VOICE_FIELDS)
                                             for v in rows):
        raise Refusal(400, "bad_request", "voices is a list of {identifier, name, language, quality}, all strings.")
    try:
        voices.report(platform, [{k: v[k] for k in VOICE_FIELDS} for v in rows])
    except voices.Refused as e:
        raise _refused_voice(e) from None
    return _json(200, {"available": voices.available()})


def _pending_drain() -> dict | None:
    from . import autonomy, version
    pending = autonomy.restart_request()
    scheduler = version.service("scheduler", stale=False)
    return pending if pending and scheduler and pending.get("pid") == scheduler.get("pid") else None


def _pause_resume(req: Request, n: str, act: str) -> Response:
    from . import web_actions
    who = _who(req)
    log(f"{who}: operator {act} {n}")
    status, said = web_actions.pause_resume(act, n, who=who)
    if status != 200:
        raise Refusal(409, "refused", said)
    return _json(200, {"settings": _settings(n)})


def _services() -> list[dict]:
    from . import actions, autonomy, version
    rows = []
    for name in ("api", "scheduler"):
        rec = version.service(name, stale=False)
        row = {"name": name, "running": bool(rec), "pid": rec.get("pid") if rec else None,
               "started": stamp(rec.get("started")) if rec else None, "commit": rec.get("commit") if rec else None,
               "version": version.service_version(rec) if rec else None,
               "busy": actions.service_guard(name, "restart")}
        if name == "scheduler":
            drain = autonomy.drain_status()
            # A request is pending even before the scheduler's next tick writes its drain record.
            pending = _pending_drain()
            if pending and (not drain or pending.get("at") != drain.get("at")):
                drain = {**pending, "state": "draining", "waiting": []}
            row["drain"] = ({"state": drain["state"], "waiting": drain.get("waiting") or [],
                             "deadline": stamp(drain.get("deadline"))} if drain else None)
        rows.append(row)
    return rows


def _services_response() -> Response:
    from . import version
    return _json(200, {"services": _services(),
                       "version": version.service_version(version.service("web", stale=False))})


# Who this web process is, for the Mac app paired over the tailnet with the server on its own Mac: /version gives it to
# a paired device with `local_port`, and GET /app/v1/local answers it on loopback with no bearer. The app sends its bearer
# to the loopback port only once the two match, so a process that took that port (the server being on another Mac)
# never receives it (Codex review 2026-11-25).
LOCAL_ID = __import__("secrets").token_hex(16)


def _local_identity(req: Request) -> Response:
    """GET /app/v1/local, loopback only and without a bearer: LOCAL_ID, nothing else. A tailnet request gets 404."""
    if not req.local:
        raise Refusal(404, "not_found", f"Nothing at {req.path}.")
    if req.method != "GET":
        raise Refusal(405, "method", f"{req.method} is not supported here: GET")
    return _json(200, {"local_id": LOCAL_ID})


def _version(req: Request) -> Response:
    """§19: what the app checks before anything else. `server` is the release this web process runs: its own service
    record when launchd runs it, else (a web started by hand, a test) the checkout's describe. On loopback only (the
    Mac app on the same Mac), `project` is the checkout it runs from: the app updates the server only from there. A
    tailnet client never learns a path on the Mac. With the loopback path on (SHAFT_WEB_LOCAL), every caller also gets
    `local_port` and `local_id`: a Mac app paired over the tailnet checks that 127.0.0.1:<local_port>/app/v1/local
    answers the same `local_id` before it sends its bearer there for the loopback-only routes (Server keys)."""
    from . import core, version
    rec = version.service("web", stale=False)
    server = (version.service_version(rec) if rec and rec.get("pid") == os.getpid()
              else version.commit_describe(version.supervisor_commit()))
    answer: dict = {"server": server, "api": API_VERSION}
    if web.LOCAL:
        answer.update(local_port=web.PORT, local_id=LOCAL_ID)
    if req.local:
        answer["project"] = str(core.PROJECT.resolve())
    return _json(200, answer)


def _changelog(req: Request) -> Response:
    """The apps' What's new: the release notes of the last tags, newest first, as the web's What's new shows them
    (version.changelog). `title` is the tag's summary ("" when it has none), `body` its notes in Markdown; `running`
    marks the release this web process runs. The
    unreleased merges since the last tag (the web's "Since the last release") stay off: branch names, not notes."""
    from . import version
    return _json(200, {"releases": [{"tag": r["tag"], "date": r["date"], "title": r["title"], "body": r["body"],
                                     "running": r["running"]}
                                    for r in version.changelog()["releases"]]})


def _get_services(req: Request) -> Response:
    return _services_response()


def _server_restart(req: Request) -> Response:
    from . import server_restart
    pid = os.getpid()
    if req.method == "GET":
        rec = server_restart.status()
        answer = {"pid": pid, **rec, "at": stamp(rec["at"]), "stale": server_restart.stale_services()}
        if req.query.get("open") == "1":   # only when asked (Restart Now's confirmation), never on the 1 s poll
            answer["open"] = server_restart.open_work()
        return _json(200, answer)
    force = _body(req).get("force", False)
    if not isinstance(force, bool):
        raise Refusal(400, "bad_request", "force must be true or false.")
    who = _who(req)
    log(f"{who}: operator requested a {'forced ' if force else ''}server restart")
    try:
        stale = server_restart.stale_services()
        at, release = server_restart.start(force)
    except server_restart.Refused as e:
        raise Refusal(409, e.code, str(e)) from None
    except Exception as e:
        raise Refusal(409, "refused", str(e) or type(e).__name__) from None
    response = _json(200, {"pid": pid, "state": "running", "at": stamp(at), "error": None, "stale": stale})
    response._after_send = release
    return response


def _service_action(req: Request, service: str, act: str) -> Response:
    from . import actions, autonomy
    lock = actions.restart_lock(service)
    if not lock.acquire(blocking=act == "cancel"):
        raise Refusal(409, "restarting", f"{service} is already restarting.")
    try:
        who = _who(req)
        log(f"{who}: operator {act} {service}")
        if act == "restart" and service == "api":
            if why := actions.service_guard("api", "restart"):
                raise Refusal(409, "busy", why)
            # `api restart`, never `api on`: on a local-only Mac that would need Tailscale, and on a tailnet-ready one
            # it would expose the API (tailscale serve) as a side effect of a restart
            args, timeout = ["api", "restart"], actions.SLOW_S
        else:
            if act == "restart" and (_pending_drain() or autonomy.draining_now()):
                return _services_response()
            args = ["autonomy", "restart"] + (["--cancel"] if act == "cancel" else [])
            timeout = actions.RUN_NOW_S
        ok, said = actions.run_now(args, timeout, who=who)
    finally:
        lock.release()
    if not ok:
        raise Refusal(409, "refused", said)
    return _services_response()


# -- supervisor settings --------------------------------------------------------------------------------------------
# The web UI's Settings page, for the apps: the listing is `shaft settings --json` run as its own process (importing
# every module that declares a knob into this service would make its own record name them all: web_settings.py), and
# a save is `shaft settings set|unset --from-web` with compare-and-set on the value the app showed, so ports, paths
# and endpoints stay terminal-only and a value changed meanwhile is refused, never overwritten.
SETTING_VALUE_MAX = 4000


def _settings_listing() -> dict:
    import subprocess
    from . import actions
    from .core import PROJECT
    try:
        r = subprocess.run(actions._cli(["settings", "--json"]), cwd=PROJECT, capture_output=True, text=True,
                           timeout=actions.RUN_NOW_S)
        listing = json.loads(r.stdout) if r.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError):
        listing, r = None, None
    if not isinstance(listing, dict) or "settings" not in listing:
        said = ((r.stderr or r.stdout).strip()[-300:] if r else "") or "no answer"
        raise Refusal(503, "unavailable", f"The supervisor's settings could not be listed: {said}")
    return {"settings": listing["settings"], "file": listing["file"]}


def _get_supervisor_settings(req: Request) -> Response:
    return _json(200, _settings_listing())


def _set_supervisor_setting(req: Request) -> Response:
    """{key, value (null: back to the default, removed from the file), saw (its value in the file as the app showed
    it; null: not in the file)} -> the verb's line and the fresh listing."""
    from . import actions
    data = _body(req)
    if set(data) != {"key", "value", "saw"}:
        raise Refusal(400, "bad_request", "Send key, value (null to unset) and saw (null when not in the file).")
    key, value, saw = data["key"], data["value"], data["saw"]
    from .core import SETTING_KEY
    if not isinstance(key, str) or not SETTING_KEY.match(key):
        raise Refusal(400, "bad_request", "key is a SHAFT_… setting name.")
    for field, v in (("value", value), ("saw", saw)):
        if v is not None and (not isinstance(v, str) or len(v) > SETTING_VALUE_MAX or "\0" in v or v.splitlines() not in ([], [v])):
            raise Refusal(400, "bad_request", f"{field} is one line of at most {SETTING_VALUE_MAX} characters, or null.")
    # a known setting the apps may set, before its value goes on a command line (whose argv is logged): a secret
    # pasted under a wrong name (an .env key) is refused here, never written to a log
    listing = _settings_listing()
    row = next((r for r in listing["settings"] if r["name"] == key), None)
    if row is None:
        raise Refusal(400, "bad_request", f"{key} is not a supervisor setting.")
    if not row["web"]:
        raise Refusal(409, "refused", f"{key} is set on the server Mac's terminal only.", **listing)
    expect = ["--expect", f"{key}={saw}"] if saw is not None else ["--expect-unset", key]
    args = ["settings", "set", f"{key}={value.strip()}"] if value is not None else ["settings", "unset", key]
    log(f"{_who(req)}: operator {'set' if value is not None else 'unset'} {key}")
    ok, said = actions.run_now([*args, "--from-web", *expect], who=_who(req))
    try:
        listing = _settings_listing()
    except Refusal:
        pass                                     # the listing before the change: the verb's line says what it did
    if not ok or said.startswith("refused"):
        raise Refusal(409, "refused", said.removeprefix("refused: "), **listing)
    return _json(200, {"said": said, **listing})


# -- setup (§18) ------------------------------------------------------------------------------------------------------
# The Mac app's setup wizard. Each state change runs the CLI verb an operator would type, as the paired device (_who):
# JSON verbs through actions.run_json, the others through actions.run_now. A secret goes on the verb's stdin (input=),
# never in argv, a log line or an answer.
SETUP_SECRETS = ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "SCRAPEBADGER_API_KEY", "SHAFT_CUSTOM_API_KEY", "HF_TOKEN")
AUTONOMY = {"own": "resume", "talk": "stay"}      # §18.1: what the first reply does to the paused new instance
BROWSER_INSTALL_S = 900                           # `browser install` downloads Chromium: the request is held this long
PROVIDERS = ("openrouter", "codex", "custom")
PROVIDER_FLAGS = {"model": str, "judge_model": str, "base_url": str, "price_in": float, "price_out": float,
                  "judge_price_in": float, "judge_price_out": float, "vision": bool}
ALIAS = r"(?!clients/)(?P<alias>[a-z][a-z0-9-]{0,30})"        # google.ALIAS_RE


def _local_only(req: Request) -> None:
    """The routes that change where every model call goes or what holds a key (the provider keys and preset, the
    custom endpoint, Claude sign-in, a Telegram bot and its service), and deleting an instance, answer only the Mac app
    on the Mac that runs SHAFT (loopback): a device paired over the tailnet could otherwise point every instance's model
    traffic at a server of its choosing, or remove an instance."""
    if not req.local:
        log(f"app api refused a local-only request from a tailnet device ({req.method} {req.path})")
        raise Refusal(403, "local_only", "Do this on the Mac that runs SHAFT.")


def _delete_instance(req: Request, n: str) -> Response:
    """`shaft kill <n>`, then `shaft delete <n> --yes`: the archive is always kept (never --no-archive), RESTORE.md
    inside. Loopback only, and the name typed to confirm ({"confirm": "<n>"}). What the document archive does not have
    is told first (409 unsaved_documents), and only its token (`unsaved`) agrees to it. A refusal of either verb: 409
    with its words, and the instance is paused only if it was before, or the delete had begun."""
    from . import actions
    _local_only(req)
    data = _body(req)
    if not {"confirm"} <= set(data) <= {"confirm", "unsaved"} or data["confirm"] != n:
        raise Refusal(400, "bad_request", "Type the instance's name to delete it.")
    agreed = _str(data, "unsaved", "")
    _all_saved(n, agreed)
    who, was_paused = _who(req), core.paused_alone(n)
    log(f"{who}: operator deletes {n}")
    ok, said = actions.run_now(["kill", n, "--wait", "120"], timeout=150, who=who)
    if not ok:
        raise Refusal(409, "refused", said)
    ok, said = actions.run_now(["delete", n, "--yes", *(["--unsaved", agreed] if agreed else [])], timeout=300, who=who)
    if not ok:
        if said.startswith("not deleted: "):                                  # nothing of it has gone
            if not was_paused:
                core.set_paused(n, False, reason="a delete that did not go through")
            _all_saved(n, agreed)                                             # the list changed meanwhile
        raise Refusal(409, "refused", said)
    log(f"{who}: operator deleted {n}")
    archive = re.fullmatch(r"archive: (.+) \(RESTORE\.md inside\)", said)    # delete.delete's last line
    return _json(200, {"deleted": n, "archive": archive[1] if archive else None})


def _all_saved(n: str, agreed: str) -> None:
    from . import archive
    try:
        archive.settle(n, agreed)
    except archive.Unsaved as e:
        raise Refusal(409, "unsaved_documents", f"{e}. This app cannot show which: update it, then try again.",
                      token=e.token, documents=[{k: d[k] for k in ("path", "why")} for d in e.documents]) from None
    except archive.Refused as e:
        raise Refusal(409, "refused", f"{n} was not deleted: {e}") from None


def _setup_models(req: Request) -> Response:
    """What a new instance may run on (Settings → Instances → New instance…): the model setting's shape (§5) without
    an instance. Suggest the first instance's model if it is offered, or the first choice."""
    from . import core, opconfig, planchannel
    choices = [{"model": c["model"], "label": c["label"], "backend": c["backend"]} for c in opconfig.model_choices()]
    for c in choices:
        c["name"] = planchannel.unprefix(c["model"]) if c["backend"] in planchannel.PROVIDERS else c["model"]
    names = core.instance_names()
    value = core.instance_config(names[0]).get("LLM_MODEL", "") if names else ""
    if not any(c["model"] == value for c in choices):
        value = choices[0]["model"] if choices else ""
    backends = {}
    for c in choices:
        backends.setdefault(c["backend"], {"id": c["backend"], "label": opconfig.backend_label(c["backend"])})
    order = (*planchannel.PROVIDERS, "openrouter", "claude", "custom", "selfhosted", "local")   # as _settings
    rank = lambda b: order.index(b) if b in order else len(order)                                 # noqa: E731
    return _json(200, {"value": value, "choices": choices,
                       "backend": next((c["backend"] for c in choices if c["model"] == value), None),
                       "backends": sorted(backends.values(), key=lambda b: rank(b["id"]))})


def _text(data: dict, key: str, most: int = 500) -> str:
    """A required, non-empty, single-line string field."""
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > most or "\n" in value or "\r" in value:
        raise Refusal(400, "bad_request", f"{key} must be one non-empty line of at most {most} characters.")
    return value


def _verb_said(rows: list[dict]) -> str:
    """What a JSON verb said when it refused: its own `error`."""
    last = rows[-1] if rows else {}
    return str(last.get("error") or last or "refused")


def _setup_instance(req: Request) -> Response:
    """`new --json --paused-until-first-reply`, then `config set`, then `drive set`: the instance as the wizard set it
    up. No opening (that is /setup/hello, once access is granted). A step's refusal: 409 with its words and `done`.
    Asked again for an instance a setup created and nobody has answered yet (it exists and still has its first-reply
    marker: `new` succeeded, then a later step was refused or the app quit before it heard), `new` is skipped and the
    remaining steps run: Try again finishes it instead of being refused "already exists"."""
    import secrets as _secrets
    from . import actions, core, opconfig
    from .web_config import DRIVE_MAX               # the web Drive page's limit, the same here
    data = _body(req)
    if set(data) != {"name", "operator", "model", "drive", "autonomy"}:
        raise Refusal(400, "bad_request", "Send name, operator, model, drive and autonomy.")
    name, operator, model = _text(data, "name", 31), _text(data, "operator"), _text(data, "model")
    drive = data["drive"]
    if not isinstance(drive, str) or not drive.strip() or len(drive) > DRIVE_MAX:
        raise Refusal(400, "bad_request", f"drive must be the drive's text, at most {DRIVE_MAX} characters.")
    if not isinstance(data["autonomy"], str) or data["autonomy"] not in AUTONOMY:
        raise Refusal(400, "bad_request", "autonomy must be own or talk.")
    if opconfig.base_url_for(model) is None:
        raise Refusal(400, "bad_request", f"{model!r} is not a model an instance may run on.")
    try:
        core.config_set_line("LLM_MODEL", model)
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    who = _who(req)
    log(f"{who}: operator set up instance {name}")
    done: list[str] = []

    def refused(said: str) -> Refusal:
        return Refusal(409, "refused", said, done=list(done))

    if name in core.instance_names() and (core.SUP_DIR / f"first-reply-{name}").exists():
        if (missing := _unfinished(name)):          # `new` stopped halfway: nothing to finish, the name is taken
            raise refused(f"{name} was only partly created ({missing}), so the setup cannot finish it. Choose another "
                          f"name: {name} stays paused and never runs.")
        paused = core.paused(name)                  # made by a setup, still waiting: finish it
    else:
        code, rows = actions.run_json(["new", name, "--json", "--paused-until-first-reply", AUTONOMY[data["autonomy"]]],
                                      actions.SLOW_S, who=who)
        if code != 0 or not rows[-1].get("ok"):
            raise refused(_verb_said(rows))
        paused = bool(rows[-1].get("paused"))
    done.append("new")
    ok, said = actions.run_now(["config", name, "set", f"OPERATOR_NAME={operator}", f"LLM_MODEL={model}"], who=who)
    if not ok:
        raise refused(said)
    done.append("config")
    text = drive.replace("\r\n", "\n")
    now, sha = opconfig.drive(name)                 # what `shaft new` left (the template's drive.md): its sha, not none
    if (now or "").rstrip("\n") != text.rstrip("\n"):
        tmp = core.SUP_DIR / "web" / f"drive-{_secrets.token_hex(6)}.md"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text)
        try:
            ok, said = actions.run_now(["drive", name, "set", "--file", str(tmp), "--expect-sha", sha], who=who)
        finally:
            tmp.unlink(missing_ok=True)
        if not ok:
            raise refused(said)
    done.append("drive")
    return _json(200, {"instance": name, "done": done, "paused": paused})


def _unfinished(name: str) -> str | None:
    """None when `shaft new` finished `name`, else what is missing. Its last step is the mind store's first commit,
    with the creation's own message, made after the instance branch's creation commit and the store itself: a store
    whose history starts with that commit proves all three. A worktree with a first-reply marker alone is a `new` that
    failed halfway (its commit, a hook, the store), not an instance waiting for its remaining setup steps."""
    from . import mind
    if mind.head(name) is None:
        return "its memory store was never made" if not mind.exists(name) else "its memory store has no first commit"
    first = mind.git(name, "log", "--reverse", "--format=%s", mind.BRANCH, check=False).stdout.splitlines()
    return None if first and first[0].startswith(f"{name}: created ") else "its memory store has no creation commit"


def _setup_drives(req: Request) -> Response:
    from . import drive_presets
    try:
        return _json(200, {"drives": drive_presets.presets()})
    except drive_presets.Missing as e:
        raise Refusal(409, "refused", str(e)) from None


def _setup_secret(req: Request) -> Response:
    """`secrets set NAME --json`, the value on its stdin: only the provider and tool keys (SETUP_SECRETS) — the
    server's own auth, Google clients and Telegram tokens have their own verbs."""
    _local_only(req)
    from . import actions
    data = _body(req)
    if set(data) != {"name", "value"} or data.get("name") not in SETUP_SECRETS:
        raise Refusal(400, "bad_request", f"name must be one of {', '.join(SETUP_SECRETS)}, with its value.")
    value = data["value"]
    if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
        raise Refusal(400, "bad_request", "value must be the key, one non-empty line.")
    code, rows = actions.run_json(["secrets", "set", data["name"], "--json"], who=_who(req), input=value + "\n")
    if code != 0 or not rows[-1].get("ok"):
        raise Refusal(409, "refused", _verb_said(rows))
    return _said(f"{data['name']} saved")


def _setup_secrets(req: Request) -> Response:
    """`secrets list --json`: which SETUP_SECRETS keys are set, in that order (Settings → Server keys). Names only;
    the server's own credentials, Google clients and Telegram tokens are left out."""
    _local_only(req)
    from . import actions
    code, rows = actions.run_json(["secrets", "list", "--json"], who=_who(req))
    if code != 0 or not rows[-1].get("ok"):
        raise Refusal(409, "refused", _verb_said(rows))
    return _json(200, {"names": [n for n in SETUP_SECRETS if n in rows[-1]["names"]]})


def _provider(data: dict) -> str:
    provider = data.get("provider")
    if provider not in PROVIDERS:
        raise Refusal(400, "bad_request", f"provider must be one of {', '.join(PROVIDERS)}.")
    return provider


def _setup_provider(req: Request) -> Response:
    """`provider use PROVIDER --json` with the given flags: the answer's coverage, `off` as a list."""
    _local_only(req)
    from . import actions
    data = _body(req)
    provider = _provider(data)
    args = ["provider", "use", provider, "--json"]
    for key, value in data.items():
        if key == "provider":
            continue
        kind = PROVIDER_FLAGS.get(key)
        flag = "--" + key.replace("_", "-")
        if kind is bool and type(value) is bool:
            args += [flag] if value else []
        elif kind is float and type(value) in (int, float) and math.isfinite(value) and value >= 0:
            args += [flag, str(value)]
        elif kind is str and isinstance(value, str) and value.strip() and "\n" not in value:
            args += [flag, value]
        else:
            raise Refusal(400, "bad_request", f"{key} is not a provider field of its type "
                                              f"({', '.join(PROVIDER_FLAGS)}).")
    code, rows = actions.run_json(args, actions.SLOW_S, who=_who(req))
    if code != 0 or not rows[-1].get("ok"):
        raise Refusal(409, "refused", _verb_said(rows))
    r = rows[-1]
    # The running services that still hold another value of the preset: the wizard restarts them before Test.
    late = sorted({svc for svcs in r["not_live"].values() for svc in svcs})
    return _json(200, {"provider": r["provider"], "model": r["model"], "changed": r["changed"], "covers": r["covers"],
                       "off": [{"function": f, "why": why} for f, why in r["off"].items()], "not_live": late})


def _setup_check(req: Request) -> Response:
    """`provider check PROVIDER --json`: one live call per configured model; a failed model is a row, not an error."""
    _local_only(req)
    from . import actions
    data = _body(req)
    if set(data) != {"provider"}:
        raise Refusal(400, "bad_request", "Send the provider alone.")
    provider = _provider(data)
    code, rows = actions.run_json(["provider", "check", provider, "--json"], actions.SLOW_S * 2, who=_who(req))
    if not all("model" in r for r in rows):          # the verb could not check at all
        raise Refusal(409, "refused", _verb_said(rows))
    return _json(200, {"provider": provider, "ok": code == 0 and all(r.get("ok") for r in rows),
                       "models": [{"ok": bool(r.get("ok")), "model": r["model"], "error": r.get("error")} for r in rows]})


def _setup_telegram(req: Request) -> Response:
    """`telegram token NAME`, the token on its stdin."""
    _local_only(req)
    from . import actions
    data = _body(req)
    if set(data) != {"name", "token"}:
        raise Refusal(400, "bad_request", "Send name and token.")
    name, token = _text(data, "name", 31), _text(data, "token")
    if name not in web._names():
        raise Refusal(404, "not_found", f"No instance named {name}.")
    ok, said = actions.run_now(["telegram", "token", name], who=_who(req), input=token + "\n")
    if not ok:
        raise Refusal(409, "refused", said)
    return _said(said)


def _telegram_named(n: str) -> dict:
    from . import setup
    if n not in web._names():
        raise Refusal(404, "not_found", f"No instance named {n}.")
    return setup.telegram_status(n)


def _setup_telegram_status(req: Request, n: str) -> Response:
    """Where n's Telegram stands: its bot, the paired account, the service (setup.telegram_status). The wizard polls it
    while the operator sends the pairing code."""
    return _json(200, _telegram_named(n))


def _setup_telegram_pair(req: Request, n: str) -> Response:
    """`telegram pair --json`: a one-time code the operator sends to n's bot as `/pair <code>`. Already paired: no code
    (one account talks to every bot). No bot yet: refused."""
    from . import actions
    if _body(req):
        raise Refusal(400, "bad_request", "Send no fields.")
    status = _telegram_named(n)
    if not status["token"]:
        raise Refusal(409, "refused", f"{n} has no Telegram bot yet: save its token first.")
    if status["paired"]:
        return _json(200, {**status, "code": None, "minutes": None})
    code, rows = actions.run_json(["telegram", "pair", "--json"], who=_who(req))
    if code != 0 or not rows[-1].get("ok"):
        if (now := _telegram_named(n))["paired"]:   # paired meanwhile: as the check above, no code to send
            return _json(200, {**now, "code": None, "minutes": None})
        raise Refusal(409, "refused", _verb_said(rows))
    return _json(200, {**_telegram_named(n), "code": rows[-1]["code"], "minutes": rows[-1]["minutes"]})


def _setup_telegram_service(req: Request) -> Response:
    """`telegram on`: installs (or restarts, to pick up a new bot) the Telegram service, through the verb."""
    _local_only(req)
    from . import actions
    if _body(req):
        raise Refusal(400, "bad_request", "Send no fields.")
    ok, said = actions.run_now(["telegram", "on"], actions.SLOW_S, who=_who(req))
    if not ok:
        raise Refusal(409, "refused", said)
    return _said(said)


def _setup_autonomy(req: Request, n: str) -> Response:
    """`first-reply <n> resume|stay --json`: the wizard's "How it works alone" choice, after the instance was created
    (with "own", i.e. resume). Refused once the first reply has happened (no marker left)."""
    from . import actions
    data = _body(req)
    if set(data) != {"then"} or data["then"] not in AUTONOMY.values():
        raise Refusal(400, "bad_request", "Send then: resume or stay.")
    code, rows = actions.run_json(["first-reply", n, data["then"], "--json"], who=_who(req))
    if code != 0 or not rows[-1].get("ok"):
        raise Refusal(409, "refused", _verb_said(rows))
    return _json(200, {"instance": n, "then": data["then"]})


def _setup_hello(req: Request, n: str) -> Response:
    """The setup's last step: the hidden opening (setup.opening_text) to Main, which the instance answers with its
    welcome. Asked again once it was sent, it answers that chat (the app's Try again completes) until the operator has
    written in it, then 409 already_answered (the wizard treats it as done); refused when Main has a conversation that
    did not start with the opening."""
    from . import setup, web_chat
    log(f"{_who(req)}: operator asked {n} for its welcome")
    try:
        chat = web_chat.opening(n, _login(req), setup.opening_text(n))
    except web_chat.AlreadyAnswered as e:            # the operator answered the welcome: nothing left to ask for
        raise Refusal(409, "already_answered", f"The welcome is already in your chat with {n}.",
                      chat={"id": e.chat["id"], "title": web_chat.title(e.chat)}) from None
    except web_chat.AlreadyOpened as e:              # Try again after the answer was lost: done already, not refused
        return _said(str(e), chat={"id": e.chat["id"], "title": web_chat.title(e.chat)})
    except web_chat.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    return _said(f"{n} is writing its welcome", chat={"id": chat["id"], "title": web_chat.title(chat)})


# -- access (§18.6) ---------------------------------------------------------------------------------------------------
GRANT_FIELDS = {"folder": {"what", "writable"}, "browser": set(), "mail": {"alias", "what", "all", "writable"},
                "mail_watch": {"alias", "what"},
                "calendar": {"alias", "what", "writable"}, "drive": {"alias", "all"}, "docs": {"alias", "what"}, "chat": {"alias", "writable", "signed"},
                "meetings": {"alias", "unfiled"}, "claude": set(), "shortcut": {"what"},
                "messenger": {"app", "what", "all"}, "reminders": set(), "event_threads": set(),
                "event_threads_quiet": set(), "location": set(), "ask_first": set(), "allowance": {"what"}, "printing": set(), "printer": {"what"}, "apple_reminders": {"what", "all"}, "remarkable": set(), "browser_tabs": set(), "browser_tabs_alone": set(), "browser_act": set(),
                "browser_never": {"what"}, "screen": set(), "screen_alone": set(), "screen_never": {"what"}, "tailnet": {"what"},
                "archive": {"what", "all", "level"}}
GRANT_VERBS = {"mail": "mail", "mail_watch": "mail", "calendar": "calendar", "drive": "gdrive", "docs": "gdocs", "chat": "gchat", "meetings": "meetings"}


def _get_access(req: Request, n: str) -> Response:
    from . import setup
    return _json(200, setup.access(n))


def _access_args(n: str, data: dict) -> list[list[str]]:
    """The verbs one access change runs, in order (the browser's and the calendar's write upgrade: _set_access)."""
    from . import google
    grant, action = data.get("grant"), data.get("action")
    if not isinstance(grant, str) or grant not in GRANT_FIELDS or action not in ("grant", "revoke"):
        raise Refusal(400, "bad_request", f"grant must be one of {', '.join(GRANT_FIELDS)}; action grant or revoke.")
    fields = GRANT_FIELDS[grant]
    if set(data) - fields - {"grant", "action"} or any(type(data[k]) is not bool for k in ("writable", "all", "signed")
                                                        if k in data):
        raise Refusal(400, "bad_request", f"{grant} takes {', '.join(sorted(fields)) or 'no other field'} "
                                          "(writable, all and signed are true or false).")
    if grant == "folder":
        if action == "revoke":   # one folder (what: its path or shared/ label), or every one
            if "writable" in data:
                raise Refusal(400, "bad_request", "to take back writing alone, grant the folder with writable: false.")
            return [["share", n, "off", *([_text(data, "what", 4096)] if "what" in data else [])]]
        if (what := _text(data, "what", 4096)) == "off":   # the CLI's word for removing every folder, never a grant
            raise Refusal(400, "bad_request", "what is a folder's path (\"off\" is not one).")
        if what.startswith("-"):   # a path, never one of the verb's options
            raise Refusal(400, "bad_request", "what is a folder's path.")
        mode = [] if "writable" not in data else ["--write"] if data["writable"] else ["--read-only"]
        return [["share", n, *mode, what]]
    if grant == "archive":   # one section (what: its id), or (all: true) every one, later ones too
        every = data.get("all") is True
        if every == ("what" in data) or action == "grant" and data.get("level") not in ("read", "propose", "write") \
                or action == "revoke" and "level" in data:
            raise Refusal(400, "bad_request", "archive takes what (a section's id) or all: true, and to grant level: read, "
                                              "propose or write.")
        what = "all" if every else _text(data, "what", 60)
        if not every and not what.startswith("sec_"):
            raise Refusal(400, "bad_request", "what is a section's id.")
        return [["archive", "access", n, what, data["level"] if action == "grant" else "off"]]
    if grant == "browser":
        return []
    if grant == "claude":
        return [["claude-notes", n, "on" if action == "grant" else "off"]]
    if grant == "reminders":
        return [["reminders", n, "on" if action == "grant" else "off"]]
    if grant in ("event_threads", "event_threads_quiet"):
        return [["event-threads", n, *(["quiet"] if grant == "event_threads_quiet" else []),
                 "on" if action == "grant" else "off"]]
    if grant in ("browser_tabs", "browser_tabs_alone", "browser_act"):
        return [["tabs", n, *(["alone"] if grant == "browser_tabs_alone" else ["act"] if grant == "browser_act" else []),
                 "on" if action == "grant" else "off"]]
    if grant == "browser_never":
        try:
            host = tabs.hostname(_text(data, "what", 253))
        except tabs.Refused as e:
            raise Refusal(400, "bad_request", str(e)) from None
        return [["tabs", n, "never" if action == "grant" else "allow", host]]
    if grant in ("screen", "screen_alone"):
        return [["screen", n, *(["alone"] if grant == "screen_alone" else []), "on" if action == "grant" else "off"]]
    if grant == "screen_never":
        try:
            app = screen.bundle_id(_text(data, "what", 255))
        except screen.Refused as e:
            raise Refusal(400, "bad_request", str(e)) from None
        return [["screen", n, "never" if action == "grant" else "allow", app]]
    if grant in ("location", "ask_first"):
        return [[grant.replace("_", "-"), n, "on" if action == "grant" else "off"]]
    if grant == "allowance":   # made only by the operator's press on a card: here it is stopped
        if action != "revoke":
            raise Refusal(400, "bad_request", "allowance is made on a card: it can only be revoked here.")
        return [["allowances", n, "stop", _text(data, "what", 40)]]
    if grant == "apple_reminders":
        every = data.get("all") is True
        if every == ("what" in data):
            raise Refusal(400, "bad_request", "Apple Reminders takes either what (a list id) or all: true.")
        if every:
            return [["apple-reminders", n, "on" if action == "grant" else "off"]]
        return [["apple-reminders", n, "allow" if action == "grant" else "deny",
                 "--id", "--", _text(data, "what", 500)]]
    if grant == "printing":
        return [["printing", n, "on" if action == "grant" else "off"]]
    if grant == "remarkable":
        return [["remarkable", n, "on" if action == "grant" else "off"]]
    if grant == "printer":
        return [["printing", n, "allow" if action == "grant" else "deny", _text(data, "what", 127)]]
    if grant == "shortcut":
        return [["shortcuts", n, action, _text(data, "what", 200)]]
    if grant == "messenger":   # one conversation (what: its id), or (all: true) every one of the app
        app, every = data.get("app"), data.get("all") is True
        if app not in ("signal", "whatsapp") or every == ("what" in data):
            raise Refusal(400, "bad_request", "messenger takes app (signal or whatsapp) and either what (a "
                                              "conversation's id) or all: true.")
        from . import messengers
        what = "" if every else _text(data, "what", 100)
        if not every and not messengers.is_handle(f"{app}/{what}"):   # ids only: the command line is logged
            raise Refusal(400, "bad_request", "what is a conversation's id.")
        return [["messenger", n, action, app, "--all" if every else what]]
    if grant == "tailnet":   # one host:port (what), or on revoke without what every one
        if action == "revoke" and "what" not in data:
            return [["tailnet", n, "off"]]
        from . import tailnet
        what = _text(data, "what", 300)
        try:
            tailnet.host_port(what)
        except ValueError as e:
            raise Refusal(400, "bad_request", str(e)) from None
        return [["tailnet", n, action, what.strip()]]
    if grant == "meetings" and "unfiled" in data:
        if data["unfiled"] is not True or "alias" in data:
            raise Refusal(400, "bad_request", "Supply either alias or unfiled: true.")
        return [["meetings", action, n, "--unfiled"]]
    alias = _text(data, "alias", 31)
    if not google.ALIAS_RE.fullmatch(alias):
        raise Refusal(400, "bad_request", "alias is a Google account alias (lowercase letters, digits, -).")
    verb = GRANT_VERBS[grant]
    if grant == "mail":   # a label, or (all: true) the whole mailbox — the reserved label "*" (mail.ALL)
        if ("what" in data) == bool(data.get("all")):
            raise Refusal(400, "bad_request", "mail takes either what (a label) or all: true (the whole mailbox).")
        what = "*" if data.get("all") else _text(data, "what")
        if what == "*" and not data.get("all"):
            raise Refusal(400, "bad_request", "the whole mailbox is all: true, not the label \"*\".")
        op = action + ("-draft" if data.get("writable") else "")
        return [[verb, n, op, alias, what]]
    if grant == "mail_watch":   # grant: watch this label (one it reads); revoke: this label, or without what all of
        # the account's chosen labels, so the watch covers every label it reads again
        op = "watch" if action == "grant" else "unwatch"
        if action == "grant" and "what" not in data:
            raise Refusal(400, "bad_request", "mail_watch grant takes what (a label it reads).")
        what = [_text(data, "what")] if "what" in data else []
        if what == ["*"]:
            raise Refusal(400, "bad_request", "the whole mailbox is not a label to watch: revoke without what instead.")
        return [[verb, n, op, alias, *what]]
    if grant == "meetings":
        return [[verb, action, n, alias]]
    if grant == "chat":   # writable: drafts it sends on the operator's request; revoking that keeps reading
        if "signed" in data and "writable" in data:
            raise Refusal(400, "bad_request", "signed and writable cannot be combined.")
        if data.get("signed"):
            return [[verb, n, "sign" if action == "grant" else "unsign", alias]]
        return [[verb, n, action + ("-send" if data.get("writable") else ""), alias]]
    if grant == "drive":
        return [[verb, n, action, alias] + (["--all"] if action == "grant" and data.get("all") else [])]
    if grant == "docs":
        from . import gdoc_edit
        what = _text(data, "what")
        try:
            gdoc_edit.parse_id(what)
        except gdoc_edit.Refused as e:
            raise Refusal(400, "bad_request", str(e)) from None
        return [[verb, n, action, alias, what.strip()]]
    op = action
    if data.get("writable") and not (grant == "calendar" and action == "grant"):   # granted first, then upgraded
        op += "-draft" if grant == "mail" else "-write"
    return [[verb, n, op, alias, _text(data, "what")]]


def _set_access(req: Request, n: str) -> Response:
    """One grant or revocation through its CLI verb (§18.6), then the fresh access."""
    from . import actions, browser, calendar, core, google, setup
    data = _body(req)
    runs = _access_args(n, data)
    who = _who(req)
    log(f"{who}: operator {data['action']} {data['grant']} for {n}")
    if data["grant"] == "calendar" and data["action"] == "grant" and data.get("writable"):
        # the calendar this request names, resolved to its ID once: the read grant and the write upgrade both name that
        # ID — never one inferred from the stored grants, which another request's grant may reorder meanwhile
        try:
            cid = calendar.grant_id(data["alias"], data["what"])
        except (google.AccountError, google.ApiError) as e:
            raise Refusal(409, "refused", f"not granted: {e}", **fix_of(e)) from None
        runs = [["calendar", n, "grant", data["alias"], cid], ["calendar", n, "grant-write", data["alias"], cid]]
    if data["grant"] == "browser":
        if data["action"] == "revoke":
            raise Refusal(409, "refused", "The browser is shared by every instance and reached from inside run: there "
                                          f"is none to take back from {n} alone (only turning off its run tool would, "
                                          "which also stops it running its own code).")
        core._read_tool_settings(n)
        if not browser.version():
            ok, said = actions.run_now(["browser", "install"], BROWSER_INSTALL_S, who=who)
            if not ok:
                raise Refusal(409, "refused", said)
        if "run" in core.disabled_tools(n):
            runs = [["tools", n, "on", "run"]]
    for args in runs:
        ok, said = actions.run_now(args, who=who)
        if not ok:
            raise Refusal(409, "refused", said)
    answer = setup.access(n)
    if data["grant"] == "folder" and data["action"] == "grant":
        # the folder this request named, as the grant resolved it here: what the composer's Folder… names in its
        # message (shared/<label>/), never a guess from the list, which another device's grant may have grown meanwhile
        path = str(core.check_shared_folder(data["what"]))
        label = next((lbl for lbl, held in core.shared_folders(n).items() if str(held) == path), None)
        answer["granted"] = {"label": label, "path": path, "write": label in core.shared_writable(n)} if label else None
    return _json(200, answer)


def _messenger_chats(req: Request, app: str) -> Response:
    """The app's conversations, most recent first: what a messenger grant may name (by id)."""
    from . import messengers
    try:
        found = messengers.store(app).conversations()
    except (messengers.ReaderError, messengers.StoreError) as e:
        raise Refusal(409, "refused", str(e)) from None
    return _json(200, {"app": app, "chats": [{"id": c.id, "name": c.name, "kind": c.kind,
                                              "last": messengers.clock(c.last) if c.last else None} for c in found]})


_asking = threading.Lock()


_asking_reminders = threading.Lock()


def _allow_apple_reminders(req: Request) -> Response:
    from . import apple_reminders as ar

    def ask():
        try:
            ar.allow()
        except ar.ReaderError as e:
            log(f"Apple Reminders permission: {e.code}")
        finally:
            _asking_reminders.release()
    if ar.state() != "needs-reminders":
        return _said("nothing to allow")
    if _asking_reminders.acquire(blocking=False):
        threading.Thread(target=ask, name="allow-reminders", daemon=True).start()
    return _said("macOS is asking on the Mac that runs SHAFT: allow Apple Reminders")


def _allow_signal(req: Request) -> Response:
    """Open macOS's Keychain prompt on the server's Mac, for the person in front of it. Answered at once: the app reads
    the result from the instance's access."""
    from . import messages_reader

    def ask() -> None:
        try:
            messages_reader.allow_signal()
        except messages_reader.ReaderError as e:
            log(f"Signal's key was not allowed: {e.code}")
        finally:
            _asking.release()
    if messages_reader.status()["signal"] != "needs-keychain":
        return _said("nothing to allow")
    if _asking.acquire(blocking=False):
        threading.Thread(target=ask, name="allow-signal", daemon=True).start()
    return _said("macOS is asking on the Mac that runs SHAFT: choose Always Allow")


def _google_account(alias: str, scope: str):
    from . import core, google
    try:
        return google.Account(alias, core.secrets_env()).require(scope)
    except google.AccountError as e:
        raise Refusal(409, "refused", str(e), **fix_of(e)) from None


def _google_client_name(data: dict) -> str:
    from . import google
    name = _str(data, "client")
    if not google.CLIENT_RE.fullmatch(name) or name.endswith("-web"):
        raise Refusal(400, "bad_request", "Choose a client name of up to 31 lowercase letters, digits or hyphens, "
                      "starting with a letter and without -web at the end.")
    return name


def _google_clients(req: Request) -> Response:
    from . import core, google
    _local_only(req)
    if req.method == "GET":
        return _json(200, {"clients": google.clients(core.secrets_env())})
    data = _body(req)
    if set(data) != {"client", "json"}:
        raise Refusal(400, "bad_request", "Send the client name and Desktop app client JSON.")
    name, source = _google_client_name(data), _str(data, "json")
    if len(source.encode("utf-8", errors="surrogatepass")) > google.CLIENT_JSON_MAX:
        raise Refusal(413, "too_large", "The client JSON must be at most 64 KB.")
    try:
        with google.client_write_lock():
            env = core.secrets_env()
            if any(env.get(key) for key in google.client_keys(name)):
                raise Refusal(409, "refused", "That Google client name already has credentials.")
            google.save_client(name, source)
    except (google.AccountError, ValueError):
        raise Refusal(400, "bad_request", "Use the Desktop app client JSON from Google Cloud → Clients.") from None
    except OSError:
        raise Refusal(409, "refused", "SHAFT could not save the Google client.") from None
    return _said("The Google client is saved.")


# The consent listener and browser must be on the same Mac. One login per alias at a time; its outcome is kept
# until the next one starts or the service restarts.
_logins: dict[str, dict] = {}
_logins_lock = threading.Lock()
LOGIN_URL_WAIT_S = 20


def _invalid_google_alias(req: Request) -> Response:
    _local_only(req)
    raise Refusal(400, "bad_request", "Choose an account name of up to 31 lowercase letters, digits or hyphens, "
                  "starting with a letter and other than clients.")


def _check_new_google_account(alias: str, address: str) -> None:
    from . import google
    path = google.accounts_dir() / f"{alias}.json"
    if path.exists() or path.is_symlink() or alias in google.unmigrated():
        raise Refusal(409, "refused", "That Google account name is already in use.")
    if address.casefold() in google.operator_addresses():
        raise Refusal(409, "refused", "That address is already signed in under another account name.")


def _claude_plan(req: Request) -> Response:
    from . import claudelogin
    return _json(200, claudelogin.plan_status())


def _claude_login_body(req: Request) -> dict:
    if len(req.body) > 4096:
        raise Refusal(413, "too_large", "The Claude sign-in request is too large.")
    try:
        return _body(req)
    except (Refusal, RecursionError):
        raise Refusal(400, "bad_request", "Send a JSON object for Claude sign-in.") from None


def _claude_login(req: Request) -> Response:
    _local_only(req)
    from .claudelogin import Refused, login
    if req.method == "GET":
        return _json(200, login.status())
    if req.method == "DELETE":
        login.cancel()
        return _json(200, {"state": "none"})
    body = _claude_login_body(req)
    restart = body.get("restart", False)
    if set(body) - {"restart"} or type(restart) is not bool:
        raise Refusal(400, "bad_request", "Send an optional boolean restart for Claude sign-in.")
    try:
        return _json(200, {"url": login.start(restart=restart)})
    except Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None


def _claude_login_code(req: Request) -> Response:
    _local_only(req)
    from .claudelogin import Refused, login
    body = _claude_login_body(req)
    code = body.get("code")
    if (set(body) != {"code"} or not isinstance(code, str) or not re.fullmatch(r"[!-~]{1,1024}", code)
            or "sk-ant-oat" in code):
        raise Refusal(400, "bad_request", "Paste the one-line code from the Claude sign-in page.")
    try:
        return _json(200, {"state": login.submit(code)})
    except Refused as exc:
        raise Refusal(409, "refused", str(exc)) from None


def _google_login(req: Request, alias: str) -> Response:
    """Start, check, or cancel a new login. An empty POST logs an existing account in again."""
    from . import core, google
    _local_only(req)
    if req.method == "GET":
        with _logins_lock:
            row = dict(_logins.get(alias) or {"state": "none"})
        row.pop("ready", None)
        row.pop("new_account", None)
        row.pop("stop", None)
        return _json(200, row)
    if req.method == "DELETE":
        with _logins_lock:
            row = _logins.get(alias)
            if row and "new_account" not in row:
                raise Refusal(409, "refused", "Logging in again cannot be cancelled.")
            if row and row["state"] == "done":
                return _json(200, {key: row[key] for key in ("state", "granted", "missing")})
            if row and row["state"] == "waiting":
                del _logins[alias]
                row["state"] = "cancelled"
                row["stop"].set()
                row["ready"].set()
                return _json(200, {"state": "cancelled"})
            return _json(200, {"state": "none"})
    body = _body(req)
    env = {}
    if body:
        if set(body) != {"address", "client"}:
            raise Refusal(400, "bad_request", "Send the Google address and client name.")
        address = _str(body, "address")
        if len(address) > 254 or not re.fullmatch(r"[!-?A-~]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+", address):
            raise Refusal(400, "bad_request", "Enter a Google email address.")
        client = _google_client_name(body)
        env = core.secrets_env()
    else:
        saved = google.account(alias)
        if not saved or not saved.get("address"):
            raise Refusal(404, "not_found", f"No Google account {alias!r} is logged in: set it up in Access first.")
        address = saved["address"]
        client = (saved.get("client") or alias).removesuffix(":web")

    with _logins_lock:
        row = _logins.get(alias)
        started = not row or row["state"] != "waiting"
        if body:
            _check_new_google_account(alias, address)
            if not all(env.get(key) for key in google.client_keys(client)):
                raise Refusal(409, "refused", "Save that Google client before signing in.")
            if not started and row.get("new_account") != (address.casefold(), client):
                raise Refusal(409, "refused", "A different Google login is already waiting for that account name.")
        elif not started and "new_account" in row:
            raise Refusal(409, "refused", "A new Google login is still waiting for that account name.")
        if started:
            row = _logins[alias] = {"state": "waiting", "url": None, "ready": threading.Event()}
            if body:
                row["new_account"] = (address.casefold(), client)
                row["stop"] = threading.Event()

    if started:
        who = _who(req)

        def opened(url: str) -> None:
            with _logins_lock:
                if _logins.get(alias) is row:
                    row["url"] = url
                    row["ready"].set()

        def run() -> None:
            try:
                if body:
                    data = google.consent(address, client, google.SCOPES, env, open_url=opened, announce=False,
                                          stop=row["stop"])
                else:
                    data = google.login(alias, address, core.secrets_env(), client=client, open_url=opened, announce=False)
                got = google.scopes(data)
                granted = [google.SCOPE_NAMES[s] for s in google.SCOPES if s in got]
                missing = [google.SCOPE_NAMES[s] for s in google.SCOPES if s not in got]
                with _logins_lock:
                    # DELETE can remove this attempt, and another POST can already have started its replacement.
                    if _logins.get(alias) is not row:
                        return
                    if body:
                        _check_new_google_account(alias, address)
                        google.save_new_account(alias, data)
                    row.update(state="done", granted=granted, missing=missing)
                    row["ready"].set()
            except Exception as e:
                if body:
                    # An AccountError is written for the operator; anything else could quote what was sent.
                    if isinstance(e, (Refusal, google.AccountError)):
                        why = str(e)
                    elif isinstance(e, FileExistsError):
                        why = "That Google account name is already in use."
                    else:
                        why = "Google sign-in did not finish. Check the browser and try again."
                else:
                    why = str(e) if isinstance(e, (google.AccountError, OSError, ValueError)) else type(e).__name__
                with _logins_lock:
                    if _logins.get(alias) is not row:
                        return
                    row.update(state="failed", error=why)
                    row["ready"].set()
                log(f"{who}: Google login for {alias} from the app failed: "
                    f"{type(e).__name__ if body else why}; nothing saved")
            else:
                if body:
                    log(f"{who}: added a Google account from the app (granted {google.scope_text(data)})")
                else:
                    log(f"{who}: Google account {alias} logged in again as {data['address']} from the app (granted "
                        f"{google.scope_text(data)})")
        threading.Thread(target=run, name=f"google-login-{alias}", daemon=True).start()
    row["ready"].wait(LOGIN_URL_WAIT_S)
    with _logins_lock:
        if row["state"] == "cancelled":
            raise Refusal(409, "refused", "Google sign-in was cancelled.")
        if row.get("url"):
            return _json(200, {"url": row["url"]})
        if row["state"] == "failed":
            raise Refusal(409, "refused", row.get("error") or "the Google login failed")
    raise Refusal(409, "refused", "Google's sign-in page did not come up: try again.")


_document_picks: dict[str, dict] = {}
_document_picks_lock = threading.Lock()


def _google_documents(req: Request, alias: str) -> Response:
    """Start a loopback picker or report the last pick for this alias."""
    from . import core, gdoc_edit, google, web
    _local_only(req)
    empty = {"state": "none", "granted": [], "refused": [], "error": None}
    if req.method == "GET":
        with _document_picks_lock:
            row = _document_picks.get(alias, empty)
            return _json(200, {key: row[key] for key in empty})
    data = _body(req)
    if set(data) != {"name"}:
        raise Refusal(400, "bad_request", "Send the instance name.")
    name = _text(data, "name")
    if name not in web._names():
        raise Refusal(404, "not_found", f"No instance named {name!r}.")
    with _document_picks_lock:
        row = _document_picks.get(alias)
        if row and row["state"] == "waiting":
            if row["name"] != name:
                raise Refusal(409, "refused", "This account is already choosing documents for another instance.")
            started = False
        else:
            saved = google.account(alias)
            if not saved or not saved.get("address"):
                raise Refusal(404, "not_found", f"No Google account {alias!r} is logged in: set it up in Access first.")
            row = _document_picks[alias] = {**empty, "state": "waiting", "name": name, "url": None,
                                             "ready": threading.Event()}
            started = True
    if started:
        who = _who(req)

        def opened(url: str) -> None:
            row["url"] = url
            row["ready"].set()

        def run() -> None:
            try:
                env = core.secrets_env()
                ids = google.pick_documents(alias, env, open_url=opened, announce=False)
                current = google.account(alias)
                if (not current or current.get("address", "").casefold() != saved["address"].casefold()
                        or current.get("client") != saved.get("client")):
                    raise google.AccountError("The Google account changed while the picker was open.")
                if name not in web._names():
                    raise ValueError("The instance no longer exists.")
                granted, refused = gdoc_edit.add(name, alias, ids, env)
            except Exception as e:
                why = str(e) if isinstance(e, (google.AccountError, google.ApiError, OSError, ValueError)) else type(e).__name__
                result = {"state": "failed", "error": why}
            else:
                for g in granted:
                    log(f"{who}: {name}: gdocs grant {g['account']}/{g['file']} added by the operator")
                result = {"state": "done" if granted else "failed", "granted": granted, "refused": refused,
                          "error": None if granted else "No document was granted."}
            with _document_picks_lock:
                row.update(result)
                row["ready"].set()

        threading.Thread(target=run, name=f"google-documents-{alias}", daemon=True).start()
    row["ready"].wait(LOGIN_URL_WAIT_S)
    if row["url"]:
        return _json(200, {"url": row["url"]})
    raise Refusal(409, "refused", row["error"] or "Google's picker did not come up: try again.")


def _google_labels(req: Request, alias: str) -> Response:
    """The account's Gmail labels, by name: what a mail grant may name."""
    from . import google, mail
    acct = _google_account(alias, google.GMAIL)
    try:
        names = sorted(mail.labels(acct), key=str.casefold)
    except (google.AccountError, google.ApiError) as e:
        raise Refusal(409, "refused", str(e), **fix_of(e)) from None
    return _json(200, {"alias": alias, "labels": names})


def _google_calendars(req: Request, alias: str) -> Response:
    """The account's calendars, primary first: what a calendar grant may name (by id)."""
    from . import calendar, google
    acct = _google_account(alias, google.CALENDAR)
    try:
        cals = calendar.calendars(acct)
    except (google.AccountError, google.ApiError) as e:
        raise Refusal(409, "refused", str(e), **fix_of(e)) from None
    return _json(200, {"alias": alias, "calendars": [{k: c[k] for k in ("id", "title", "primary", "access")}
                                                     for c in cals]})


# -- instance keys (§18.6.1) -----------------------------------------------------------------------------------------
def _keys_verb(req: Request, n: str, args: list[str], value: str | None = None) -> Response:
    """The key verb's metadata or refusal. A value travels only on stdin."""
    from . import actions
    code, rows = actions.run_json(["secret", n, *args, "--json"], who=_who(req), input=value)
    last = rows[-1] if rows else {}
    if code != 0 or not last.get("ok"):
        kind = last.get("code")
        status = {"bad_request": 400, "not_found": 404}.get(kind, 409)
        raise Refusal(status, kind if kind in ("bad_request", "not_found", "exists", "changed") else "refused",
                      _verb_said(rows))
    if args[0] in {"login", "code", "delete", "account"}:
        apns.refresh_widgets()
    return _json(200, {"keys": last["keys"], **({"warning": last["warning"]} if last.get("warning") else {})})


def _get_keys(req: Request, n: str) -> Response:
    return _keys_verb(req, n, ["list"])


def _set_key(req: Request, n: str) -> Response:
    from .core import validate_secret
    data = _body(req)
    if set(data) - {"name", "value", "hosts", "header", "scheme", "replace"} or type(data.get("replace", False)) is not bool:
        raise Refusal(400, "bad_request", "A key takes name, value, hosts, optional header and scheme, and a boolean replace.")
    name = data.get("name")
    header, scheme = data.get("header", "Authorization"), data.get("scheme", "Bearer")
    try:
        value, hosts = validate_secret(name, data.get("value"), data.get("hosts"), header, scheme)
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    args = ["set", name, "--hosts=" + ",".join(hosts), "--header=" + header, "--scheme=" + scheme, "--protect-google"]
    if not data.get("replace", False):
        args.append("--refuse-existing")
    return _keys_verb(req, n, args, value + "\n")


def _fill_login(req: Request, n: str) -> Response:
    """The operator's user name and password for a login the instance asked for, on the verb's stdin."""
    from .core import SECRET_NAME_RE
    data = _body(req)
    name, digest = data.get("name"), data.get("digest")
    if set(data) - {"name", "username", "password", "digest", "cloud"} or type(data.get("cloud", False)) is not bool or not isinstance(name, str) \
            or not SECRET_NAME_RE.fullmatch(name) or not isinstance(digest, str) \
            or not re.fullmatch(r"[0-9a-f]{32}", digest) \
            or not all(isinstance(data.get(k, ""), str) for k in ("username", "password")):
        raise Refusal(400, "bad_request", "A login takes name, digest, username and password.")
    typed = {k: data.get(k, "") for k in ("username", "password")}
    return _keys_verb(req, n, ["login", name, "--digest=" + digest, *(["--cloud"] if data.get("cloud") else []),
                               *(["--account"] if data.get("account") else [])], json.dumps(typed))


def _login_code(req: Request, n: str) -> Response:
    """The one-time code of a login, on the verb's stdin. {"name"} alone asks the service to send one."""
    from .core import SECRET_NAME_RE
    data = _body(req)
    name, code = data.get("name"), data.get("code")
    if set(data) - {"name", "code"} or not isinstance(name, str) or not SECRET_NAME_RE.fullmatch(name) \
            or "code" in data and (not isinstance(code, str) or not code.strip()):
        raise Refusal(400, "bad_request", "A login's code takes name and code, or name alone to ask for one.")
    return _keys_verb(req, n, ["code", name], json.dumps({"code": code} if "code" in data else {}))


def _key_devices(req: Request, n: str) -> Response:
    """A cloud login's devices: {"name"} asks the service for them again; with digest, devices and commands it keeps the
    operator's choice."""
    from . import cloud_format
    from .core import SECRET_NAME_RE
    data = _body(req)
    name = data.get("name")
    if not isinstance(name, str) or not SECRET_NAME_RE.fullmatch(name):
        raise Refusal(400, "bad_request", "A valid key name is required.")
    if set(data) == {"name"}:
        return _keys_verb(req, n, ["devices", name])
    digest, ids, commands = data.get("digest"), data.get("devices"), data.get("commands")
    if set(data) != {"name", "digest", "devices", "commands"} or not isinstance(digest, str) \
            or not re.fullmatch(r"[0-9a-f]{32}", digest) or type(commands) is not bool or not isinstance(ids, list) \
            or len(ids) > cloud_format.DEVICES_MAX or not all(cloud_format.device_id(i) for i in ids):
        raise Refusal(400, "bad_request", "Devices take name, digest, a list of device ids and a boolean commands.")
    return _keys_verb(req, n, ["devices", name, "--digest=" + digest, "--allow=" + (",".join(ids) or "none"),
                               "--commands=" + ("on" if commands else "off")])


def _delete_key(req: Request, n: str) -> Response:
    from .core import SECRET_NAME_RE
    data = _body(req)
    name = data.get("name")
    if set(data) != {"name"} or not isinstance(name, str) or not SECRET_NAME_RE.fullmatch(name):
        raise Refusal(400, "bad_request", "A valid key name is required.")
    return _keys_verb(req, n, ["delete", name])


def _change_account(req: Request, n: str) -> Response:
    data = _body(req)
    name = data.pop("name", None)
    if (not isinstance(name, str) or not core.SECRET_NAME_RE.fullmatch(name) or set(data) - {"username", "password"}
            or not all(isinstance(v, str) for v in data.values())):
        raise Refusal(400, "bad_request", "An account change takes name and optional username and password.")
    return _keys_verb(req, n, ["account", name], json.dumps(data))


def _reveal_account(req: Request, n: str) -> Response:
    from . import accounts
    data = _body(req)
    name = data.get("name")
    if set(data) != {"name"} or not isinstance(name, str) or not core.SECRET_NAME_RE.fullmatch(name):
        raise Refusal(400, "bad_request", "A valid key name is required.")
    try:
        entry = accounts.get(core.instance_root(n), name)
    except SystemExit:
        entry = None
    if entry is None:
        raise Refusal(404, "not_found", "There is no account with that name.")
    log(f"{_who(req)}: operator showed the password for {n}'s account {name}")
    return _json(200, {"name": name, "username": entry["username"], "password": entry["password"]})


# -- SSH hosts (§18.6.4) ----------------------------------------------------------------------------------------------
def _ssh_hosts(n: str, **more) -> Response:
    from . import ssh
    rows = ssh.shown(n)
    return _json(200, {"hosts": [{**r, "tested": stamp(r["tested"]) if r["tested"] else None} for r in rows], **more})


def _ssh_fields(req: Request, *names: str) -> dict:
    data = _body(req)
    if set(data) != set(names):
        raise Refusal(400, "bad_request", f"Takes {', '.join(names) or 'no field'}.")
    return data


def _ssh(req: Request, n: str) -> Response:
    from . import ssh
    if req.method == "GET":
        return _ssh_hosts(n)
    data = _ssh_fields(req, "label", "host", "port", "user", "host_key")
    try:
        row = ssh.add(n, **data)
    except ssh.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    log(f"{_who(req)}: operator added the SSH host {row['label']} ({row['user']}@{row['host']}:{row['port']}) for {n}")
    return _ssh_hosts(n, added=row["id"])


def _ssh_scan(req: Request, n: str) -> Response:
    from . import ssh
    data = _ssh_fields(req, "host", "port")
    try:
        return _json(200, ssh.scan(data["host"], data["port"]))
    except ssh.Refused as e:
        raise Refusal(409, "refused", str(e)) from None


def _ssh_host(req: Request, n: str, ident: str, act: str) -> Response:
    from . import ssh
    try:
        if act == "log":
            ssh.get(n, ident)
            return _json(200, {"runs": [{"id": r["run"], "at": stamp(r["ts"]), "what": r["what"], "how": r["how"],
                                         "state": r["state"], "exit": r["exit"], "seconds": r["seconds"]}
                                        for r in ssh.runs(n, ident)]})
        data = _ssh_fields(req, *{"mode": ("mode",), "trust": ("host_key",)}.get(act, ()))
        if act == "test":
            row = ssh.test(n, ident)
        elif act == "mode":
            row = ssh.set_mode(n, ident, data["mode"])
        elif act == "trust":
            row = ssh.trust(n, ident, data["host_key"])
        else:
            row = ssh.remove(n, ident)
    except LookupError as e:
        raise Refusal(404, "not_found", str(e)) from None
    except ssh.Refused as e:
        raise Refusal(409, "refused", str(e)) from None
    log(f"{_who(req)}: operator {act} {data.get('mode', '')} the SSH host {row['label']} of {n}")
    if act in {"trust", "remove"}:
        apns.refresh_widgets()
    return _ssh_hosts(n)


# -- commands on the operator's other Macs (mac_commands.py, §18.6.5) ----------------------------------------------------
def _mac_done(call, *args):
    """A refusal of mac_commands in the API's words."""
    from . import mac_commands
    try:
        return call(*args)
    except mac_commands.ThisMac as e:
        raise Refusal(409, "this_mac", str(e)) from None
    except mac_commands.Off as e:
        raise Refusal(409, "off", str(e)) from None
    except mac_commands.Conflict as e:
        raise Refusal(409, "conflict", str(e)) from None
    except mac_commands.Refused as e:
        raise Refusal(400, "bad_request", str(e)) from None


def _own_mac(req: Request) -> None:
    """Only the app on a Mac speaks for that Mac, and never one that reaches SHAFT on loopback: that is SHAFT's own."""
    if req.local:
        raise Refusal(409, "this_mac", "This is the Mac SHAFT runs on: an instance never gets a shell here.")
    if _platform(req) != "macos":
        raise Refusal(403, "forbidden", "Only the SHAFT app on a Mac can do this, for that Mac.")


def _macs(req: Request) -> Response:
    from . import mac_commands
    return _json(200, {"macs": [{**m, "since": stamp(m["since"])} for m in mac_commands.shown(req.device)]})


def _mac_on(req: Request) -> Response:
    from . import mac_commands
    _own_mac(req)
    data = _ssh_fields(req, "name", "machine", "secret", "grants", "id", "held")
    row = _mac_done(mac_commands.turn_on, req.device, *(data[k] for k in (
        "name", "machine", "secret", "grants", "id", "held")))
    log(f"{_who(req)}: operator allowed commands on the Mac {row['name']} ({row['id']}): "
        + ", ".join(f"{n} {m}" for n, m in row["grants"].items()))
    return _json(200, {k: row[k] for k in ("id", "name", "grants")})


def _mac_grants(req: Request) -> Response:
    from . import mac_commands
    _own_mac(req)
    row = _mac_done(mac_commands.narrow, req.device, _ssh_fields(req, "grants")["grants"])
    log(f"{_who(req)}: operator narrowed commands on the Mac {row['name']} ({row['id']}): "
        + (", ".join(f"{n} {m}" for n, m in row["grants"].items()) or "off"))
    return _json(200, {k: row[k] for k in ("id", "name", "grants")})


def _mac(req: Request, ident: str, act: str) -> Response:
    from . import mac_commands
    if act == "log":
        return _json(200, {"runs": [{"run": r["run"], "ts": stamp(r["ts"]), **{k: r[k] for k in (
            "instance", "what", "how", "state", "exit", "seconds")}} for r in mac_commands.runs(ident)]})
    _ssh_fields(req)
    if row := mac_commands.turn_off(ident):
        log(f"{_who(req)}: operator turned off commands on the Mac {row['name']} ({ident})")
    return _json(200, {"ok": True})


def _mac_work(req: Request) -> Response:
    from . import mac_commands
    _own_mac(req)
    wait = req.query.get("wait", "0")
    if not re.fullmatch(r"[0-9]{1,2}", wait) or int(wait) > WAIT_MAX:
        raise Refusal(400, "bad_request", f"wait must be a whole number from 0 to {WAIT_MAX}.")
    return _json(200, _mac_done(mac_commands.work, req.device, int(wait), req.query.get("nonce")))


def _mac_answer(req: Request) -> Response:
    from . import mac_commands
    _own_mac(req)
    data = _body(req)
    if data.get("ok") is True and isinstance(data.get("result"), dict):
        payload = {"ok": True, "result": data["result"]}
    elif data.get("ok") is False:
        payload = {"ok": False, "error": _str(data, "error")}
    else:
        raise Refusal(400, "bad_request", "An answer needs ok and a result object or an error.")
    _mac_done(mac_commands.answer, req.device, _str(data, "id"), payload)
    return _json(200, {"ok": True})


# -- standing orders -------------------------------------------------------------------------------------------------
def _orders_verb(req: Request, n: str, action: str, *values: str) -> Response:
    from . import actions
    code, rows = actions.run_json(["orders", n, action, "--via", "app", "--json", "--", *values], who=_who(req))
    last = rows[-1] if rows else {}
    if code != 0 or not last.get("ok"):
        kind = last.get("code")
        status = {"bad_request": 400, "not_found": 404}.get(kind, 409)
        raise Refusal(status, kind if kind in ("bad_request", "not_found") else "refused", _verb_said(rows))
    return _json(200, {k: last[k] for k in ("orders", "dropped", "max_text", "max_orders")})


def _alerts_verb(req: Request, n: str, action: str, *values: str) -> Response:
    from . import actions
    code, rows = actions.run_json(["alerts", "--json", n, action, *values], who=_who(req))
    last = rows[-1] if rows else {}
    if code != 0 or not last.get("ok"):
        kind = last.get("code")
        status = {"bad_request": 400, "not_found": 404}.get(kind, 409)
        raise Refusal(status, kind if kind in ("bad_request", "not_found") else "refused", _verb_said(rows))
    return _json(200, {k: last[k] for k in ("alerts", "ended", "devices")})


def _get_alerts(req: Request, n: str) -> Response:
    return _alerts_verb(req, n, "list")


def _cancel_alert(req: Request, n: str) -> Response:
    from . import urgent_alerts
    data = _body(req)
    oid = data.get("id")
    if set(data) != {"id"} or not isinstance(oid, str) or not urgent_alerts.ID.fullmatch(oid):
        raise Refusal(400, "bad_request", "A valid urgent alert id is required.")
    return _alerts_verb(req, n, "cancel", oid)


def _get_orders(req: Request, n: str) -> Response:
    return _orders_verb(req, n, "list")


def _add_order(req: Request, n: str) -> Response:
    from . import orders
    data = _body(req)
    text = data.get("text")
    if (set(data) != {"text"} or not isinstance(text, str) or not text.strip()
            or len(text) > orders.TEXT_MAX or "\x00" in text):
        raise Refusal(400, "bad_request", f"An order needs text of at most {orders.TEXT_MAX} characters.")
    return _orders_verb(req, n, "add", text)


def _drop_order(req: Request, n: str) -> Response:
    from . import orders
    data = _body(req)
    oid = data.get("id")
    if set(data) != {"id"} or not isinstance(oid, str) or not orders.ID.fullmatch(oid):
        raise Refusal(400, "bad_request", "A valid order id is required.")
    return _orders_verb(req, n, "drop", oid)


# -- meetings (§20) ---------------------------------------------------------------------------------------------------
MEETING_ID = rf"(?P<meeting_id>{meetings.ID})"
MEETING_ERRORS = {
    meetings.Invalid: (400, "bad_request"),
    meetings.Missing: (404, "not_found"),
    meetings.Conflict: (409, "refused"),
    meetings.TooLarge: (413, "too_large"),
}


def _meeting_call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except meetings.Error as e:
        status, code = MEETING_ERRORS[type(e)]
        raise Refusal(status, code, str(e)) from None


def _meeting_metadata(row: dict) -> dict:
    private = {"notified", "notification_owed", "ready_revision", "account_suggestion_dismissed"}
    public = {key: value for key, value in row.items() if key not in private}
    return {**public, "has_transcript": meetings.has_transcript(row),
            "unnamed_speakers": meetings.unnamed_speakers(row),
            **{key: stamp(row[key]) for key in ("created", "started", "ended", "audio_deleted", "ready_at")
               if key in row}}


def _create_meeting(req: Request) -> Response:
    row = _meeting_call(meetings.create, _body(req))
    return _json(201, {"id": row["id"], **meetings.upload_status(row)})


def _meeting_chunk(req: Request, meeting_id: str, index: str) -> Response:
    content_type = req.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "application/octet-stream":
        raise Refusal(400, "bad_request", "Send each chunk as application/octet-stream.")
    digits = index.lstrip("0") or "0"
    if len(digits) > 255:
        raise Refusal(400, "bad_request", "Chunk index is too large.")
    source, length = req.body_stream or (io.BytesIO(req.body), len(req.body))
    received = _meeting_call(meetings.put_chunk, meeting_id, int(digits), source, length)
    return _json(200, {"received": received})


def _meeting_upload(req: Request, meeting_id: str) -> Response:
    return _json(200, meetings.upload_status(_meeting_call(meetings.get, meeting_id)))


def _finish_meeting(req: Request, meeting_id: str) -> Response:
    data = _body(req)
    fields = {key: data.get(key) for key in ("size", "sha256", "chunks")}
    return _json(200, _meeting_metadata(_meeting_call(meetings.finish, meeting_id, **fields)))


def _list_meetings(req: Request) -> Response:
    return _json(200, {"meetings": [_meeting_metadata(row) for row in _meeting_call(meetings.list_meetings)]})


def _show_meeting(req: Request, meeting_id: str) -> Response:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    try:
        page = int(query.get("page", ["1"])[0])
        if page < 1:
            raise ValueError
    except ValueError:
        raise Refusal(400, "bad_request", "page must be a positive integer.") from None
    return _json(200, _meeting_metadata(_meeting_call(meetings.detail, meeting_id, page)))


def _update_meeting(req: Request, meeting_id: str) -> Response:
    changes = _body(req)
    row = _meeting_call(meetings.update, meeting_id, changes)
    if changes.keys() & {"account", "leave_unnamed"}:
        apns.refresh_widgets()
    return _json(200, _meeting_metadata(row))


def _meeting_proposals(req: Request) -> Response:
    from . import meeting_proposals
    return _json(200, {"proposals": meeting_proposals.pending()})


def _decide_meeting_proposal(req: Request) -> Response:
    from . import meeting_proposals
    data = _body(req)
    row = _meeting_call(meeting_proposals.decide, data.get("id"), data.get("approve"))
    if data.get("approve"):
        apns.refresh_widgets()
    return _json(200, row)


def _upcoming_meetings(req: Request) -> Response:
    from . import meeting_upcoming
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    if "until" not in query:
        return _json(200, {"events": meeting_upcoming.upcoming()})
    if query["until"] != ["today"]:
        raise Refusal(400, "bad_request", "until must be today.")
    until, events = meeting_upcoming.remaining_today()
    return _json(200, {"events": events, "until": until.isoformat(timespec="seconds")})


def _reprocess_meeting(req: Request, meeting_id: str) -> Response:
    row = _meeting_call(meetings.reprocess, meeting_id)
    apns.refresh_widgets()
    return _json(200, _meeting_metadata(row))


def _delete_meeting(req: Request, meeting_id: str) -> Response:
    from . import meetings_delete
    forget = _meeting_flag(req, "forget_voices")
    row = _meeting_call(meetings_delete.delete, meeting_id, forget_voices=forget)
    apns.refresh_widgets()
    return _json(200, row)


def _delete_meeting_audio(req: Request, meeting_id: str) -> Response:
    return _json(200, _meeting_metadata(_meeting_call(meetings.delete_audio, meeting_id)))


def _meeting_flag(req: Request, key: str) -> bool:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    value = query.get(key, ["0"])
    if value not in (["0"], ["1"]):
        raise Refusal(400, "bad_request", f"{key} must be 0 or 1.")
    return value == ["1"]


def _meeting_clip(req: Request, meeting_id: str) -> Response:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(req.target).query, keep_blank_values=True)
    try:
        index = int(query.get("n", ["0"])[0])
        if index < 0:
            raise ValueError
    except ValueError:
        raise Refusal(400, "bad_request", "n must be a non-negative integer.") from None
    try:
        audio = _meeting_call(speakers.clip, meeting_id, query.get("speaker", [""])[0], index)
    except OSError:
        raise Refusal(500, "internal", "Could not read speaker clip.") from None
    return Response(200, audio, {"Content-Type": "audio/wav", "Cache-Control": "no-store"})


def _meeting_transcript_response(operation, meeting_id: str, media_type: str) -> Response:
    try:
        document = _meeting_call(operation, meeting_id)
    except OSError:
        raise Refusal(500, "internal", "Could not read the meeting transcript.") from None
    return Response(200, document.encode("utf-8"),
                    {"Content-Type": f"{media_type}; charset=utf-8", "Cache-Control": "no-store"})


def _meeting_transcript_markdown(req: Request, meeting_id: str) -> Response:
    return _meeting_transcript_response(meetings.markdown_document, meeting_id, "text/markdown")


def _meeting_transcript_text(req: Request, meeting_id: str) -> Response:
    return _meeting_transcript_response(meetings.text_document, meeting_id, "text/plain")


def _meeting_speaker(req: Request, meeting_id: str) -> Response:
    body = _body(req)
    if ("name" in body) == ("merge_into" in body):
        raise Refusal(400, "bad_request", "Supply either name or merge_into.")
    operation, value = ((speakers.name_label, body["name"]) if "name" in body
                        else (speakers.merge_labels, body["merge_into"]))
    row = _meeting_call(operation, meeting_id, body.get("label"), value)
    apns.refresh_widgets()
    return _json(200, row)


def _list_speakers(req: Request) -> Response:
    people = _meeting_call(speakers.list_people)
    return _json(200, {"people": [{**p, "created": stamp(p["created"])} for p in people]})


def _rename_speaker(req: Request, pid: str) -> Response:
    person = _meeting_call(speakers.rename, pid, _body(req).get("name"))
    return _json(200, {**person, "created": stamp(person["created"])})


def _forget_speaker(req: Request, pid: str) -> Response:
    _meeting_call(speakers.forget, pid, anonymise=_meeting_flag(req, "anonymise"))
    return _json(200, {"id": pid, "deleted": True})


def _ux_default(req: Request) -> Response:
    return _json(200, {"default": ux_log.DEFAULT})


def _ux_append(req: Request) -> Response:
    if len(req.body) > web.DEFAULT_BODY_LIMIT:
        raise Refusal(413, "too_large", "An interaction batch can be at most 1 MB.")
    try:
        data = _body(req)
    except (Refusal, RecursionError):
        raise Refusal(400, "bad_request", "Send an interaction batch as a JSON object.") from None
    try:
        kept, dropped = ux_log.append(data)
    except ValueError as e:
        raise Refusal(400, "bad_request", str(e)) from None
    return _json(200, {"kept": kept, "dropped": dropped})


ROUTES: list[tuple[str, dict]] = [
    (r"/ux", {"GET": _ux_default, "POST": _ux_append}),
    (r"/meetings", {"GET": _list_meetings, "POST": _create_meeting}),
    (r"/meetings/proposals", {"GET": _meeting_proposals, "POST": _decide_meeting_proposal}),
    (r"/meetings/upcoming", {"GET": _upcoming_meetings}),
    (rf"/calendar/{N}", {"GET": _calendar}),
    (rf"/calendar/{N}/thread", {"POST": _calendar_thread}),
    (rf"/calendar/{N}/mute", {"POST": _calendar_mute}),
    (rf"/meetings/{MEETING_ID}", {"GET": _show_meeting, "POST": _update_meeting, "DELETE": _delete_meeting}),
    (rf"/meetings/{MEETING_ID}/audio", {"DELETE": _delete_meeting_audio}),
    (meetings.CHUNK_ROUTE, {"PUT": _meeting_chunk}),
    (rf"/meetings/{MEETING_ID}/upload", {"GET": _meeting_upload}),
    (rf"/meetings/{MEETING_ID}/finish", {"POST": _finish_meeting}),
    (rf"/meetings/{MEETING_ID}/reprocess", {"POST": _reprocess_meeting}),
    (rf"/meetings/{MEETING_ID}/clip", {"GET": _meeting_clip}),
    (rf"/meetings/{MEETING_ID}/transcript\.md", {"GET": _meeting_transcript_markdown}),
    (rf"/meetings/{MEETING_ID}/transcript\.txt", {"GET": _meeting_transcript_text}),
    (rf"/meetings/{MEETING_ID}/speakers", {"POST": _meeting_speaker}),
    (r"/speakers", {"GET": _list_speakers}),
    (rf"/speakers/(?P<pid>{speakers.ID})/rename", {"POST": _rename_speaker}),
    (rf"/speakers/(?P<pid>{speakers.ID})", {"DELETE": _forget_speaker}),
    (r"/unpair", {"POST": _unpair}),
    (r"/mailbox", {"GET": _mailbox_status, "POST": _set_mailbox}),
    (r"/mailbox/key", {"GET": _mailbox_key}),
    (r"/instances", {"GET": _instances}),
    (r"/instances/move", {"POST": _move}),
    (rf"/instances/{N}/delete", {"POST": _delete_instance}),
    (rf"/plan/{N}", {"GET": _plan}),
    (rf"/commitments/{N}", {"GET": _commitments}),
    (rf"/work/{N}", {"GET": _work, "POST": _work}),
    (rf"/work/{N}/(?P<wid>[^/]+)", {"GET": _work, "POST": _work}),
    (rf"/work-group/{N}", {"POST": _work_group}),
    (rf"/waits/{N}/close", {"POST": _wait_close}),
    (rf"/cycles/{N}", {"GET": _cycles}),
    (rf"/cycles/{N}/(?P<ts>\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}:\d{{2}}:\d{{2}})", {"GET": _cycle}),
    (rf"/settings/{N}", {"GET": _get_settings, "POST": _set_settings}),
    (rf"/settings/{N}/(?P<act>pause|resume)", {"POST": _pause_resume}),
    (rf"/usage/{N}", {"GET": _usage}),
    (r"/heartbeat", {"GET": _heartbeat}),
    (r"/voices/report", {"POST": _report_voices}),            # before /voices/<n>: "report" is not an instance
    (rf"/voices/{N}", {"GET": _voices, "POST": _set_voice}),
    (rf"/voices/{N}/proposals/(?P<pid>[A-Za-z0-9_-]{{1,64}})", {"POST": _decide_voice}),
    (r"/version", {"GET": _version}),
    (r"/changelog", {"GET": _changelog}),
    (r"/server/restart", {"GET": _server_restart, "POST": _server_restart}),
    (r"/services", {"GET": _get_services}),
    (r"/supervisor/settings", {"GET": _get_supervisor_settings, "POST": _set_supervisor_setting}),
    (r"/services/(?P<service>api|scheduler)/(?P<act>restart)", {"POST": _service_action}),
    (r"/services/(?P<service>scheduler)/(?P<act>cancel)", {"POST": _service_action}),
    (rf"/chat/{N}", {"GET": _feed}),
    (rf"/chat/{N}/card", {"POST": _card}),
    (rf"/map/{N}", {"GET": _map_list}),
    (rf"/map/{N}/usual", {"POST": _map_usual}),
    (rf"/map/{N}/forget", {"POST": _map_forget}),
    (rf"/chat/{N}/answer", {"POST": _answer}),
    (rf"/chat/{N}/mail-draft", {"POST": _mail_draft}),
    (rf"/chat/{N}/mail-preview", {"POST": _mail_preview}),
    (rf"/chat/{N}/send", {"POST": _send}),
    (rf"/chat/{N}/photo-original", {"PUT": _photo_original}),
    (rf"/chat/{N}/marked", {"POST": _marked}),
    (rf"/chat/{N}/stream", {"GET": _stream}),
    (rf"/chat/{N}/prepare", {"POST": _prepare}),
    (rf"/chat/{N}/voice/warm", {"POST": _voice_warm}),
    (rf"/chat/{N}/voice/heard", {"POST": _voice_heard}),
    (rf"/chat/{N}/voice/position", {"POST": _voice_position}),
    (rf"/chat/{N}/voice/results", {"POST": _voice_results}),
    (rf"/chat/{N}/voice/log", {"POST": _voice_log}),
    (r"/speech", {"POST": _speech}),
    (rf"/chat/{N}/(?P<act>new|cowork|rename|unqueue|requeue|uncycle|recycle|stop|end|reopen|clear|model|seen|away)", {"POST": _action}),
    (rf"/chat/{N}/{CID}", {"GET": _feed}),
    (rf"/chat-models/{N}", {"GET": _chat_models}),
    (rf"/chats/{N}", {"GET": _chats}),
    (rf"/threads/{N}", {"GET": _threads}),
    (rf"/notes/{N}", {"GET": _notes}),
    (rf"/threads/{N}/pin", {"POST": _thread_pin}),
    (rf"/threads/{N}/move", {"POST": _thread_move}),
    (rf"/threads/{N}/sort", {"POST": _thread_sort}),
    (rf"/threads/{N}/groups/(?P<op>create|rename|move|delete|assign)", {"POST": _thread_group}),
    (rf"/threads/{N}/groups/(?P<gid>[^/]+)/context", {"GET": _group_context}),
    (rf"/threads/{N}/groups/(?P<gid>[^/]+)/context/"
     r"(?P<op>instructions|source|source-remove|decision|decision-edit|decision-remove|file|person|person-edit|"
     r"person-remove|question|question-edit|question-remove|replaced-remove|proposal-accept|proposal-dismiss)",
     {"POST": _group_context}),
    (rf"/from/{N}", {"GET": _from}),
    (rf"/file/chat/{CID}/(?P<k>\d+)/(?P<j>\d+)", {"GET": _chat_file}),
    (rf"/file/instance/{N}", {"GET": _instance_file}),
    (r"/file/message/(?P<file>[^/]+)/(?P<j>\d+)", {"GET": _message_file}),
    (rf"/feedback/{N}", {"POST": _feedback}),
    (rf"/chat/{N}/react", {"POST": _react}),
    (r"/archive", {"GET": _archive}),
    (r"/archive/export", {"GET": _archive_export}),
    (r"/archive/doc", {"GET": _archive_doc}),
    (r"/archive/versions", {"GET": _archive_versions}),
    (r"/archive/version", {"GET": _archive_version}),
    (r"/archive/add", {"POST": _archive_add}),
    (r"/archive/folder", {"POST": _archive_folder}),
    (r"/archive/waiting", {"GET": _archive_waiting}),
    (r"/archive/section", {"POST": _archive_section}),
    (r"/archive/find", {"GET": _archive_find}),
    (r"/archive/label", {"POST": _archive_label}),
    (r"/archive/label/rename", {"POST": _archive_label_rename}),
    (r"/archive/link", {"POST": _archive_link}),
    (r"/archive/link/remove", {"POST": _archive_unlink}),
    (r"/archive/citation", {"GET": _archive_citation}),
    (r"/archive/move", {"GET": _archive_move, "POST": _archive_move}),
    (r"/archive/change", {"POST": _archive_change}),
    (r"/search/docs", {"GET": _search_docs}),
    (rf"/docs/{N}", {"GET": _docs}),
    (rf"/docs/{N}/doc", {"GET": _doc}),
    (rf"/docs/{N}/overwritten", {"POST": _ignore_overwritten}),
    (rf"/docs/{N}/raw", {"GET": _raw}),
    (rf"/docs/{N}/(?P<action>word)", {"GET": doc_export_route}),
    (rf"/docs/{N}/(?P<action>google)", {"GET": doc_export_route, "POST": doc_export_route}),
    (rf"/docs/{N}/save", {"POST": _save}),
    (rf"/docs/{N}/delete", {"POST": _delete}),
    (rf"/docs/{N}/favorite", {"POST": _favorite}),
    (rf"/docs/{N}/seen", {"POST": lambda req, n: page_seen_route(req, n, "docs")}),
    (rf"/docs/{N}/pin", {"POST": _doc_pin}),
    (rf"/docs/{N}/rename", {"POST": _rename_doc}),
    (rf"/docs/{N}/versions", {"GET": _doc_versions}),
    (rf"/docs/{N}/version", {"GET": _doc_version}),
    (rf"/docs/{N}/restore", {"POST": _doc_restore}),
    (rf"/docs/{N}/suggestion", {"POST": _suggestion}),
    (rf"/docs/{N}/suggest", {"POST": doc_suggest_route}),
    (rf"/docs/{N}/comment(?:/(?P<act>edit|delete|send|state))?", {"POST": _comment}),
    (rf"/artifacts/{N}", {"GET": _artifacts}),
    (rf"/artifacts/{N}/page", {"GET": _artifact_page}),
    (rf"/artifacts/{N}/places", {"POST": _artifact_places}),
    (rf"/artifacts/{N}/word", {"GET": _artifact_word, "POST": _artifact_word}),
    (rf"/artifacts/{N}/state", {"GET": _artifact_state, "POST": _artifact_state}),
    (r"/widget/(?P<instance>[A-Za-z0-9_-]+)", {"GET": _widget}),
    (rf"/artifacts/{N}/message", {"POST": _artifact_message}),
    (rf"/artifacts/{N}/deck", {"GET": deck_route, "POST": deck_route}),
    (rf"/artifacts/{N}/deck/(?P<action>versions|version)", {"GET": deck_route}),
    (rf"/artifacts/{N}/deck/(?P<action>restore)", {"POST": deck_route}),
    (rf"/artifacts/{N}/deck/(?P<action>google)", {"GET": deck_route, "POST": deck_route}),
    (rf"/artifacts/{N}/deck/image", {"GET": lambda req, n: deck_data(n, req.query, image=True)}),
    (rf"/artifacts/{N}/seen", {"POST": lambda req, n: page_seen_route(req, n, "artifacts")}),
    (rf"/artifacts/{N}/pin", {"POST": _pin}),
    (rf"/artifacts/{N}/delete", {"POST": _delete_artifact}),
    (rf"/artifacts/{N}/rename", {"POST": _rename_artifact}),
    (r"/push/register", {"POST": _register, "DELETE": _unregister}),
    (r"/push/widgets", {"POST": _register_widgets, "DELETE": _unregister_widgets}),
    (r"/push/status", {"GET": _push_status}),
    (r"/push/latest", {"GET": _latest}),
    (r"/browser", {"GET": _browser}),
    (r"/browser/link", {"POST": _browser_link}),
    (r"/browser/work", {"GET": _browser_work}),
    (r"/browser/answer", {"POST": _browser_answer}),
    (r"/screen", {"GET": _screen}),
    (r"/screen/link", {"POST": _screen_link}),
    (r"/screen/work", {"GET": _screen_work}),
    (r"/screen/answer", {"POST": _screen_answer}),
    (r"/transcribe", {"POST": _transcribe}),
    (r"/transcribe/warm", {"POST": _transcribe_warm}),
    (r"/location", {"GET": _location, "POST": _report_location, "DELETE": _forget_location}),
    (r"/location/background", {"POST": _report_location_background}),
    (r"/location/car", {"POST": _report_location_car}),
    (r"/remarkable", {"GET": _remarkable}),
    (r"/remarkable/pair", {"POST": _remarkable_pair}),
    (r"/remarkable/unpair", {"POST": _remarkable_unpair}),
    (r"/contacts", {"GET": _contacts}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/messages", {"GET": _contact_messages}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/messages/(?P<mid>[0-9a-f]{16})/"
     r"(?P<act>approve|reject|dismiss)", {"POST": _contact_messages}),
    (r"/contacts/(?P<act>setup|invite|open|accept|stop)", {"POST": _contact_action}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/(?P<act>confirm|edit|block|unblock|remove|reinvite)", {"POST": _contact_action}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/topics", {"POST": _contact_topic}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/topics/(?P<tid>[0-9a-f]{8})", {"POST": _contact_topic}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/topics/(?P<tid>[0-9a-f]{8})/(?P<op>share|remove)", {"POST": _contact_topic}),
    (r"/contacts/(?P<ident>[0-9a-f]{16})/topics/(?P<tid>[0-9a-f]{8})/(?P<op>document)", {"GET": _contact_topic}),
    (r"/approvals", {"GET": _approvals}),
    (r"/waiting", {"GET": _waiting}),
    (r"/waiting/ignore", {"POST": _waiting_ignore}),
    (r"/unread", {"GET": _unread}),
    (r"/unread/read", {"POST": _unread_read}),
    (rf"/receipts/{N}", {"POST": _receipts}),
    (r"/approvals/(?P<pid>[0-9a-f]{32})/(?P<act>approve|decline|overreach)", {"POST": _approval_action}),
    (r"/reminders", {"GET": _reminders, "POST": _create_reminder}),
    (rf"/reminders/{RID}/thread", {"POST": _reminder_thread}),
    (rf"/reminders/{RID}/(?P<act>complete|cancel|reopen|snooze|update)", {"POST": _reminder_action}),
    (r"/setup/instance", {"POST": _setup_instance}),
    (r"/setup/drives", {"GET": _setup_drives}),
    (r"/setup/models", {"GET": _setup_models}),
    (r"/setup/secret", {"POST": _setup_secret}),
    (r"/setup/secrets", {"GET": _setup_secrets}),
    (r"/setup/provider", {"POST": _setup_provider}),
    (r"/setup/provider/check", {"POST": _setup_check}),
    (r"/setup/telegram", {"POST": _setup_telegram}),
    (r"/setup/telegram/service", {"POST": _setup_telegram_service}),
    (rf"/setup/telegram/pair/{N}", {"POST": _setup_telegram_pair}),
    (rf"/setup/telegram/status/{N}", {"GET": _setup_telegram_status}),
    (rf"/setup/hello/{N}", {"POST": _setup_hello}),
    (rf"/setup/autonomy/{N}", {"POST": _setup_autonomy}),
    (rf"/access/{N}", {"GET": _get_access, "POST": _set_access}),
    (rf"/keys/{N}", {"GET": _get_keys, "POST": _set_key}),
    (rf"/keys/{N}/login", {"POST": _fill_login}),
    (rf"/keys/{N}/code", {"POST": _login_code}),
    (rf"/keys/{N}/devices", {"POST": _key_devices}),
    (rf"/keys/{N}/delete", {"POST": _delete_key}),
    (rf"/keys/{N}/account", {"POST": _change_account}),
    (rf"/keys/{N}/reveal", {"POST": _reveal_account}),
    (rf"/ssh/{N}", {"GET": _ssh, "POST": _ssh}),
    (rf"/ssh/{N}/scan", {"POST": _ssh_scan}),
    (rf"/ssh/{N}/(?P<ident>h-[0-9a-f]{{8}})/(?P<act>log)", {"GET": _ssh_host}),
    (rf"/ssh/{N}/(?P<ident>h-[0-9a-f]{{8}})/(?P<act>test|mode|trust|remove)", {"POST": _ssh_host}),
    (r"/mac-commands", {"GET": _macs}),
    (r"/mac-commands/on", {"POST": _mac_on}),
    (r"/mac-commands/grants", {"POST": _mac_grants}),
    (r"/mac-commands/work", {"GET": _mac_work}),
    (r"/mac-commands/answer", {"POST": _mac_answer}),
    (r"/mac-commands/(?P<ident>m-[0-9a-f]{8})/(?P<act>log)", {"GET": _mac}),
    (r"/mac-commands/(?P<ident>m-[0-9a-f]{8})/(?P<act>off)", {"POST": _mac}),
    (rf"/urgent-alerts/{N}", {"GET": _get_alerts}),
    (rf"/urgent-alerts/{N}/cancel", {"POST": _cancel_alert}),
    (rf"/orders/{N}", {"GET": _get_orders, "POST": _add_order}),
    (rf"/orders/{N}/drop", {"POST": _drop_order}),
    (r"/messengers/(?P<app>signal|whatsapp)/chats", {"GET": _messenger_chats}),
    (r"/apple-reminders/allow", {"POST": _allow_apple_reminders}),
    (r"/messengers/signal/allow", {"POST": _allow_signal}),
    (r"/google/clients", {"GET": _google_clients, "POST": _google_clients}),
    (rf"/google/{ALIAS}/labels", {"GET": _google_labels}),
    (r"/plans/claude", {"GET": _claude_plan}),
    (r"/plans/claude/login", {"GET": _claude_login, "POST": _claude_login, "DELETE": _claude_login}),
    (r"/plans/claude/login/code", {"POST": _claude_login_code}),
    (rf"/google/{ALIAS}/login", {"GET": _google_login, "POST": _google_login, "DELETE": _google_login}),
    (r"/google/[^/]*/login", {"POST": _invalid_google_alias, "DELETE": _invalid_google_alias}),
    (rf"/google/{ALIAS}/documents", {"GET": _google_documents, "POST": _google_documents}),
    (rf"/google/{ALIAS}/calendars", {"GET": _google_calendars}),
]

"""The web UI's half of channel.py: every message an instance sends the operator
that is routed to the web (`alert` "web" in .supervisor/messages.jsonl) wakes the operator's devices with a push that
opens the instance's From feed, where the message shows. Telegram's half is telegram.forward_new; both read the one log,
each with its own cursor. Runs in the web service (a thread of web.serve): it is the process that knows which devices have the
instance's chat on screen (web_chat.watchers), and the one a push is sent from. Digests reach Web Push and APNs
subscribers, including operators with only native devices.
"""
from __future__ import annotations

import json
import threading

from . import core, messages
from .core import log

EVERY_S = 5


def _cursor_path():
    return core.SUP_DIR / "web" / "alert-cursor.json"


def _read_cursor() -> int | None:
    """How far into the message log this service has read (a byte offset: messages.appended)."""
    try:
        value = json.loads(_cursor_path().read_text()).get("offset")
        return value if isinstance(value, int) else None
    except (OSError, ValueError, AttributeError):
        return None


def _write_cursor(offset: int) -> None:
    path = _cursor_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"offset": offset}))


def _cid_of_message(row: dict) -> str:
    """The thread a message to the operator shows in — the one it was routed to (a cycle's answer to work queued
    there), else its conversation's (web_chat.thread_of_talk) — else "from": its push opens that, and a device looking
    at exactly that feed is not pushed."""
    from . import web_chat
    if row.get("re"):                          # an ended thread's answer: From, whatever conversation sent it
        return "from"
    # the From conversation, by its id: "from", as its page and the apps name it
    return web_chat.public_id(row["from"], row.get("thread") or web_chat.thread_of_talk(row["from"], row.get("talk"))
                              ) or "from"


def event(m: dict) -> dict:
    """What the notification shows: who, whether it asks, its first line; it opens the instance's From feed."""
    name, cid = m["from"], _cid_of_message(m)
    from . import docs_card, file_card, outbox
    from .web_md import first_line
    first = first_line(messages.text_without_attachments(m)) or "(a file)"   # the text, not its Markdown
    out = {"title": f"{name} {'asks' if m.get('kind') == 'question' else 'says'}", "body": first[:160],
            "url": f"/i/{name}/chat" if cid == "from" else f"/i/{name}/chat?id={cid}",
            "cid": cid, "tag": f"{name}-{m['file']}", "_receipt": {"file": m["file"]}}
    if m.get("time_sensitive") is True:
        out.update(title=f"Urgent from {name}", time_sensitive=True)
    # Notifications show only the first line. Open the full card for mail, Docs and action tickets.
    if m.get("kind") == "question" and m.get("choices") and not (outbox.mail_of(name, m) or docs_card.of_message(name, m)
                                                                    or file_card.of_message(name, m)
                                                                    or outbox.ticket_of(name, m)):
        out["question"] = {"file": m["file"], "cid": cid, "choices": m["choices"]}
    return out


def delivered(events: list[dict], source: str) -> list[dict]:
    """Record the notification's message, then return its public fields."""
    import re
    from urllib.parse import urlsplit
    from . import receipts

    out = []
    for event in events:
        target = event.get("_receipt")
        if target and (match := re.fullmatch(r"/i/([A-Za-z0-9_-]+)/(?:chat|from)", urlsplit(event["url"]).path)):
            receipts.note(match[1], target, source, "notification", state="delivered")
        out.append({k: v for k, v in event.items() if k != "_receipt"})
    return out


def contact_notice(title: str, count: int = 0, *, mid: str = "") -> None:
    from . import webpush
    body = f"{count} automatic {'reply' if count == 1 else 'replies'} today" if count else ""
    webpush.notify({"title": title, "body": body, "url": "/overview?contacts=1", "standalone": True,
                    "tag": "contacts-automatic" if count else f"contacts-{mid}"})


def _notify_message(row: dict) -> bool:
    from . import web_chat, webpush
    looking = web_chat.watchers(row["from"], _cid_of_message(row))
    if looking:
        log(f"web: {row['from']}'s message {row['file']} not pushed to {', '.join(sorted(looking))}: its chat is "
            "on screen there")
    return bool(webpush.notify(event(row), skip=looking))


def _on_desktop(shown: dict) -> bool:
    from .broker import notify
    notify(f"SHAFT · {shown['title']}", shown["body"])
    return True


def forward_new() -> int:
    """Push each message to the operator routed to the web since the last call, in the order they were logged. Starts
    from 'now' the first time (no backlog). Returns how many were pushed."""
    from . import pushes, webpush
    rows, end = messages.appended(_read_cursor())
    pushed = 0
    for m, after in rows:
        if m.get("to") == "operator" and m.get("alert") == "web" and not pushes.held(m):
            if _notify_message(m):
                pushed += 1
        _write_cursor(after)
    _write_cursor(end)
    if webpush.can_wake():
        pushed += pushes.digest(webpush.notify)
        # No device is skipped for having the chat on screen: a window left open there is no sign that he saw a message
        # that waited, and one he did read is dropped by its receipt.
        pushed += pushes.release_at_mac("web", lambda row: webpush.notify(event(row)), webpush.notify)
    else:
        pushed += pushes.release_at_mac("desktop", lambda row: _on_desktop(event(row)), _on_desktop)
    return pushed


def forward_pauses() -> int:
    """Push each long operator pause once, across restarts (2026-10-28, A1). Resuming drops its saved id;
    a failed push remains eligible on the next loop."""
    from . import panel, webpush
    path = core.SUP_DIR / "web" / "pause-alerts.json"
    try:
        saved = set(json.loads(path.read_text()))
    except (OSError, ValueError):
        saved = set()
    sent = {key for key in saved if (core.SUP_DIR / (
        "paused" if key.split(":")[1] == "all" else f"paused-{key.split(':')[1]}")).exists()}
    pushed = 0
    for pause in core.long_pauses():
        alert = panel.pause_alert(pause)
        if alert["id"] not in sent:
            if webpush.notify({"title": "Operator pause", "body": alert["text"],
                               "url": "/overview", "tag": alert["id"]}):
                sent.add(alert["id"])
                pushed += 1
    if sent != saved:   # this runs every EVERY_S seconds: write only what changed
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(sent)))
    return pushed


def forward_providers() -> int:
    """Like pause pushes, retry failed notifications and forget IDs when the provider recovers."""
    from . import panel, webpush
    path = core.SUP_DIR / "web" / "provider-alerts.json"
    try:
        saved = set(json.loads(path.read_text()))
    except (OSError, ValueError):
        saved = set()
    alerts = panel.provider_alerts()
    sent = saved & {a["id"] for a in alerts}
    pushed = 0
    for alert in alerts:
        if alert["id"] not in sent and webpush.notify({"title": "Provider needs attention", "body": alert["text"],
                                                     "url": "/overview", "tag": alert["id"]}):
            sent.add(alert["id"])
            pushed += 1
    if sent != saved:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(sent)))
    return pushed


def start() -> threading.Event:
    """The forwarding thread, every EVERY_S seconds; set the returned event to stop it."""
    from . import presence
    presence.started()
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                forward_new()
            except Exception as e:                   # one bad row must not stop the alerts; say what went wrong
                log(f"web: alerts: {type(e).__name__}: {e}")
            try:
                forward_pauses()
            except Exception as e:
                log(f"web: alerts: {type(e).__name__}: {e}")
            try:
                forward_providers()
            except Exception as e:
                log(f"web: alerts: {type(e).__name__}: {e}")
            stop.wait(EVERY_S)
    threading.Thread(target=loop, daemon=True, name="web-alerts").start()
    return stop

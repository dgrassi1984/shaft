"""Drafts an instance writes for the operator's own conversations, held by the supervisor. Stdlib only.

Google Chat: the instance drafts (broker gchat_draft) and the operator is shown a card with Send as me and Don't send. Only
the operator's request sends it, as the operator: the card's Send (app_api answer hook, `answered`), or their words in
a later turn of a conversation with the instance (broker gchat_send, `sendable`). The account's send grant and its
chat.messages.create scope are checked again at the send.

WhatsApp: SHAFT never sends. The operator is shown the text and a link that opens WhatsApp on that conversation with
the text written (`whatsapp_link`); they press send there. The number is in the link only, never in the instance's
answer.

Email: the draft is in the operator's Gmail and only the operator sends it, on its card (mail_card.py); its row here,
with app "gmail", holds the version the card shows under `mail`.

Google Docs: a change the operator applies, on its card (docs_card.py); its row here, with app "gdoc", holds the change
and the paragraphs the card shows under `doc`.

A file asked of the operator, on its card (file_card.py): its row here, with app "file", holds the request under `want`.

SSH: a command or a file copy the operator lets run once, on its card (ssh_card.py); its row here, with app "ssh", holds
it under `job`. Shortcut and reminder confirmation cards use app "confirm" and also hold their request under `job`. `allow`: the terms of
the card's offer to repeat the request for a while (allowances.py).

  new(name, app, ...)          a pending draft, with its id
  get(name, id) / of_card(name, file)
  update(name, id, **fields)   under the store's lock
  sendable(draft, talk, turn)  why gchat_send may not send it now, or ""
  send_gchat(name, draft, acct, how, text=None)  posts it (gchat.send), marks it sent; the one place a draft is sent
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from . import core

ID_RE = re.compile(r"d-[0-9a-f]{12}")
APPS = ("gchat", "whatsapp", "gmail", "browser", "gdoc", "ssh", "confirm", "file")
SEND, DISCARD = "Send as me", "Don't send"      # the card's options: a label is what the answer carries back
TEXT_MAX = 4_000
KEEP = 200                                # drafts kept per instance: the oldest settled ones go first


class Refused(ValueError):
    """A draft that cannot be sent (or found): the message says why, for the instance or the operator."""


def store() -> Path:
    return core.SUP_DIR / "drafts"


def _path(name: str) -> Path:
    if not core.NAME_RE.fullmatch(name):
        raise ValueError("bad instance name")
    return store() / f"{name}.json"


@contextlib.contextmanager
def _locked(name: str):
    store().mkdir(parents=True, exist_ok=True)
    with (store() / f"{name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load(name: str) -> list[dict]:
    try:
        data = json.loads(_path(name).read_text())
    except FileNotFoundError:
        return []
    return [d for d in data if isinstance(d, dict) and ID_RE.fullmatch(str(d.get("id")))] if isinstance(data, list) else []


def _save(name: str, drafts: list[dict]) -> None:
    week = (datetime.now() - timedelta(days=8)).isoformat()   # an allowed request can be redeemed for 7 days
    settled = [d for d in drafts if d.get("state") not in ("pending", "running", "approved")
               and not (d.get("state") == "allowed" and d["approved"] > week)]
    drop = {d["id"] for d in settled[:max(0, len(drafts) - KEEP)]}
    path = _path(name)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([d for d in drafts if d["id"] not in drop], ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def new(name: str, app: str, *, conversation: str, label: str, text: str, account: str = "", space: str = "",
        talk: str | None = None, turn: str = "", mail: dict | None = None, act: dict | None = None, doc: dict | None = None,
        job: dict | None = None, want: dict | None = None, now: datetime | None = None) -> dict:
    """A pending draft. `conversation` is the instance's handle, `label` the conversation's name as the operator
    knows it; `talk`/`turn` say in which conversation and which reply of it the draft was made (sendable)."""
    if app not in APPS:
        raise ValueError(f"app is one of {', '.join(APPS)}")
    text = text.strip()
    if app in ("gmail", "gdoc", "ssh", "confirm", "file"):
        text = ""   # its text is in `mail` (an email may have none), `doc`, `job` or `want`
    elif not text:
        raise Refused("a draft needs text")
    if len(text) > (7000 if app == "browser" else TEXT_MAX):
        raise Refused(f"a draft is at most {TEXT_MAX:,} characters ({len(text):,} given)")
    draft = {"id": f"d-{secrets.token_hex(6)}", "app": app, "conversation": conversation, "label": label,
             "text": text, "state": "pending", "created": (now or datetime.now()).isoformat(timespec="seconds"),
             "talk": talk, "turn": turn, **({"account": account, "space": space} if app == "gchat" else {}),
             **({"account": account, "mail": mail} if app == "gmail" else {}),
             **({"account": account, "doc": doc} if app == "gdoc" else {}),
             **({"want": want} if app == "file" else {}),
             **({"job": job} if app in ("ssh", "confirm") else {})}
    if app == "browser":
        draft["act"] = act
    with _locked(name):
        rows = _load(name)
        if app == "browser":
            existing = next((d for d in rows if d["app"] == "browser" and d["state"] == "pending"
                             and d["act"]["tab"] == act["tab"] and d["act"]["digest"] == act["digest"]
                             and d["act"].get("args", {}).get("account") == act.get("args", {}).get("account")
                             and d["act"].get("account_created") == act.get("account_created")), None)
            if existing:
                return existing
        _save(name, rows + [draft])
    return draft


def _shown(draft):
    if draft and draft["state"] == "running" and time.time() - draft["started"] > 90:
        return {**draft, "state": "unknown", "outcome": "Outcome unknown. Check on the site."}
    return draft


def get(name: str, draft_id: str) -> dict:
    draft_id = str(draft_id or "").strip()
    found = next((d for d in _load(name) if d["id"] == draft_id), None) if ID_RE.fullmatch(draft_id) else None
    if not found:
        raise Refused(f"no draft {draft_id[:40]!r} of yours")
    return _shown(found)


_cards: dict[str, tuple[tuple, dict[str, dict], list[dict]]] = {}


def _held(name: str) -> tuple[dict[str, dict], list[dict]]:
    """The drafts by card, and the file requests. To read, never to change: a feed asks for every question it shows, so
    the file is read once per change of it."""
    path = _path(name)
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}, []
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
    held = _cards.get(str(path))
    if held is None or held[0] != stamp:
        rows = _load(name)
        held = _cards[str(path)] = (stamp, {d["card"]: d for d in rows if d.get("card")},
                                    [d for d in rows if d["app"] == "file"])
    return held[1], held[2]


def of_card(name: str, card: str) -> dict | None:
    """The draft whose card (the question message's file) this is, or None (_held: to read only)."""
    return _shown(_held(name)[0].get(card))


def files(name: str) -> list[dict]:
    """The requests for a file (file_card.py), oldest first (_held: to read only)."""
    return _held(name)[1]


def pending_mail(name: str, gmail_id: str) -> list[dict]:
    """The email drafts still on a card for this Gmail draft."""
    return [d for d in _load(name) if d["app"] == "gmail" and d["state"] == "pending"
            and d["mail"]["gmail_id"] == gmail_id]


def mail_of(name: str, message: dict) -> dict | None:
    """The email draft whose card a logged message is, or None."""
    return typed_of(name, message, "gmail")


def typed_of(name: str, message: dict, app: str) -> dict | None:
    """The draft of `app` whose card a logged message is, or None. At its push the draft does not name its card yet:
    until it does, the message's topic names the draft (which may take its card between the two looks)."""
    if found := of_card(name, message["file"]):
        return found if found["app"] == app else None
    m = re.fullmatch(r"draft (d-[0-9a-f]{12})", str(message.get("topic") or ""))
    return next((d for d in _load(name) if d["id"] == m[1] and d["app"] == app
                 and d.get("card") in (None, "", message["file"])), None) if m else None


def draft_of(name: str, message: dict) -> dict | None:
    """Find any draft card, including a push sent before its file is saved on the draft."""
    if found := of_card(name, message["file"]):
        return found
    m = re.fullmatch(r"draft (d-[0-9a-f]{12})", str(message.get("topic") or ""))
    if not m:
        return None
    return next((d for d in _load(name) if d["id"] == m[1] and d.get("card") in (None, "", message["file"])
                 and (d["app"] != "browser" or d["text"] == message.get("text", "").strip())), None)


def ticket_of(name: str, message: dict) -> dict | None:
    """The one-use approval associated with a question."""
    return typed_of(name, message, "ssh") or typed_of(name, message, "confirm")


def browser_of(name: str, message: dict) -> dict | None:
    """Find a browser card even during the push before its file is attached to the row."""
    m = re.fullmatch(r"draft (d-[0-9a-f]{12})", str(message.get("topic") or ""))
    if not m:
        return None
    return next((d for d in _load(name) if d["id"] == m[1] and d["app"] == "browser"
                 and not d.get("card") and d["text"] == message.get("text", "").strip()), None)


def mail_registry(name: str) -> dict:
    """The Gmail drafts the instance wrote (broker._draft_registry), read by a caller that holds its lock."""
    try:
        return json.loads((core.SUP_DIR / "mail-drafts" / f"{name}.json").read_text())
    except FileNotFoundError:
        return {}


def update(name: str, draft_id: str, **fields) -> dict:
    with _locked(name):
        drafts = _load(name)
        for d in drafts:
            if d["id"] == draft_id:
                d.update(fields)
                _save(name, drafts)
                return d
    raise Refused(f"no draft {draft_id!r}")


def signed_text(name: str, text: str) -> str:
    """The message with the instance's signature at the start."""
    tag = f"[Sent by {name[:1].upper()}{name[1:]}]"
    return text if text.startswith(tag) else f"{tag}\n{text}"


def edited_note(name: str, draft: dict) -> str:
    """The actual message, when the operator changed the draft (also on a retry of its answer)."""
    if "original" not in draft:
        return ""
    text = signed_text(name, draft["text"]) if draft.get("signed") else draft["text"]
    quoted = "\n".join("> " + line for line in text.split("\n"))
    return (f"The operator edited the draft and sent it to {draft['label']} in Google Chat as the operator, "
            f"at {draft['sent'][11:16]}.\n\n{quoted}")


def card_text(draft: dict) -> str:
    from . import action_ticket
    return f"{_heading('Google Chat', draft)}\n\n{action_ticket.block(draft['text'])}\n\nSend it as you?"


def _heading(app: str, draft: dict) -> str:
    from . import action_ticket
    label = action_ticket.reveal(draft["label"]).replace("\n", "[U+000A]").replace("\t", "[U+0009]")
    return f"{app} draft to {action_ticket.plain(label)}:"


def sendable(draft: dict, talk: str | None, turn: str, began: str = "") -> str:
    """Why gchat_send may not send `draft` now ("" when it may): only a pending Chat draft, in a conversation with the
    operator (never a cycle), in a later turn than the one that wrote it — the operator spoke after seeing it. `began`:
    when they began the message being answered, if it was said in pieces: a draft made since is of this same message."""
    if draft.get("app") != "gchat":
        raise Refused("only a Google Chat draft is sent this way; a WhatsApp or email draft is sent by the operator")
    if draft["state"] != "pending":
        return f"this draft was {draft['state']} already"
    if not talk:
        return ("a draft is sent only when the operator asks, in a conversation with you: they press Send on its card, "
                "or ask you in a later message")
    if draft.get("turn") and draft["turn"] == turn or began and draft["created"] >= began:
        return ("you wrote this draft in this same reply: the operator has not seen it yet. Show it and let them ask "
                "(or press Send on its card)")
    return ""


def discard(name: str, draft_id: str, at: str) -> dict:
    """Discard a pending draft, under the lock a send holds: a draft sent meanwhile stays sent (its state says so)."""
    with _locked(name):
        drafts = _load(name)
        current = next((d for d in drafts if d["id"] == draft_id), None)
        if not current:
            raise Refused(f"no draft {draft_id!r}")
        if current["state"] == "pending":
            current.update(state="discarded", discarded=at)
            _save(name, drafts)
        return current


def send_gchat(name: str, draft: dict, acct, how: str, text: str | None = None) -> dict:
    """Post a pending Chat draft as the operator and mark it sent. `how`: "card" or "words". The send grant is read
    again under the lock, just before the post: a revoke that lands after the caller's check still holds. Chat's
    requestId is the draft's id: a retry after a lost answer returns the message already posted, never a second one."""
    from . import gchat, google
    with _locked(name):
        drafts = _load(name)
        current = next((d for d in drafts if d["id"] == draft["id"]), None)
        if not current or current["state"] != "pending":
            raise Refused(f"this draft was {current['state'] if current else 'removed'} already")
        grant = next((g for g in core.gchat_grants(name) if g["account"] == current["account"]), {})
        if not grant.get("send"):
            raise Refused(f"Google Chat drafts on {current['account']} are no longer granted")
        text = current["text"] if text is None else text
        tried = current.setdefault("tried", [])
        fresh = text not in tried
        if fresh:
            tried.append(text)
        _save(name, drafts)   # the post may reach Google even when its answer never reaches us
        signed = bool(grant.get("signed"))
        try:
            posted = gchat.send(acct, current["space"], signed_text(name, text) if signed else text,
                                request_id=f"shaft-{current['id']}")
        except google.ApiError as e:
            if fresh and 400 <= e.status < 500:   # refused: this text never reached the conversation
                tried.remove(text)
                _save(name, drafts)
            raise
        # A retry returns the first message posted, which may have had different text or signing.
        if isinstance(posted.get("text"), str):
            # As written first, then by its words only (Chat may drop markup), the oldest attempt first.
            for bare, texts in ((str.strip, [text, *tried]), (lambda t: re.sub(r"\W", "", t), tried)):
                if found := next(((c, s) for c in texts for s in (signed, not signed)
                                  if bare(signed_text(name, c) if s else c) == bare(posted["text"])), None):
                    text, signed = found
                    break
            else:
                if len(tried) > 1:   # which attempt it was is unknown: what Chat has is the record
                    text, signed = posted["text"].strip(), False
        if text != current["text"]:
            current.update(original=current["text"], text=text)
        current.update(state="sent", sent=datetime.now().isoformat(timespec="seconds"), how=how, signed=signed,
                       message=str(posted.get("name") or ""))
        _save(name, drafts)
        return current


def whatsapp_link(number: str | None, text: str) -> str:
    """A link that opens WhatsApp (app or web) with `text` written: on the person's chat when the number is known, else
    WhatsApp asks which chat. Nothing is sent until the operator presses send there."""
    return f"https://wa.me/{number or ''}?text={quote(text, safe='')}"


def whatsapp_note(draft: dict, number: str | None) -> str:
    from . import action_ticket
    where = "" if number else " (WhatsApp asks which chat: pick it there)"
    return (f"{_heading('WhatsApp', draft)}\n\n{action_ticket.block(draft['text'])}\n\n"
            f"[Open in WhatsApp]({whatsapp_link(number, draft['text'])}){where}. It is not sent: you press send there.")

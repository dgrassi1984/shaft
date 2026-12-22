"""An email draft on a card: the operator reads it, edits it and sends it from the chat. Stdlib only.

The draft itself is in the operator's Gmail, where the instance left it (broker mail_draft). Its card holds the version it
shows (`version`, Gmail's message ID, which changes at every edit). Nothing an instance can call sends an email: `send`
runs only for the operator's Send on the card (app_api), and only what the card shows goes out. So a draft edited in Gmail
meanwhile is never sent unseen: the card takes Gmail's version and the operator presses Send again. One already sent or
deleted there closes its card.

  post(broker, ...)              the card of a draft just written, or why there is none
  replaced(name, gmail_id)       the instance rewrote the draft: its earlier card closes
  refresh(name, id)              the card as Gmail has the draft now
  send(name, id, shown)          sends it, with the operator's changes
  shown(draft)                   the feed's `mail_draft` (docs/app-api.md)

Every call that reads or changes the Gmail draft holds the lock the broker's mail_draft_update holds ("mail-drafts").
"""
from __future__ import annotations

import contextlib
import urllib.parse
from datetime import datetime, timedelta

from . import core, google, mail, outbox

SEND, DISCARD = outbox.SEND, outbox.DISCARD
CHOICES = {"options": [{"label": SEND}, {"label": DISCARD, "detail": "It stays in Gmail's Drafts."}]}
TEXT_MAX = 50_000                        # a longer email is edited in Gmail
LINE_MAX = 10_000                        # a field of addresses, or the subject
FIELDS = ("to", "cc", "bcc", "subject", "text")
CARD_CHARS = 6_000                       # of the text, in the card's message and in what the instance is told
KEPT_CHARS = 4_000                       # of the text, once nothing is left to edit


class Changed(outbox.Refused):
    """The draft is not what the card showed: the card now shows Gmail's version."""


class Unknown(RuntimeError):
    """Gmail never said whether a send went out. Sending again is safe: a draft that went out is no longer there."""


def _lock(name: str):
    return core._grant_lock(name, "mail-drafts")


def _fields(raw: bytes, version: str) -> dict:
    return {**mail.draft_fields(raw), "version": version}


def card_text(m: dict, account: str) -> str:
    return f"Email draft from {account}:\n\n{_quoted(m, _cut(m['text']))}\n\nSend it as you?"


def _cut(text: str) -> str:
    return text if len(text) <= CARD_CHARS else text[:CARD_CHARS] + "\n[…]"


def _quoted(m: dict, text: str) -> str:
    lines = [f"To: {m['to']}", *(f"{k.capitalize()}: {m[k]}" for k in ("cc", "bcc") if m[k]), f"Subject: {m['subject']}",
             *([f"Attachments: {', '.join(a['name'] for a in m['attachments'])}"] if m["attachments"] else [])]
    # Two spaces: Markdown's line break, or the headers run together.
    return "\n".join([*("> " + line + "  " for line in lines), ">",
                      *("> " + line if line else ">" for line in text.split("\n"))])


def post(broker, account: str, gmail_id: str, answer: dict, raw: bytes, thread: str) -> str:
    """Put a draft just left in Gmail in front of the operator. The draft stands whatever happens here: this returns what
    to tell the instance, never raises."""
    draft = None
    try:
        m = _fields(raw, answer["message"]["id"])
        if len(m["text"]) > TEXT_MAX:
            return f"No card in the chat: the text is over {TEXT_MAX:,} characters. The operator sends it from Gmail."
        draft = broker._outbox_new("gmail", conversation=thread, label=account, text=m["text"], account=account,
                                   mail={**m, "gmail_id": gmail_id, "reply": bool(thread),
                                         "thread_id": str(answer["message"].get("threadId") or "")})
        card = broker._draft_card(draft, card_text(m, account), CHOICES, vetted=True)
        broker._outbox_update(draft["id"], card=card)
    except Exception as e:
        if draft:
            with contextlib.suppress(Exception):
                broker._outbox_update(draft["id"], state="failed")
        return f"No card in the chat ({type(e).__name__}: {e}). The operator sends it from Gmail."
    return ("The operator has it on a card in the chat: he can edit it and press Send there, or do it in Gmail. Only he "
            "sends it. If he sends it from the card, you are told what went out. Say it is waiting; do not repeat its text.")


def _close(draft: dict) -> None:
    """Its card has nothing left to ask."""
    from . import messages
    if draft.get("card"):
        with contextlib.suppress(OSError):
            messages._archive(messages.OPERATOR_INBOX / draft["card"], "reply")


def _settle(name: str, draft: dict, state: str, **fields) -> dict:
    m = draft["mail"]
    return outbox.update(name, draft["id"], state=state, text="", **fields,
                         mail={**m, "text": m["text"][:KEPT_CHARS]})


def replaced(name: str, gmail_id: str) -> None:
    """The instance wrote this draft again: an earlier card would show a text that is gone. Called under the lock."""
    for d in outbox.pending_mail(name, gmail_id):
        _close(_settle(name, d, "replaced"))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _account(name: str, draft: dict) -> google.Account:
    alias = draft["account"]
    if not any(g["account"] == alias and g.get("draft") for g in core.mail_grants(name)):
        raise outbox.Refused(f"{name} no longer has email drafts on {alias}. The draft is still in Gmail.")
    return google.Account(alias, core.secrets_env()).require(google.GMAIL_COMPOSE)


def _adopt(name: str, draft: dict, acct: google.Account) -> dict:
    """The card takes what Gmail has now: a new version, or the end of a draft that was sent or deleted there."""
    m = draft["mail"]
    found = mail.read_draft(acct, m["gmail_id"])
    if found is None:
        # A minute's grace: this Mac's clock and Google's differ. A Send of ours whose answer was lost is one of these.
        since = datetime.fromisoformat(draft.get("attempt") or draft["created"]) - timedelta(minutes=1)
        when = mail.sent_since(acct, m.get("thread_id") or "", since)
        if when:
            return _settle(name, draft, "sent", sent=when.isoformat(timespec="seconds"),
                           how="card" if draft.get("attempt") else "gmail")
        return _settle(name, draft, "gone")
    version, thread_id, raw = found
    if version == m["version"]:
        return draft
    return outbox.update(name, draft["id"], original=draft.get("original") or _as_written(m),
                         mail={**m, **_fields(raw, version), "thread_id": thread_id or m.get("thread_id") or ""})


def _as_written(m: dict) -> dict:
    return {k: m[k] for k in FIELDS}


def refresh(name: str, draft_id: str) -> dict:
    """The draft as Gmail has it now, on its card."""
    with _lock(name):
        draft = outbox.get(name, draft_id)
        if draft["app"] != "gmail" or draft["state"] != "pending":
            return draft
        acct = _account(name, draft)
        if mail.draft_message_id(acct, draft["mail"]["gmail_id"]) == draft["mail"]["version"]:
            return draft
        draft = _adopt(name, draft, acct)
        if draft["state"] != "pending":
            _close(draft)
        return draft


def validate(value) -> dict:
    """The operator's Send: the version the card showed and every field as it stood there."""
    if not isinstance(value, dict) or not all(isinstance(value.get(k), str) for k in ("version", *FIELDS)):
        raise ValueError("mail must carry version, to, cc, bcc, subject and text.")
    out = {k: value[k].replace("\r\n", "\n").replace("\r", "\n").strip() for k in FIELDS}
    out["subject"] = " ".join(out["subject"].split())
    if len(out["text"]) > TEXT_MAX or any(len(out[k]) > LINE_MAX for k in FIELDS if k != "text"):
        raise ValueError(f"the text is at most {TEXT_MAX:,} characters.")
    return {**out, "version": value["version"]}


def _changes(m: dict, wanted: dict) -> dict:
    """What the operator changed, ready for mail.edit_draft. An address field left as it was is never parsed again."""
    out = {k: wanted[k] for k in ("subject", "text") if wanted[k] != m[k]}
    for k in ("to", "cc", "bcc"):
        if wanted[k] != m[k]:
            out[k] = mail.parse_addresses(wanted[k])
    if not any(out.get(k, m[k]) for k in ("to", "cc", "bcc")):
        raise ValueError("Add at least one recipient.")
    return out


def differs(draft: dict, wanted: dict) -> bool:
    """Whether what the operator sent differs from the draft as it went out (whose kept text may be cut)."""
    m = draft["mail"]
    return any(wanted[k] != m[k] for k in FIELDS if k != "text") or wanted["text"][:KEPT_CHARS] != m["text"][:KEPT_CHARS]


def send(name: str, draft_id: str, wanted: dict) -> tuple[dict, str]:
    """Send the draft as the operator sees it, their changes written into it first. Returns it as sent, and its whole
    text. Raises Changed when Gmail holds another version, Refused when it can no longer be sent, ValueError for a
    field that is not valid."""
    with _lock(name):
        draft = outbox.get(name, draft_id)
        if draft["state"] != "pending":
            raise outbox.Refused(f"this draft was {STATES.get(draft['state'], draft['state'])}")
        acct, m = _account(name, draft), draft["mail"]
        if mail.draft_message_id(acct, m["gmail_id"]) != m["version"]:
            draft = _adopt(name, draft, acct)
            if draft["state"] != "pending":
                _close(draft)
                if draft.get("how") == "card":   # our own Send had gone out and its answer was lost
                    return draft, draft["mail"]["text"]
                raise outbox.Refused(f"this draft was {STATES[draft['state']]}")
        if draft["mail"]["version"] != wanted["version"]:
            raise Changed("This draft was changed in Gmail. The card now shows that version: check it and send again.")
        m = draft["mail"]
        if changes := _changes(m, wanted):
            draft = _write(name, draft, acct, changes)
            m = draft["mail"]
        draft = outbox.update(name, draft_id, attempt=_now())   # the send may reach Google and its answer never us
        try:
            sent = mail.send_draft(acct, m["gmail_id"])
        except google.ApiError as e:
            if 400 <= e.status < 500:   # refused: nothing went out
                outbox.update(name, draft_id, attempt=None)
                raise
            raise Unknown(f"Gmail's answer was lost ({e}).") from None
        except (OSError, ValueError) as e:   # a dropped connection, or an answer cut short
            raise Unknown(f"Gmail's answer was lost ({type(e).__name__}: {e}).") from None
        text = m["text"]
        return _settle(name, draft, "sent", sent=_now(), how="card", message=str(sent.get("id") or "")), text


def _write(name: str, draft: dict, acct: google.Account, changes: dict) -> dict:
    """Put the operator's changes in the Gmail draft: a send that then fails keeps them, on the card and in Gmail."""
    m = draft["mail"]
    found = mail.read_draft(acct, m["gmail_id"])
    if found is None or found[0] != m["version"]:
        raise Changed("This draft was changed in Gmail just now. Check it and send again.")
    raw = mail.edit_draft(found[2], changes)
    thread_id = found[1] or m.get("thread_id") or ""
    answer = mail.update_draft(acct, m["gmail_id"], raw, thread_id if m.get("reply") else None)["message"]
    draft = outbox.update(name, draft["id"], original=draft.get("original") or _as_written(m),
                          mail={**m, **_fields(raw, answer["id"]), "thread_id": str(answer.get("threadId") or thread_id)})
    labels = outbox.mail_registry(name).get(m["gmail_id"], {}).get("labels") or {}
    if labels:   # Gmail gives the replaced message none of the earlier one's
        with contextlib.suppress(google.ApiError, google.AccountError, OSError):
            mail.label_message(acct, answer["id"], sorted(labels.values()), [])
    return draft


STATES = {"sent": "already sent", "gone": "no longer in Gmail's Drafts: sent or deleted there", "replaced": "replaced by a newer version",
          "discarded": "left in Gmail's Drafts already", "failed": "never shown"}


def sent_note(draft: dict, text: str) -> str:
    """What the instance is told: that it went out, and the whole email when it is not the one it wrote."""
    m, at = draft["mail"], str(draft.get("sent") or "")[11:16]
    if not draft.get("original") or draft["original"] == {**_as_written(m), "text": text}:
        return f"(Email sent to {m['to'] or m['cc'] or m['bcc']} from {draft['account']} as the operator, at {at}.)"
    return (f"The operator edited the email draft and sent it from {draft['account']}, at {at}. What went out:\n\n"
            + _quoted(m, _cut(text)))


def shown(draft: dict) -> dict:
    """The feed's `mail_draft`. No Gmail link once the draft is no longer there."""
    m, address = draft["mail"], google.account(draft["account"]) or {}
    link = (f"https://mail.google.com/mail/?authuser={urllib.parse.quote(address.get('address') or '')}"
            f"#drafts?compose={m['version']}") if draft["state"] in ("pending", "discarded") else None
    return {"state": draft["state"], "account": draft["account"], "sent": draft.get("sent"), "how": draft.get("how"),
            **{k: m[k] for k in ("from", *FIELDS, "formatted", "attachments", "version")}, "max": TEXT_MAX, "url": link}

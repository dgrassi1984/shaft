"""An email draft on a card: the operator reads it, edits it and sends it from the chat. Stdlib only.

The draft itself is in the operator's Gmail, where the instance left it (broker mail_draft). Its card holds the version it
shows (`version`, Gmail's message ID, which changes at every edit). Nothing an instance can call sends an email: `send`
runs only for the operator's Send on the card (app_api), and only what the card shows goes out. So a draft edited in Gmail
meanwhile is never sent unseen: the card takes Gmail's version and the operator presses Send again. One already sent or
deleted there closes its card.

  register(broker, ...)          the record of a draft just written; post(broker, draft) shows its card
  replaced(name, gmail_id)       the instance rewrote the draft: its earlier card closes
  refresh(name, id)              the card as Gmail has the draft now
  send(name, id, shown)          sends it, with the operator's changes
  keep(name, id, shown, at)      leaves it in Gmail's Drafts, saving any changes made on the card
  shown(draft)                   the feed's `mail_draft` (docs/app-api.md)

Every call that reads or changes the Gmail draft holds the lock the broker's mail_draft_update holds ("mail-drafts").
"""
from __future__ import annotations

import contextlib
import hashlib
import urllib.parse
from datetime import datetime, timedelta

from . import action_ticket, core, google, mail, outbox

SEND, DISCARD = outbox.SEND, outbox.DISCARD
CHOICES = {"options": [{"label": SEND}, {"label": DISCARD, "detail": "It stays in Gmail's Drafts."}]}
TEXT_MAX = 50_000                        # a longer email is edited in Gmail
LINE_MAX = 10_000                        # a field of addresses, or the subject
FIELDS = ("to", "cc", "bcc", "subject", "text")
CARD_CHARS = 6_000                       # of the text, in the card's message and in what the instance is told
KEPT_CHARS = 4_000                       # of the text, once nothing is left to edit
CHECK_SENT_NOTE = "The earlier Send may have gone out. Check Gmail's Sent folder."


class Changed(outbox.Refused):
    """The draft is not what the card showed: the card now shows Gmail's version."""


class Unknown(RuntimeError):
    """Gmail never said whether a send went out or edits were saved. A retry checks the draft first."""


def _lock(name: str):
    return core._grant_lock(name, "mail-drafts")


def _fields(raw: bytes, version: str) -> dict:
    return {**mail.draft_fields(raw), "version": version}


def card_text(m: dict, account: str) -> str:
    from .broker import MAX_MESSAGE_CHARS
    heading = f"Email draft from {action_ticket.plain(action_ticket.reveal(account))}:"
    lines = _headers(m)
    body = action_ticket.reveal("\n".join([*lines, "", m["text"][:CARD_CHARS]]))
    cut = len(m["text"]) > CARD_CHARS

    def card(text, cut):
        ending = ("This is not the whole email. It is sent only from the card that shows all of it."
                  if cut else "Send it as you?")
        return f"{heading}\n\n{action_ticket.block(text)}\n\n{ending}"

    text = card(body, cut)
    if len(text) <= MAX_MESSAGE_CHARS:
        return text
    # The headers and the fence also take space. Fit the longest prefix with the warning intact.
    lo, hi = 0, len(body)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(card(body[:mid], True)) <= MAX_MESSAGE_CHARS:
            lo = mid
        else:
            hi = mid - 1
    return card(body[:lo], True)


def _cut(text: str) -> str:
    return text if len(text) <= CARD_CHARS else text[:CARD_CHARS] + "\n[…]"


def _headers(m: dict) -> list[str]:
    return [f"To: {m['to']}", *(f"{k.capitalize()}: {m[k]}" for k in ("cc", "bcc") if m[k]),
            f"Subject: {m['subject']}",
            *([f"Attachments: {', '.join(a['name'] for a in m['attachments'])}"] if m["attachments"] else [])]


def _quoted(m: dict, text: str) -> str:
    # Two spaces: Markdown's line break, or the headers run together.
    return "\n".join([*("> " + line + "  " for line in _headers(m)), ">",
                      *("> " + line if line else ">" for line in text.split("\n"))])


def register(broker, account: str, gmail_id: str, answer: dict, raw: bytes, thread: str) -> dict | str:
    """The record of a draft just left in Gmail, for `post`; or why it gets no card. Called under the lock, so a second
    update of the draft always finds the first one's record. Never raises: the draft stands whatever happens here."""
    try:
        m = _fields(raw, answer["message"]["id"])
        if len(m["text"]) > TEXT_MAX:
            return f"No card in the chat: the text is over {TEXT_MAX:,} characters. The operator sends it from Gmail."
        return broker._outbox_new("gmail", conversation=thread, label=account, text=m["text"], account=account,
                                  mail={**m, "gmail_id": gmail_id, "reply": bool(thread)})
    except Exception as e:
        return f"No card in the chat ({type(e).__name__}: {e}). The operator sends it from Gmail."


def post(broker, draft: dict | str) -> str:
    """Put a registered draft in front of the operator, and return what to tell the instance. Never raises, as above."""
    if isinstance(draft, str):
        return draft
    try:
        if broker._outbox_get(draft["id"])["state"] != "pending":
            return "No card in the chat: the draft was written again meanwhile, and that version has one."
        card = broker._draft_card(draft, card_text(draft["mail"], draft["account"]), CHOICES, vetted=True)
        broker._outbox_update(draft["id"], card=card)
    except Exception as e:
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


def _digest(fields: dict) -> str:
    return hashlib.sha256("\0".join(fields[k] for k in FIELDS).encode()).hexdigest()


def _settle(name: str, draft: dict, state: str, **fields) -> dict:
    m = draft["mail"]
    return outbox.update(name, draft["id"], state=state, digest=_digest(m), save_attempt=None, **fields,
                         mail={**m, "text": m["text"][:KEPT_CHARS]})


def replaced(name: str, gmail_id: str) -> None:
    """The instance wrote this draft again: an earlier card would show a text that is gone. Called under the lock."""
    for d in outbox.pending_mail(name, gmail_id):
        _close(_settle(name, d, "replaced"))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def has_draft_grant(name: str, alias: str) -> bool:
    return any(g["account"] == alias and g.get("draft") for g in core.mail_grants(name))


def _account(name: str, draft: dict) -> google.Account:
    alias = draft["account"]
    if not has_draft_grant(name, alias):
        note = CHECK_SENT_NOTE if draft.get("attempt") else "The draft is still in Gmail."
        raise outbox.Refused(f"{name} no longer has email drafts on {alias}. {note}")
    return google.Account(alias, core.secrets_env()).require(google.GMAIL_COMPOSE)


def _adopt(name: str, draft: dict, acct: google.Account) -> dict:
    """The card takes what Gmail has now: a new version, or the end of a draft that was sent or deleted there."""
    m = draft["mail"]
    found = mail.read_draft(acct, m["gmail_id"])
    if found is None:
        attempt, proof = draft.get("attempt"), draft.get("proof")
        if not attempt or proof:
            was = {**m, **(draft.get("trying") or {})} if attempt else m
            # A minute's grace: this Mac's clock and Google's differ.
            since = datetime.fromisoformat(attempt or draft["created"]) - timedelta(minutes=1)
            if when := mail.find_sent(acct, was["to"], was["subject"], since, proof if attempt else None):
                return _settle(name, {**draft, "mail": was}, "sent", sent=when.isoformat(timespec="seconds"),
                               how="card" if attempt else "gmail",
                               **({"original": draft.get("original") or _as_written(m)} if was != m else {}))
        return _settle(name, draft, "gone")
    version, _, raw = found
    if version == m["version"]:
        return draft
    return outbox.update(name, draft["id"], original=draft.get("original") or _as_written(m), save_attempt=None,
                         mail={**m, **_fields(raw, version)})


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
    """The operator's card fields: the version the card showed and every field as it stood there."""
    if not isinstance(value, dict) or not all(isinstance(value.get(k), str) for k in ("version", *FIELDS)):
        raise ValueError("mail must carry version, to, cc, bcc, subject and text.")
    out = {k: value[k].replace("\r\n", "\n").replace("\r", "\n").strip() for k in FIELDS}
    out["subject"] = " ".join(out["subject"].split())
    if len(out["text"]) > TEXT_MAX or any(len(out[k]) > LINE_MAX for k in FIELDS if k != "text"):
        raise ValueError(f"the text is at most {TEXT_MAX:,} characters.")
    return {**out, "version": value["version"]}


def _changes(m: dict, wanted: dict, *, require_recipient: bool = True) -> dict:
    """What the operator changed, ready for mail.edit_draft. An address field left as it was is never parsed again."""
    out = {k: wanted[k] for k in ("subject", "text") if wanted[k] != m[k]}
    for k in ("to", "cc", "bcc"):
        if wanted[k] != m[k]:
            out[k] = mail.parse_addresses(wanted[k])
    if require_recipient and not any(out.get(k, m[k]) for k in ("to", "cc", "bcc")):
        raise ValueError("Add at least one recipient.")
    return out


def differs(draft: dict, wanted: dict) -> bool:
    """Whether what the operator sent differs from the draft as it went out."""
    return draft.get("digest") != _digest(wanted)


def _prepare(name: str, draft: dict, wanted: dict, *, sending: bool):
    """Check the grant and Gmail's current version; adopt any newer version or closure.
    Returns (acct, draft, changes, raw, out, thread, labels), or acct=None when a lost Send already went out."""
    acct, m = _account(name, draft), draft["mail"]
    msg = mail.draft_message(acct, m["gmail_id"])
    if msg is None or msg["id"] != m["version"]:
        draft = _adopt(name, draft, acct)
        if draft["state"] != "pending":
            _close(draft)
            if sending and draft.get("how") == "card" and not differs(draft, wanted):   # our own Send, its answer lost
                return None, draft, {}, b"", {}, "", []
            raise outbox.Refused(f"this draft was {ended(draft)}.")
    if msg is None or msg["id"] != wanted["version"]:
        raise Changed(f"This draft was changed in Gmail meanwhile. Check it and {'send' if sending else 'try'} again.")
    m = draft["mail"]
    changes = _changes(m, wanted, require_recipient=sending)
    raw = mail._b64(msg["raw"])
    edited = mail.edit_draft(raw, changes) if changes else raw
    fields = mail.draft_fields(edited)
    out = {**m, **{k: fields[k] for k in (*changes, "formatted") if k in fields}}
    thread = str(msg.get("threadId") or "") if m.get("reply") or "subject" not in changes else ""
    labels = sorted(i for i in (msg.get("labelIds") or []) if i.startswith("Label_") or i in ("STARRED", "IMPORTANT"))
    return acct, draft, changes, edited, out, thread, labels


def send(name: str, draft_id: str, wanted: dict) -> tuple[dict, str]:
    """Send the draft as the operator sees it. The version is checked and the message itself goes with the request, so
    nothing else can go out in its place. Returns the draft as sent, and its whole text. Raises Changed when Gmail holds
    another version, Refused when it can no longer be sent, ValueError for a field that is not valid."""
    with _lock(name):
        draft = outbox.get(name, draft_id)
        if draft["state"] != "pending":
            raise outbox.Refused(f"this draft was {ended(draft)}.")
        acct, draft, changes, raw, out, thread, _ = _prepare(name, draft, wanted, sending=True)
        if acct is None:   # our own Send, its answer lost
            return draft, wanted["text"]
        m = draft["mail"]
        # Keep what was sent in case Gmail's answer is lost and _adopt needs to check Sent.
        previous = {k: draft.get(k) for k in ("attempt", "trying", "proof")}
        draft = outbox.update(name, draft_id, attempt=previous["attempt"] or _now(),
                              trying=_as_written(out), proof=mail.fingerprint(raw))
        try:
            sent = mail.send_draft(acct, m["gmail_id"], raw, thread)
        except google.ApiError as e:
            if 400 <= e.status < 500:
                outbox.update(name, draft_id, **previous)
                if e.status == 404 and previous["attempt"]:
                    raise Unknown("The draft is no longer in Gmail's Drafts.") from None
                raise
            raise Unknown(f"Gmail's answer was lost ({e}).") from None
        except (OSError, ValueError) as e:   # a dropped connection, or an answer cut short
            raise Unknown(f"Gmail's answer was lost ({type(e).__name__}: {e}).") from None
        mid = str(sent.get("id") or "")
        _relabel(name, acct, m["gmail_id"], mid)
        original = {"original": draft.get("original") or _as_written(m)} if changes else {}
        return _settle(name, {**draft, "mail": out}, "sent", sent=_now(), how="card", message=mid, **original), out["text"]


def keep(name: str, draft_id: str, wanted: dict | None, at: str) -> tuple[dict, str]:
    """Leave the draft in Gmail's Drafts, saving any edits the operator made on the card. Missing or unchanged fields
    settle without calling Gmail unless a send or save answer was lost. Does not update the broker's draft register:
    this is an operator's edit, so the instance must read it before changing it again. Returns the draft and its whole text."""
    with _lock(name):
        draft = outbox.get(name, draft_id)
        if draft["state"] != "pending":
            return draft, draft["mail"]["text"]
        m = draft["mail"]
        if wanted is None or (wanted["version"] == m["version"] and all(wanted[k] == m[k] for k in FIELDS)):
            if draft.get("attempt") or draft.get("save_attempt"):
                acct = _account(name, draft)
                if mail.draft_message_id(acct, m["gmail_id"]) != m["version"]:
                    draft = _adopt(name, draft, acct)
                    if draft["state"] != "pending":
                        _close(draft)
                        return draft, draft["mail"]["text"]
                    raise Changed("This draft was changed in Gmail meanwhile. Check it and try again.")
            return _settle(name, draft, "discarded", discarded=at), m["text"]
        acct, draft, changes, raw, out, thread, labels = _prepare(name, draft, wanted, sending=False)
        m = draft["mail"]
        if not changes:
            return _settle(name, draft, "discarded", discarded=at), m["text"]
        outbox.update(name, draft_id, save_attempt=True)
        try:
            saved = mail.update_draft(acct, m["gmail_id"], raw, thread)
        except google.ApiError as e:
            if 400 <= e.status < 500:
                outbox.update(name, draft_id, save_attempt=None)
                raise
            raise Unknown(f"Gmail's answer was lost ({e}).") from None
        except (OSError, ValueError) as e:   # a dropped connection, or an answer cut short
            raise Unknown(f"Gmail's answer was lost ({type(e).__name__}: {e}).") from None
        mid = str((saved.get("message") or {}).get("id") or "")
        _restore_labels(acct, mid, labels)
        out = {**out, **({"version": mid} if mid else {})}
        original = {"original": draft.get("original") or _as_written(m)}
        return _settle(name, {**draft, "mail": out}, "discarded", discarded=at, **original), out["text"]


def _restore_labels(acct: google.Account, mid: str, labels: list[str]) -> None:
    """Restore labels onto the replacement message; a label failure never undoes the save or send."""
    if labels and mid:
        with contextlib.suppress(google.ApiError, google.AccountError, OSError, ValueError):
            mail.label_message(acct.require(google.GMAIL_MODIFY), mid, labels, [])


def _relabel(name: str, acct: google.Account, gmail_id: str, mid: str) -> None:
    """The labels the instance put on the draft go on the email sent: the message in the request carries none."""
    labels = outbox.mail_registry(name).get(gmail_id, {}).get("labels") or {}
    _restore_labels(acct, mid, sorted(labels.values()))


STATES = {"sent": "already sent", "gone": "no longer in Gmail's Drafts: sent or deleted there", "replaced": "replaced by a newer version",
          "discarded": "left in Gmail's Drafts already", "failed": "never shown"}


def ended(draft: dict) -> str:
    state = draft["state"]
    if state == "gone" and draft.get("attempt"):
        return "no longer in Gmail's Drafts, and SHAFT could not confirm whether the email went out. Check Gmail's Sent folder"
    return STATES.get(state, state)


def sent_note(draft: dict, text: str) -> str:
    """What the instance is told: that it went out, and the whole email when it is not the one it wrote."""
    m, at = draft["mail"], str(draft.get("sent") or "")[11:16]
    if not draft.get("original") or draft["original"] == {**_as_written(m), "text": text}:
        return f"(Email sent to {m['to'] or m['cc'] or m['bcc']} from {draft['account']} as the operator, at {at}.)"
    return (f"The operator edited the email draft and sent it from {draft['account']}, at {at}. What went out:\n\n"
            + _quoted(m, _cut(text)))


KEPT_NOTE = "(Not sent. The draft stays in the operator's Gmail.)"
STAYS_NOTE = "(The draft stays in the operator's Gmail.)"


def kept_note(draft: dict, text: str) -> str:
    """What the instance is told on Don't send when the draft stays in Gmail."""
    m = draft["mail"]
    prefix = "Not sent. " if not draft.get("attempt") else ""
    if not draft.get("original") or draft["original"] == {**_as_written(m), "text": text}:
        return KEPT_NOTE if prefix else STAYS_NOTE
    return (f"{prefix}The operator edited the email draft and left it in {draft['account']}'s Drafts in Gmail. "
            f"What it now has:\n\n" + _quoted(m, _cut(text)))


def shown(name: str, draft: dict) -> dict:
    """The feed's `mail_draft`. No Gmail link once the draft is no longer there."""
    from . import file_card
    m, address = draft["mail"], google.account(draft["account"]) or {}
    link = (f"https://mail.google.com/mail/?authuser={urllib.parse.quote(address.get('address') or '')}"
            f"#drafts?compose={m['version']}") if draft["state"] in ("pending", "discarded") else None
    rows = outbox.files(name) if m["attachments"] else []
    attachments = [{"name": a["name"], "size": a["size"], "signed": file_card.signed_copy(rows, a)}
                   for a in m["attachments"]]
    return {"state": draft["state"], "account": draft["account"], "sent": draft.get("sent"), "how": draft.get("how"),
            "reply": bool(m.get("reply")),
            **{k: m[k] for k in ("from", *FIELDS, "formatted", "version")}, "attachments": attachments, "max": TEXT_MAX, "url": link}

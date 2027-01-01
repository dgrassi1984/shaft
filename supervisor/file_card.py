"""A card that asks the operator for a file, and is answered by the file itself. Stdlib only.

"marks" asks for a PDF to be signed or annotated. "photo" asks for a photo framed as described on the card.

States: pending, then returned, declined, withdrawn (a newer request replaced it, _replaces) or
failed (never shown)."""
from __future__ import annotations

import contextlib
import hashlib
from pathlib import PurePosixPath

from . import action_ticket, outbox, pdfmarks, questions

CHOICES = {"marks": "Write on it", "photo": "Take photo"}


def card_text(want: dict) -> str:
    def escaped(key):
        return action_ticket.plain(want[key])

    note = action_ticket.block(want["note"]) if want["note"] else ""
    if want["kind"] == "photo":
        return f"Please take a photo. {escaped('purpose')}" + (f"\n\n{note}" if note else "")
    name = escaped("name")
    ask = "Please sign" if want["purpose"] == "signature" else "Please write your notes on"
    pages = ", ".join(map(str, want["pages"])) or "Any page"
    return (f"{ask} “{name}”\n\nPages: {pages}" + (f"\n\n{note}" if note else "")
            + "\n\nOpen this card in the SHAFT app on iPhone or iPad.")


def propose(broker, path: str, purpose: str, note: str = "", pages: list | None = None) -> str:
    if purpose not in ("signature", "notes"):
        raise ValueError("purpose must be signature or notes")
    if not isinstance(path, str) or not path.strip() or not isinstance(note, str):
        raise ValueError("give one path in your folder and a text note")
    action_ticket.check_hidden(path, "path")
    action_ticket.check_hidden(note, "note")
    if "\n" in path or "\t" in path:
        raise ValueError("path must be one line, with no control characters")   # it is quoted in the operator's answer
    path, note = PurePosixPath(path.strip()).as_posix(), " ".join(note.split())
    if len(note) > 300:
        raise ValueError("note is at most 300 characters")
    if pages is not None and (not isinstance(pages, list) or len(pages) > 20
                              or any(type(p) is not int or p < 1 for p in pages)):
        raise ValueError("pages must list up to 20 positive whole page numbers")
    broker._draft_route("ask_marks")
    files = broker._read_attachments([path])
    (name, data), = files
    if not name.lower().endswith(".pdf"):
        raise ValueError("ask_marks needs a PDF file")
    count = pdfmarks.check(data, replay=broker.as_of is not None)
    if pages and max(pages) > count:
        raise ValueError(f"the PDF has {count} pages")
    want = {"kind": "marks", "purpose": purpose, "note": note, "path": path, "name": name,
            "sha256": hashlib.sha256(data).hexdigest(), "page_count": count, "pages": sorted(set(pages or []))}
    draft = _propose(broker, want, path, name, tuple(files))
    return (f"Request {draft['id']} is waiting on a card. Do not repeat it. The marked copy arrives as the "
            "operator's answer. Only the operator's word makes it signed.")


def propose_photo(broker, show: str, why: str = "") -> str:
    if not isinstance(show, str) or not show.strip() or len(show) > 120 or "\n" in show or "\t" in show:
        raise ValueError("show must be one printable line of 1–120 characters")
    if not isinstance(why, str) or len(why) > 300:
        raise ValueError("why must be text of at most 300 characters")
    action_ticket.check_hidden(show, "purpose")
    action_ticket.check_hidden(why, "note")
    broker._draft_route("ask_photo")
    show = show.strip()
    from . import web_chat
    want = {"kind": "photo", "purpose": show, "note": " ".join(why.split()),
            "aloud": broker.as_of is None and web_chat.asked_aloud(broker._own_thread())}
    draft = _propose(broker, want, show, show)
    return (f"Request {draft['id']} is waiting on a card. Do not repeat it. End your reply in a sentence. "
            "The photo arrives as the operator's next message.")


def _propose(broker, want: dict, conversation: str, label: str, files: tuple = ()) -> dict:
    draft = broker._outbox_new("file", conversation=conversation, label=label, text="", want=want)
    choices = {"options": [{"label": CHOICES[want["kind"]]}, {"label": "Not now"}]}
    try:
        card = broker._draft_card(draft, card_text(want), choices, files=files)
    except BaseException:
        broker._outbox_update(draft["id"], state="failed")
        raise
    broker._outbox_update(draft["id"], card=card)
    if broker.as_of is None:
        withdraw_older(broker.name, draft)
    return draft


def of_message(name: str, message: dict) -> dict | None:
    return outbox.typed_of(name, message, "file")


def settle(name: str, draft: dict, state: str, **fields) -> dict:
    return outbox.update(name, draft["id"], state=state, **fields)


def _replaces(new: dict, old: dict) -> bool:
    """Whether `new` asks again for what `old` waits for: the same PDF, or any photo, in the same conversation. Cycles
    share one conversation, so there a photo replaces only one with the same words."""
    a, b = new["want"], old["want"]
    if a["kind"] != b["kind"] or new.get("talk") != old.get("talk"):
        return False
    return a["path"] == b["path"] if a["kind"] == "marks" else bool(new.get("talk")) or a["purpose"] == b["purpose"]


def withdraw_older(name: str, new: dict) -> None:
    """Close waiting requests that `new` replaces. Leave any whose answer has been sent to its settlement."""
    from . import messages, web_chat
    with questions.lock():
        for d in outbox.files(name):
            if d["id"] == new["id"]:
                break
            if (d["state"] == "pending" and _replaces(new, d)
                    and not web_chat.sent_chat(name, (d.get("return_attempt") or {}).get("mid", ""))):
                settle(name, d, "withdrawn")
                if d.get("card"):
                    with contextlib.suppress(OSError):
                        messages._archive(messages.OPERATOR_INBOX / d["card"], "reply")


def reopen(name: str, mid: str) -> bool:
    """The operator cancelled the queued message `mid`: a request it had answered waits again, unless a newer one
    took its place (_replaces). The caller holds questions.lock."""
    from . import apns, messages
    draft = next((d for d in outbox.files(name) if (d.get("return_attempt") or {}).get("mid") == mid), None)
    if not draft:
        return False
    stored = dict(questions.answers())
    if stored.pop(draft["card"], None):
        questions.save_answers(stored)
    rows = outbox.files(name)
    newer = any(d["state"] == "pending" and _replaces(d, draft)
                for d in rows[[d["id"] for d in rows].index(draft["id"]) + 1:])
    if not newer:
        with contextlib.suppress(FileNotFoundError):      # still there when a crash came before it was archived
            (messages.OPERATOR_INBOX / "read" / draft["card"]).replace(messages.OPERATOR_INBOX / draft["card"])
    settle(name, draft, "withdrawn" if newer else "pending", return_attempt=None, returned=None, signed=None, marked=None)
    apns.refresh_widgets()
    return True


def told(draft: dict, signed: bool | None) -> str:
    if draft["want"]["kind"] == "photo":
        purpose = draft["want"]["purpose"].replace("\\", "\\\\").replace("«", "\\«").replace("»", "\\»")
        message = f"This answers your request {draft['id']}: «{purpose}»."
        return message + " The operator declined the request." if signed is None else message
    message = f"This answers your request {draft['id']} about {draft['want']['path']}."
    if signed is None:
        return message + " The operator declined the request."
    if signed:
        return message + " The operator says it is signed and finished."
    if draft["want"]["purpose"] == "signature":
        return message + " The operator did not say it is signed."
    return message + " The marks alone do not declare the document signed or finished."


def said(draft: dict) -> str | None:
    if draft["state"] == "returned":
        return ("Photo sent." if draft["want"]["kind"] == "photo"
                else "Returned as signed." if draft.get("signed") else "Returned with marks.")
    return {"declined": "Declined.", "withdrawn": "Replaced by a newer request.",
            "failed": "This request was never shown."}.get(draft["state"])


def shown(draft: dict) -> dict:
    want = draft["want"]
    common = {**{k: want[k] for k in ("kind", "purpose", "note")}, "state": draft["state"],
              "returned": draft.get("returned"), "said": said(draft)}
    if want["kind"] == "photo":
        return {**common, "name": "", "aloud": want.get("aloud", False)}
    return {**common, **{k: want[k] for k in ("name", "page_count", "pages", "sha256")},
            "url_index": 0, "signed": draft.get("signed")}


def signed_copy(rows: list[dict], attachment: dict) -> dict | None:
    """Compare bytes before falling back to the name of a signed copy."""
    if not (digest := attachment.get("sha256")):
        return None
    changed = unsigned = False
    for draft in reversed(rows):
        if draft["state"] == "failed" or draft["want"]["kind"] != "marks":
            continue
        marked = draft.get("marked") or {}
        if draft["state"] == "returned" and draft["signed"]:
            if marked.get("sha256") == digest:
                return {"state": "signed", "at": draft["returned"]}
            changed |= marked.get("name") == attachment["name"]
        elif draft["state"] == "returned":
            unsigned |= marked.get("sha256") == digest
        unsigned |= draft["want"]["purpose"] == "signature" and draft["want"]["sha256"] == digest
    return {"state": "unsigned"} if unsigned else {"state": "changed"} if changed else None

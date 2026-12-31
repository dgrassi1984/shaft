"""A card that asks the operator for a file, and is answered by the file itself. Stdlib only.

One kind so far, "marks": a PDF to sign or write notes on, returned from the iPhone or iPad app (app_api._marked). The
card, its states and its settlement are the same for any kind.

States: pending, then returned, declined, withdrawn (a newer request for the same file in the same conversation) or
failed (never shown)."""
from __future__ import annotations

import contextlib
import hashlib
import re
from pathlib import PurePosixPath

from . import outbox, pdfmarks, questions

CHOICES = {"options": [{"label": "Write on it"}, {"label": "Not now"}]}


def card_text(want: dict) -> str:
    name, note = (re.sub(r"([\\`*_\[\]<>])", r"\\\1", want[k]) for k in ("name", "note"))
    ask = "Please sign" if want["purpose"] == "signature" else "Please write your notes on"
    pages = ", ".join(map(str, want["pages"])) or "Any page"
    return (f"{ask} “{name}”\n\nPages: {pages}" + (f"\n\n{note}" if note else "")
            + "\n\nOpen this card in the SHAFT app on iPhone or iPad.")


def propose(broker, path: str, purpose: str, note: str = "", pages: list | None = None) -> str:
    if purpose not in ("signature", "notes"):
        raise ValueError("purpose must be signature or notes")
    if not isinstance(path, str) or not path.strip() or not isinstance(note, str):
        raise ValueError("give one path in your folder and a text note")
    if not path.isprintable():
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
    draft = broker._outbox_new("file", conversation=path, label=name, text="", want=want)
    try:
        card = broker._draft_card(draft, card_text(want), CHOICES, files=tuple(files))
    except BaseException:
        broker._outbox_update(draft["id"], state="failed")
        raise
    broker._outbox_update(draft["id"], card=card)
    if broker.as_of is None:
        withdraw_older(broker.name, draft)
    return (f"Request {draft['id']} is waiting on a card. Do not repeat it. The marked copy arrives as the "
            "operator's answer. Only the operator's word makes it signed.")


def of_message(name: str, message: dict) -> dict | None:
    return outbox.typed_of(name, message, "file")


def settle(name: str, draft: dict, state: str, **fields) -> dict:
    return outbox.update(name, draft["id"], state=state, **fields)


def withdraw_older(name: str, new: dict) -> None:
    """Close the waiting requests that `new` replaces: the same file, asked in the same conversation. One whose file is
    already delivered is left to its answer."""
    from . import messages, web_chat
    with questions.lock():
        for d in outbox.files(name):
            if (d["id"] != new["id"] and d["state"] == "pending" 
                    and not web_chat.sent_chat(name, (d.get("return_attempt") or {}).get("mid", ""))
                    and d["want"]["path"] == new["want"]["path"] and d.get("talk") == new.get("talk")):
                settle(name, d, "withdrawn")
                if d.get("card"):
                    with contextlib.suppress(OSError):
                        messages._archive(messages.OPERATOR_INBOX / d["card"], "reply")


def reopen(name: str, mid: str) -> bool:
    """The operator cancelled the queued message `mid`: a request it had answered waits again, unless a newer one for
    the same file took its place. The caller holds questions.lock."""
    from . import apns, messages
    draft = next((d for d in outbox.files(name) if (d.get("return_attempt") or {}).get("mid") == mid), None)
    if not draft:
        return False
    stored = dict(questions.answers())
    if stored.pop(draft["card"], None):
        questions.save_answers(stored)
    rows = outbox.files(name)
    newer = any(d["state"] == "pending" and d["want"]["path"] == draft["want"]["path"] and d.get("talk") == draft.get("talk")
                for d in rows[[d["id"] for d in rows].index(draft["id"]) + 1:])
    if not newer:
        with contextlib.suppress(FileNotFoundError):      # still there when a crash came before it was archived
            (messages.OPERATOR_INBOX / "read" / draft["card"]).replace(messages.OPERATOR_INBOX / draft["card"])
    settle(name, draft, "withdrawn" if newer else "pending", return_attempt=None, returned=None, signed=None, marked=None)
    apns.refresh_widgets()
    return True


def told(draft: dict, signed: bool | None) -> str:
    message = f"This answers your request {draft['id']} about {draft['want']['path']}."
    if signed is None:
        return message + " The operator declined the request."
    if signed:
        return message + " The operator says it is signed and finished."
    if draft["want"]["purpose"] == "signature":
        return message + " The operator did not say it is signed."
    return message + " The marks alone do not declare the document signed or finished."


def said(draft: dict) -> str | None:
    return {"returned": "Returned as signed." if draft.get("signed") else "Returned with marks.",
            "declined": "Declined.", "withdrawn": "Replaced by a newer request.",
            "failed": "This request was never shown."}.get(draft["state"])


def shown(draft: dict) -> dict:
    want = draft["want"]
    return {**{k: want[k] for k in ("kind", "purpose", "note", "name", "page_count", "pages", "sha256")},
            "state": draft["state"], "url_index": 0, "returned": draft.get("returned"),
            "signed": draft.get("signed"), "said": said(draft)}


def signed_copy(rows: list[dict], attachment: dict) -> dict | None:
    """Compare bytes before falling back to the name of a signed copy."""
    if not (digest := attachment.get("sha256")):
        return None
    changed = unsigned = False
    for draft in reversed(rows):
        if draft["state"] == "failed":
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

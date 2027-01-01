"""A change an instance proposes to one of the operator's Google Docs, on a card. Stdlib only.

The card shows every paragraph the change touches, as it is and as it would be. Nothing an instance can call writes in
the document: `apply` runs only for the operator's Apply on the card (app_api), and writes only when those paragraphs
are still the ones shown (gdoc_edit.apply). If anyone changed them meanwhile, nothing is written, the card closes and the
instance is told to read the document again.

  propose(broker, ...)     checks the change on the document as it is now, and shows its card
  apply(name, id)          the operator's Apply
  decline(name, id, at)    any other answer
  shown(draft)             the feed's `doc_edit` (docs/app-api.md)
  of_message(name, m)      the proposal whose card a logged message is
"""
from __future__ import annotations

import re
from datetime import datetime

from . import action_ticket, core, gdoc_edit, google, outbox

APPLY, DECLINE = "Apply", "Don't apply"
CHOICES = {"options": [{"label": APPLY}, {"label": DECLINE}]}
NOTE_MAX = 300


class Unknown(RuntimeError):
    """Google never said whether the change was made. Pressing again is safe: the document is read first."""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def card_text(doc: dict, account: str, note: str) -> str:
    """The card as plain Markdown, for a client that does not draw `doc_edit`: the paragraphs in a code block, where
    nothing in them can pass for formatting or a link."""
    lines = []
    for c in doc["changes"]:
        lines += [*([f"@@ tab: {c['tab']}"] if c["tab"] else ["@@"]),
                  *("- " + line for line in c["before"].split("\n")),
                  *("+ " + line for line in c["after"].split("\n"))]
    body = "\n".join(lines)
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall("`+", body)), default=0))
    title, note = action_ticket.plain(action_ticket.reveal(doc["title"])), action_ticket.plain(note)
    return (f"Change to your Google Doc “{title}” ({account})" + (f": {note}" if note else "")
            + f"\n\n{fence}diff\n{body}\n{fence}\n\nApply it to the document?")


def propose(broker, account: str, file: str, name: str, acct: google.Account, edits, note: str) -> str:
    note = action_ticket.check_hidden(str(note or ""), "note", refused=gdoc_edit.Refused)
    note = " ".join(note.split())
    if len(note) > NOTE_MAX:
        raise gdoc_edit.Refused(f"note is at most {NOTE_MAX} characters: why you propose the change")
    edits = gdoc_edit.check_edits(edits)
    doc = gdoc_edit.read(acct, file)
    if not doc.revision:
        raise google.AccountError(f"Google does not let SHAFT edit this document with account {account!r}: the operator "
                                  "chooses it again in Access")
    changes, _ = gdoc_edit.plan(doc, edits)
    row = {"file": file, "title": doc.title or name, "edits": edits, "changes": changes, "note": note}
    text = card_text(row, account, note)
    from .broker import MAX_MESSAGE_CHARS
    if len(text) > MAX_MESSAGE_CHARS:       # the card is cut there: nothing may be applied that it does not show
        raise gdoc_edit.Refused("the change is too long for one card: propose fewer changes at a time")
    broker._draft_route("gdoc_edit")
    draft = broker._outbox_new("gdoc", conversation=f"{account}/{file}", label=row["title"], text="", account=account,
                               doc=row)
    try:
        card = broker._draft_card(draft, text, CHOICES)
    except BaseException:
        broker._outbox_update(draft["id"], state="failed")
        raise
    broker._outbox_update(draft["id"], card=card)
    return (f"proposal {draft['id']} for “{row['title']}” is on a card in front of the operator, with every changed "
            "paragraph and the buttons Apply and Don't apply. Nothing is in the document until he presses Apply; you are "
            "told what he does. Say it is waiting; do not repeat the text.")


def of_message(name: str, message: dict) -> dict | None:
    return outbox.typed_of(name, message, "gdoc")


def apply(name: str, draft_id: str) -> dict:
    """Make the change, for the operator's press. Returns the proposal as it ended: applied, or stale with nothing
    written. Raises Refused when it was settled or is no longer granted, Unknown when Google's answer was lost, and
    Google's own error otherwise; the card then stays."""
    with core.gdocs_lock(name):
        draft = outbox.get(name, draft_id)
        if draft["state"] != "pending":
            return draft
        doc, alias = draft["doc"], draft["account"]
        if not any(g["account"] == alias and g["file"] == doc["file"] for g in core.gdocs_grants(name)):
            raise outbox.Refused(f"{name} may no longer propose changes to this document")
        acct = google.Account(alias, core.secrets_env()).require(google.DRIVE_FILE)
        tried, wrote = draft.get("attempt"), False

        def trying(digests: dict) -> None:
            # The write may reach Google and its answer never us: what was tried is kept, to look for it first.
            nonlocal wrote
            outbox.update(name, draft_id, attempt=digests)
            wrote = True

        try:
            gdoc_edit.apply(acct, doc["file"], doc["edits"], doc["changes"], tried, trying)
        except (gdoc_edit.Stale, gdoc_edit.Unsure) as e:
            return outbox.update(name, draft_id, state="stale" if isinstance(e, gdoc_edit.Stale) else "unknown",
                                 why=str(e), settled=_now())
        except (google.ApiError, google.AccountError, OSError, ValueError) as e:
            refused = isinstance(e, google.AccountError) or isinstance(e, google.ApiError) and e.status < 500
            if refused and wrote:        # nothing was written by this press
                outbox.update(name, draft_id, attempt=tried)
            if refused or not wrote and not tried:
                raise
            raise Unknown(f"Google's answer was lost ({type(e).__name__}: {e}).") from None
        try:
            return outbox.update(name, draft_id, state="applied", applied=_now())
        except OSError as e:
            raise Unknown(f"The change is in the document, but SHAFT could not note it ({e}).") from None


def decline(name: str, draft_id: str, at: str) -> dict:
    """Close the proposal with the document as it is. One whose Apply lost its answer may be in there already."""
    with core.gdocs_lock(name):
        draft = outbox.get(name, draft_id)
        if draft["state"] == "pending" and draft.get("attempt"):
            return outbox.update(name, draft_id, state="unknown", settled=at)
        return outbox.discard(name, draft_id, at)


SAID = {"applied": "The change is in the document.",
        "stale": "Nothing was changed: someone edited those paragraphs after this was proposed.",
        "unknown": "Google's answer was lost, and SHAFT cannot tell whether this change went in. Check the document.",
        "discarded": "Not applied.", "failed": "This proposal was never shown."}


def said(draft: dict) -> str:
    """How it ended, for the operator and the instance."""
    return SAID.get(draft["state"], draft["state"])


def told(draft: dict) -> str:
    """What the instance is told after the operator's answer."""
    handle = f"“{draft['doc']['title']}” ({draft['conversation']}), proposal {draft['id']}"
    more = {"applied": " The version before it is in the document's version history. To undo it, propose the reverse.",
            "stale": " Read it again with gdoc_read. Propose again only if the change still makes sense there.",
            "unknown": " Read it with gdoc_read before you propose anything else."}.get(draft["state"], "")
    return f"({handle}: {said(draft)}{more})"


def shown(draft: dict) -> dict:
    doc = draft["doc"]
    return {"state": draft["state"], "account": draft["account"], "title": action_ticket.reveal(doc["title"]), "note": doc["note"],
            "url": f"https://docs.google.com/document/d/{doc['file']}/edit", "changes": doc["changes"],
            "applied": draft.get("applied") if draft["state"] == "applied" else None,
            "said": None if draft["state"] == "pending" else said(draft)}

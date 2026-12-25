"""One-use approvals for SSH and action cards, stored in the outbox. Stdlib only."""
from __future__ import annotations

import contextlib
import fcntl
import re
import unicodedata
from datetime import datetime, timedelta

from . import outbox

CARD_HOURS, TICKET_HOURS = 24, 6
_GAP = re.compile(r"\S[^\S\n]{20,}\S")      # any kind of space: a no-break one pushes as far
# Letters, marks and symbols that draw nothing: Hangul fillers, the blank Braille cell, joiners, variation selectors (but
# the one emoji carry, U+FE0F).
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]")


def visible(text: str, what: str, *, refused=outbox.Refused) -> str:
    """`text` if a card shows all of it as it is: no control or invisible character, nothing pushed out of sight."""
    for c in text:
        if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp") or _BLANK.match(c):
            raise refused(f"{what} has a character that does not show (U+{ord(c):04X})")
    if _GAP.search(text):
        raise refused(f"{what} has a long gap inside a line, which would push the rest out of sight on the card")
    return text


def block(text: str) -> str:
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall("`+", text)), default=0))
    longest = max(len(line) for line in text.split("\n"))
    return f"{fence}\n{text}\n{fence}" + (f"\nIts longest line has {longest} characters: scroll it to the end."
                                         if longest > 100 else "")


def plain(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", text)


def show(broker, app: str, conversation: str, label: str, job: dict, text: str, choices: dict) -> dict:
    """Store the job and deliver its card, with the job already discoverable when the notification fires."""
    draft = broker._outbox_new(app, conversation=conversation, label=label, text="", job=job)
    try:
        card = broker._draft_card(draft, text, choices)
    except BaseException:
        broker._outbox_update(draft["id"], state="failed")
        raise
    broker._outbox_update(draft["id"], card=card)
    return draft


def _older(stamp: str, hours: int) -> bool:
    return datetime.now() - datetime.fromisoformat(stamp) > timedelta(hours=hours)


def _settle(app: str, name: str, draft_id: str, change) -> dict:
    """change(row) under the store's lock: each state is left once."""
    with outbox._locked(name):
        rows = outbox._load(name)
        row = next((d for d in rows if d["id"] == draft_id and d["app"] == app), None)
        if row is None:
            raise outbox.Refused(f"no request {str(draft_id)[:40]!r} of yours")
        change(row)
        outbox._save(name, rows)
        return row


def waiting(app: str, name: str, job: dict) -> dict | None:
    """The request for this same job whose card the operator still has open, or None."""
    from . import messages
    open_cards = messages._unread("operator")    # one closed without an answer stays pending: it can no longer be pressed
    return next((d for d in outbox._load(name) if d["app"] == app and d["state"] == "pending" and d.get("card") in open_cards
                 and d["job"] == job and not _older(d["created"], CARD_HOURS)), None)


@contextlib.contextmanager
def one_card(name: str):
    """Held from waiting() to the card shown: two runs of one instance asking at once show one card."""
    outbox.store().mkdir(parents=True, exist_ok=True)
    with (outbox.store() / f"{name}.cards.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def approve(app: str, name: str, draft_id: str, at: str) -> dict:
    def change(row: dict) -> None:
        if row["state"] == "pending":
            if _older(row["created"], CARD_HOURS):
                row.update(state="expired")
            else:
                row.update(state="approved", approved=at)
    return _settle(app, name, draft_id, change)


def decline(app: str, name: str, draft_id: str, at: str) -> dict:
    """Not run, an approval not used yet included."""
    return _settle(app, name, draft_id, lambda row: row["state"] in ("pending", "approved")
                   and row.update(state="discarded", discarded=at))


def take_back(app: str, name: str, draft_id: str) -> dict:
    """The answer did not reach the instance and the card is open again: so is its approval, unless it was used."""
    return _settle(app, name, draft_id, lambda row: row["state"] == "approved" and row.update(state="pending", approved=None))


def claim(app: str, name: str, draft_id, *, refused=outbox.Refused) -> dict:
    """The approved request, now `used`: whatever happens next, it is never run a second time."""
    why = {"pending": "the operator has not answered its card yet", "discarded": "the operator said no",
           "expired": "it waited too long: ask again",
           "used": ("it was run already: ask again to run it once more" if app == "ssh"
                    else "this approval was already used: ask again"),
           "failed": "its card was never shown"}

    won = False

    def change(row: dict) -> None:
        nonlocal won
        if row["state"] == "approved" and _older(row["approved"], TICKET_HOURS):
            row.update(state="expired")
        if won := row["state"] == "approved":
            row.update(state="used", used=datetime.now().isoformat(timespec="seconds"))
    row = _settle(app, name, str(draft_id or "").strip(), change)
    if not won:
        raise refused(f"nothing was run: {why.get(row['state'], row['state'])}")
    return row


def said(draft: dict) -> str:
    """How it ended, for the operator."""
    if draft["state"] == "used" and draft.get("app") == "confirm":
        return "This approval was already used."
    return {"approved": "Approved. It runs once.", "discarded": "Not run.", "used": "It was run already.",
            "expired": "Not run: this card was too old."}.get(draft["state"], draft["state"])

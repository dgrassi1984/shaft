"""A command, or a file copy, an instance wants to run on one of its SSH hosts, on a card. Stdlib only.

Used for a host in `ask`, and for every host of an instance with conservative actions. The operator's Run is a ticket for
exactly what the card shows, once, on that host with that host key: the instance then redeems it with ssh_approved
(broker), so its output comes to the instance's own run. Nothing runs from the press itself.

  propose(broker, grant, job, note)   shows the card
  approve / decline(name, id, at)     the operator's answer (app_api)
  claim(name, id)                     the instance redeems a ticket: once, before anything runs
  told(name, draft)                   what the instance is told after the answer
  of_message(name, m)                 the request whose card a logged message is

A job is {"kind": "run", "command", "input", "timeout"} or {"kind": "get"|"put", "remote", "local", "size", "sha256"}.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta

from . import outbox, ssh

RUN, DECLINE = "Run", "Don't run"
CHOICES = {"options": [{"label": RUN}, {"label": DECLINE}]}
NOTE_MAX = 300
CARD_HOURS, TICKET_HOURS = 24, 6
_GAP = re.compile(r"\S[^\S\n]{20,}\S")      # any kind of space: a no-break one pushes as far
# Letters, marks and symbols that draw nothing: Hangul fillers, the blank Braille cell, joiners, variation selectors (but
# the one emoji carry, U+FE0F).
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]")


def visible(text: str, what: str) -> str:
    """`text` if a card shows all of it as it is: no control or invisible character, nothing pushed out of sight."""
    for c in text:
        if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp") or _BLANK.match(c):
            raise ssh.Refused(f"{what} has a character that does not show (U+{ord(c):04X})")
    if _GAP.search(text):
        raise ssh.Refused(f"{what} has a long gap inside a line, which would push the rest out of sight on the card")
    return text


def _block(text: str) -> str:
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall("`+", text)), default=0))
    longest = max(len(line) for line in text.split("\n"))
    return f"{fence}\n{text}\n{fence}" + (f"\nIts longest line has {longest} characters: scroll it to the end."
                                         if longest > 100 else "")


def _plain(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", text)


def card_text(grant: dict, job: dict, note: str) -> str:
    where = f"**{_plain(grant['label'])}** ({_plain(grant['user'])}@{_plain(grant['host'])}, port {grant['port']})"
    if job["kind"] == "run":
        body = f"Command to run on {where}:\n\n{_block(visible(job['command'], 'the command'))}"
        if job["input"]:
            body += f"\n\nIts input:\n\n{_block(visible(job['input'], 'the input'))}"
    elif job["kind"] == "put":
        body = (f"File to copy to {where}, replacing what is there:\n\n{_block(visible(job['remote'], 'remote'))}\n\n"
                f"From its folder ({job['size']:,} bytes):\n\n{_block(visible(job['local'], 'local'))}")
    else:
        body = f"File to copy from {where} into its folder:\n\n{_block(visible(job['remote'], 'remote'))}"
    return body + (f"\n\nWhy: {_plain(visible(note, 'note'))}" if note else "") + "\n\nRun it?"


def propose(broker, grant: dict, job: dict, note) -> str:
    from .broker import MAX_MESSAGE_CHARS
    note = " ".join(str(note or "").split())
    if len(note) > NOTE_MAX:
        raise ssh.Refused(f"note is at most {NOTE_MAX} characters: why you want it")
    text = card_text(grant, job, note)
    if len(text) > MAX_MESSAGE_CHARS:       # the card is cut there: nothing may run that it does not show
        raise ssh.Refused("this is too long for one card: make the command shorter, or copy a script there first")
    draft = broker._outbox_new("ssh", conversation=grant["id"], label=grant["label"], text="",
                               job={**job, "host_key": grant["host_key"]})
    try:
        card = broker._draft_card(draft, text, CHOICES)
    except BaseException:
        broker._outbox_update(draft["id"], state="failed")
        raise
    broker._outbox_update(draft["id"], card=card)
    return (f"request {draft['id']} is on a card in front of the operator, with Run and Don't run. Nothing has run on "
            f"{grant['label']}. If he presses Run you are told: then call ssh_approved(id='{draft['id']}'), which runs it. "
            "Say it is waiting; do not ask again.")


def of_message(name: str, message: dict) -> dict | None:
    return outbox.typed_of(name, message, "ssh")


def _older(stamp: str, hours: int) -> bool:
    return datetime.now() - datetime.fromisoformat(stamp) > timedelta(hours=hours)


def _settle(name: str, draft_id: str, change) -> dict:
    """change(row) under the store's lock: each state is left once."""
    with outbox._locked(name):
        rows = outbox._load(name)
        row = next((d for d in rows if d["id"] == draft_id and d["app"] == "ssh"), None)
        if row is None:
            raise outbox.Refused(f"no request {str(draft_id)[:40]!r} of yours")
        change(row)
        outbox._save(name, rows)
        return row


def approve(name: str, draft_id: str, at: str) -> dict:
    def change(row: dict) -> None:
        if row["state"] == "pending":
            if _older(row["created"], CARD_HOURS):
                row.update(state="expired")
            else:
                row.update(state="approved", approved=at)
    return _settle(name, draft_id, change)


def decline(name: str, draft_id: str, at: str) -> dict:
    """Not run, an approval not used yet included."""
    return _settle(name, draft_id, lambda row: row["state"] in ("pending", "approved")
                   and row.update(state="discarded", discarded=at))


def take_back(name: str, draft_id: str) -> dict:
    """The answer did not reach the instance and the card is open again: so is its approval, unless it was used."""
    return _settle(name, draft_id, lambda row: row["state"] == "approved" and row.update(state="pending", approved=None))


def claim(name: str, draft_id) -> dict:
    """The approved request, now `used`: whatever happens next, it is never run a second time."""
    why = {"pending": "the operator has not answered its card yet", "discarded": "the operator said no",
           "expired": "it waited too long: ask again", "used": "it was run already: ask again to run it once more",
           "failed": "its card was never shown"}

    won = False

    def change(row: dict) -> None:
        nonlocal won
        if row["state"] == "approved" and _older(row["approved"], TICKET_HOURS):
            row.update(state="expired")
        if won := row["state"] == "approved":
            row.update(state="used", used=datetime.now().isoformat(timespec="seconds"))
    row = _settle(name, str(draft_id or "").strip(), change)
    if not won:
        raise ssh.Refused(f"nothing was run: {why.get(row['state'], row['state'])}")
    return row


def said(draft: dict) -> str:
    """How it ended, for the operator."""
    return {"approved": "Approved. It runs once.", "discarded": "Not run.", "used": "It was run already.",
            "expired": "Not run: this card was too old."}.get(draft["state"], draft["state"])


def told(draft: dict) -> str:
    handle = f"SSH request {draft['id']} on {draft['label']}"
    if draft["state"] == "approved":
        return f"({handle}: approved. Call ssh_approved(id='{draft['id']}') now to run it, once.)"
    return f"({handle}: {said(draft)})"

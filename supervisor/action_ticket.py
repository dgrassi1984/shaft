"""One-use approvals for SSH and action cards, stored in the outbox, and the card's other yes: an allowance for the
same request for a while (allowances.py). Stdlib only."""
from __future__ import annotations

import contextlib
import fcntl
import re
import unicodedata
from datetime import datetime, timedelta

from . import allowances, outbox

CARD_HOURS, TICKET_HOURS = 24, 6
_GAP = re.compile(r"\S[^\S\n]{20,}\S")      # any kind of space: a no-break one pushes as far
# Letters, marks and symbols that draw nothing: Hangul fillers, the blank Braille cell, joiners, variation selectors (but
# the one emoji carry, U+FE0F, right after a symbol that has an emoji drawing).
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0e\uffa0\U000e0100-\U000e01ef]")
# The bases of emoji that are not "other symbols"; a digit, # and * only as a keycap.
_EMOJI_BASE = "\u203c\u2049\u2139\u2194\u25fb\u25fc\u25fd\u25fe\u2934\u2935\u3030\u303d"
_FLAGS = re.compile("\U0001f3f4(?:" + "|".join(
    "".join(chr(0xE0000 + ord(c)) for c in flag) for flag in ("gbeng", "gbsct", "gbwls")) + ")\U000e007f")


def _hidden_positions(text: str):
    flags = {i for m in _FLAGS.finditer(text) for i in range(m.start() + 1, m.end())}
    for i, c in enumerate(text):
        if c == "\ufe0f":
            before = text[i - 1] if i else ""
            if before and (before in _EMOJI_BASE or unicodedata.category(before) == "So"
                           or before in "0123456789#*" and text[i + 1:i + 2] == "\u20e3"):
                continue
            yield i
            continue
        if c in "\n\t" or (unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp")
                           and not _BLANK.match(c)):
            continue
        # After a virama a joiner picks the letter's shape, at the end of a word too.
        if c == "\ufe0e" and i and unicodedata.category(text[i - 1]) == "So":
            continue    # asks for a symbol's plain drawing, as in ↩︎
        if c in "\u200c\u200d" and i and unicodedata.combining(text[i - 1]) == 9:
            continue
        if c in "\u200c\u200d" and 0 < i < len(text) - 1:
            left, right = text[i - 1], text[i + 1]
            if c == "\u200d" and (unicodedata.category(right) == "So" or right == "\u2194") and (
                    unicodedata.category(left) == "So" or "\U0001f3fb" <= left <= "\U0001f3ff" or left == "\ufe0f"):
                continue
            if all("\u0600" <= side <= "\u0dff" and unicodedata.category(side)[0] in "LM" for side in (left, right)):
                continue
        if i not in flags:
            yield i


def hidden(text: str) -> str | None:
    """The first character the card cannot show, accounting for joiners and flag tags."""
    i = next(_hidden_positions(text), None)
    return text[i] if i is not None else None


def map_hidden(text: str, replace) -> str:
    """Replace invisible characters using their original context."""
    parts, start = [], 0
    for i in _hidden_positions(text):
        parts.extend((text[start:i], replace(text[i])))
        start = i + 1
    return "".join([*parts, text[start:]])


def reveal(text: str) -> str:
    """Spell out invisible characters in text that someone else wrote."""
    return map_hidden(text, lambda c: f"[U+{ord(c):04X}]")


def lines(text: str) -> str:
    """`text` with its line ends as the card, and what is sent, have them."""
    return text.replace("\r\n", "\n")


def check_hidden(text: str, what: str, *, refused=ValueError) -> str:
    if c := hidden(text):
        raise refused(f"{what} has a character that does not show (U+{ord(c):04X})")
    return text


def visible(text: str, what: str, *, refused=outbox.Refused) -> str:
    """`text` if a card shows all of it as it is: nothing invisible or pushed out of sight."""
    check_hidden(text, what, refused=refused)
    if _GAP.search(text):
        raise refused(f"{what} has a long gap inside a line, which would push the rest out of sight on the card")
    return text


def block(text: str) -> str:
    """`text` as a fenced block: every client shows it as written. The apps and the web wrap a `literal` one."""
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall("`+", text)), default=0))
    longest = max(len(line) for line in text.split("\n"))
    return f"{fence}literal\n{text}\n{fence}" + (f"\nIts longest line has {longest} characters: check that you see it to the end."
                                         if longest > 100 else "")


def plain(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>&!~|#:])", r"\\\1", text)


def repeatable(accept: str, decline: str) -> tuple[dict, dict, str]:
    """A card that can also allow the same request for a while: (its choices, its terms, what the card says of them)."""
    terms = allowances.terms()
    allow = f"Allow for {terms['days']} days"
    return ({"options": [{"label": accept}, {"label": decline}, {"label": allow}]}, terms,
            f"\n\n**{allow}** runs exactly this without asking, at most {terms['uses']} times. You can stop it in "
            "Settings, Access, Allowed without asking.")


def choice(draft: dict, picked) -> str:
    """What the card's answer means. The terms are the draft's own: a card without them has two options."""
    return "run" if picked == [0] else "allow" if picked == [2] and draft.get("allow") else "decline"


def show(broker, app: str, conversation: str, label: str, job: dict, text: str, choices: dict,
         allow: dict | None = None) -> dict:
    """Store the job and deliver its card, with the job already discoverable when the notification fires."""
    draft = broker._outbox_new(app, conversation=conversation, label=label, text="", job=job)
    if allow:
        broker._outbox_update(draft["id"], allow=allow)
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
        if row["state"] in ("pending", "allowed"):   # allowed: an earlier Allow that was not kept as the answer
            allowances.end_draft(name, draft_id)
            if _older(row["created"], CARD_HOURS):
                row.update(state="expired")
            else:
                row.update(state="approved", approved=at)
    return _settle(app, name, draft_id, change)


def cannot_allow(name: str, draft: dict) -> str:
    """Why this card can no longer allow its request for a while, or "": the access it had may be gone since."""
    from . import actions, core, ssh
    tool, where = draft["job"].get("tool") or ("ssh_run" if draft["job"]["kind"] == "run" else "ssh_copy"), draft["conversation"]
    if draft["app"] == "ssh":
        granted = any(g["id"] == where and g["host_key"] == draft["job"]["host_key"] for g in ssh.hosts(name))
    else:
        granted = any(g["id"] == where for g in core.shortcut_grants(name))
    if not granted:
        return "Not allowed: the access this needs changed since the card was shown."
    if actions.status(name)["classes"][actions.classify(tool, {})] == "refused":
        return "Not allowed: you marked an action as going too far, and these actions are refused until you restore them."
    return ""


def allow(app: str, name: str, draft_id: str, at: str) -> dict:
    """The same request may run without a card for the card's terms. A crash before the answer is kept leaves the card
    open with this in force: any other answer to it ends it (approve, decline)."""
    def change(row: dict) -> None:
        if row["state"] == "pending":
            if _older(row["created"], CARD_HOURS):
                row.update(state="expired")
            else:
                allowances.create(name, row)
                row.update(state="allowed", approved=at)
    return _settle(app, name, draft_id, change)


def decline(app: str, name: str, draft_id: str, at: str) -> dict:
    """Not run, an approval not used yet included."""
    def change(row: dict) -> None:
        if row["state"] in ("pending", "approved", "allowed"):
            allowances.end_draft(name, draft_id)
            row.update(state="discarded", discarded=at)
    return _settle(app, name, draft_id, change)


def take_back(app: str, name: str, draft_id: str) -> dict:
    """The answer did not reach the instance and the card is open again: so is its approval, unless it was used."""
    def change(row: dict) -> None:
        if row["state"] == "allowed":
            allowances.end_draft(name, draft_id)
        if row["state"] in ("approved", "allowed"):
            row.update(state="pending", approved=None)
    return _settle(app, name, draft_id, change)


def give_back(app: str, name: str, draft_id: str) -> None:
    """The claimed request certainly did not start: its approval stands as it was."""
    def change(row: dict) -> None:
        if row["state"] == "used":
            row.update(state="approved", used=None)
    _settle(app, name, draft_id, change)


def claim(app: str, name: str, draft_id, *, refused=outbox.Refused) -> dict:
    """The approved request, now `used`: whatever happens next, it is never run a second time. An allowed one takes a
    use of its allowance instead, for as long as that lasts."""
    why = {"pending": "the operator has not answered its card yet", "discarded": "the operator said no",
           "expired": "it waited too long: ask again",
           "used": ("it was run already: ask again to run it once more" if app == "ssh"
                    else "this approval was already used: ask again"),
           "failed": "its card was never shown", "allowed": "the operator's permission to repeat it is over: ask again"}

    won = False

    def change(row: dict) -> None:
        nonlocal won
        if row["state"] == "approved" and _older(row["approved"], TICKET_HOURS):
            row.update(state="expired")
        if won := row["state"] == "approved":
            row.update(state="used", used=datetime.now().isoformat(timespec="seconds"))
    row = _settle(app, name, str(draft_id or "").strip(), change)
    if row["state"] == "allowed":
        won = allowances.take(name, app, row["conversation"], row["job"]) is not None
    if not won:
        raise refused(f"nothing was run: {why.get(row['state'], row['state'])}")
    return row


def said(draft: dict) -> str:
    """How it ended, for the operator."""
    if draft["state"] == "used" and draft.get("app") == "confirm":
        return "This approval was already used."
    if draft["state"] == "allowed":
        return (f"Allowed: exactly this may run without asking for {draft['allow']['days']} days, at most "
                f"{draft['allow']['uses']} times.")
    return {"approved": "Approved. It runs once.", "discarded": "Not run.", "used": "It was run already.",
            "expired": "Not run: this card was too old."}.get(draft["state"], draft["state"])

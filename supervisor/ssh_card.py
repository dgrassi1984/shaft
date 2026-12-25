"""A command, or a file copy, an instance wants to run on one of its SSH hosts, on a card. Stdlib only.

Used for a host in `ask`. The operator's Run is a ticket for exactly what the card shows, once, on that host with that
host key: the instance then redeems it with ssh_approved (broker), so its output comes to the instance's own run. The
card's Allow lets exactly the same request run without a card for a while (allowances.py).
Nothing runs from the press itself.

  propose(broker, grant, job, note)   shows the card
  claim(name, id)                     the instance redeems a ticket: once, before anything runs
  told(name, draft)                   what the instance is told after the answer

A job is {"kind": "run", "command", "input", "timeout"} or {"kind": "get"|"put", "remote", "local", "size", "sha256"}.
"""
from __future__ import annotations

from . import action_ticket, ssh
from .action_ticket import block as _block, plain as _plain, said

RUN, DECLINE = "Run", "Don't run"
ASK = "\n\nRun it?"
NOTE_MAX = 300


def visible(text: str, what: str) -> str:
    return action_ticket.visible(text, what, refused=ssh.Refused)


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
    return body + (f"\n\nWhy: {_plain(visible(note, 'note'))}" if note else "") + ASK


def propose(broker, grant: dict, job: dict, note) -> str:
    from .broker import MAX_MESSAGE_CHARS
    note = " ".join(str(note or "").split())
    if len(note) > NOTE_MAX:
        raise ssh.Refused(f"note is at most {NOTE_MAX} characters: why you want it")
    choices, terms, about = action_ticket.repeatable(RUN, DECLINE)
    text = card_text(grant, job, note).removesuffix(ASK) + about + ASK
    if len(text) > MAX_MESSAGE_CHARS:       # the card is cut there: nothing may run that it does not show
        raise ssh.Refused("this is too long for one card: make the command shorter, or copy a script there first")
    draft = action_ticket.show(broker, "ssh", grant["id"], grant["label"], {**job, "host_key": grant["host_key"]},
                               text, choices, terms)
    return (f"request {draft['id']} is on a card in front of the operator. Nothing has run on "
            f"{grant['label']}. If he presses Run you are told: then call ssh_approved(id='{draft['id']}'), which runs it. "
            "Say it is waiting; do not ask again.")


def claim(name: str, draft_id) -> dict:
    return action_ticket.claim("ssh", name, draft_id, refused=ssh.Refused)


def told(draft: dict) -> str:
    handle = f"SSH request {draft['id']} on {draft['label']}"
    if draft["state"] == "approved":
        return f"({handle}: approved. Call ssh_approved(id='{draft['id']}') now to run it, once.)"
    if draft["state"] == "allowed":
        return (f"({handle}: {said(draft)} Call ssh_approved(id='{draft['id']}') now to run it. After that make the same "
                "call again whenever you need it: it runs at once.)")
    return f"({handle}: {said(draft)})"

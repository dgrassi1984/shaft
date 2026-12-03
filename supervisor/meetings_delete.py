"""Deleting a meeting with what was made from it.

The meeting's folder holds the recording, the uploaded chunks, the transcript and its renderings, and the speakers'
voice samples; the speaker gallery holds the voices learned in it (forgotten on request: the people stay named). Beyond
the folder, a ready meeting reached instances: its first transcript page went to the inbox of each instance watching
its account, and into the message log. Deleting the meeting takes those back too — the note from an inbox not yet read,
the read copy from memory/messages/, the page from the log — and drops the speaker-name proposals made for it.

What it cannot take back: what an instance wrote down itself, the past commits of its mind store, and pushes already
sent. The broker reads meetings live (meetings_access), so no instance reaches the transcript once the folder is gone.
"""
from __future__ import annotations

import re

from . import core, meeting_proposals, meetings, messages, speakers

DELETED_TEXT = "[Meeting {id} was deleted by the operator: its transcript is gone.]"


def _watch_note(meeting_id: str) -> str:
    return f"-from-supervisor-{meeting_id}-watch.md"      # watch.meeting_ready's inbox file name ends so


def delete(meeting_id: str, *, forget_voices: bool = False) -> dict:
    """Delete the meeting, then what reached instances. Each later step is best effort: the meeting is gone once the
    first returns, and a step that fails is logged, never undoes it. A meeting already gone still has those steps run,
    then meetings.Missing: a delete repeated after one that stopped half way finishes it."""
    try:
        (speakers.delete_meeting if forget_voices else meetings.delete)(meeting_id)
    except meetings.Missing:
        if re.fullmatch(meetings.ID, meeting_id or ""):
            _take_back(meeting_id)
        raise
    return {"id": meeting_id, "deleted": True, **_take_back(meeting_id)}


def _take_back(meeting_id: str) -> dict:
    out = {"notes_recalled": 0, "log_rows_blanked": 0, "proposals_dropped": 0}
    suffix = _watch_note(meeting_id)
    try:
        names = core.instance_names()
    except OSError as e:
        core.log(f"meetings: {meeting_id}: could not list the instances ({type(e).__name__}: {e})")
        names = []
    for name in names:
        try:
            root = core.instance_root(name)
            for folder in ("inbox", "memory/messages"):
                for file in core.list_beneath(root, folder):
                    if file.endswith(suffix) and core.unlink_beneath(root, f"{folder}/{file}"):
                        out["notes_recalled"] += 1
        except (Exception, SystemExit) as e:
            core.log(f"meetings: {meeting_id}: could not recall {name}'s note ({type(e).__name__}: {e})")
    try:
        out["log_rows_blanked"] = messages.blank(
            lambda row: row.get("kind") == "watch" and str(row.get("file", "")).endswith(suffix),
            DELETED_TEXT.format(id=meeting_id))
    except OSError as e:
        core.log(f"meetings: {meeting_id}: could not blank the message log ({type(e).__name__}: {e})")
    try:
        out["proposals_dropped"] = meeting_proposals.drop(meeting_id)
    except OSError as e:
        core.log(f"meetings: {meeting_id}: could not drop its speaker proposals ({type(e).__name__}: {e})")
    core.log(f"meetings: took back what {meeting_id} left: {out['notes_recalled']} instance notes recalled, "
             f"{out['log_rows_blanked']} log rows blanked, {out['proposals_dropped']} speaker proposals dropped")
    return out

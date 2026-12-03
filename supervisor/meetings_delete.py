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

from . import core, meeting_proposals, meetings, messages, speakers

DELETED_TEXT = "[Meeting {id} was deleted by the operator: its transcript is gone.]"


def _watch_note(meeting_id: str) -> str:
    return f"-from-supervisor-{meeting_id}-watch.md"      # watch.meeting_ready's inbox file name ends so


def delete(meeting_id: str, *, forget_voices: bool = False) -> dict:
    """Delete the meeting (meetings.Missing when there is none), then what reached instances. Each later step is best
    effort: the meeting is gone once the first returns, and a step that fails is logged, never undoes it."""
    (speakers.delete_meeting if forget_voices else meetings.delete)(meeting_id)
    out = {"id": meeting_id, "deleted": True, "notes_recalled": 0, "log_rows_blanked": 0, "proposals_dropped": 0}
    suffix = _watch_note(meeting_id)
    for name in core.instance_names():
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
    core.log(f"meetings: deleted {meeting_id}{' and the voices learned in it' if forget_voices else ''}; "
             f"{out['notes_recalled']} instance notes recalled, {out['log_rows_blanked']} log rows blanked, "
             f"{out['proposals_dropped']} speaker proposals dropped")
    return out

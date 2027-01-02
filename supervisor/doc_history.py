"""Earlier versions of an instance's documents (notes/docs/), kept by the supervisor beside the files.

The operator's saves are recorded as they are written (docs.write, docs.remove). An instance writes its files without the
supervisor, so its versions are recorded when they are seen: at the start and end of a reply and of a cycle, and when a
document is shown. What it wrote and replaced between two of those is not kept.

A version is {id, sha, at, by, bytes, added, removed}: `id` grows by one, `by` is "operator" or the instance's name,
`sha` is "none" for a deletion. Keeping history never fails the save, reply or cycle that calls it.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import core, docs
from .deck_history import _index, _write

COUNT_S = 1        # telling which lines a version changed may take this long

MAX_VERSIONS = 100                 # a document
MAX_BYTES = 20_000_000             # a document, its versions' text together
GONE_DAYS = 90                     # how long a deleted document's versions stay
NOTICE_CHARS = 8000                # what a cycle is told of the operator's edits, at most
_seen: dict[str, tuple] = {}       # index file -> (its stamp, its last sha): a document is read again only when it moved


def _root(name: str):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise docs.Refused("invalid instance name")
    return core.SUP_DIR / "web" / "doc-history" / name


def _folder(name: str, rel: str):
    return _root(name) / hashlib.sha256(rel.encode()).hexdigest()[:24]


def lock(name: str, rel: str):
    """Held around an operator's write and its recording, so an observation never lands between the two."""
    return core.config_lock(_folder(name, rel))


def _last_sha(folder) -> str | None:
    path = folder / "index.jsonl"
    try:
        st = path.stat()
    except OSError:
        return None
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
    if (hit := _seen.get(str(path))) and hit[0] == stamp:
        return hit[1]
    rows = _index(folder)
    last = rows[-1]["sha"] if rows else None
    _seen[str(path)] = (stamp, last)
    return last


def _text(folder, row: dict | None) -> str | None:
    if row is None or row["sha"] == "none":
        return None
    return (folder / "blobs" / row["sha"]).read_bytes().decode(errors="replace")


def _counts(old: str | None, new: str | None) -> tuple[int, int]:
    """Lines added and removed. Where telling takes long, those that one text has more of: a version never waits for it."""
    a, b = (old or "").splitlines(), (new or "").splitlines()
    try:
        changed = [o for o in docs.changes(a, b, time.monotonic() + COUNT_S) if o[0] != "equal"]
    except docs.TooMuch:
        there, here = Counter(a), Counter(b)
        return (here - there).total(), (there - here).total()
    return sum(o[4] - o[3] for o in changed), sum(o[2] - o[1] for o in changed)


def record(name: str, rel: str, text: str | bytes | None, sha: str, by: str) -> None:
    """Add a version unless it is the last one already. The caller holds lock()."""
    record_all(name, rel, [(text, sha, by)])


def record_all(name: str, rel: str, new: list[tuple[str | bytes | None, str, str]], marks: tuple[dict, ...] = ({},)) -> None:
    """Add these versions, (text, sha, by), in one write of the index: all of them or none. `marks`, of each: what doc_lead
    keeps with a version of a leading document. "apart": it did not come from the instance's copy; "alone": it is a text as
    it was written, and the next version is what the document became; "job" and "run": the job that published it, and in which run; "took": the
    suggestions whose acceptance it is, and those of versions dropped before it, as many as "inherited"; "accepted": the operator took a job's text,
    and these new lines in it are not the job's (doc_lead._yours); "said": what was kept so with the versions dropped."""
    folder = _folder(name, rel)
    if len(new) == 1 and _last_sha(folder) == new[0][1]:
        return
    rows, same = _index(folder), True
    try:
        before = _text(folder, rows[-1] if rows else None)
    except FileNotFoundError:                         # lost: that costs its line counts, never the version after it
        before = None
    for (text, sha, by), mark in zip(new, marks, strict=True):
        data = text.encode() if isinstance(text, str) else text  # an instance's file may hold bytes that are no text
        text = None if data is None else data.decode(errors="replace")
        if sha == (rows[-1]["sha"] if rows else "none"):
            continue
        same = False
        added, removed = _counts(before, text)
        if text is not None and not (folder / "blobs" / sha).exists():
            _write(folder / "blobs" / sha, data)
        rows.append({"id": rows[-1]["id"] + 1 if rows else 1, "sha": sha, "path": rel, "by": by,
                     "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "bytes": len(data or b""), "added": added, "removed": removed, **mark})
        before = text
    if same:
        return
    # Comments are followed through the versions later (doc_comments.follow, which then calls trim): until then the ones
    # past the bound stay, up to as many again, so that nobody waits here and no place is lost
    kept = _bounded(rows, 2 if _commented(name, rel) else 1)
    _keep(folder, kept if len(kept) == len(rows) or _archived(name, rel) else rows)


def _archived(name: str, rel: str) -> bool:
    """Before versions are dropped: the archive has those of a document it keeps. Until it does, they stay."""
    from . import archive
    return archive.may_drop(name, rel)


def _bounded(rows: list[dict], times: int = 1) -> list[dict]:
    kept = rows[-MAX_VERSIONS * times:]
    while len(kept) > 1 and sum({r["sha"]: r["bytes"] for r in kept}.values()) > MAX_BYTES * times:
        kept = kept[1:]
    # Which suggestions are in stays known for good, or one whose answer was lost in a stop could be taken twice
    dropped = rows[:len(rows) - len(kept)]
    if took := [key for r in dropped for key in r.get("took", ())]:
        kept = [{**kept[0], "took": took + kept[0].get("took", []), "inherited": len(took)}, *kept[1:]]
    if said := _said(dropped):
        kept = [{**kept[0], "said": said}, *kept[1:]]
    return kept


def _said(rows: list[dict]) -> dict[str, dict]:
    """{id: marks} of these versions and of those dropped before them: the archive has their texts, not whose the lines are."""
    said = {k: v for r in rows for k, v in r.get("said", {}).items()}
    for r in rows:
        marks = {k: r[k] for k in ("alone", "accepted") if k in r}
        if len(r.get("took", ())) > r.get("inherited", 0):
            marks["took"] = ["one"]
        if marks:
            said[str(r["id"])] = marks
    return said


def _keep(folder, rows: list[dict]) -> None:
    _write(folder / "index.jsonl", b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in rows))
    kept = {r["sha"] for r in rows}
    for blob in (folder / "blobs").glob("*"):
        if blob.name not in kept:
            blob.unlink(missing_ok=True)


def _commented(name: str, rel: str) -> bool:
    from . import doc_comments
    try:
        return doc_comments.placed(name, rel)
    except (Exception, SystemExit) as e:              # noqa: BLE001: comments that cannot be read never cost the version
        _log(f"{name}: could not read the comments on {docs.DIR}/{rel}: {type(e).__name__}: {e}")
        return True


def trim(name: str, rel: str, last: int) -> None:
    """Drop the versions past the bound, now that the comments are followed to the version `last`. A later one waits for
    its own following."""
    folder = _folder(name, rel)
    rows = _index(folder)
    if len(_bounded(rows)) == len(rows):
        return
    with lock(name, rel):
        rows = _index(folder)
        if rows and rows[-1]["id"] == last and _archived(name, rel):
            _keep(folder, _bounded(rows))


def rows(name: str, rel: str) -> list[dict]:
    """The versions kept, the oldest first. No lock: the index is replaced whole."""
    return _index(_folder(name, rel))


def text(name: str, rel: str, sha: str) -> str:
    return (_folder(name, rel) / "blobs" / sha).read_bytes().decode(errors="replace")


def blob(name: str, rel: str, sha: str) -> bytes:
    return (_folder(name, rel) / "blobs" / sha).read_bytes()


def mend(name: str, rel: str, sha: str, data: bytes) -> None:
    """Put back what a version holds, which was lost or damaged here."""
    _write(_folder(name, rel) / "blobs" / sha, data)


def holds(name: str, rel: str, sha: str) -> bool:
    """Whether this text is a version that can be read here."""
    try:
        return any(r["sha"] == sha for r in rows(name, rel)) and docs.sha(blob(name, rel, sha)) == sha
    except OSError:
        return False


def record_best_effort(name: str, rel: str, text: str | bytes | None, sha: str, by: str) -> None:
    try:
        record(name, rel, text, sha, by)
    except (OSError, ValueError, KeyError, docs.Refused) as e:
        _log(f"{name}: could not keep a version of {docs.DIR}/{rel}: {type(e).__name__}: {e}")


def follow_comments(name: str, rel: str) -> None:
    """After a version was recorded, and never under lock(): its comments, without holding the caller up."""
    from . import doc_comments
    try:
        doc_comments.follow_soon(name, rel)
    except (Exception, SystemExit) as e:              # noqa: BLE001: a comment's place never costs the version
        _log(f"{name}: could not follow the comments on {docs.DIR}/{rel}: {type(e).__name__}: {e}")


def _log(message: str) -> None:
    try:
        core.log(message)
    except OSError:
        pass


def observe(name: str, shas: dict[str, str]) -> None:
    """Record the documents that moved since their last version, as the instance's; `shas`: docs.snapshot's. Not one that
    the archive leads: what its copy holds is a version only once it is settled (doc_lead)."""
    from . import doc_lead
    leading = doc_lead.leading(name)
    for rel, sha in shas.items():
        try:
            if rel in leading or sha == "too-big" or _last_sha(_folder(name, rel)) == sha:
                continue
            with lock(name, rel):
                text, now = docs.read_bytes(name, rel)       # under the lock: never an operator's save taken for the instance's
                if text is not None:
                    record(name, rel, text, now, name)
            follow_comments(name, rel)
        except (OSError, ValueError, KeyError, docs.Refused) as e:
            _log(f"{name}: could not keep a version of {docs.DIR}/{rel}: {type(e).__name__}: {e}")


def versions(name: str, path: str) -> list[dict]:
    """A document's versions, the newest first: the first is what it holds now."""
    rel = docs._rel(path)
    text, sha = docs.read(name, rel)
    if text is not None:
        observe(name, {rel: sha})
    with lock(name, rel):
        rows = _index(_folder(name, rel))
    return [{k: r[k] for k in ("id", "sha", "at", "by", "bytes", "added", "removed")}
            for r in reversed(rows) if r["sha"] != "none"]


def version(name: str, path: str, vid: int) -> dict:
    """One version: its text and `changes`, the unified diff from the version before it."""
    rel = docs._rel(path)
    folder = _folder(name, rel)
    with lock(name, rel):
        rows = _index(folder)
        at = next((i for i, r in enumerate(rows) if r["id"] == vid and r["sha"] != "none"), None)
        if at is None:
            raise docs.Refused("that version is no longer kept")
        text, before = _text(folder, rows[at]), _text(folder, rows[at - 1]) if at else None
    return {**{k: rows[at][k] for k in ("id", "sha", "at", "by", "bytes", "added", "removed")},
            "path": rel, "text": text, "changes": changes(before, text), "first": before is None}


def changes(before: str | None, text: str) -> str:
    return "" if before is None else "\n".join(difflib.unified_diff(
        before.splitlines(), text.splitlines(), "before", "this version", lineterm="", n=2))


# -- what a cycle is told ---------------------------------------------------------------------------------------------
def _told(folder) -> int:
    try:
        return int((folder / "told").read_text())
    except (OSError, ValueError):
        return 0


def _untold(folder) -> tuple[list[tuple[str, str | None, str | None]], int]:
    """The operator's edits since the last cycle was told, [(path, before, after)], saves in a row folded into one;
    and the id to remember once they are told."""
    rows, told = _index(folder), _told(folder)
    out, start = [], None
    for i, row in enumerate(rows):
        if row["id"] > told and row["by"] == "operator":
            start = i if start is None else start
            if i + 1 == len(rows) or rows[i + 1]["by"] != "operator":
                old, new = _text(folder, rows[start - 1]) if start else None, _text(folder, row)
                if old != new:
                    out.append((row["path"], old, new))
                start = None
        else:
            start = None
    return out, rows[-1]["id"] if rows else told


def deliver_cycle(name: str, root) -> None:
    """The operator's edits to documents, in the inbox before a live cycle reads it: a chat may have heard of them, the
    cycle has not. One note for all of them; they count as told only once it is written."""
    from .web_chat import edit_diff
    try:
        if not _root(name).is_dir():
            return
        blocks, marks, room, cut = [], [], NOTICE_CHARS, []
        for folder in sorted(p for p in _root(name).iterdir() if p.is_dir()):
            if not (rows := _index(folder)) or rows[-1]["id"] <= _told(folder):
                continue
            edits, last = _untold(folder)
            marks.append((folder, last))
            for rel, old, new in edits:
                block = edit_diff(rel, old, new)
                if len(block) > room:
                    cut.append(f"{docs.DIR}/{rel}")
                    continue
                blocks.append(block)
                room -= len(block)
        if cut:
            blocks.append("[The operator also edited these, too much to show here; read them, one on each line:\n"
                          + "\n".join(dict.fromkeys(cut)) + "\n]")
        if blocks:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            text = ("From: supervisor\n\nThe operator edited your documents since your last cycle. You may have heard of it "
                    "in a conversation. Keep these changes unless they ask otherwise.\n\n" + "\n\n".join(blocks) + "\n")
            core.safe_write_bytes(root, f"inbox/{stamp}-from-supervisor-documents.md", text.encode(), exclusive=True)
        for folder, last in marks:
            _write(folder / "told", str(last).encode())
        _prune(name)
    except (OSError, ValueError, KeyError, docs.Refused, core.UnsafePath) as e:
        _log(f"{name}: could not tell the cycle of the operator's document edits: {type(e).__name__}: {e}")


def _prune(name: str) -> None:
    """Note a document the instance deleted or moved, and forget one gone for GONE_DAYS."""
    there = docs.snapshot(name)
    if not there and not (core.instance_root(name) / docs.DIR).is_dir():
        return                                        # the folder cannot be read now: nothing is known to be gone
    cutoff = datetime.now(timezone.utc) - timedelta(days=GONE_DAYS)
    for folder in _root(name).iterdir():
        rows = _index(folder) if folder.is_dir() else []
        if not rows or (rel := rows[-1]["path"]) in there:
            continue
        with lock(name, rel):                          # read again under it: the operator may have just made it anew
            rows = _index(folder)
            if not rows or docs._path(name, rel).exists():
                continue
            if rows[-1]["sha"] != "none":
                record(name, rel, None, "none", name)
            elif datetime.fromisoformat(rows[-1]["at"]) < cutoff and _archived(name, rel):
                shutil.rmtree(folder, ignore_errors=True)
        follow_comments(name, rel)

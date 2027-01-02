"""Documents whose version in the archive is the one that counts: the file in notes/docs/ is the instance's copy of it.

Nothing leads until the operator says so (lead), and release gives the document back to its file. Only a text accepted
here enters a leading document's history (doc_history), from where the archive takes it as it takes any other.

A writer is a run or a reply. Each holds a lock on a file of its own, in which it says what every copy was when it began:
a file that nobody holds is a writer that was killed. At a writer's end its changes are settled: a version, a version
merged with what was written beside it meanwhile, or a proposal, which waits for the operator. Nothing is dropped. Where a
text came from is a version's number, never only its words: the operator may have gone back to words that were there before.
Beside
other writers only what changed since it began is taken for its own. Which of two at work wrote something cannot be told,
so a text of one that fails later may be a version by then; it never undoes an edit of the operator's.

A job writes no copy: what it publishes comes here by itself (publish), and is brought together with the document from the
job's own last text that counted, which is kept. So it never meets a draft in the copy, and never undoes an edit. That holds
only for a run that could read nothing from before that text counted: what the document was when each run began is kept
too (job_begins), as numbers, never as times. A text of any other run waits, whatever its words.

Locks, in this order: runner.run_lock (only to lead) -> doc_comments.decision_lock -> _state (one per instance) -> the
comments' store -> doc_history.lock -> the archive's own."""
from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
import time
from bisect import bisect_left
from collections import Counter
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime, timezone
from pathlib import Path

from . import archive, core, doc_history, docs

FRESH_S = 2        # a copy changed this recently may be half written, while a writer is at work
ASIDE_S = 86400    # a file that was the copy is kept this long: a process that outlives its reply may have it open
MERGE_VERSIONS = 400           # a text from before more versions than these waits
MERGE_S = 10       # bringing a text together with what was written since may take this long: past it, the text waits
UNKNOWN = -1       # the number of a version older than any
CALM_S = 120       # a change that no writer explains is settled once its file was left alone for this long


# Why a text waits for the operator: the apps say it in their own language by its key
WHY = {
    "conflict": "it and another change made meanwhile touch the same words",
    "costly": "comparing it with what was written meanwhile takes too long",
    "long": "it is over 256 KB",
    "long_together": "together with what was written meanwhile it is over 256 KB",
    "empty": "it is empty",
    "not_text": "it is not valid UTF-8 text",
    "older": "it is an older version, from before what is there now",
    "alone": "it was changed while nothing of the instance was running",
    "stopped": "what was writing it was stopped before its end",
    "late": "it was written just as the copy was replaced",
    "deleted": "the operator deleted the document meanwhile",
    "restored": "a backup was put back before it was settled",
    "unwritten": "a backup was put back, and its file could not be written: this was its last version",
    "asks": "another instance, which may only propose, wrote it",
    "follows": "another instance wrote it, and this document follows its own instance's file",
    "yours": "it would take away a line of the operator's, or bring back one they took away",
    "before": "the scheduled job that wrote it may have read the document as it was before",
    "first": "a scheduled job wrote it without the document as it is: what it wrote before is not known",
}


GONE = "that text no longer waits"
KINDS = "proposals", "aside", "jobs"                             # where texts of a document are kept beside its history


class Unsettled(docs.Refused):
    """The copy holds something that is not settled yet."""


class Changed(docs.Refused):
    """The document is not what the operator was looking at any more."""


class Damaged(docs.Refused):
    """The version that counts cannot be read anywhere."""


# -- what is kept -----------------------------------------------------------------------------------------------------
def _folder(kind: str, gen: str) -> Path:
    return archive._root() / kind / gen


def _file(gen: str) -> Path:
    return archive._root() / "leading" / f"{gen}.json"


def _load(gen: str) -> dict[str, dict]:
    """{path: {"doc", "era": this time that it leads, "base" and "n": digest and number of the version its copy was last
    made from, "target": those of the one being written to it, or None, "starts": those of the versions that writers who
    are gone began from, while what they wrote is not settled}}"""
    try:
        return json.loads(_file(gen).read_text())
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise Unsettled(f"which documents the archive leads cannot be read ({_file(gen)}: {e})") from e


def _save_json(path: Path, value) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    try:
        with open(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            json.dump(value, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        archive._sync_folder(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


_held = threading.local()


@contextmanager
def _state(name: str):
    """(generation, its leading documents), to change only in here; what changed is saved by _save_json. Within another of
    the same thread it is that one."""
    mine = _held.__dict__.setdefault("states", {})
    while True:
        gen = archive.generation(name)
        if (key := gen or f"none-{name}") in mine:
            yield gen, mine[key]
            return
        with core.config_lock(_file(key)):
            if archive.generation(name) != gen:                  # deleted, or made again, while this waited
                continue
            mine[key] = _load(gen) if gen else {}
            try:
                yield gen, mine[key]
            finally:
                del mine[key]
            return


@contextmanager
def steady(name: str):
    """No document begins to lead, or ends, for as long as this lasts."""
    with _state(name) if archive.generation(name) else nullcontext():
        yield


def leading(name: str) -> dict[str, dict]:
    """The instance's leading documents by path; none for an instance the archive does not know."""
    gen = archive.generation(name)
    return _load(gen) if gen else {}


# -- the copy and the head --------------------------------------------------------------------------------------------
def _copy(name: str, rel: str) -> bytes | None:
    """What the file holds, None when it is not there. core.TooBig past what may be read at all."""
    return docs.raw_copy(name, rel)


def head(name: str, rel: str) -> tuple[str, bytes]:
    """(sha, bytes) of the version that counts: from its history, else from the archive, else from a copy that is it, and
    then its history has it again."""
    row = next((r for r in reversed(doc_history.rows(name, rel)) if r["sha"] != "none"), None)
    if row is None:
        raise Damaged(f"{docs.DIR}/{rel} has no version in its history: give it back to its file, or restore a backup")
    sha = row["sha"]
    for n, read in enumerate((lambda: doc_history.blob(name, rel, sha), lambda: archive.blob(sha), lambda: _copy(name, rel))):
        try:
            if (data := read()) is not None and docs.sha(data) == sha:
                if n:
                    with suppress(OSError):
                        doc_history.mend(name, rel, sha, data)
                return sha, data
        except (docs.Refused, archive.Refused, OSError, ValueError):
            continue
    raise Damaged(f"the last version of {docs.DIR}/{rel} is damaged")


def _top(name: str, rel: str) -> dict:
    """{"base", "n"}: digest and number of the version that counts. The caller holds doc_history.lock."""
    row = next(r for r in reversed(doc_history.rows(name, rel)) if r["sha"] != "none")
    return {"base": row["sha"], "n": row["id"]}


def _level_state(one: dict, top: dict) -> dict:
    """What is kept of a document whose copy is this version."""
    return {"doc": one["doc"], "era": one["era"], **top, "target": None}


_SWAP, _EXCL = 2, 4                # renameatx_np's RENAME_SWAP and RENAME_EXCL


def _renamed(source: Path | str, fd: int, base: str, how: int, source_fd: int = -2) -> bool:
    """macOS's own rename, in one step: change places (_SWAP), or only where nothing is (_EXCL)."""
    if ctypes.CDLL(None, use_errno=True).renameatx_np(
            source_fd, os.fsencode(source), fd, os.fsencode(base), ctypes.c_uint(how)) == 0:
        return True
    if (e := ctypes.get_errno()) in (errno.ENOENT, errno.EEXIST):
        return False
    raise OSError(e, os.strerror(e), base)


def _parent(name: str, rel: str) -> int:
    root, path = core.instance_root(name), Path(docs.DIR, rel)
    try:
        core.safe_mkdir(root, str(path.parent))
        return core.open_beneath(root, path.parent.parts, os.O_RDONLY | os.O_DIRECTORY)
    except core.UnsafePath as e:                                 # a folder on the way is a link
        raise docs.Refused(f"{path}: {e}") from None


def _beside(rel: str) -> str:
    """A name of its own, in the same folder, for what stood in the place of a document."""
    return f"set-aside-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}{Path(rel).suffix}"


def put_in_place(fd: int, tmp: str, rel: str, known) -> str | None:
    """The file `tmp` of the folder `fd` takes the place of rel there, in one step. What stood there goes only when
    `known(its digest)`: otherwise it stays beside it, under the name given back."""
    base = Path(rel).name
    for _ in range(5):
        if _renamed(tmp, fd, base, _SWAP, fd):
            return keep_unknown(fd, tmp, rel, known)
        if _renamed(tmp, fd, base, _EXCL, fd):                   # nothing stood there, and nothing came meanwhile
            return None
    os.unlink(tmp, dir_fd=fd)
    raise docs.Refused(f"{docs.DIR}/{rel} comes and goes: try again in a moment")


def _out_of_the_way(fd: int, file: str, rel: str) -> str:
    """Out of the way of rel, over nothing: the name it has now."""
    while not _renamed(file, fd, to := _beside(rel), _EXCL, fd):
        os.stat(file, dir_fd=fd, follow_symlinks=False)          # it is there, so the name was taken: another one
    return to


def keep_unknown(fd: int, file: str, rel: str, known) -> str | None:
    """What stood in the place of rel, or may have: removed only once it was read and is known."""
    sha = None
    try:
        with open(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        drop = known(sha)
    except Exception as e:                                       # noqa: BLE001: whatever it is, the text stays
        drop = sha is None and getattr(e, "errno", None) == errno.ELOOP      # a link holds no text
    if drop:
        os.unlink(file, dir_fd=fd)
        return None
    return _out_of_the_way(fd, file, rel)


def _clear(name: str, rel: str) -> None:
    """A folder, a link or a file too big to read in the place of the copy goes beside it, under a name of its own. Never
    while a writer is at work, which may be making it."""
    fd, base = _parent(name, rel), Path(rel).name
    try:
        try:
            st = os.stat(base, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if stat.S_ISREG(st.st_mode) and st.st_size <= core.FILE_READ_MAX_MB * 2**20:
            return
        to = _out_of_the_way(fd, base, rel)
        core.log(f"archive: {name}/{docs.DIR}/{rel} was no document that can be read: what stood there is {to} now")
    finally:
        os.close(fd)


def _aside(gen: str, rel: str, doc: str, *known: str) -> Path:
    """Where a file that was the copy goes, and what it is expected to hold."""
    path = _folder("aside", gen) / f"{secrets.token_hex(8)}.text"
    _save_json(path.with_suffix(".json"), {"path": rel, "doc": doc, "known": known, "since": time.time()})
    return path


def _replace(name: str, gen: str, rel: str, doc: str, data: bytes, expect: str) -> bool:
    """Put these bytes in the place of the copy, whole or not at all, if it is still `expect` ("none": not there). The
    two files change places, so what was there is never gone: a writer may have changed it since, or still have it open."""
    fd, base = _parent(name, rel), Path(rel).name
    try:
        path = _aside(gen, rel, doc, expect, docs.sha(data))
        with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        now = _copy(name, rel)
        if (docs.sha(now) if now is not None else "none") != expect:
            return False
        done = expect != "none" and _renamed(path, fd, base, _SWAP) or _renamed(path, fd, base, _EXCL)
        os.fsync(fd)
        return done
    finally:
        os.close(fd)


def _look_aside(name: str, gen: str, live: bool) -> None:
    """What a writer wrote into a file that was no longer the copy waits for the operator."""
    if live:
        return
    for path in sorted(_folder("aside", gen).glob("*.json")):
        try:
            one, text = json.loads(path.read_text()), path.with_suffix(".text")
            new = _if_new(name, gen, one["path"], one["doc"], text, one["known"])
            if new:
                _save_json(path, {**one, "known": [*one["known"], new]})
            if not text.exists() or not 0 <= time.time() - one["since"] < ASIDE_S:
                text.unlink(missing_ok=True)
                path.unlink()
        except (Exception, SystemExit) as e:                     # noqa: BLE001: it stays, and costs the others nothing
            doc_history._log(f"archive: {path}: {type(e).__name__}: {e}")


def _if_new(name: str, gen: str, rel: str, doc: str, path: Path, known: list[str]) -> str | None:
    """The digest of what the file holds, when that was proposed: nobody has it yet."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return None
    rows, sha = doc_history.rows(name, rel), docs.sha(data)
    if not data.strip() or sha in known or _last(rows, sha) is not None:
        return None
    last = next((r["sha"] for r in reversed(rows) if r["sha"] != "none"), "none")
    propose(name, gen, rel, doc, data, known[0], last, "late")
    return sha


def _refresh(name: str, gen: str, state: dict, rel: str, was: str) -> bool:
    """Make the copy the head again. Said before and after in the state: a kill between the two is known for what it is."""
    _, data = head(name, rel)
    state[rel]["target"] = top = _top(name, rel)
    _save_json(_file(gen), state)
    done = _replace(name, gen, rel, state[rel]["doc"], data, was)
    if done:
        state[rel] = _level_state(state[rel], top)
    state[rel]["target"] = None
    _save_json(_file(gen), state)
    return done


def _catch_up(name: str, gen: str, state: dict, rel: str) -> None:
    """A copy that nobody has changed since it was made is the head again; any other waits for its writer's end."""
    try:
        now = _sha_of(_copy(name, rel))
        if now in ("none", state[rel]["base"]):
            _refresh(name, gen, state, rel, now)
    except (Exception, SystemExit) as e:                         # noqa: BLE001: the version is kept; the copy follows
        doc_history._log(f"archive: the copy of {name}/{docs.DIR}/{rel} waits: {type(e).__name__}: {e}")


def _sha_of(data: bytes | None) -> str:
    return docs.sha(data) if data is not None else "none"


# -- writers ----------------------------------------------------------------------------------------------------------
class Writer:
    """A run or a reply, which can write the instance's files: begin() before it starts, end() once it is over."""

    def __init__(self, name: str):
        self.name, self._f, self._path = name, None, None

    def begin(self) -> None:
        if not leading(self.name):
            return
        with _state(self.name) as (gen, state):
            live, dead = _writers(gen)
            if not live:                                         # what a killed one left is not this one's
                _settle(self.name, gen, state, live, dead, explained=False)
            others = [*live, *_read(dead)]
            path = _folder("writers", gen) / f"{time.time_ns()}-{secrets.token_hex(4)}.json"
            _save_json(path, {rel: {**_oldest(rel, d, others), "copy": _sha(self.name, rel)} for rel, d in state.items()})
            self._f, self._path = path.open("r+"), path
            fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def end(self, ok: bool) -> None:
        """`ok`: it came to its own end. Otherwise what it left is a proposal, as if it had been killed."""
        if self._f is None:
            return
        try:
            mine = json.loads(self._path.read_text())
            changed = [rel for rel, d in mine.items() if _sha(self.name, rel) != d["copy"]]
            if ok and any(_fresh(self.name, rel) for rel in changed):
                time.sleep(FRESH_S)                              # beside another writer it would not be settled yet
            with _state(self.name) as (gen, state):
                live, dead = _writers(gen, mine=self._path)
                ok = ok or not changed
                if _settle(self.name, gen, state, live, dead if ok else [*dead, self._path], explained=True,
                           mine=mine) and ok:
                    self._path.unlink(missing_ok=True)
        finally:
            self._f.close()
            self._f = None


def _sha(name: str, rel: str) -> str:
    try:
        return _sha_of(_copy(name, rel))
    except (Exception, SystemExit):                              # noqa: BLE001
        return "unreadable"


def _fresh(name: str, rel: str, within: float = FRESH_S) -> bool:
    try:
        return 0 <= time.time() - docs._path(name, rel).stat().st_mtime < within
    except (OSError, docs.Refused):                              # a link, a folder: it never costs the others
        return False


class _Hooked(Writer):
    """A writer as the runner holds it: what goes wrong here never costs the run. What it then changed has no
    writer, so it waits for the operator."""
    ok = True

    def begin(self) -> None:
        try:
            super().begin()
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            doc_history._log(f"archive: {self.name}: its leading documents are not watched: {type(e).__name__}: {e}")

    def end(self, ok: bool) -> None:
        try:
            super().end(ok)
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            doc_history._log(f"archive: {self.name}: its leading documents could not be settled: {type(e).__name__}: {e}")


def writer(name: str) -> Writer:
    """One that has begun."""
    w = _Hooked(name)
    w.begin()
    return w


@contextmanager
def writing(name: str):
    """A writer for as long as this lasts, unless it is ended before: left in any other way, it did not reach its end."""
    w = writer(name)
    try:
        yield w
    finally:
        w.end(False)


def _writers(gen: str, mine: Path | None = None) -> tuple[list[dict], list[Path]]:
    """(what the copies were when each writer still at work began, the files of those that were killed)."""
    live, dead = [], []
    for path in sorted(_folder("writers", gen).glob("*.json")):
        if path == mine:
            continue
        try:
            with path.open("r+") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    dead.append(path)
                except BlockingIOError:
                    live.append(json.loads(f.read()))
        except FileNotFoundError:
            continue
    return live, dead


# -- settling ---------------------------------------------------------------------------------------------------------
def _settle(name: str, gen: str, state: dict, live: list[dict], dead: list[Path], *, explained: bool,
            mine: dict | None = None, skip: set[str] = frozenset()) -> bool:
    """Bring every leading document and its copy together, not those to `skip` this time. `explained`: a writer just
    ended, and may have changed them; `mine`: what they were when it began. One document that cannot be settled never costs
    the others: its copy stays as it is, for the next time, and where that writer began is kept with it. Whether all that
    this writer began from is kept or needed no more."""
    _look_aside(name, gen, bool(live))
    failed, known, gone = bool(skip), True, _read(dead)
    for rel in [r for r in state if r not in skip]:
        try:
            with doc_history.lock(name, rel):
                new = _settle_one(name, gen, state, rel, live, gone, explained, mine or {})
            if new:
                doc_history.follow_comments(name, rel)
                archive.take(name, rel)
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            failed = True
            doc_history._log(f"archive: {name}/{docs.DIR}/{rel} could not be settled: {type(e).__name__}: {e}")
            began = mine or {}
            if not live and not explained:                       # or the next writer's end would explain what is there
                began = {rel: {"base": "unknown", "n": UNKNOWN}}
            known = _keep_start(gen, state, rel, began) and known
    if not live and not failed:                                  # all that the killed ones left is settled
        for path in dead:
            path.unlink(missing_ok=True)
    return known


def _keep_start(gen: str, state: dict, rel: str, mine: dict) -> bool:
    """Where a writer that is gone began, while what it wrote is not settled; whether that is kept."""
    if rel not in mine or (start := _start(mine[rel])) in (starts := state[rel].get("starts", [])):
        return True
    try:
        state[rel]["starts"] = [*starts, start]                  # a writer that begins now reads it here
        _save_json(_file(gen), state)
        return True
    except OSError as e:
        doc_history._log(f"archive: where the last writer of {docs.DIR}/{rel} began is not kept: {e}")
        return False


def _settle_one(name: str, gen: str, state: dict, rel: str, live: list[dict], killed: list[dict], explained: bool,
                mine: dict) -> bool:
    """Whether the document has a new version. The caller holds doc_history.lock."""
    if not live:
        _clear(name, rel)
    try:
        data = _copy(name, rel)
    except core.TooBig:                                          # its writer may make it smaller yet
        return False
    now, one = _sha_of(data), state[rel]
    try:
        sha, current = head(name, rel)
    except Damaged:
        if live or data is None or _unfit(data):
            raise
        doc_history.record(name, rel, data, now, name)           # all there is of it
        state[rel] = _level_state(one, _top(name, rel))
        _save_json(_file(gen), state)
        return True
    if one["target"] is not None:                                # killed while the copy was being replaced
        one.update(one["target"] if now == one["target"]["base"] else {}, target=None)
        _save_json(_file(gen), state)
    if now == sha:
        if one != (clean := _level_state(one, _top(name, rel))):
            state[rel] = clean
            _save_json(_file(gen), state)
        return False
    if data is None or now == one["base"]:                       # deleted, or untouched while the head moved
        _refresh(name, gen, state, rel, now)
        return False
    rows = doc_history.rows(name, rel)
    if (at := _last(rows, now)) is not None and at > (-1 if (b := _at(rows, one)) is None else b):
        _refresh(name, gen, state, rel, now)                     # killed once it was a version, before the copy was the head
        return False
    began = [_start(d[rel]) for d in [mine] if rel in d]
    changed = rel in mine and now != mine[rel]["copy"]
    if live and (killed or not changed or _fresh(name, rel)):
        # Another's, or nobody can tell whose, or perhaps half written: settled once the others are done. This writer's
        # start is kept for then, or an edit of the operator's since would be taken for one it had seen.
        if changed:
            _keep_start(gen, state, rel, mine)
        return False
    starts = [*one.get("starts", []), *(_start(d[rel]) for d in [*live, *killed] if rel in d), *began]
    start, apart = _from(rows, starts or [_start(one)])
    why, text = _unfit(data) or _undoes(one["doc"], rows, now), data
    if not explained:
        why = "alone"
    if killed:
        why = "stopped"
    if not why and apart:
        text, why = _together(name, rel, one["doc"], rows, _base_text(name, rel, start["base"]), start["n"], data)
    if why:
        propose(name, gen, rel, one["doc"], data, start["base"], sha, why)
        _refresh(name, gen, state, rel, now)
        return False
    # Both are kept, the instance's own and the two together, in one write: alone, the first would undo the operator's edit.
    # The second did not come from the copy: the first, written again, would undo it
    doc_history.record_all(name, rel, [(data, now, name), (text, docs.sha(text), name)],
                           ({} if text == data else {"alone": True}, {"apart": True}))
    if text == data:
        state[rel] = _level_state(one, _top(name, rel))
        _save_json(_file(gen), state)
    else:
        _refresh(name, gen, state, rel, now)
    return True


def _first(starts: list[dict]) -> dict:
    """The earliest of these. A writer may read a draft of another that is at work, which comes from before its own start."""
    return _start(min(starts, key=lambda s: s["n"]))


def _oldest(rel: str, one: dict, others: list[dict]) -> dict:
    """The earliest version that the copy may have something of, or get it from a writer at work or killed."""
    return _first([one, *one.get("starts", []), *(o[rel] for o in others if rel in o)])


def _read(writers: list[Path]) -> list[dict]:
    return [json.loads(p.read_text()) for p in writers if p.exists()]


def _start(one: dict) -> dict:
    return {"base": one["base"], "n": one["n"]}


def _at(rows: list[dict], start: dict) -> int | None:
    """Where this very version is, None when history keeps it no more."""
    return next((i for i, r in enumerate(rows) if (r["id"], r["sha"]) == (start["n"], start["base"])), None)


def _from(rows: list[dict], starts: list[dict]) -> tuple[dict, bool]:
    """(the version the instance's text was written from, whether anything was written beside its copy since)."""
    if gone := [s for s in starts if _at(rows, s) is None]:      # older than all that history keeps
        return _first(gone), True
    start = _first(starts)
    return start, any(_apart(r) for r in rows if r["id"] > start["n"])


def _apart(row: dict) -> bool:
    """Whether a version did not come from the instance's copy: the operator's, or one recorded here beside it."""
    return row["by"] == "operator" or bool(row.get("apart"))


def _together(name: str, rel: str, doc: str, rows: list[dict], base: str | None, n: int, data: bytes,
              since: int | None = None, until: float | None = None) -> tuple[bytes, str]:
    """(a text written from `base` brought together with the document as it is, why it cannot be or ""). `n`: the version
    that counted then. Its writer may have read any version since. So every change since is made in the text, one after the
    other, and the text is also brought together from the version it is nearest to. Only where the two agree, and no words
    that were taken away beside it are back and none that were added are gone, is it known what its writer wrote.
    `since`: `base` was answered by the operator at `n` but had waited since then (0: nobody knows since when). The versions
    between count only when the text is as near to one of them as to any other."""
    until, first = until or time.monotonic() + MERGE_S, n if since is None else since
    written = _since(doc, rows, first)
    ids = [r["id"] for r in written]
    if base is None or not ids or len(ids) > MERGE_VERSIONS or ids != list(range(first or 1, ids[-1] + 1)):
        return data, "older"                                     # not all that was written since is known
    plain = lambda t: t.replace("\r\n", "\n")                    # or every line would differ
    theirs, base = plain(data.decode()), plain(base)
    texts: dict[str, str | None] = {}
    away: dict[str, int] = {base: 0}
    try:
        away[base] = _far(base, theirs, until)
        for row in written:
            docs.in_time(until)
            if (sha := row["sha"]) not in texts:
                texts[sha] = text = None if sha in (None, "none") else _base_text(name, rel, sha)
                if text is None and sha not in (None, "none"):
                    return data, "older"
                if text is not None and (text := plain(text)) not in away:
                    away[text] = _far(text, theirs, until)
                texts[sha] = text
        nearest = min(away.values())
        near = {t for t, far in away.items() if far == nearest}
        # One alone was never the document: only a draft. One with no text is a file that was away for a while
        chain = lambda rows: [(texts[r["sha"]], _apart(r)) for r in rows if not r.get("alone") and texts[r["sha"]] is not None]
        whole = chain(written)
        if first < n and not any((t := texts[r["sha"]]) in near and t != base for r in written if r["id"] < n):
            written = [r for r in written if r["id"] >= n]
        since_then = chain(written)
        if not since_then:
            return data, "older"
        merged, before = theirs, base
        for after, _ in since_then:
            if before != after:
                merged, _ = docs.merge3(before, merged, after, until)
            before = after
        for source in near:
            other, dropped = docs.merge3(source, theirs, before, until)
            if dropped or other != merged:
                return data, "conflict"
        # Its writer may have read the document before the answer all the same: nothing taken away since then is back either
        if _against(base, since_then, theirs, merged, until) \
                or len(whole) > len(since_then) and _against(whole[0][0], whole[1:], theirs, merged, until, base):
            return data, "conflict"
    except docs.TooMuch:
        return data, "costly"
    text = merged.encode()
    return text, "conflict" if not text.strip() else "long_together" if len(text) > docs.MAX_BYTES else ""


def _since(doc: str, rows: list[dict], n: int) -> list[dict]:
    """The versions from the one numbered n on (0: all): the archive has those that history dropped, as if none of them had
    come from the copy, since it does not say."""
    earlier = archive.numbered(doc, n, rows[0]["id"]) if rows and rows[0]["id"] > max(n, 1) else []
    return [*({**r, "by": "operator"} for r in earlier), *(r for r in rows if r["id"] >= n)]


def _against(base: str, chain: list[tuple[str, bool]], theirs: str, merged: str, until: float, known: str = "") -> bool:
    """Whether words or whole lines that were taken away beside the text are back in the merged one, or words that were
    added are gone. Two ways of comparing can be wrong alike, where lines repeat or were moved: counting is not. `known`:
    an earlier text of its writer, who did not add those words since, and may take them away."""
    words, lines = (lambda t: Counter(re.findall(r"\w+", t))), (lambda t: Counter(x for x in t.splitlines() if x.strip()))
    for count, whole in ((words, False), (lines, True)):
        now, new, own = count(chain[-1][0]), count(merged), count(theirs)
        before, its = count(base), count(known)
        most = Counter(its)
        gone, added = set(), set()
        most |= before
        for text, apart in chain:
            docs.in_time(until)
            after = count(text)
            most |= after
            if apart:
                gone |= {x for x, k in before.items() if after[x] < (k if whole else 1)}
                added |= {x for x in after if not before[x] and not its[x]}
            before = after
        # More of them than any version had: those its writer added
        if any(now[x] < (most[x] if whole else 1) and new[x] > now[x] + max(0, own[x] - most[x]) for x in gone) \
                or not whole and any(now[x] and not new[x] for x in added):
            return True
    return False


def _key(part: str) -> str:
    return hashlib.sha256(part.encode()).hexdigest()[:16]


def _lines(text: str) -> Counter:
    """How many times each line is there, however it is spaced."""
    return Counter(_key(line) for x in text.splitlines() if (line := " ".join(x.split())))


def _words(text: str) -> dict[str, set[str]]:
    """{line: its words}, as _lines has the lines. One without words is its own only word."""
    return {_key(line): {_key(w) for w in re.findall(r"\w+", line) or [line]}
            for x in text.splitlines() if (line := " ".join(x.split()))}


def _order(before: str, after: str) -> tuple[set[str], set[str]]:
    """Of the lines in both: (the fewest that explain the other order, all those that are on the other side of another).
    Of a line that is there more often in one of them, the first ones are the same or the last ones are: whichever says
    that less was moved."""
    texts = [[_key(line) for x in t.splitlines() if (line := " ".join(x.split()))] for t in (before, after)]
    return min((_crossed(*(_places(t, step) for t in texts)) for step in (1, -1)), key=lambda found: len(found[0]))


def _places(lines: list[str], step: int) -> dict[tuple[str, int], int]:
    """{(line, which of those like it, counted from the start or from the end): where it is}, in the order of the text."""
    seen: Counter = Counter()
    found = {}
    for i in range(len(lines))[::step]:
        found[lines[i], seen[lines[i]]] = i
        seen[lines[i]] += 1
    return dict(sorted(found.items(), key=lambda x: x[1]))


def _crossed(a: dict, b: dict) -> tuple[set[str], set[str]]:
    both = [x for x in a if x in b]
    to = [b[x] for x in both]
    if to == sorted(to):
        return set(), set()
    ends, tails, back = [], [], []                               # the longest run that kept its order
    for i, at in enumerate(to):
        k = bisect_left(ends, at)
        ends[k:k + 1], tails[k:k + 1] = [at], [i]
        back.append(tails[k - 1] if k else -1)
    i, stayed = tails[-1], set()
    while i >= 0:
        stayed.add(i)
        i = back[i]
    crossed, most, least = set(), -1, len(b)
    for i, at in enumerate(to):
        if at < most:
            crossed.add(both[i][0])
        most = max(most, at)
    for i in reversed(range(len(to))):
        if to[i] > least:
            crossed.add(both[i][0])
        least = min(least, to[i])
    return {x[0] for i, x in enumerate(both) if i not in stayed}, crossed


def _within(few: dict[str, set[str]], many: dict[str, set[str]], until: float) -> set[str]:
    """Those of `few` whose words are all in one of `many`."""
    docs.in_time(until)
    same: dict[frozenset, set[str]] = {}
    for x, words in few.items():
        same.setdefault(frozenset(words), set()).add(x)
    often = Counter(w for words in same for w in words)
    by: dict[str, set[frozenset]] = {}
    for words in same:                                           # each found by its rarest word, and once
        by.setdefault(min(words, key=lambda w: (often[w], w)), set()).add(words)
    found: set[str] = set()
    for its in {frozenset(words) for words in many.values()}:
        for w in its & by.keys():
            docs.in_time(until)
            for words in {words for words in by[w] if words <= its}:
                by[w].remove(words)
                found |= same[words]
    docs.in_time(until)
    return found


def _yours(name: str, gen: str, rel: str, one: dict, rows: list[dict], now: str, new: str, until: float) -> str:
    """Why a job's text asks the operator first, whatever it was written from, or "": a line they added that is there would
    go, or one they took away that is not there would be back, perhaps with more in it, or one they moved would change
    places. Who added and who took away is read from all the versions, once: what came out is kept, as digests, with the
    number of the last one looked at. Lines of a job's text that they took (_accept) stay the job's. Of a version that is
    missing nobody knows who wrote it, nor what was taken away in it: the lines after it are theirs, and any new one asks
    until they took a text."""
    path = _folder("jobs", gen) / f"yours-{_key(one['doc'] + one['era'])}.json"
    try:
        kept = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        kept = {}
    first, n = rows[0]["id"] if rows else 1, kept.get("n", 0)
    said = rows[0].get("said", {}) if rows else {}

    def since(n: int) -> list[dict]:
        old = archive.numbered(one["doc"], n, first) if first > max(n, 1) else []
        return [*({**r, **said.get(str(r["id"]), {})} for r in old), *(r for r in rows if r["id"] >= n)]
    todo = since(n)
    if n and ("placed" not in kept or not todo or (todo[0]["id"], todo[0]["sha"]) != (n, kept["sha"])):        # not the history it was read from
        kept, n = {}, 0
        todo = since(0)
    # {line: (how many of it are away, its words, or none once they took one with more in it: then only itself asks)}
    added, gone = set(kept.get("added", [])), {x: (k, set(words)) for x, (k, words) in kept.get("gone", {}).items()}
    blind, placed = kept.get("blind", False), set(kept.get("placed", []))
    before, last, lost, at = "", None, not n and archive.began_again(one["doc"]), n or 1
    try:
        for row in todo:
            docs.in_time(until)
            lost, at = lost or row["id"] > at, row["id"] + 1
            if row["id"] == n:
                before, last = _base_text(name, rel, row["sha"]), row
                before, lost = before or "", before is None
                continue
            if row.get("alone") or row["sha"] in (None, "none"):          # only a draft, or a file that was away for a while
                continue
            text = _base_text(name, rel, row["sha"])
            if text is None:                                     # what it changed is found in the next one
                lost = True
                continue
            a, b = _lines(before), _lines(text)
            come, went = {x for x in b if b[x] > a[x]}, {x for x in a if a[x] > b[x]}
            took = "accepted" in row
            theirs = lost or row["by"] == "operator" or len(row.get("took", ())) > row.get("inherited", 0)
            more = _within({x: words for x, (_, words) in gone.items() if words and x not in come},
                           {x: words for x, words in _words(text).items() if x in come}, until) if took else set()
            added -= {x for x in went if not b[x]}
            moved = _order(before, text)[0] if theirs else set()
            placed = placed - moved - come if took else placed | (b.keys() if lost else moved) if theirs else placed
            if theirs:                                           # one that is there may have been away in a version that is missing
                added |= b.keys() if lost else come & set(row["accepted"]) if took else come
            gone = {x: (left, set() if x in more else words) for x, (k, words) in gone.items()
                    if (left := k - max(b[x] - a[x], 0)) > 0}
            if theirs and not took:
                gone |= {x: (a[x] - b[x] + gone.get(x, (0,))[0], words) for x, words in _words(before).items() if x in went}
            blind = (blind or lost) and not took
            before, last, lost = text, row, False
        a, b = _lines(now), _lines(new)
        come = {x: words for x, words in _words(new).items() if b[x] > a[x]}
        # Of a moved line that is not there now, or of which one of several goes, nobody can say that it is where it was put
        return "yours" if placed & (_order(now, new)[1] | {x for x in b if not a[x] or b[x] < a[x]}) or any(b[x] < a[x] for x in added & a.keys()) or come and (blind or lost) \
            or come.keys() & gone.keys() or _within({x: words for x, (_, words) in gone.items() if words}, come, until) else ""
    except docs.TooMuch:
        return "costly"                                          # the next time goes on from here
    finally:
        if last is not None and last["id"] != n:
            _save_json(path, {"doc": one["doc"], "n": last["id"], "sha": last["sha"], "added": sorted(added), "blind": blind,
                              "placed": sorted(placed),
                              "gone": {x: [k, sorted(words)] for x, (k, words) in gone.items()}})


def _far(one: str, other: str, until: float) -> int:
    """How much was changed between two texts, counted in words."""
    a, b, count = one.splitlines(), other.splitlines(), 0
    for tag, i, j, k, m in docs.changes(a, b, until):
        if tag != "equal":
            x, y = (docs._TOKEN.findall("\n".join(t)) for t in (a[i:j], b[k:m]))
            same = sum(j - i for tag, i, j, *_ in docs.changes(x, y, until) if tag == "equal") if x and y else 0
            count += len(x) + len(y) - 2 * same
    return count


def _base_text(name: str, rel: str, sha: str) -> str | None:
    """A text by its digest, None when it is known nowhere."""
    for read in (lambda: doc_history.blob(name, rel, sha), lambda: archive.blob(sha)):
        try:
            if sha and docs.sha(data := read()) == sha:
                return data.decode(errors="replace")
        except (OSError, archive.Missing):
            continue
    return None


def _last(rows: list[dict], sha: str) -> int | None:
    return next((i for i in range(len(rows) - 1, -1, -1) if rows[i]["sha"] == sha), None)


def _unfit(data: bytes) -> str:
    """Why this can never be a version, or ""."""
    if len(data) > docs.MAX_BYTES:
        return "long"
    try:
        return "" if data.decode().strip() else "empty"
    except UnicodeDecodeError:
        return "not_text"


def _undoes(doc: str, rows: list[dict], sha: str) -> str:
    """Why this is no version by itself: it is one from before something written beside the copy, or older than all that
    history keeps, where nobody can tell any more. Or ""."""
    if (at := _last(rows, sha)) is not None:
        return "older" if any(_apart(r) for r in rows[at + 1:]) else ""
    return "older" if archive.had(doc, sha) else ""


# -- what comes beside the copy ---------------------------------------------------------------------------------------
def _job_key(one: dict, job: str) -> str:
    """Of a job in one document, while that leads this time: before, it may have written the file itself."""
    return hashlib.sha256(f"{one['doc']} {one['era']} {job}".encode()).hexdigest()[:24]


def _job_file(gen: str, one: dict, job: str) -> Path:
    return _folder("jobs", gen) / f"{_job_key(one, job)}.json"


def _job_kept(gen: str, one: dict, job: str) -> dict:
    """{"text", "n", "since": its last text that counted, and the numbers of the version that did then and of the one when it
    was written, where it waited between the two, "answers": how many of its texts
    the operator answered, "start": {"n": the earliest version that what it writes now can come from, "copy": the version
    that the copy was, and its file, "answers", "source": the digest of its text when it began, "runs"}, "from": the earliest
    version that its text that waits can come from}, each only where there is one."""
    try:
        return json.loads(_job_file(gen, one, job).read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _keep_job(gen: str, one: dict, job: str, kept: dict, **new) -> None:
    _save_json(_job_file(gen, one, job), {"doc": one["doc"], "job": job,
                                          **{k: v for k, v in {**kept, **new}.items() if v is not None}})


def _job_last(name: str, gen: str, rel: str, one: dict, job: str) -> tuple[str, int, int] | None:
    """The last text of this job that the document has in it, or that the operator answered, and the two numbers of it
    (_job_kept). Its publication says so itself, in one write with the version: the file is for when history has it
    no more, and for what made no version."""
    kept = _job_kept(gen, one, job)
    last = (kept["text"], kept["n"], kept["since"]) if "text" in kept else None
    row = next((r for r in reversed(doc_history.rows(name, rel)) if r.get("job") == _job_key(one, job)), None)
    if row and (last is None or row["id"] > last[1]) and (text := _base_text(name, rel, row["sha"])) is not None:
        return text, row["id"], row["id"]
    return last


def job_begins(name: str, rel: str, job: str, source: str | None, resumed: bool = False) -> str:
    """A run of a job that publishes into this document is about to start: what stands for it, for publish. `source`: the
    digest of what the job would publish now, "" when there is nothing, None when that is not known. One that failed may
    have written its text all the same, and the next publishes it: the earliest that any of them may have read is what
    counts, until one is over (job_over). `resumed`: the last did not reach its end, and this one may go on from what it
    left, which may be from before the document led."""
    run = secrets.token_hex(8)
    if rel in leading(name):
        with _state(name) as (gen, state):
            if one := state.get(rel):
                live, dead = _writers(gen)
                kept = _job_kept(gen, one, job)
                start = kept.get("start")
                if start and any(r.get("run") in start["runs"] for r in doc_history.rows(name, rel)):
                    start = None                                 # killed once its text was a version, before it said so
                others, file = [*live, *_read(dead)], _file_id(name, rel)            # before it is read
                clean = _sha(name, rel) in ("none", one["base"])
                known = source is not None and (start is not None or not resumed)
                told = clean or "starts" in one or any(rel in o for o in others)
                n = _oldest(rel, one, others)["n"] if known and told else UNKNOWN
                copy = [one["n"], file] if known and clean and file else None
                if start:                                        # one that failed read what was there then, this one what is now
                    start.update(n=min(start["n"], n), copy=copy if copy == start.get("copy") else None)
                else:
                    start = {"n": n, "copy": copy, "runs": [], "source": source, "answers": kept.get("answers", 0)}
                _keep_job(gen, one, job, kept, start={**start, "runs": [*start["runs"], run][-50:]})
    return run


def job_over(name: str, rel: str, job: str) -> None:
    """All that the job wrote until now was published or is the same as before: its next run begins anew."""
    if rel in leading(name):
        with _state(name) as (gen, state):
            if (one := state.get(rel)) and "start" in (kept := _job_kept(gen, one, job)):
                _keep_job(gen, one, job, kept, start=None)


def _file_id(name: str, rel: str) -> list[int] | None:
    """Another one after any change of the copy, also one that was taken back; None without one, which tells nothing."""
    try:
        st = os.lstat(docs._path(name, rel))
        return [st.st_ino, st.st_ctime_ns]
    except FileNotFoundError:
        return None


def _job_from(name: str, rel: str, kept: dict, run: str, sha: str) -> int:
    """The number of the earliest version that this text of a job can have something of: what the copy was when the run
    began, if nobody touched it since, else the earliest that a writer at work may have put there. A job may also go on from
    its own text that waits. UNKNOWN when it began before the operator's last answer, or nobody can tell."""
    start = kept.get("start")
    if start is None or run not in start["runs"] or start["answers"] != kept.get("answers", 0) \
            or start["source"] == sha:                           # it was there already, and no run of the job wrote it
        return UNKNOWN
    n = start["copy"][0] if start.get("copy") and start["copy"][1] == _file_id(name, rel) else start["n"]
    return min(n, kept.get("from", n))


def _forget_jobs(gen: str, doc: str | None = None) -> None:
    """What jobs published while it led says nothing once they wrote its file themselves."""
    for path in _folder("jobs", gen).glob("*.json"):
        with suppress(OSError, ValueError, KeyError):
            if doc is None or json.loads(path.read_text())["doc"] == doc:
                path.unlink()


def publish(name: str, rel: str, data: bytes, job: str, before: str = "", run: str = "") -> bool:
    """What a job publishes into a leading document, brought together with it from the job's own last text; False when the
    document does not lead. The copy, and what is not settled in it, is left alone. `before`: the digest of what the job
    published last, for its first time here. `run`: what job_begins said, without which the text waits."""
    if rel not in leading(name):
        return False
    with _state(name) as (gen, state):
        if rel not in state:
            return False
        with doc_history.lock(name, rel):
            one, (sha, current), kept = state[rel], head(name, rel), _job_kept(gen, state[rel], job)
            rows = doc_history.rows(name, rel)
            last, n, since = _job_last(name, gen, rel, one, job) or (None, 0, 0)
            if last is None and (last := _base_text(name, rel, before)) is not None:
                # The operator's where they took it: how long before that the job wrote it is known only of its own
                n, since = (next((r["id"] for r in reversed(rows) if r["sha"] == before and r["by"] in by), 0)
                            for by in ((name, "operator"), (name,)))
            if last is not None and last.encode() == data:       # nothing new from it
                _keep_job(gen, one, job, kept, **{"from": None})
                _forget_waiting(gen, one, job)
                return True
            text, why, least = data, _unfit(data), _job_from(name, rel, kept, run, docs.sha(data))
            if not why and data != current:
                until = time.monotonic() + MERGE_S
                why = "first" if last is None else "before" if least < n else ""
                if not why:
                    text, why = _together(name, rel, one["doc"], rows, last, n, data, since, until)
                why = why or _yours(name, gen, rel, one, rows, current.decode(errors="replace"), text.decode(), until)
            if why:
                _keep_job(gen, one, job, kept, **{"from": least})                  # first: killed after it, it only waits more
                pid = propose(name, gen, rel, one["doc"], data, docs.sha((last or "").encode()), sha, why, job, one["era"],
                              _top(name, rel)["n"])
                _forget_waiting(gen, one, job, pid)       # its newest text has all it has to say
                return True
            doc_history.record_all(name, rel, [(data, docs.sha(data), name), (text, docs.sha(text), name)],
                                   ({"apart": True, "job": _job_key(one, job), "run": run, **({} if text == data else {"alone": True})},
                                    {"apart": True}))
            top = _top(name, rel)["n"]
            _keep_job(gen, one, job, kept, text=data.decode(), n=top, since=top, start=None, **{"from": None})
            _forget_waiting(gen, one, job)
            _catch_up(name, gen, state, rel)
        doc_history.follow_comments(name, rel)
        archive.take(name, rel)
    return True


class NotTaken(docs.Refused):
    """What another instance asked for, with why in words it may read."""


MAX_ASKED = 20     # texts of one other instance that wait here at most


def contribute(name: str, owner: str, rel: str, doc: str, data: bytes, base: str, n: int | None, by: str, level) -> str:
    """What another instance, `by`, makes of a version that it was given (`base`, its digest, and `n`, its number in the
    history kept now): "written", "merged" with what was written since, "same", or it "waits" for the operator. `level()`:
    what it may do, asked again where neither the document nor its section can change any more."""
    if why := _unfit(data):
        raise NotTaken(f"this cannot be a version: {WHY[why]}")
    with _state(name) as (gen, state):
        if gen != owner:
            raise NotTaken("the instance that wrote this document was deleted: it takes no changes")
        may = level()
        leads = rel in state and state[rel]["doc"] == doc
        with doc_history.lock(name, rel) if leads else nullcontext():
            text, rows = data, doc_history.rows(name, rel)
            if leads:
                sha, current = head(name, rel)
                text, why = (data, "older") if n is None else \
                    _together(name, rel, doc, rows, _base_text(name, rel, base), n, data) if data != current else (data, "")
            else:
                current, sha = docs.read_bytes(name, rel)
                why = "follows"
            if text == current:
                return "same"
            if may != "write":
                text, why = data, "asks"
            if why:
                mine = [p for p in waiting(gen) if p["by"] == by]
                # The same text made of another version asks for something else
                if not any((p["doc"], p["sha"], p["base"]) == (doc, docs.sha(data), base) for p in mine):
                    if len(mine) >= MAX_ASKED:
                        raise NotTaken(f"{len(mine)} of your texts already wait for the operator there")
                    propose(name, gen, rel, doc, data, base, sha, why, by=by)
                return "waits"
            doc_history.record_all(name, rel, [(data, docs.sha(data), by), (text, docs.sha(text), by)],
                                   ({"apart": True, **({} if text == data else {"alone": True})}, {"apart": True}))
            _catch_up(name, gen, state, rel)
        doc_history.follow_comments(name, rel)
        archive.take(name, rel)
    return "written" if text == data else "merged"


@contextmanager
def deciding(name: str, rel: str):
    """While the instance answers a suggestion: None when the document does not lead, else what makes a text its next
    version, the operator's words that the instance took. Its copy gets them where it has them not."""
    if rel not in leading(name):
        yield None
        return
    with _state(name) as (gen, state):
        if rel not in state:
            yield None
            return
        done = []

        def accept(change, key: str) -> None:
            """`change`: text -> text, or None where the words it is about are not there. `key`: stands for the suggestion,
            and is kept with the version, so that one killed before its answer was noted is known to be in."""
            with doc_history.lock(name, rel):
                _, data = head(name, rel)
                if (new := change(data.decode(errors="replace"))) is None:
                    raise docs.Refused("the text the suggestion is on has changed")
                copy = _copy(name, rel)
                drafted = copy is not None and docs.sha(copy) != state[rel]["base"]
                doc_history.record_all(name, rel, [(new, docs.sha(new.encode()), name)], ({"apart": True, "took": [key]},))
                _catch_up(name, gen, state, rel)
                if drafted and not _unfit(copy) and (mine := change(copy.decode())) is not None:
                    # Not when it changed just now: its writer's end brings the two together
                    _replace(name, gen, rel, state[rel]["doc"], mine.encode(), docs.sha(copy))
            done.append(rel)
        yield accept
        if done:
            archive.take(name, rel)


# -- proposals --------------------------------------------------------------------------------------------------------
def propose(name: str, gen: str, rel: str, doc: str, data: bytes, base: str, sha: str, reason: str, job: str = "",
            era: str = "", n: int = 0, by: str = "") -> str:
    """Set the instance's text aside for the operator. On disk before its copy is replaced. `reason`: a key of WHY. Of a
    job's: `era`, and the number `n` of the version that counted: what its next has from since then is looked at too. `by`: another
    instance, whose text it is."""
    folder = _folder("proposals", gen)
    for p in waiting(gen):
        if (p["doc"], p["sha"], p["base"], p["head"], p["job"], p["era"], p["by"]) == (doc, docs.sha(data), base, sha, job, era, by):
            return p["id"]
    pid = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}-{secrets.token_hex(2)}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(os.open(folder / f"{pid}.text", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    _save_json(folder / f"{pid}.json", {"id": pid, "path": rel, "doc": doc, "sha": docs.sha(data), "base": base, "head": sha,
                                       "reason": reason, "job": job, "era": era, "n": n, "by": by,
                                       "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    core.log(f"archive: {name}/{docs.DIR}/{rel}: the instance's text waits for the operator: {WHY[reason]}")
    return pid


def _forget_waiting(gen: str, one: dict, job: str, but: str = "") -> None:
    """Not a text from an earlier time that the document led: the job's newest may not have all that it says."""
    for p in waiting(gen):
        if (p["doc"], p["era"], p["job"]) == (one["doc"], one["era"], job) and p["id"] != but:
            _unlink(gen, p["id"])


def _unlink(gen: str, pid: str) -> None:
    for suffix in (".json", ".text"):
        (_folder("proposals", gen) / f"{pid}{suffix}").unlink(missing_ok=True)


def proposals(name: str) -> list[dict]:
    """What waits for the operator, the oldest first, each with the `path` its document has now."""
    if not (gen := archive.generation(name)) or not (found := waiting(gen)):
        return []
    bound = archive.bound(gen)
    return [{**p, "path": bound.get(p["doc"], p["path"])} for p in found]


def adopt(name: str, gen: str, rel: str, doc: str) -> None:
    """This document just entered the archive. After a backup from before it was put back it is one that was there under
    another id, when its file goes on from the version a text waited beside: that text is its own again."""
    kinds = {"proposals": lambda p: [p["head"]], "aside": lambda p: p["known"]}
    if not any(next(_folder(kind, gen).glob("*.json"), None) for kind in kinds):
        return
    with _state(name):
        here, rows = archive.bound(gen), doc_history.rows(name, rel)
        gone = _last(rows, "none")
        since = {r["sha"] for r in rows[0 if gone is None else gone + 1:]}
        texts = [path for kind in kinds for path in _folder(kind, gen).glob("*.json")]
        here = here.keys() | archive.erased({d for p in texts if (d := _doc_of(p))})     # deleted for good is no one's
        for kind, shas in kinds.items():
            for path in _folder(kind, gen).glob("*.json"):
                with suppress(FileNotFoundError, ValueError, KeyError):
                    one = json.loads(path.read_text())
                    if one["doc"] not in here and one["path"] == rel and since & set(shas(one)):
                        _save_json(path, {**one, "doc": doc})


def _doc_of(path: Path) -> str | None:
    """The document that a file here belongs to, None when it is gone or cannot be read."""
    try:
        return json.loads(path.read_text())["doc"]
    except (OSError, ValueError, KeyError):
        return None


def waiting(gen: str) -> list[dict]:
    """As proposals(), each as it was written."""
    found = []
    for path in sorted(_folder("proposals", gen).glob("*.json")):
        try:
            one = json.loads(path.read_text())
            found.append({**{k: one[k] for k in ("id", "path", "doc", "sha", "base", "head", "reason", "job", "era", "n", "at")},
                          "by": one.get("by", ""), "why": WHY.get(one["reason"], one["reason"])})
        except FileNotFoundError:                                # taken or discarded meanwhile
            continue
        except (OSError, ValueError, KeyError) as e:
            core.log(f"archive: a text that waits cannot be read: {path}: {type(e).__name__}: {e}")
    return found


def states() -> dict[str, dict]:
    """{document id: {"leads", "waiting": [{id, at, why, reason}]}} of every document that leads, or has a text waiting."""
    found: dict[str, dict] = {}
    for name in core.instance_names():
        try:
            state, texts = leading(name), proposals(name)
        except (docs.Refused, OSError, SystemExit) as e:         # one instance never takes the whole archive's list down
            core.log(f"archive: {name}: {e}")
            continue
        if not state and not texts:
            continue
        for rel, doc in archive.ids(name).items():
            waits = [{k: p[k] for k in ("id", "at", "why", "reason", "by")} for p in texts if p["doc"] == doc]
            if rel in state or waits:
                found[doc] = {"leads": rel in state, "waiting": waits}
    return found


def place(doc: str) -> tuple[str, str]:
    """(instance, path) of a document in the archive whose instance is still there."""
    name, gen, rel = archive.place(doc)
    if archive.generation(name) != gen:
        raise docs.Refused("its instance was deleted")
    return name, rel


def proposal_text(name: str, pid: str) -> bytes:
    _proposal(name, pid)
    try:
        return (_folder("proposals", archive.generation(name)) / f"{pid}.text").read_bytes()
    except FileNotFoundError:                                    # a newer text of its job took its place just now
        raise docs.Refused(GONE) from None


def accept(name: str, pid: str, expect: str | None = None) -> int:
    """The operator takes the instance's text: a version of theirs, with what was written since where the two do not meet.
    How many pieces of the document it replaced; they stay in the version before. `expect`: seen() of what they were
    shown, Changed when taking it would make another document by now."""
    with _state(name):                                           # nothing is published between the save and its noting
        return _accept(name, pid, expect)


def taken(name: str, one: dict, theirs: str, text: str | None, until: float | None = None) -> tuple[str, list]:
    """(what the document `text` becomes when this waiting text is taken, what goes from it where both changed the same
    words). Shown before the operator takes it, and what taking it writes. docs.TooMuch when comparing takes longer than until
    `until`, or MERGE_S: its instance waits meanwhile."""
    base = _base_text(name, one["path"], one["base"]) or _job_base(name, one)
    if text is None or not base or base == theirs:               # it is taken whole: nothing tells what is new in it
        return theirs, [text] if text not in (None, theirs) else []
    return docs.merge3(base, text, theirs, until or time.monotonic() + MERGE_S)


def seen(sha: str, merged: str) -> str:
    """Stands for a comparison: the version of the document it was with, and what taking the text makes of it."""
    return docs.sha(f"{sha}\n{merged}".encode())


def _accept(name: str, pid: str, expect: str | None) -> int:
    one = _proposal(name, pid)
    if archive.ids(name).get(one["path"]) != one["doc"]:
        raise docs.Refused("its document is in the trash: take it out first" if one["doc"] in archive.bound(
            archive.generation(name)) else "its document is not in the archive (any more)")
    data = proposal_text(name, pid)
    if why := _unfit(data):
        raise docs.Refused(f"this text cannot be a version: {WHY[why]}. It can be read and discarded")
    until = time.monotonic() + MERGE_S
    for _ in range(3):
        text, sha = docs.read(name, one["path"])
        try:
            merged, dropped = taken(name, one, data.decode(), text, until)
        except docs.TooMuch:
            raise docs.Refused(f"this text cannot be taken: {WHY['costly']}. It can be read and discarded") from None
        if why := _unfit(merged.encode()):                       # the two together may be nothing, or too long
            raise docs.Refused(f"taken, this text would make a document that cannot be a version: {WHY[why]}")
        if expect not in (None, seen(sha, merged)):
            raise Changed(f"{docs.DIR}/{one['path']} changed since you looked")
        try:
            if merged != text:
                its = _lines(data.decode()) + _lines(text or "")       # what is new and the job's text does not say is the operator's
                docs.write(name, one["path"], merged, sha,
                           {"accepted": [x for x in _lines(merged) if not its[x]]} if one["job"] else None)
            break
        except docs.Refused:
            if docs.read(name, one["path"])[1] == sha:
                raise
    else:
        raise docs.Refused(f"{docs.DIR}/{one['path']} keeps changing: try again in a moment")
    _answered(name, one, data)
    return len(dropped)


def _job_base(name: str, one: dict) -> str | None:
    last = _job_last(name, archive.generation(name), one["path"], one, one["job"]) if one["job"] else None
    return last and last[0]


def discard(name: str, pid: str) -> None:
    """It waits no longer. A job goes on from here: of its next text only what is new since this one is looked at, and what a
    run that is going on now publishes waits."""
    one = _proposal(name, pid)
    _answered(name, one, proposal_text(name, pid))


def _answered(name: str, one: dict, data: bytes) -> None:
    with _state(name) as (gen, _):
        _proposal(name, one["id"])                               # or a newer text of its job is there by now
        if one["job"]:                                           # of an earlier time that it led: nothing reads it then
            kept = _job_kept(gen, one, one["job"])
            _keep_job(gen, one, one["job"], kept, **{"from": None}, answers=kept.get("answers", 0) + 1, **({} if _unfit(data) else {
                "text": data.decode(), "since": one["n"],
                "n": next((r["id"] for r in reversed(doc_history.rows(name, one["path"]))), 0)}))
        _unlink(gen, one["id"])


def _proposal(name: str, pid: str) -> dict:
    if not (one := next((p for p in proposals(name) if p["id"] == pid), None)):
        raise docs.Refused(GONE)
    return one


# -- the operator's verbs ---------------------------------------------------------------------------------------------
@contextmanager
def _idle(name: str):
    """Nothing of the instance runs, nor starts, for as long as this lasts. One that began before anything led holds no
    file of its own here, so only the instance's own lock tells."""
    from . import alongside, runner
    busy = Unsettled(f"{name} is working now: try again when it is done")
    try:
        with runner.run_lock(name, wait=False):
            if alongside.active(name):
                raise busy
            yield
    except runner.Busy:
        raise busy from None


def lead(name: str, path: str, doc_id: str | None = None, expect: str | None = None) -> None:
    """From now on the archive's version of this document is the one that counts. `doc_id`: only if it is still that one;
    `expect`: the version the operator was looking at, Changed when it is another by now."""
    rel = docs._rel(path)
    with _idle(name), _state(name) as (gen, state):
        if rel in state:
            return
        if not (doc := archive.ids(name).get(rel)):
            raise docs.Refused(f"{docs.DIR}/{rel} is not in the archive: add it first")
        if doc_id not in (None, doc):
            raise docs.Refused(f"{docs.DIR}/{rel} is another document now")
        live, dead = _writers(gen)
        if live:
            raise Unsettled(f"{name} is working now: try again when it is done")
        with docs.staying(name), doc_history.lock(name, rel):
            if (data := _copy(name, rel)) is None:
                raise docs.Refused(f"{docs.DIR}/{rel} is not there (any more)")
            if expect not in (None, docs.sha(data)):
                raise Changed(f"{docs.DIR}/{rel} changed since you looked")
            if why := _unfit(data):
                raise docs.Refused(f"{docs.DIR}/{rel}: {WHY[why]}")
            doc_history.record(name, rel, data, docs.sha(data), name)
        if not archive.take(name, rel):
            raise docs.Refused(f"{docs.DIR}/{rel} did not reach the archive: try again")
        _forget_jobs(gen, doc)
        with doc_history.lock(name, rel):
            state[rel] = _level_state({"doc": doc, "era": secrets.token_hex(8)}, _top(name, rel))
        _save_json(_file(gen), state)


def release(name: str, path: str) -> None:
    """Give the document back to its file, which is the last version first. Done again after a kill it ends the same."""
    with released(name, docs._rel(path)):
        pass


@contextmanager
def released(name: str, rel: str):
    """It follows its file, and cannot be made to lead for as long as this lasts."""
    with _state(name) as (gen, state):
        if rel in state:
            live, dead = _writers(gen)
            if live:
                raise Unsettled(f"{name} is working now: try again when it is done")
            _settle(name, gen, state, live, dead, explained=False)
            _level(name, rel)
            one = state.pop(rel)
            _save_json(_file(gen), state)
            try:
                yield
            except BaseException:                                # refused: it leads as before
                state[rel] = one
                _save_json(_file(gen), state)
                raise
        else:
            yield


def _level(name: str, rel: str) -> None:
    """Refused while the copy is not the last version. Where that can never be, because its folder is a link or no version
    of it can be read, the document goes on without: its history and the archive keep what there is."""
    try:
        now, sha = _sha(name, rel), head(name, rel)[0]
    except Damaged as e:
        doc_history._log(f"archive: {name}/{docs.DIR}/{rel} goes on from its file: {e}")
        return
    if now == "unreadable":
        doc_history._log(f"archive: {name}/{docs.DIR}/{rel} goes on without its file, which cannot be reached")
    elif now != sha:
        raise Unsettled(f"{docs.DIR}/{rel} could not be made its last version: try again")


def write(name: str, rel: str, data: bytes, expect: str, mark: dict | None = None) -> bytes | None:
    """The operator's save of a leading document, as docs.write checks it: what it held before. `mark`: kept with it.
    A copy the instance has changed stays as it is, and the two are brought together when it is settled."""
    with _state(name) as (gen, state):
        if rel not in state:
            raise docs.Refused(f"{docs.DIR}/{rel} changed since you looked")
        if not archive.take(name, rel):                          # before anything is written: the archive can take it
            raise docs.Refused(f"{docs.DIR}/{rel} was not saved: the archive cannot be written now")
        with doc_history.lock(name, rel):
            sha, before = head(name, rel)
            if sha != expect:
                raise docs.Refused(f"{docs.DIR}/{rel} changed since you looked" if expect != "none" else
                                   f"{docs.DIR}/{rel} exists already")
            doc_history.record_all(name, rel, [(data, docs.sha(data), "operator")], (mark or {},))
            _catch_up(name, gen, state, rel)
        if not archive.take(name, rel):
            core.log(f"archive: the last version of {name}/{docs.DIR}/{rel} is in its history, not in the archive yet")
    return before


def remove(name: str, rel: str, expect: str) -> bytes | None:
    """The operator's deletion of a leading document's file: what it held, None when it does not lead (any more). What only
    the copy had is set aside. Stopped before the state is saved, nothing was deleted: the copy comes back."""
    if rel not in leading(name):
        return None
    with _state(name) as (gen, state):
        if rel not in state:
            return None
        with doc_history.lock(name, rel):
            sha, data = head(name, rel)
            if sha != expect:
                raise docs.Refused(f"{docs.DIR}/{rel} changed since you looked")
            _clear(name, rel)
            copy, one = _copy(name, rel), state[rel]
            now = _sha_of(copy)
            if now not in ("none", sha, one["base"], (one["target"] or one)["base"]):
                propose(name, gen, rel, one["doc"], copy, one["base"], sha, "deleted")
            if copy is not None:
                fd = _parent(name, rel)
                try:
                    os.rename(Path(rel).name, _aside(gen, rel, one["doc"], now), src_dir_fd=fd)
                finally:
                    os.close(fd)
            del state[rel]
            _save_json(_file(gen), state)
            doc_history.record_best_effort(name, rel, None, "none", "operator")
        _look_aside(name, gen, bool(_writers(gen)[0]))
    return data


def end_all(name: str) -> None:
    """The instance is being deleted, and nothing of it runs: what its copies hold is taken as its last word."""
    with _state(name) as (gen, state):
        if not gen:
            return
        live, dead = _writers(gen)
        if live:
            raise docs.Refused(f"{name} is still working")
        _settle(name, gen, state, live, dead, explained=True)    # also what was written into a file set aside
        for rel in state:
            _level(name, rel)


def ended(gen: str) -> None:
    """The instance of this generation is gone for good, and not before: nothing of it leads, and the operator has agreed
    to lose what waited."""
    _file(gen).unlink(missing_ok=True)
    for kind in ("proposals", "aside", "jobs", "writers"):
        shutil.rmtree(_folder(kind, gen), ignore_errors=True)


def purged(gen: str, doc: str) -> None:
    """The document was deleted for good: none of its texts stay here either."""
    key = gen in _held.__dict__.get("states", {})
    with nullcontext() if key else core.config_lock(_file(gen)):
        for kind in KINDS:
            for path in _folder(kind, gen).glob("*.json"):
                if _doc_of(path) == doc:
                    path.with_suffix(".text").unlink(missing_ok=True)
                    path.unlink(missing_ok=True)
        _unfinished(gen)


def _unfinished(gen: str) -> None:
    """Files that a kill left half written, which may hold a text. Under _state, where all of them are written."""
    for kind in KINDS:
        for path in _folder(kind, gen).glob(".*"):
            path.unlink(missing_ok=True)


def _clean(gen: str) -> None:
    """What a kill left behind of texts that were answered, or whose document was deleted for good. Under _state."""
    _unfinished(gen)
    for path in _folder("proposals", gen).glob("*.text"):        # its description is written last and goes first
        if not path.with_suffix(".json").exists():
            path.unlink(missing_ok=True)
    for doc in archive.erased({d for k in KINDS for p in _folder(k, gen).glob("*.json") if (d := _doc_of(p))}):
        purged(gen, doc)


@contextmanager
def given_up():
    """Another archive is about to take this one's place, which may be damaged: every document follows its file again, as
    its last version is. What was not settled waits for the operator. When that archive does not come, they lead again."""
    def archived():
        try:
            return archive._path().stat().st_ino
        except FileNotFoundError:
            return None
    was, led = archived(), {}
    try:
        for name in core.instance_names():
            if leading(name):
                with _state(name) as (gen, state):
                    _give_up(name, gen, state)
                    led[gen] = state
                    _file(gen).unlink()
        yield
    except BaseException:
        if archived() == was:
            for gen, state in led.items():
                if not _file(gen).exists():
                    _forget_jobs(gen)
                    for one in state.values():                   # jobs may have written the files meanwhile
                        one["era"] = secrets.token_hex(8)
                    _save_json(_file(gen), state)
        raise


def _give_up(name: str, gen: str, state: dict) -> None:
    if _writers(gen)[0]:
        raise docs.Refused(f"{name} is working now: try again when it is done")
    for rel, one in list(state.items()):
        with doc_history.lock(name, rel):
            try:
                sha, data = head(name, rel)
            except Damaged as e:                                 # its file is then all there is
                doc_history._log(f"archive: {name}/{docs.DIR}/{rel} goes on from its file: {e}")
                continue
            try:
                _clear(name, rel)
                now = _sha_of(copy := _copy(name, rel))
                if now not in ("none", sha, one["base"], (one["target"] or one)["base"]):
                    propose(name, gen, rel, one["doc"], copy, one["base"], sha, "restored")
                level = now == sha or _refresh(name, gen, state, rel, now)
            except (docs.Refused, core.UnsafePath, OSError, ValueError, SystemExit) as e:
                # The file cannot be made its last version, and the other archive may not have it: the operator is asked
                doc_history._log(f"archive: {name}/{docs.DIR}/{rel}: its file could not be written: {e}")
                propose(name, gen, rel, one["doc"], data, sha, sha, "unwritten")
                continue
            if not level:
                raise docs.Refused(f"{docs.DIR}/{rel} of {name} is being written: try again in a moment")


def forget() -> None:
    """Within given_up: also one that was made to lead since."""
    for path in (archive._root() / "leading").glob("*.json"):
        path.unlink(missing_ok=True)


def sweep(name: str) -> None:
    """Settle what no writer's end did: after a kill, or a change made from outside, once it was left alone."""
    gen = archive.generation(name)
    if not gen or not _load(gen) and not any(next(_folder(k, gen).glob("*"), None) for k in KINDS):
        return
    with _state(name) as (gen, state):
        _clean(gen)
        ids, bound = archive.ids(name), archive.bound(gen)
        for rel in {p["path"] for p in waiting(gen) if p["doc"] not in bound} & ids.keys():
            adopt(name, gen, rel, ids[rel])                      # killed between the archive's own save and this
        live, dead = _writers(gen)
        if not live:
            _settle(name, gen, state, live, dead, explained=False, skip={rel for rel in state if _fresh(name, rel, CALM_S)})

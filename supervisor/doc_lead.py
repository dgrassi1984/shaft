"""Documents whose version in the archive is the one that counts: the file in notes/docs/ is the instance's copy of it.

Nothing leads until the operator says so (lead), and release gives the document back to its file. Only a text accepted
here enters a leading document's history (doc_history), from where the archive takes it as it takes any other.

A writer is a run, a reply or a job. Each holds a lock on a file of its own, in which it says what every copy was when it
began: a file that nobody holds is a writer that was killed. At a writer's end its changes are settled: a version, a
version merged with what the operator wrote meanwhile, or a proposal, which waits for the operator. Nothing is dropped.

Locks, in this order: _state (one per instance) -> doc_history.lock -> the archive's own."""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import archive, core, doc_history, docs

FRESH_S = 2        # a copy changed this recently may be half written, while a writer is at work
CALM_S = 120       # a change that no writer explains is settled once its file was left alone for this long


class Unsettled(docs.Refused):
    """The copy holds something that is not settled yet."""


# -- what is kept -----------------------------------------------------------------------------------------------------
def _folder(kind: str, gen: str) -> Path:
    return archive._root() / kind / gen


def _file(gen: str) -> Path:
    return archive._root() / "leading" / f"{gen}.json"


def _load(gen: str) -> dict[str, dict]:
    """{path: {"doc", "base": the version its copy was last made from, "target": the one being written to it, or None}}"""
    try:
        return json.loads(_file(gen).read_text())
    except FileNotFoundError:
        return {}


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


@contextmanager
def _state(name: str):
    """(generation, its leading documents), to change only in here; what changed is saved by _save_json."""
    gen = archive.generation(name)
    with core.config_lock(_file(gen or f"none-{name}")):
        yield gen, _load(gen) if gen else {}


def leading(name: str) -> dict[str, dict]:
    """The instance's leading documents by path; none for an instance the archive does not know."""
    gen = archive.generation(name)
    return _load(gen) if gen else {}


# -- the copy and the head --------------------------------------------------------------------------------------------
def _copy(name: str, rel: str) -> bytes | None:
    """What the file holds, None when it is not there. core.TooBig past what may be read at all."""
    return docs.raw_copy(name, rel)


def head(name: str, rel: str) -> tuple[str, bytes]:
    """(sha, bytes) of the version that counts."""
    row = next((r for r in reversed(doc_history.rows(name, rel)) if r["sha"] != "none"), None)
    if row is None:
        raise docs.Refused(f"{docs.DIR}/{rel} has no version in its history: give it back to its file, or restore a backup")
    data = doc_history.blob(name, rel, row["sha"])
    if docs.sha(data) != row["sha"]:
        raise docs.Refused(f"the last version of {docs.DIR}/{rel} is damaged")
    return row["sha"], data


def _replace(name: str, rel: str, data: bytes, expect: str) -> bool:
    """Put these bytes in the place of the copy, whole or not at all, if it is still `expect` ("none": not there)."""
    root, path = core.instance_root(name), Path(docs.DIR, rel)
    core.safe_mkdir(root, str(path.parent))
    fd = core.open_beneath(root, path.parent.parts, os.O_RDONLY | os.O_DIRECTORY)
    tmp = f".{secrets.token_hex(8)}.shaft-copy"
    try:
        with open(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644, dir_fd=fd), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        now = _copy(name, rel)
        if (docs.sha(now) if now is not None else "none") != expect:
            return False
        os.replace(tmp, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
        return True
    finally:
        try:
            os.unlink(tmp, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def _refresh(name: str, gen: str, state: dict, rel: str, was: str) -> bool:
    """Make the copy the head again. Said before and after in the state: a kill between the two is known for what it is."""
    sha, data = head(name, rel)
    state[rel]["target"] = sha
    _save_json(_file(gen), state)
    done = _replace(name, rel, data, was)
    if done:
        state[rel]["base"] = sha
    state[rel]["target"] = None
    _save_json(_file(gen), state)
    return done


# -- writers ----------------------------------------------------------------------------------------------------------
class Writer:
    """A run, a reply or a job that can write the instance's files: begin() before it starts, end() once it is over."""

    def __init__(self, name: str):
        self.name, self._f, self._path = name, None, None

    def begin(self) -> None:
        with _state(self.name) as (gen, state):
            if not state:
                return
            live, dead = _writers(gen)
            _settle(self.name, gen, state, live, dead, explained=False)     # what a killed one left is not this one's
            path = _folder("writers", gen) / f"{time.time_ns()}-{secrets.token_hex(4)}.json"
            _save_json(path, {rel: d["base"] for rel, d in state.items()})
            self._f, self._path = path.open("r+"), path
            fcntl.flock(self._f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def end(self, ok: bool) -> None:
        """`ok`: it came to its own end. Otherwise what it left is a proposal, as if it had been killed."""
        if self._f is None:
            return
        try:
            with _state(self.name) as (gen, state):
                live, dead = _writers(gen, mine=self._path)
                ok = ok or all(_untouched(self.name, rel, one) for rel, one in state.items())
                _settle(self.name, gen, state, live, dead if ok else [*dead, self._path], explained=True,
                        started=json.loads(self._path.read_text()))
                if ok:
                    self._path.unlink(missing_ok=True)
        finally:
            self._f.close()
            self._f = None


class _Hooked(Writer):
    """A writer as the runner and the jobs hold it: what goes wrong here never costs the run. What it then changed has no
    writer, so it waits for the operator."""
    ok = True

    def begin(self) -> None:
        try:
            super().begin()
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            core.log(f"archive: {self.name}: its leading documents are not watched: {type(e).__name__}: {e}")

    def end(self, ok: bool) -> None:
        try:
            super().end(ok)
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            core.log(f"archive: {self.name}: its leading documents could not be settled: {type(e).__name__}: {e}")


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
            started: dict | None = None) -> None:
    """Bring every leading document and its copy together. `explained`: a writer just ended, and may have changed them.
    One document that cannot be settled never costs the others: its copy stays as it is, for the next time."""
    failed = False
    for rel in list(state):
        try:
            with doc_history.lock(name, rel):
                moved = _settle_one(name, gen, state, rel, live, bool(dead), explained, started or {})
            if moved:
                doc_history.follow_comments(name, rel)
                archive.take(name, rel)
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            failed = True
            core.log(f"archive: {name}/{docs.DIR}/{rel} could not be settled: {type(e).__name__}: {e}")
    if not live and not failed:                                  # all that the killed ones left is settled
        for path in dead:
            path.unlink(missing_ok=True)


def _untouched(name: str, rel: str, one: dict) -> bool:
    try:
        return (copy := _copy(name, rel)) is not None and docs.sha(copy) in (one["base"], one["target"])
    except (Exception, SystemExit):                              # noqa: BLE001: not known, so not said
        return False


def _settle_one(name: str, gen: str, state: dict, rel: str, live: list[dict], killed: bool, explained: bool,
                started: dict) -> bool:
    """Whether the document has a new version. The caller holds doc_history.lock."""
    try:
        data = _copy(name, rel)
    except core.TooBig:
        raise Unsettled("its copy is too big to read") from None
    now = docs.sha(data) if data is not None else "none"
    one, (sha, mine) = state[rel], head(name, rel)
    if one["target"] is not None:                                # killed while the copy was being replaced
        one.update(base=one["target"] if now == one["target"] else one["base"], target=None)
        _save_json(_file(gen), state)
    if now == sha:
        if one["base"] != sha:
            one["base"] = sha
            _save_json(_file(gen), state)
        return False
    if data is None or now == one["base"]:                       # deleted, or untouched while the head moved
        _refresh(name, gen, state, rel, now)
        return False
    if live and (killed or time.time() - docs._path(name, rel).stat().st_mtime < FRESH_S):
        return False                                             # told apart, or whole, once the others are done
    rows = doc_history.rows(name, rel)
    since = [d[rel] for d in [*live, started] if rel in d]
    at = min((i for s in since if (i := _last(rows, s)) is not None), default=_last(rows, one["base"]))
    theirs = at is None or any(r["by"] == "operator" for r in rows[at + 1:])
    why, text = _unfit(data, rows, now), data
    if not explained:
        why = "it was changed while nothing of the instance was running"
    if killed:
        why = "what was writing it was stopped before its end"
    if not why and theirs:
        if at is None:
            why = "the version it was written from is no longer kept"
        else:
            base = doc_history.blob(name, rel, rows[at]["sha"])
            merged, dropped = docs.merge3(base.decode(), data.decode(), mine.decode())
            text = merged.encode()
            if dropped:
                why = "it and the operator's edit change the same words"
            elif len(text) > docs.MAX_BYTES:
                why = "together with the operator's edit it is over 256 KB"
    if why:
        propose(name, gen, rel, data, one["base"], sha, why)
        _refresh(name, gen, state, rel, now)
        return False
    if text != data:                                             # both are kept: the instance's own, then the two together
        doc_history.record(name, rel, data, now, name)
    doc_history.record(name, rel, text, docs.sha(text), name)
    if text == data:
        one["base"] = now
        _save_json(_file(gen), state)
    else:
        _refresh(name, gen, state, rel, now)
    return True


def _last(rows: list[dict], sha: str) -> int | None:
    return next((i for i in range(len(rows) - 1, -1, -1) if rows[i]["sha"] == sha), None)


def _unfit(data: bytes, rows: list[dict], sha: str) -> str:
    """Why this can never be a version by itself, or ""."""
    if len(data) > docs.MAX_BYTES:
        return "it is over 256 KB"
    try:
        if not data.decode().strip():
            return "it is empty"
    except UnicodeDecodeError:
        return "it is not valid UTF-8 text"
    if (at := _last(rows, sha)) is not None and any(r["by"] == "operator" for r in rows[at + 1:]):
        return "it is an older version, from before an edit of the operator's"
    return ""


# -- proposals --------------------------------------------------------------------------------------------------------
def propose(name: str, gen: str, rel: str, data: bytes, base: str, sha: str, why: str) -> str:
    """Set the instance's text aside for the operator. On disk before its copy is replaced."""
    folder = _folder("proposals", gen)
    for p in proposals(name):
        if p["path"] == rel and p["sha"] == docs.sha(data) and p["head"] == sha:
            return p["id"]
    pid = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}-{secrets.token_hex(2)}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(os.open(folder / f"{pid}.text", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    _save_json(folder / f"{pid}.json", {"id": pid, "path": rel, "sha": docs.sha(data), "base": base, "head": sha, "why": why,
                                       "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    core.log(f"archive: {name}/{docs.DIR}/{rel}: the instance's text waits for the operator: {why}")
    return pid


def proposals(name: str) -> list[dict]:
    """What waits for the operator, the oldest first."""
    gen = archive.generation(name)
    return [json.loads(p.read_text()) for p in sorted(_folder("proposals", gen).glob("*.json"))] if gen else []


def proposal_text(name: str, pid: str) -> bytes:
    _proposal(name, pid)
    return (_folder("proposals", archive.generation(name)) / f"{pid}.text").read_bytes()


def accept(name: str, pid: str) -> int:
    """The operator takes the instance's text: a version of theirs, with what was written since where the two do not meet.
    How many pieces of the document it replaced; they stay in the version before."""
    one = _proposal(name, pid)
    for _ in range(3):
        text, sha = docs.read(name, one["path"])
        theirs = proposal_text(name, pid).decode()
        if text is None:
            merged, dropped = theirs, []
        else:
            merged, dropped = docs.merge3(archive.text(one["base"]), text, theirs)
        try:
            if merged != text:
                docs.write(name, one["path"], merged, sha)
            break
        except docs.Refused:
            if docs.read(name, one["path"])[1] == sha:
                raise
    else:
        raise docs.Refused(f"{docs.DIR}/{one['path']} keeps changing: try again in a moment")
    discard(name, pid)
    return len(dropped)


def discard(name: str, pid: str) -> None:
    _proposal(name, pid)
    folder = _folder("proposals", archive.generation(name))
    (folder / f"{pid}.json").unlink(missing_ok=True)
    (folder / f"{pid}.text").unlink(missing_ok=True)


def _proposal(name: str, pid: str) -> dict:
    if not (one := next((p for p in proposals(name) if p["id"] == pid), None)):
        raise docs.Refused("there is no such proposal (any more)")
    return one


# -- the operator's verbs ---------------------------------------------------------------------------------------------
def lead(name: str, path: str) -> None:
    """From now on the archive's version of this document is the one that counts."""
    rel = docs._rel(path)
    if not (doc := archive.ids(name).get(rel)):
        raise docs.Refused(f"{docs.DIR}/{rel} is not in the archive: add it first")
    with _state(name) as (gen, state):
        if rel in state:
            return
        live, dead = _writers(gen)
        if live:
            raise Unsettled(f"{name} is working now: try again when it is done")
        with docs.staying(name), doc_history.lock(name, rel):
            if (data := _copy(name, rel)) is None:
                raise docs.Refused(f"{docs.DIR}/{rel} is not there (any more)")
            if why := _unfit(data, [], ""):
                raise docs.Refused(f"{docs.DIR}/{rel}: {why}")
            doc_history.record(name, rel, data, docs.sha(data), name)
        if not archive.take(name, rel):
            raise docs.Refused(f"{docs.DIR}/{rel} did not reach the archive: try again")
        state[rel] = {"doc": doc, "base": docs.sha(data), "target": None}
        _save_json(_file(gen), state)


def release(name: str, path: str) -> None:
    """Give the document back to its file, which is the last version first. Done again after a kill it ends the same."""
    rel = docs._rel(path)
    with _state(name) as (gen, state):
        if rel not in state:
            return
        live, dead = _writers(gen)
        if live:
            raise Unsettled(f"{name} is working now: try again when it is done")
        _settle(name, gen, state, live, dead, explained=False)
        copy = _copy(name, rel)
        if copy is None or docs.sha(copy) != head(name, rel)[0]:
            raise Unsettled(f"{docs.DIR}/{rel} could not be made its last version: try again")
        del state[rel]
        _save_json(_file(gen), state)


def write(name: str, rel: str, data: bytes, expect: str) -> bytes | None:
    """The operator's save of a leading document, as docs.write checks it: what it held before. A copy the instance has
    changed stays as it is, and the two are brought together when it is settled."""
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
            doc_history.record(name, rel, data, docs.sha(data), "operator")
            try:
                copy = _copy(name, rel)
                if (now := docs.sha(copy) if copy is not None else "none") in ("none", state[rel]["base"]):
                    _refresh(name, gen, state, rel, now)
            except (Exception, SystemExit) as e:                 # noqa: BLE001: it is saved; the copy follows
                core.log(f"archive: the copy of {name}/{docs.DIR}/{rel} waits: {type(e).__name__}: {e}")
        if not archive.take(name, rel):
            core.log(f"archive: the last version of {name}/{docs.DIR}/{rel} is in its history, not in the archive yet")
    return before


def drop(name: str, rel: str, expect: str) -> None:
    """Before the operator's deletion of the file: it leads no more, and what only the copy held is set aside."""
    with _state(name) as (gen, state):
        if rel not in state:
            return
        with doc_history.lock(name, rel):
            sha, data = head(name, rel)
            if sha != expect:
                raise docs.Refused(f"{docs.DIR}/{rel} changed since you looked")
            copy = _copy(name, rel)
            now = docs.sha(copy) if copy is not None else "none"
            if now not in ("none", sha, state[rel]["base"]):
                propose(name, gen, rel, copy, state[rel]["base"], sha, "the operator deleted the document meanwhile")
            if now != sha and not _replace(name, rel, data, now):
                raise docs.Refused(f"{docs.DIR}/{rel} is being written: try again in a moment")
        del state[rel]
        _save_json(_file(gen), state)


def end_all(name: str) -> None:
    """The instance is being deleted, and nothing of it runs: what its copies hold is taken as its last word."""
    with _state(name) as (gen, state):
        if not state:
            return
        live, dead = _writers(gen)
        if live:
            raise docs.Refused(f"{name} is still working")
        _settle(name, gen, state, [], [], explained=True)
        for rel, one in state.items():
            if (copy := _copy(name, rel)) is None or docs.sha(copy) != head(name, rel)[0]:
                raise docs.Refused(f"{docs.DIR}/{rel} could not be settled")
        for path in dead:
            path.unlink(missing_ok=True)
        _file(gen).unlink()


def forget() -> None:
    """Another archive takes this one's place: every document follows its file again, which has all it had."""
    for path in (archive._root() / "leading").glob("*.json"):
        path.unlink(missing_ok=True)


def sweep(name: str) -> None:
    """Settle what no writer's end did: after a kill, or a change made from outside, once it was left alone."""
    if not leading(name):
        return
    with _state(name) as (gen, state):
        live, dead = _writers(gen)
        if live:
            return
        for rel in state:
            try:
                if time.time() - docs._path(name, rel).stat().st_mtime < CALM_S:
                    return
            except OSError:
                continue
        _settle(name, gen, state, live, dead, explained=False)

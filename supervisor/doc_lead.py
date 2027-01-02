"""Documents whose version in the archive is the one that counts: the file in notes/docs/ is the instance's copy of it.

Nothing leads until the operator says so (lead), and release gives the document back to its file. Only a text accepted
here enters a leading document's history (doc_history), from where the archive takes it as it takes any other.

A writer is a run, a reply or a job. Each holds a lock on a file of its own, in which it says what every copy was when it
began: a file that nobody holds is a writer that was killed. At a writer's end its changes are settled: a version, a
version merged with what the operator wrote meanwhile, or a proposal, which waits for the operator. Nothing is dropped.
Beside other writers only what changed since it began is taken for its own. Which of two at work wrote something cannot be
told, so a text of one that fails later may be a version by then; it never undoes an edit of the operator's.

Locks, in this order: _state (one per instance) -> doc_history.lock -> the archive's own."""
from __future__ import annotations

import ctypes
import errno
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
ASIDE_S = 86400    # a file that was the copy is kept this long: a process that outlives its reply may have it open
CALM_S = 120       # a change that no writer explains is settled once its file was left alone for this long


class Unsettled(docs.Refused):
    """The copy holds something that is not settled yet."""


# -- what is kept -----------------------------------------------------------------------------------------------------
def _folder(kind: str, gen: str) -> Path:
    return archive._root() / kind / gen


def _file(gen: str) -> Path:
    return archive._root() / "leading" / f"{gen}.json"


def _load(gen: str) -> dict[str, dict]:
    """{path: {"doc", "base": the version its copy was last made from, "target": the one being written to it, or None,
    "starts": the versions that writers who are gone began from, while what they wrote is not settled, "source": for a
    job's text its last one, "" when that is not known}}"""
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


_SWAP, _EXCL = 2, 4                # renameatx_np's RENAME_SWAP and RENAME_EXCL


def _renamed(source: Path, fd: int, base: str, how: int) -> bool:
    """macOS's own rename, in one step: change places (_SWAP), or only where nothing is (_EXCL)."""
    if ctypes.CDLL(None, use_errno=True).renameatx_np(-2, os.fsencode(source), fd, os.fsencode(base), ctypes.c_uint(how)) == 0:
        return True
    if (e := ctypes.get_errno()) in (errno.ENOENT, errno.EEXIST):
        return False
    raise OSError(e, os.strerror(e), base)


def _parent(name: str, rel: str) -> int:
    root, path = core.instance_root(name), Path(docs.DIR, rel)
    core.safe_mkdir(root, str(path.parent))
    return core.open_beneath(root, path.parent.parts, os.O_RDONLY | os.O_DIRECTORY)


def _aside(gen: str, rel: str, *known: str) -> Path:
    """Where a file that was the copy goes, and what it is expected to hold."""
    path = _folder("aside", gen) / f"{secrets.token_hex(8)}.text"
    _save_json(path.with_suffix(".json"), {"path": rel, "known": known, "since": time.time()})
    return path


def _replace(name: str, gen: str, rel: str, data: bytes, expect: str) -> bool:
    """Put these bytes in the place of the copy, whole or not at all, if it is still `expect` ("none": not there). The
    two files change places, so what was there is never gone: a writer may have changed it since, or still have it open."""
    fd, base = _parent(name, rel), Path(rel).name
    try:
        path = _aside(gen, rel, expect, docs.sha(data))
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
            new = _if_new(name, gen, one["path"], text, one["known"])
            if new:
                _save_json(path, {**one, "known": [*one["known"], new]})
            if not text.exists() or not 0 <= time.time() - one["since"] < ASIDE_S:
                text.unlink(missing_ok=True)
                path.unlink()
        except (Exception, SystemExit) as e:                     # noqa: BLE001: it stays, and costs the others nothing
            doc_history._log(f"archive: {path}: {type(e).__name__}: {e}")


def _if_new(name: str, gen: str, rel: str, path: Path, known: list[str]) -> str | None:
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
    propose(name, gen, rel, data, known[0], last, "it was written just as the copy was replaced")
    return sha


def _refresh(name: str, gen: str, state: dict, rel: str, was: str) -> bool:
    """Make the copy the head again. Said before and after in the state: a kill between the two is known for what it is."""
    sha, data = head(name, rel)
    state[rel]["target"] = sha
    _save_json(_file(gen), state)
    done = _replace(name, gen, rel, data, was)
    if done:
        state[rel] = {"doc": state[rel]["doc"], "base": sha}
    state[rel]["target"] = None
    _save_json(_file(gen), state)
    return done


# -- writers ----------------------------------------------------------------------------------------------------------
class Writer:
    """A run, a reply or a job that can write the instance's files: begin() before it starts, end() once it is over."""

    def __init__(self, name: str):
        self.name, self._f, self._path = name, None, None
        self.sources: dict[str, str] = {}        # of a job: {a document it published: the text it published before, or ""}

    def begin(self) -> None:
        if not leading(self.name):
            return
        with _state(self.name) as (gen, state):
            live, dead = _writers(gen)
            if not live:                                         # what a killed one left is not this one's
                _settle(self.name, gen, state, live, dead, explained=False)
            path = _folder("writers", gen) / f"{time.time_ns()}-{secrets.token_hex(4)}.json"
            _save_json(path, {rel: {"base": d["base"], "copy": _sha(self.name, rel)} for rel, d in state.items()})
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
                _settle(self.name, gen, state, live, dead if ok else [*dead, self._path], explained=True,
                        mine=mine, sources=self.sources)
                if ok:
                    self._path.unlink(missing_ok=True)
        finally:
            self._f.close()
            self._f = None


def _sha(name: str, rel: str) -> str:
    try:
        return docs.sha(copy) if (copy := _copy(name, rel)) is not None else "none"
    except (Exception, SystemExit):                              # noqa: BLE001
        return "unreadable"


def _fresh(name: str, rel: str) -> bool:
    try:
        return time.time() - docs._path(name, rel).stat().st_mtime < FRESH_S
    except OSError:
        return False


class _Hooked(Writer):
    """A writer as the runner and the jobs hold it: what goes wrong here never costs the run. What it then changed has no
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
            mine: dict | None = None, sources: dict[str, str] | None = None) -> None:
    """Bring every leading document and its copy together. `explained`: a writer just ended, and may have changed them;
    `mine`: what they were when it began. One document that cannot be settled never costs the others: its copy stays as it
    is, for the next time."""
    _look_aside(name, gen, bool(live))
    failed, gone = False, [json.loads(p.read_text()) for p in dead]
    for rel in list(state):
        try:
            with doc_history.lock(name, rel):
                new = _settle_one(name, gen, state, rel, live, gone, explained, mine or {}, sources or {})
            if new:
                doc_history.follow_comments(name, rel)
                archive.take(name, rel)
        except (Exception, SystemExit) as e:                     # noqa: BLE001
            failed = True
            doc_history._log(f"archive: {name}/{docs.DIR}/{rel} could not be settled: {type(e).__name__}: {e}")
    if not live and not failed:                                  # all that the killed ones left is settled
        for path in dead:
            path.unlink(missing_ok=True)


def _settle_one(name: str, gen: str, state: dict, rel: str, live: list[dict], killed: list[dict], explained: bool,
                mine: dict, sources: dict[str, str]) -> bool:
    """Whether the document has a new version. The caller holds doc_history.lock."""
    try:
        data = _copy(name, rel)
    except core.TooBig:
        raise Unsettled("its copy is too big to read") from None
    now = docs.sha(data) if data is not None else "none"
    one, (sha, current) = state[rel], head(name, rel)
    if one["target"] is not None:                                # killed while the copy was being replaced
        one.update(base=one["target"] if now == one["target"] else one["base"], target=None)
        _save_json(_file(gen), state)
    if now == sha:
        if one != (clean := {"doc": one["doc"], "base": sha, "target": None}):
            state[rel] = clean
            _save_json(_file(gen), state)
        return False
    if data is None or now == one["base"]:                       # deleted, or untouched while the head moved
        _refresh(name, gen, state, rel, now)
        return False
    source = sources.get(rel, one.get("source"))
    began = [d[rel]["base"] for d in [mine] if rel in d]
    changed = rel in mine and now != mine[rel]["copy"]
    if live and (killed or not changed or _fresh(name, rel)):
        # Another's, or nobody can tell whose, or perhaps half written: settled once the others are done. This writer's
        # start is kept for then, or an edit of the operator's since would be taken for one it had seen.
        if changed:
            one["starts"] = list(dict.fromkeys([*one.get("starts", []), *began]))
            if source is not None:
                one["source"] = source
            _save_json(_file(gen), state)
        return False
    starts = [*one.get("starts", []), *(d[rel]["base"] for d in [*live, *killed] if rel in d), *began]
    rows = doc_history.rows(name, rel)
    base, theirs = _from(rows, starts or [one["base"]], source)
    why, text = _unfit(data, rows, now), data
    if not explained:
        why = "it was changed while nothing of the instance was running"
    if killed:
        why = "what was writing it was stopped before its end"
    if not why and theirs:
        merged, dropped = docs.merge3(_base_text(name, rel, base), data.decode(), current.decode())
        text = merged.encode()
        if dropped:
            why = "it and the operator's edit change the same words"
        elif len(text) > docs.MAX_BYTES:
            why = "together with the operator's edit it is over 256 KB"
    if why:
        propose(name, gen, rel, data, base, sha, why)
        _refresh(name, gen, state, rel, now)
        return False
    # Both are kept, the instance's own and the two together, in one write: alone, the first would undo the operator's edit
    doc_history.record_all(name, rel, [(data, now, name), (text, docs.sha(text), name)])
    if text == data:
        state[rel] = {"doc": one["doc"], "base": now, "target": None}
        _save_json(_file(gen), state)
    else:
        _refresh(name, gen, state, rel, now)
    return True


def _from(rows: list[dict], starts: list[str], source: str | None) -> tuple[str, bool]:
    """(the version the instance's text was written from, whether the operator wrote since)."""
    if source is not None:                                       # a job writes from its own last text, not from the file
        # The operator's edit may be older than that text: the version that brought the two together is the instance's
        return source, bool(source) and _last(rows, source) is None or any(r["by"] == "operator" for r in rows)
    if gone := [s for s in starts if _last(rows, s) is None]:    # older than all that history keeps; the archive has it
        return gone[0], True
    at = min(_last(rows, s) for s in starts)
    return rows[at]["sha"], any(r["by"] == "operator" for r in rows[at + 1:])


def _base_text(name: str, rel: str, sha: str) -> str:
    if not sha:
        return ""
    try:
        return doc_history.blob(name, rel, sha).decode(errors="replace")
    except OSError:
        try:
            return archive.text(sha)
        except archive.Missing:                                  # a job's text that never became a version
            return ""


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
    return waiting(gen) if (gen := archive.generation(name)) else []


def waiting(gen: str) -> list[dict]:
    found = []
    for path in sorted(_folder("proposals", gen).glob("*.json")):
        try:
            one = json.loads(path.read_text())
            found.append({k: one[k] for k in ("id", "path", "sha", "base", "head", "why", "at")})
        except FileNotFoundError:                                # taken or discarded meanwhile
            continue
        except (OSError, ValueError, KeyError) as e:
            core.log(f"archive: a text that waits cannot be read: {path}: {type(e).__name__}: {e}")
    return found


def states() -> dict[str, dict]:
    """{document id: {"leads", "waiting": [{id, at, why}]}} of every document that leads, or has a text waiting."""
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
            waits = [{k: p[k] for k in ("id", "at", "why")} for p in texts if p["path"] == rel]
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
            merged, dropped = docs.merge3(_base_text(name, one["path"], one["base"]), text, theirs)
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
def lead(name: str, path: str, doc_id: str | None = None) -> None:
    """From now on the archive's version of this document is the one that counts. `doc_id`: only if it is still that one."""
    rel = docs._rel(path)
    with _state(name) as (gen, state):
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
            if why := _unfit(data, [], ""):
                raise docs.Refused(f"{docs.DIR}/{rel}: {why}")
            doc_history.record(name, rel, data, docs.sha(data), name)
        if not archive.take(name, rel):
            raise docs.Refused(f"{docs.DIR}/{rel} did not reach the archive: try again")
        state[rel] = {"doc": doc, "base": docs.sha(data), "target": None}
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
            if _sha(name, rel) != head(name, rel)[0]:
                raise Unsettled(f"{docs.DIR}/{rel} could not be made its last version: try again")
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


def remove(name: str, rel: str, expect: str) -> bytes | None:
    """The operator's deletion of a leading document's file: what it held, None when it does not lead (any more). What only
    the copy had is set aside. Stopped before the state is saved, nothing was deleted: the copy comes back."""
    with _state(name) as (gen, state):
        if rel not in state:
            return None
        with doc_history.lock(name, rel):
            sha, data = head(name, rel)
            if sha != expect:
                raise docs.Refused(f"{docs.DIR}/{rel} changed since you looked")
            copy, one = _copy(name, rel), state[rel]
            now = docs.sha(copy) if copy is not None else "none"
            if now not in ("none", sha, one["base"], one["target"]):
                propose(name, gen, rel, copy, one["base"], sha, "the operator deleted the document meanwhile")
            if copy is not None:
                fd = _parent(name, rel)
                try:
                    os.rename(Path(rel).name, _aside(gen, rel, now), src_dir_fd=fd)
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
        if not state:
            return
        live, dead = _writers(gen)
        if live:
            raise docs.Refused(f"{name} is still working")
        _settle(name, gen, state, live, dead, explained=True)
        for rel, one in state.items():
            if (copy := _copy(name, rel)) is None or docs.sha(copy) != head(name, rel)[0]:
                raise docs.Refused(f"{docs.DIR}/{rel} could not be settled")


def ended(gen: str) -> None:
    """The instance of this generation is gone for good: nothing of it leads."""
    _file(gen).unlink(missing_ok=True)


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
                    _save_json(_file(gen), state)
        raise


def _give_up(name: str, gen: str, state: dict) -> None:
    if _writers(gen)[0]:
        raise docs.Refused(f"{name} is working now: try again when it is done")
    for rel, one in list(state.items()):
        with doc_history.lock(name, rel):
            try:
                (sha, _), copy = head(name, rel), _copy(name, rel)
            except (docs.Refused, OSError, core.TooBig) as e:    # its file is then all there is
                doc_history._log(f"archive: {name}/{docs.DIR}/{rel} goes on from its file: {e}")
                continue
            now = docs.sha(copy) if copy is not None else "none"
            if now not in ("none", sha, one["base"], one["target"]):
                propose(name, gen, rel, copy, one["base"], sha, "a backup was put back before it was settled")
            if now != sha and not _refresh(name, gen, state, rel, now):
                raise docs.Refused(f"{docs.DIR}/{rel} of {name} is being written: try again in a moment")


def forget() -> None:
    """Within given_up: also one that was made to lead since."""
    for path in (archive._root() / "leading").glob("*.json"):
        path.unlink(missing_ok=True)


def sweep(name: str) -> None:
    """Settle what no writer's end did: after a kill, or a change made from outside, once it was left alone."""
    gen = archive.generation(name)
    if not gen or not _load(gen) and not any(_folder("aside", gen).glob("*.json")):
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

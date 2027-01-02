"""The document archive: documents the operator keeps, with every version and comment, whatever happens to the instance
that wrote them. For the operator alone: no instance can read, list or count anything here.

Every document of every instance enters by itself (archive_intake.py), but for what the operator leaves out.

For now the instance's file decides and the archive follows it. doc_history already records every version of a document;
the archive takes each one from there before history drops it. A document therefore outlives its file, its instance and
the 100 versions history keeps.

One SQLite file, .supervisor/archive/archive.db, which only this module opens. A document has an id of its own, never
made from its name or path. Its `binding` says which file it follows: a path of one *generation* of an instance. Names can
be used again after a delete, generations cannot (.supervisor/generations/<name>), so a new instance with an old name
never touches the old one's documents.

Every night the file is copied to archive/backups/, and a copy counts only after all of it was read back.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import time
import unicodedata
import zipfile
import zlib
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import archive_folder, core, docs

SCHEMA = 4                         # 1 until the first label or link, 2 until documents enter by themselves, 3 until one has a topic
KEEP_FREE = 10 * 10 ** 9            # what an export leaves on SHAFT's own disk
DAILY, WEEKLY = 7, 4               # backups kept: the last of each of 7 days, and of each of 4 weeks
BACKUP_HOUR = 3
STALE = timedelta(days=3)          # with no good backup for this long, the operator is told
BIG_BYTES = 5 * 1024 ** 3          # past this size the operator is told; nothing is ever thinned out
DETACHED = "deleting "             # before the id in .supervisor/generations/<name>: a delete has begun
CALM_S = 120                       # a new file in a kept folder enters once it has been left alone this long

_TABLES = (
    "CREATE TABLE section (id TEXT PRIMARY KEY, title TEXT NOT NULL, instance TEXT NOT NULL, generation TEXT NOT NULL UNIQUE)",
    """CREATE TABLE document (id TEXT PRIMARY KEY, section TEXT NOT NULL REFERENCES section(id), title TEXT NOT NULL,
       added TEXT NOT NULL, trashed TEXT)""",
    "CREATE TABLE blob (sha TEXT PRIMARY KEY, bytes INTEGER NOT NULL, data BLOB NOT NULL)",
    # legacy: the version's id in doc_history, which comments point at; epoch: history began again at 1, or the file moved
    """CREATE TABLE revision (id TEXT PRIMARY KEY, doc TEXT NOT NULL REFERENCES document(id), n INTEGER NOT NULL,
       epoch INTEGER NOT NULL, legacy INTEGER NOT NULL, sha TEXT REFERENCES blob(sha), author TEXT NOT NULL,
       at TEXT NOT NULL, added INTEGER NOT NULL, removed INTEGER NOT NULL, UNIQUE (doc, n), UNIQUE (doc, epoch, legacy))""",
    "CREATE INDEX revision_sha ON revision(sha)",
    """CREATE TABLE binding (doc TEXT PRIMARY KEY REFERENCES document(id), instance TEXT NOT NULL, generation TEXT NOT NULL,
       path TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 1, legacy INTEGER NOT NULL DEFAULT 0,
       problem TEXT NOT NULL DEFAULT '', UNIQUE (generation, path))""",
    """CREATE TABLE comment (doc TEXT NOT NULL REFERENCES document(id), tid TEXT NOT NULL, path TEXT NOT NULL,
       body TEXT NOT NULL, PRIMARY KEY (doc, tid, path))""",
    "CREATE TABLE folder (generation TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (generation, path))",
    # deleted for good while its folder is kept: it must not come back by itself. A digest, so no name is left behind
    "CREATE TABLE excluded (generation TEXT NOT NULL, path_sha TEXT NOT NULL, PRIMARY KEY (generation, path_sha))",
    "CREATE TABLE tombstone (id TEXT PRIMARY KEY, at TEXT NOT NULL)",
)
# What describes a document, and what joins two (archive_about.py). Since 2. off: the operator took it away, which holds
_ABOUT = (
    """CREATE TABLE label (doc TEXT NOT NULL REFERENCES document(id), kind TEXT NOT NULL, fold TEXT NOT NULL, name TEXT NOT NULL,
       by TEXT NOT NULL, at TEXT NOT NULL, off INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (doc, kind, fold))""",
    # target: also one deleted for good, and then without the version cited (rev) and its words
    """CREATE TABLE link (id TEXT PRIMARY KEY, doc TEXT NOT NULL REFERENCES document(id), target TEXT NOT NULL,
       kind TEXT NOT NULL, rev TEXT, exact TEXT NOT NULL DEFAULT '', prefix TEXT NOT NULL DEFAULT '',
       suffix TEXT NOT NULL DEFAULT '', start INTEGER NOT NULL DEFAULT 0, by TEXT NOT NULL, at TEXT NOT NULL,
       off INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX link_doc ON link(doc)",
    "CREATE INDEX link_target ON link(target)",
)
# What enters by itself (archive_intake.py). Since 3: with these tables there, every instance's documents do
_INTAKE = (
    # the section an instance's documents enter by themselves, and whose: no grant given before covers it
    "CREATE TABLE intake (section TEXT PRIMARY KEY REFERENCES section(id), generation TEXT NOT NULL UNIQUE)",
    # kind: folder ("" is all of them) or document, by the operator. Of a file with another name (archive_intake.known):
    # trash, it is the document `of`, which is in the trash; doubt, it may be one that is out, `of` says how; in, the
    # operator let it in
    """CREATE TABLE left_out (generation TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL, at TEXT NOT NULL,
       of TEXT NOT NULL DEFAULT '', PRIMARY KEY (generation, kind, path))""",
)
# What a document was sorted as (archive_sort.py). Since 4. sha: of the version read; rules: of archive_sort.RULES, 0 while
# it is still to sort; tries: in vain; fixed: the operator said whether it is a working note
_SORTING = (
    """CREATE TABLE sorting (doc TEXT PRIMARY KEY REFERENCES document(id), sha TEXT, rules INTEGER NOT NULL, tries INTEGER NOT NULL,
       title TEXT NOT NULL, about TEXT NOT NULL, working INTEGER NOT NULL, fixed INTEGER NOT NULL, at TEXT NOT NULL)""",
)
_LATER = {2: _ABOUT, 3: _INTAKE, 4: _SORTING}


class Refused(Exception):
    pass


class Missing(Refused):
    pass


class Unfit(Refused):
    """This text never can enter: only another one."""


class Unsaved(Refused):
    """An instance cannot be deleted yet: `documents` would be lost, and the operator has not agreed to that list."""

    def __init__(self, name: str, documents: list[dict]):
        self.documents, self.token = documents, token(documents)
        n = len(documents)
        super().__init__(f"{n} document{'s' if n > 1 else ''} of {name} {'are' if n > 1 else 'is'} not in the archive, or not "
                         "up to date there")


class Overtaken(Refused):
    """Something of this instance went out while the file was compared with what is out: it is to be compared again."""


class Unavailable(Refused):
    """The archive itself cannot be opened or written."""


class Busy(Unavailable):
    """It can be again in a moment."""


def _root() -> Path:
    return core.SUP_DIR / "archive"


def _path() -> Path:
    return _root() / "archive.db"


def _backups() -> Path:
    return _root() / "backups"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _id(prefix: str) -> str:
    """A UUIDv7: in the order they were made, and never to be guessed from what they name."""
    value = (time.time_ns() // 1_000_000) << 80 | 7 << 76 | secrets.randbits(12) << 64 | 2 << 62 | secrets.randbits(62)
    h = f"{value:032x}"
    return f"{prefix}_{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def _log(message: str) -> None:
    """Never in a line that begins with an instance's name: its `record` tool gives it those."""
    with suppress(OSError):
        core.log(message)


# -- the file ---------------------------------------------------------------------------------------------------------
@contextmanager
def _locked(file: str, how: int, wait: float, busy: str):
    """`wait`: for how many seconds at most, then Busy: a save or the scheduler never waits for long."""
    _root().mkdir(mode=0o700, parents=True, exist_ok=True)
    _root().chmod(0o700)
    with (_root() / file).open("a") as f:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, how | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise Busy(busy) from None
                time.sleep(0.02)
        yield


def _held(how: int):
    """Shared by everyone who has the file open, exclusive for replacing it with a backup."""
    return _locked("lock", how, 600 if how == fcntl.LOCK_EX else 1,
                   "a backup of the archive is being put back: try again in a moment")


def _intake(wait: float = 5):
    """Held from reading a document's file, history and comments until they are in the archive: what was read earlier never
    lands on what was read later, nor after the document was trashed, its instance deleted or a backup put back. Taken
    after doc_history.lock and before _held, never the other way round."""
    return _locked("intake", fcntl.LOCK_EX, wait, "the archive is taking in other changes: try again in a moment")


def _mark() -> Path:
    """There once the archive holds something: a missing file is then a lost one, not a new one."""
    return _root() / "started"


def _set_mark() -> None:
    if not _mark().exists():
        _mark().touch(mode=0o600)
        _sync_folder(_root())


def _filled() -> bool:
    return _path().exists() and _path().stat().st_size > 0


def _started() -> bool:
    return _mark().exists() or _filled()


def _open(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        for name, value, held in (("journal_mode", "DELETE", "delete"), ("synchronous", "EXTRA", 3), ("fullfsync", "ON", 1),
                                  ("foreign_keys", "ON", 1), ("secure_delete", "ON", 1)):
            db.execute(f"PRAGMA {name}={value}")
            if (got := db.execute(f"PRAGMA {name}").fetchone()[0]) != held:
                raise Unavailable(f"the archive could not be opened safely ({name} is {got})")
    except BaseException:
        db.close()
        raise
    return db


def _make(db, version: int) -> None:
    for table in (*_TABLES, *(t for v, tables in _LATER.items() if v <= version for t in tables)):
        db.execute(table)
    db.execute(f"PRAGMA user_version={version}")


def _fit(db) -> None:
    """One of an earlier version reads as one with nothing in the later tables. Inside the transaction: until then another
    process may still bring it to a later one."""
    there = {n for n, in db.execute("SELECT name FROM main.sqlite_master UNION SELECT name FROM temp.sqlite_master")}
    for tables in _LATER.values():
        if tables[0].split()[2] not in there:
            for table in tables:
                if table.startswith("CREATE TABLE"):
                    db.execute(re.sub(r" REFERENCES \w+\(id\)", "", table.replace("CREATE TABLE", "CREATE TEMP TABLE", 1)))


def _widen(db, to: int) -> None:
    """Before the first row of a later version's tables."""
    version, = db.execute("PRAGMA user_version").fetchone()
    for v, tables in _LATER.items():
        if version < v <= to:
            for table in tables:
                if table.startswith("CREATE TABLE"):
                    db.execute(f"DROP TABLE temp.{table.split()[2]}")
                db.execute(table)
            db.execute(f"PRAGMA user_version={v}")


@contextmanager
def _nothing(version: int = SCHEMA):
    with closing(sqlite3.connect(":memory:")) as db:
        _make(db, version)
        _fit(db)
        yield db


@contextmanager
def _db(write: bool = False):
    """One transaction on the archive. Reading one that was never started finds it empty and makes nothing."""
    path = _path()
    if not write and not _started():
        with _nothing(1) as db:
            yield db
        return
    try:
        with _held(fcntl.LOCK_SH):
            empty = not _filled()
            if empty and _mark().exists():    # never a fresh, empty archive in the place of a lost one
                raise Unavailable("the archive's file is gone or empty: " + (
                    "put a backup back (`shaft archive backups`)" if _kept() else
                    "there is no backup; to begin a new archive, delete .supervisor/archive/started"))
            if empty:
                os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
            with closing(_open(path)) as db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    version, = db.execute("PRAGMA user_version").fetchone()
                    fresh = version == 0 and not _mark().exists() and not db.execute("SELECT 1 FROM sqlite_master").fetchone()
                    if fresh and not write:                      # its first write was stopped: it is still to begin
                        with _nothing(1) as none:
                            yield none
                        db.execute("ROLLBACK")
                        return
                    if fresh:
                        _make(db, 1)
                    elif version == 0 or version > SCHEMA and write:
                        raise Unavailable("the archive was written by a newer SHAFT: this one only reads it" if version
                                          else "the archive's file is damaged: see `shaft archive backups`")
                    _fit(db)
                    yield db
                    db.execute("COMMIT")
                    _set_mark()                                  # also when who made the archive was stopped before this
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
    except (sqlite3.Error, OSError) as e:
        locked = getattr(e, "sqlite_errorcode", 0) & 255 == sqlite3.SQLITE_BUSY
        raise (Busy if locked else Unavailable)(f"the archive cannot be used: {e}") from e


# -- which instance ---------------------------------------------------------------------------------------------------
def _generation_path(name: str) -> Path:
    if not core.NAME_RE.match(name):
        raise Refused(f"not an instance name: {name!r}")
    return core.SUP_DIR / "generations" / name


def generation(name: str) -> str:
    """The id of the instance that has this name now, "" when it was given none (nothing of it was ever archived) or is
    being deleted."""
    found = _generation_file(name)
    return "" if found.startswith(DETACHED) else found


def _generation_file(name: str) -> str:
    try:
        return _generation_path(name).read_text().strip()
    except FileNotFoundError:
        return ""


def _attach(name: str) -> None:
    """A delete that was stopped is begun again, or its instance goes on after all: its documents follow it again."""
    if _generation_file(name).startswith(DETACHED):
        with _intake():
            if (found := _generation_file(name)).startswith(DETACHED):
                _write_generation(name, found.removeprefix(DETACHED))


def forget_generation(name: str) -> None:
    """A delete is done, or a new instance is about to be made: what the archive keeps under this name belongs to an
    earlier one. Only now what the operator agreed to lose goes: a delete that was stopped may not go on."""
    if (found := _generation_file(name)).startswith(DETACHED):
        from . import doc_lead
        doc_lead.ended(found.removeprefix(DETACHED))
    if (path := _generation_path(name)).exists():
        path.unlink(missing_ok=True)


def _write_generation(name: str, value: str) -> str:
    path = _generation_path(name)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{name}.{secrets.token_hex(6)}")
    try:
        with tmp.open("x") as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return value


def _need_generation(name: str) -> str:
    core.instance_root(name)
    _attach(name)
    with core.config_lock(_generation_path(name)):
        return generation(name) or _write_generation(name, _id("gen"))


# -- taking versions in -----------------------------------------------------------------------------------------------
_taken: dict[str, tuple] = {}      # document -> what its history, comments and name looked like when last taken in
_comments: dict[str, tuple] = {}   # instance -> (its comments file's stamp, what doc_comments.stored gave)
_refused: dict[tuple, str] = {}    # a file of a kept folder that never can enter as it is -> its version
_told: dict[tuple, str] = {}       # ... and why one did not this time: said once in the log, and tried again


def _stamp(path: Path) -> tuple | None:
    try:
        st = path.stat()
    except (FileNotFoundError, NotADirectoryError):              # any other error is not knowing: never "nothing there"
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _looks(name: str, rel: str, title: str) -> tuple:
    from . import doc_comments, doc_history
    return (_stamp(_path())[:1] if _path().exists() else None, name, rel, title, _stamp(docs._path(name, rel)),
            _stamp(doc_history._folder(name, rel) / "index.jsonl"), _stamp(doc_comments._path(name)))


def _threads(name: str, rel: str) -> dict[str, str] | None:
    """A document's threads as they are kept, packed, by id; None when the instance has no comments file."""
    from . import doc_comments
    stamp = _stamp(doc_comments._path(name))                     # before the read: a newer file is read again next time
    if stamp is None:
        return None
    if (hit := _comments.get(name)) is None or hit[0] != stamp:
        hit = _comments[name] = (stamp, doc_comments.stored(name))
    if hit[1] is None:
        return None
    return {tid: json.dumps(t, ensure_ascii=False) for tid, t in hit[1][1].get(rel, {}).items()}


def _posts(body: str) -> set[str]:
    return {p["pid"] for p in json.loads(body)["posts"]}


def _other_comments(name: str, kept: dict[str, str]) -> bool:
    """Whether the comments file read last is not the one these threads came from: it was lost and began again at c1, so
    its numbers are others'."""
    following, by_doc, gone = _comments[name][1]
    now = {tid: gone | {p["pid"] for p in t["posts"]} for threads in by_doc.values() for tid, t in threads.items()}
    return any(int(tid[1:]) >= following or tid in now and not now[tid] & _posts(body) for tid, body in kept.items())


def _versions(name: str, rel: str, epoch: int, last: int, seen: tuple | None) -> tuple[int, list[tuple], str]:
    """The versions in doc_history after the one taken last, `seen` as (sha, when) (() when that is not to be checked):
    (their epoch, [(row, (sha, size, its packed bytes) or None for a deletion)], what is wrong with them)."""
    from . import doc_history
    for attempt in range(3):
        rows = doc_history.rows(name, rel)
        if last and rows and seen != ():
            same = next((r for r in rows if r["id"] == last), None)
            if not (rows[0]["id"] > last or same and seen and same["at"] == seen[1] and seen[0] in (
                    same["sha"], _blob_sha(name, rel, same["sha"]))):
                epoch, last = epoch + 1, 0                       # history was forgotten and began again at 1
        out, problem = [], ""
        try:
            for row in rows:
                if row["id"] <= last:
                    continue
                data = None
                if row["sha"] != "none":
                    data = (doc_history._folder(name, rel) / "blobs" / row["sha"]).read_bytes()
                    if docs.sha(data) != row["sha"]:             # before 2027 history replaced a byte that is no text
                        try:
                            now = docs.raw(name, rel)
                        except core.TooBig:
                            now = None
                        if docs.sha(now) == row["sha"]:
                            data = now
                        else:                                    # all there is of it: never skipped, or it would be lost
                            problem = f"The version of {row['at']} is kept as its history had it, not as it was written."
                out.append((row, None if data is None else (docs.sha(data), len(data), zlib.compress(data))))
            return epoch, out, problem
        except FileNotFoundError:                                # dropped by history meanwhile: its index moved on too
            if attempt == 2:
                raise
    raise AssertionError


def _blob_sha(name: str, rel: str, sha: str) -> str | None:
    from . import doc_history
    with suppress(OSError):
        return docs.sha((doc_history._folder(name, rel) / "blobs" / sha).read_bytes())


def _put(db, doc: str, epoch: int, rows: list[tuple]) -> None:
    n, = db.execute("SELECT COALESCE(MAX(n), 0) FROM revision WHERE doc=?", (doc,)).fetchone()
    for row, data in rows:
        n += 1
        if data is not None:
            db.execute("INSERT OR IGNORE INTO blob VALUES (?, ?, ?)", data)
        db.execute("INSERT INTO revision VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (_id("rev"), doc, n, epoch, row["id"], data and data[0], row["by"], row["at"], row["added"], row["removed"]))


def _deleted_comments(name: str, rel: str, kept: dict[str, str]) -> set[str]:
    """Those of these threads that the operator deleted, as their file says: one it merely does not have may be from a
    file that was lost."""
    _, by_doc, gone = _comments[name][1]
    return {tid for tid, body in kept.items() if tid not in by_doc.get(rel, {}) and gone & _posts(body)}


def _put_comments(db, doc: str, rel: str, threads: dict[str, str] | None, deleted: set[str] = frozenset()) -> None:
    """As they are now, without those the operator deleted."""
    for tid, body in (threads or {}).items():
        db.execute("INSERT INTO comment VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET body=excluded.body", (doc, tid, rel, body))
    for tid in deleted:
        db.execute("DELETE FROM comment WHERE doc=? AND tid=? AND path=?", (doc, tid, rel))


def _take(name: str, gen: str, doc: str, rel: str, title: str | None = None, wait: float = 5) -> bool:
    """Bring one document up to its file's history. All of it in one transaction: after a crash it is simply done again.
    Whether the archive now has all that history has."""
    with _intake(wait):
        return _take_held(name, gen, doc, rel, title)


def _take_held(name: str, gen: str, doc: str, rel: str, title: str | None = None) -> bool:
    if generation(name) != gen:                                  # deleted, and perhaps another one has its name
        return False
    title = docs.shown_title(name, rel) if title is None else title
    looks = _looks(name, rel, title)
    if _taken.get(doc) == looks:
        return True
    with _db() as db:
        row = db.execute("SELECT b.epoch, b.legacy, b.problem, d.title FROM binding b JOIN document d ON d.id=b.doc "
                         "WHERE b.doc=? AND b.path=? AND d.trashed IS NULL", (doc, rel)).fetchone()
        if row is None:
            return False
        cursor, had = row[:2], row[2:]
        if title != had[1]:                                      # the caller's may be from before a later rename
            title = docs.shown_title(name, rel)
        seen = db.execute("SELECT COALESCE(sha, 'none'), at FROM revision WHERE doc=? AND epoch=? AND legacy=?", (doc, *cursor)).fetchone()
        kept = dict(db.execute("SELECT tid, body FROM comment WHERE doc=? AND path=?", (doc, rel)).fetchall())
    epoch, rows, problem = _versions(name, rel, *cursor, seen)
    threads, now = _threads(name, rel), docs.digest(name, rel)
    if other := threads is not None and _other_comments(name, kept):
        kept = {}
    there = now is not None
    if now == "too-big":
        problem = "Its file is over 256 KB now: this is the last version that was not."
    elif not rows and had[0].startswith("The version of"):
        problem = had[0]
    has = (problem, title if there else had[1])
    deleted = _deleted_comments(name, rel, kept) if threads is not None and there else set()
    same = threads is None or threads.items() <= kept.items()
    if rows or has != had or not same or other or deleted:       # a write is dear: never one document for another's comment
        with _db(write=True) as db:
            if db.execute("SELECT epoch, legacy FROM binding WHERE doc=? AND path=?", (doc, rel)).fetchone() != cursor:
                return False                                     # a backup was put back meanwhile
            _put(db, doc, epoch, rows)
            if other:                                            # the earlier file's stay, out of the new one's way
                db.execute("UPDATE comment SET path=? WHERE doc=? AND path=?", (f"{rel} {_id('before')}", doc, rel))
            _put_comments(db, doc, rel, threads, deleted)
            if rows:
                db.execute("UPDATE binding SET epoch=?, legacy=? WHERE doc=?", (epoch, rows[-1][0]["id"], doc))
            db.execute("UPDATE binding SET problem=? WHERE doc=?", (has[0], doc))
            db.execute("UPDATE document SET title=? WHERE id=?", (has[1], doc))
    _taken[doc] = looks
    return True


def take(name: str, rel: str) -> bool:
    """Bring this document up to its history now. Whether the archive has all of it."""
    try:
        gen = generation(name)
        return bool(gen and (doc := ids(name).get(rel)) and _take(name, gen, doc, rel))
    except (Exception, SystemExit) as e:                         # noqa: BLE001: its history keeps it until it can
        _log(f"archive: {name}/{docs.DIR}/{rel} was not copied to the archive: {type(e).__name__}: {e}")
        return False


def may_drop(name: str, rel: str) -> bool:
    """Before doc_history drops versions of a document: whether the archive has all it wants of them. Its caller holds
    doc_history.lock. When the archive cannot be written the versions stay where they are."""
    try:
        if not _started() or not (gen := generation(name)):
            return not _generation_file(name)                    # in a delete nothing is dropped: it may be stopped
        with _db() as db:
            row = db.execute("SELECT d.id, d.trashed FROM binding b JOIN document d ON d.id=b.doc "
                             "WHERE b.generation=? AND b.path=?", (gen, rel)).fetchone()
        return not row or bool(row[1]) or _take(name, gen, row[0], rel, wait=0.5)
    except (Exception, SystemExit) as e:                         # noqa: BLE001: history goes on whatever happens here
        _log(f"archive: versions of {name}/{docs.DIR}/{rel} wait for the archive: {type(e).__name__}: {e}")
        return False


def _in(folder: str, rel: str) -> bool:
    return not folder or rel.startswith(folder + "/")


def _path_sha(rel: str) -> str:
    return hashlib.sha256(rel.encode()).hexdigest()


def _missing(db, gen: str, listing: list[dict]) -> dict[str, str]:
    """{a document whose file is gone: its last text}: a new file with that text was probably moved there."""
    there = {d["path"] for d in listing}
    return {doc: sha for doc, path, sha in db.execute(
        "SELECT b.doc, b.path, (SELECT sha FROM revision WHERE doc=b.doc AND sha IS NOT NULL ORDER BY n DESC LIMIT 1) "
        "FROM binding b JOIN document d ON d.id=b.doc WHERE b.generation=? AND d.trashed IS NULL", (gen,))
        if path not in there and sha}


def _moves(db, name: str, gen: str, listing: list[dict]) -> dict[str, str]:
    """{document whose file is gone: where it probably is now}: a file that holds its last text, or did since then."""
    from . import doc_history
    if not (gone := _missing(db, gen, listing)):
        return {}
    bound = {p for p, in db.execute("SELECT path FROM binding WHERE generation=?", (gen,))}
    taken = {d["sha"] for d in listing if d["path"] in bound}
    free, out = [d for d in listing if d["path"] not in bound], {}
    for doc, sha in gone.items():
        if sha in taken:
            continue
        place = next((d["path"] for d in free if d["sha"] == sha and d["path"] not in out.values()), None)
        if place is None:                                        # written again since it was moved
            at = _head(db, doc)[3]
            place = next((d["path"] for d in free if d["path"] not in out.values() and any(
                r["sha"] == sha and r["at"] >= at for r in doc_history.rows(name, d["path"]))), None)
        if place is not None:
            out[doc] = place
    return out


class Rules:
    """What of an instance enters by itself. The rule of the nearest folder holds; without one, everything does once
    documents enter by themselves at all (`auto`)."""

    def __init__(self, db, gen: str, auto: bool | None = None):
        self.auto = db.execute("PRAGMA user_version").fetchone()[0] >= 3 if auto is None else auto
        self.folders = {p: True for p, in db.execute("SELECT path FROM folder WHERE generation=?", (gen,))}
        out = db.execute("SELECT kind, path, of FROM left_out WHERE generation=?", (gen,)).fetchall()
        self.folders |= {p: False for kind, p, _ in out if kind == "folder"}
        self.out = {p for kind, p, _ in out if kind == "document"}
        self.held = {p: (kind, of) for kind, p, of in out if kind in ("trash", "doubt")}
        self.let = {p for kind, p, _ in out if kind == "in"}
        self.gone = {p for p, in db.execute("SELECT path_sha FROM excluded WHERE generation=?", (gen,))}

    def of(self, folder: str) -> bool:
        """Whether new documents of this folder enter."""
        while folder not in self.folders and folder:
            folder = folder.rpartition("/")[0]
        return self.folders.get(folder, self.auto)

    def enters(self, rel: str) -> bool:
        """As of(), for a document: one that was let in by itself, and not one that was left out or deleted for good, or that
        may be one under a new name."""
        return _path_sha(rel) not in self.gone and (rel in self.let or rel not in self.out and rel not in self.held
                                                    and self.of(rel.rpartition("/")[0]))

    @property
    def any(self) -> bool:
        return self.of("") or any(self.folders.values()) or bool(self.let)


def decided(db, gen: str, rel: str) -> str:
    """"in" or "out" where the operator said so of this file or its folder, "" where they did not. Asked in the transaction
    that writes what a scan found: what they said while it looked wins. "out" also of one that is in by now: nothing is to be
    written of it."""
    if db.execute("SELECT 1 FROM binding WHERE generation=? AND path=?", (gen, rel)).fetchone():
        return "out"
    rules = Rules(db, gen, True)
    return "out" if not rules.enters(rel) else "in" if rel in rules.let else ""


def _new(name: str, gen: str, calm: float, leaving: bool, auto: bool | None = False) -> list[dict]:
    """The files that are to enter now, the last changed first. `auto`: also those no kept folder brings (None: once any do).
    `leaving`: the instance is about to go, so nothing waits for where it came from to be settled."""
    with _db() as db:
        rules = Rules(db, gen, auto)
        if not rules.any:
            return []
        listing = docs.listing(name)
        bound = {p for p, in db.execute("SELECT path FROM binding WHERE generation=?", (gen,))}
        held = () if leaving else {*(_moved_whole if auto else _moves)(db, name, gen, listing).values()}
    new = [d for d in listing if d["path"] not in bound and d["path"] not in held and rules.enters(d["path"])
           and abs(time.time() - d["mtime"]) >= calm and (leaving or _refused.get((gen, d["path"])) != d["sha"])]
    return sorted(new, key=lambda d: (gen, d["path"]) in _told)    # one that failed before keeps no other waiting


def _moved_whole(db, name: str, gen: str, listing: list[dict]) -> dict[str, str]:
    """_moves, where nobody is asked: only a file last written before the document's last version was seen. One written
    after that merely says the same, as two that begin from one form do. Nor one the operator let in as one of its own."""
    let = {p for p, in db.execute("SELECT path FROM left_out WHERE generation=? AND kind='in' "
                                  "AND path NOT IN (SELECT path FROM binding WHERE generation=?)", (gen, gen))}
    listing = [d for d in listing if d["path"] not in let]
    written = {d["path"]: d["mtime"] for d in listing}
    return {doc: rel for doc, rel in _moves(db, name, gen, listing).items()
            if written[rel] <= datetime.fromisoformat(_head(db, doc)[3]).timestamp() + 1}


def _outs(db, gen: str) -> set[tuple[str, str]]:
    """What is out of this instance: deleted for good, in the trash, left out. And what is kept in a folder that is out."""
    return {("gone", p) for p, in db.execute("SELECT path_sha FROM excluded WHERE generation=?", (gen,))} \
        | {("trash", doc) for doc, in db.execute("SELECT d.id FROM document d JOIN binding b ON b.doc=d.id "
                                                 "WHERE b.generation=? AND d.trashed IS NOT NULL", (gen,))} \
        | set(db.execute("SELECT kind, path FROM left_out WHERE generation=? AND kind IN ('folder', 'document', 'in')", (gen,)).fetchall()) \
        | {("kept", p) for p, in db.execute("SELECT path FROM folder WHERE generation=?", (gen,))}


def _more_out(then: set[tuple[str, str]], now: set[tuple[str, str]]) -> bool:
    """Whether something went out since: it was added, or what kept it in was taken away."""
    keeps = ("in", "kept")
    return any(kind not in keeps for kind, _ in now - then) or any(kind in keeps for kind, _ in then - now)


def _enter(name: str, gen: str, new: list[dict], failed: dict[str, str] | None = None, until: float | None = None) -> int:
    """Take these in. `failed`: of an instance about to go, it tells why a file could not enter. `until`: no further one is
    begun after this moment."""
    from . import archive_intake

    def look() -> tuple:
        with _db() as db:                                        # first: what goes out while the rest is read is seen as new
            outs = _outs(db, gen)
        return outs, archive_intake.outside(name, gen)           # with that read closed: the operator's writes wait for it
    count, (outs, outside) = 0, look() if new else (None, None)
    for d in new:
        rel = d["path"]
        if failed is None and low_space():
            break
        try:
            while True:
                if archive_intake.known(name, gen, d, outside, outs):
                    break
                try:
                    if add(name, rel, _folder_of=gen, _sha=d["sha"], _outs_then=outs):
                        count += 1
                        outs.discard(("in", rel))                # it is in: that was for this
                    break
                except Overtaken:                                # this may be what went out just now, under another name
                    outs, outside = look()
        except Unavailable:
            raise
        except (Exception, SystemExit) as e:                     # noqa: BLE001: one document never costs the others
            if failed is not None:
                failed[rel] = str(e).removeprefix(f"{docs.DIR}/{rel} ")
                continue
            if isinstance(e, Unfit):
                _refused[gen, rel] = d["sha"]
            if _told.get((gen, rel)) != str(e):
                _told[gen, rel] = str(e)
                _log(f"archive: {name}/{docs.DIR}/{rel} did not enter the archive: {e}")
        if until is not None and time.monotonic() >= until:
            break
    return count


def _enrol(name: str, gen: str, calm: float = CALM_S) -> int:
    """Take in the new files of the folders the operator keeps, at once."""
    from . import archive_intake
    if low_space() or not (new := _new(name, gen, calm, False)):
        return 0
    archive_intake.start()                                       # first: a grant made before must not show these
    return _enter(name, gen, new)


def low_space() -> bool:
    """Too little is free on the disk for documents to enter by themselves. What is in still takes in its changes."""
    place = _root()
    return shutil.disk_usage(place if place.exists() else core.PROJECT).free < KEEP_FREE


def sync(name: str) -> None:
    """Take in what this instance's archived documents have gained, and the new files of its kept folders."""
    if not core.paused_alone(name):                              # a delete pauses it first, and resuming it ends one
        _attach(name)
    if not _started() or not (gen := generation(name)):
        return
    from . import doc_lead
    try:
        doc_lead.sweep(name)
    except (Exception, SystemExit) as e:                         # noqa: BLE001: the others are taken in anyway
        _log(f"archive: {name}: its leading documents could not be settled: {type(e).__name__}: {e}")
    _enrol(name, gen)
    with _db() as db:
        rows = db.execute("SELECT b.doc, b.path FROM binding b JOIN document d ON d.id=b.doc "
                          "WHERE b.generation=? AND d.trashed IS NULL", (gen,)).fetchall()
    from . import display_names
    names = display_names.names() if rows else {}
    for doc, rel in rows:
        try:
            _take(name, gen, doc, rel, docs._shown_title(names, name, rel))
        except Unavailable:
            raise
        except (Exception, SystemExit) as e:                     # noqa: BLE001: one document never costs the others
            _problem(doc, f"Its latest changes could not be copied: {e}")
            _log(f"archive: {name}/{docs.DIR}/{rel} was not copied to the archive: {type(e).__name__}: {e}")


def _problem(doc: str, text: str) -> None:
    with _db(write=True) as db:
        db.execute("UPDATE binding SET problem=? WHERE doc=? AND problem<>?", (text, doc, text))


def token(documents: list[dict]) -> str:
    """Names one list of unsaved(): agreeing to it agrees to no other."""
    return hashlib.sha256(json.dumps([[d[k] for k in ("path", "why", "sha")] for d in documents]).encode()).hexdigest()[:16]


def unsaved(name: str) -> list[dict]:
    """What deleting an instance now would lose, [{"path", "why", "sha"}]: the documents that are not in the archive, and
    that the delete could not put there or bring up to date. Nothing for an instance the operator left out, of which the
    archive keeps nothing. It only reads."""
    gen = _generation_file(name).removeprefix(DETACHED)
    if not (core.INSTANCES / name).is_dir():
        return []
    why: dict[str, str] = {}
    listing = docs._listing(name, unreadable=lambda rel, e: why.setdefault(rel, f"could not be read: {e}"))
    with _db() as db:
        bound = {rel: (doc, trashed, epoch, legacy, _head(db, doc)[1]) for doc, rel, trashed, epoch, legacy in db.execute(
            "SELECT b.doc, b.path, d.trashed, b.epoch, b.legacy FROM binding b JOIN document d ON d.id=b.doc "
            "WHERE b.generation=?", (gen,)).fetchall()}
        rules = Rules(db, gen, True)
        kept = rules.any
        was = {doc: rel for rel, (doc, *_) in bound.items()}
        origin = {place: was[doc] for doc, place in _moves(db, name, gen, listing).items()}
    waits = _waiting(gen, {doc: rel for rel, (doc, *_) in bound.items()})
    if not bound and not kept:
        if not waits:
            return []
        why.clear()                                              # the archive keeps nothing of it, but these would go
    shas = {d["path"]: d["sha"] for d in listing}
    for rel in {*shas, *bound} - set(why) if bound or kept else ():
        doc, trashed, epoch, legacy, sha = bound.get(rel, (None, None, 1, 0, None))
        if trashed:
            if shas.get(rel, sha) != sha:
                why[rel] = "is in the archive's trash, without its latest changes"
        elif doc is None and not rules.enters(rel):
            why[rel] = (f"is not in the archive: it was probably moved from {origin[rel]}, which is" if rel in origin
                        else "is not in the archive")
        else:
            try:                                                 # what the delete will do with it, short of writing
                if rel in shas and (data := _fitting(name, rel)) is not None and doc is None:
                    _valid(rel, data)
                _versions(name, rel, epoch, legacy, ())
                _threads(name, rel)
            except (Exception, SystemExit) as e:                 # noqa: BLE001: told, and for the operator to decide
                why[rel] = str(e).removeprefix(f"{docs.DIR}/{rel} ") if isinstance(e, Unfit) else \
                    f"its latest changes cannot be copied: {e}"
    for rel, ids in waits.items():
        why[rel] = "; ".join(filter(None, [why.get(rel), *(f"a text {name} wrote waits for your decision ({i})" for i in ids)]))
    return [{"path": rel, "why": why[rel], "sha": _mark_of(name, rel, shas.get(rel, ""))} for rel in sorted(why)]


def _waiting(gen: str, paths: dict[str, str]) -> dict[str, list[str]]:
    """{path: ids} of the texts that wait for the operator. `paths`: {document: where it is now}."""
    from . import doc_lead
    found: dict[str, list[str]] = {}
    for p in doc_lead.waiting(gen):
        found.setdefault(paths.get(p["doc"], p["path"]), []).append(p["id"])
    return found


def _mark_of(name: str, rel: str, sha: str) -> str:
    """Which version of a document an agreement is about: its digest, or its size and date when it is too big to read."""
    with suppress(OSError, ValueError, docs.Refused):
        try:
            return docs.sha(docs.raw(name, rel))
        except core.TooBig:
            st = docs._path(name, rel).stat()
            return f"{st.st_size} {st.st_mtime_ns}"
    return sha


def settle(name: str, agreed: str = "") -> set[str]:
    """Before an instance is deleted: Unsaved, unless the operator agreed to lose just what it lists (`agreed`: its
    token). The paths they agreed to. It only reads."""
    left = unsaved(name)
    if left and token(left) != agreed:
        raise Unsaved(name, left)
    return {d["path"] for d in left}


def retire(name: str, agreed: str = "") -> None:
    """The instance is being deleted, from its next step on: its documents are taken in as they are now, and from here
    they follow nothing. What goes missing piece by piece is then never taken for the operator's own deletions."""
    from . import archive_intake, doc_lead
    waited = _waiting(gen, bound(gen)) if (gen := generation(name)) else {}      # before the list that was agreed to
    given_up = settle(name, agreed)
    _attach(name)
    if (core.INSTANCES / name).is_dir() and _new(name, generation(name), 0, True, True):
        archive_intake.start()                                   # deleted before these had entered
        _need_generation(name)
    if not generation(name):
        return
    with doc_lead._state(name) as (gen, _):                      # no text of another instance comes in until it is detached
        _retire(name, gen, given_up, waited)


def _retire(name: str, gen: str, given_up: set[str], waited: dict[str, list[str]]) -> None:
    from . import doc_history, doc_lead
    if (core.INSTANCES / name).is_dir():
        doc_lead.end_all(name)
        failed: dict[str, str] = {}
        _enter(name, gen, _new(name, gen, 0, True, None), failed)
        with _db() as db:
            rows = db.execute("SELECT b.doc, b.path FROM binding b JOIN document d ON d.id=b.doc "
                              "WHERE b.generation=? AND d.trashed IS NULL", (gen,)).fetchall()
        for doc, rel in rows:
            try:
                sha = docs.digest(name, rel)
                if sha not in (None, "too-big"):
                    doc_history.observe(name, {rel: sha})
                _take(name, gen, doc, rel)
                with _db() as db:
                    if sha not in (None, "too-big", _head(db, doc)[1]):
                        failed[rel] = "its last text did not reach its history"
            except Unavailable:
                raise
            except (Exception, SystemExit) as e:                 # noqa: BLE001: refused before anything of it goes
                failed[rel] = str(e)
        for rel, e in failed.items():
            if rel not in given_up:
                raise Refused(f"{docs.DIR}/{rel} could not be copied to the archive: {e}")
        # A text found just now was in no list, also where its document was
        new = {rel for rel, ids in _waiting(gen, bound(gen)).items() if set(ids) - set(waited.get(rel, ()))}
        left = unsaved(name)
        if any(d["path"] not in given_up or d["path"] in new for d in left):
            raise Unsaved(name, left)
    with _intake():
        _write_generation(name, DETACHED + gen)                  # nothing of it leads from here (generation)


# -- the operator's verbs ---------------------------------------------------------------------------------------------
def _fitting(name: str, rel: str) -> bytes | None:
    try:
        data = docs.raw(name, rel)
    except core.TooBig:
        data = bytes(docs.MAX_BYTES + 1)
    if data is not None and len(data) > docs.MAX_BYTES:
        raise Unfit(f"{docs.DIR}/{rel} is over 256 KB: too big for the archive")
    return data


def _valid(rel: str, data: bytes) -> None:
    try:
        data.decode()
    except UnicodeDecodeError:
        raise Unfit(f"{docs.DIR}/{rel} is not valid UTF-8 text") from None


def add(name: str, path: str, _folder_of: str = "", _sha: str = "", _outs_then: set | None = None) -> str:
    """Put a document in the archive with all the versions and comments there are. Its id, also when it was in already.
    `_folder_of`: by itself, as of that generation; "" when that is no longer wanted, or
    the file no longer has the text it was looked at with (`_sha`). `_outs_then`: what was out when it was compared with
    that; Overtaken where more is by now."""
    from . import archive_intake, doc_history
    rel = docs._rel(path)
    gen = _folder_of or _need_generation(name)
    if (data := _fitting(name, rel)) is None:
        raise Missing(f"{docs.DIR}/{rel} is not there (any more)")
    if _sha not in ("", "too-big", docs.sha(data)):
        return ""
    _valid(rel, data)
    doc_history.observe(name, {rel: docs.sha(data)})
    with _intake():
        epoch, rows, problem = _versions(name, rel, 1, 0, None)
        last = rows[-1][1] if rows else None
        if last is None or last[0] != docs.sha(docs.raw(name, rel)):      # never an older text in the place of this one
            raise Refused(f"{docs.DIR}/{rel} could not be read into its history: try again")
        threads, title = _threads(name, rel), docs.shown_title(name, rel)
        with _db(write=True) as db:
            if generation(name) != gen:
                raise Refused(f"{name} was deleted meanwhile")
            rules = Rules(db, gen)
            if _folder_of and (not rules.enters(rel)
                               or db.execute("SELECT 1 FROM binding WHERE generation=? AND path=?", (gen, rel)).fetchone()):
                return ""                                            # taken in, deleted for good or left out meanwhile
            if _outs_then is not None and _more_out(_outs_then, _outs(db, gen)):
                raise Overtaken()
            db.execute("DELETE FROM left_out WHERE generation=? AND kind<>'folder' AND path=?", (gen, rel))
            if row := db.execute("SELECT doc FROM binding WHERE generation=? AND path=?", (gen, rel)).fetchone():
                db.execute("UPDATE document SET trashed=NULL WHERE id=?", row)
                return row[0]
            if rules.auto:                                           # never the one of before, which others may see
                section = (archive_intake.section(db, name, gen),)
            elif (section := db.execute("SELECT id FROM section WHERE generation=?", (gen,)).fetchone()) is None:
                section = (_id("sec"),)
                db.execute("INSERT INTO section VALUES (?, ?, ?, ?)", (*section, _own_title(db, name), name, gen))
            doc = _id("doc")
            db.execute("INSERT INTO document VALUES (?, ?, ?, ?, NULL)", (doc, *section, title, _now()))
            db.execute("INSERT INTO binding VALUES (?, ?, ?, ?, ?, ?, ?)", (doc, name, gen, rel, epoch, rows[-1][0]["id"], problem))
            db.execute("DELETE FROM excluded WHERE generation=? AND path_sha=?", (gen, _path_sha(rel)))
            _put(db, doc, epoch, rows)
            _put_comments(db, doc, rel, threads)
    from . import doc_lead
    doc_lead.adopt(name, gen, rel, doc)
    _log(f"archive: {name}/{docs.DIR}/{rel} is in the archive ({len(rows)} version(s), {len(threads or {})} comment(s))")
    return doc


def _own_title(db, name: str) -> str:
    """A section's name is told by: never one that another has."""
    taken = {t.casefold() for t, in db.execute("SELECT title FROM section")}
    return next(t for n in range(1, len(taken) + 2) if (t := name if n == 1 else f"{name} {n}").casefold() not in taken)


def keep_folder(name: str, path: str, on: bool) -> int:
    """Keep a folder ("" is all of notes/docs/): every document in it, and each new one by itself. How many entered now.
    Turning it off leaves what is in. Once everything enters by itself, off is leaving the folder out, and on ends that."""
    from . import archive_intake
    folder, gen = docs.folder(path), _need_generation(name)
    with _db(write=True) as db:
        if auto := Rules(db, gen).auto:
            pass
        elif on:
            db.execute("INSERT OR IGNORE INTO folder VALUES (?, ?)", (gen, folder))
        else:
            db.execute("DELETE FROM folder WHERE generation=? AND path=?", (gen, folder))
    if auto:
        archive_intake.leave_out(name, "folder", folder, not on)
    return _enrol(name, gen, 0) if on else 0


def _kept_folders(db, gen: str) -> list[str]:
    rules = Rules(db, gen)
    return sorted(p for p in {"", *rules.folders} if rules.of(p) and (rules.auto or rules.folders.get(p)))


def folders(name: str) -> list[str]:
    """Those whose new documents enter by themselves, "" for all of them."""
    with _db() as db:
        return _kept_folders(db, generation(name))


def rules(name: str) -> dict:
    """{"by_itself": whether documents enter without being chosen, "left_out": [{kind: "folder" or "document", path}]}."""
    with _db() as db:
        found = Rules(db, generation(name))
    return {"by_itself": found.auto, "left_out": [{"kind": "folder", "path": p} for p in sorted(p for p, on in found.folders.items() if not on)]
            + [{"kind": "document", "path": p} for p in sorted(found.out)]}


def enters(name: str, folder: str) -> bool:
    """Whether new documents of this folder enter by themselves."""
    with _db() as db:
        return Rules(db, generation(name)).of(docs.folder(folder))


def _there(db, doc: str) -> tuple:
    row = db.execute("SELECT d.id, d.trashed, b.instance, b.generation, b.path FROM document d JOIN binding b ON b.doc=d.id "
                     "WHERE d.id=?", (doc,)).fetchone()
    if row is None:
        raise Missing("there is no such document in the archive")
    return row


def place(doc: str) -> tuple[str, str, str]:
    """(instance, generation, path) of the file a document follows, or followed."""
    with _db() as db:
        _, _, name, gen, rel = _there(db, doc)
    return name, gen, rel


def trash(doc: str, on: bool = True) -> None:
    """In the trash a document is kept but no longer follows its file; taken out, it catches up."""
    with _db() as db:
        _, trashed, name, gen, rel = _there(db, doc)
    follows = on and not trashed and generation(name) == gen
    if follows:
        from . import doc_lead
        with doc_lead.released(name, rel):                       # in the trash nothing leads: the file goes on by itself
            _trash(doc, name, gen, rel, on, True)
    else:
        _trash(doc, name, gen, rel, on, False)


def _trash(doc: str, name: str, gen: str, rel: str, on: bool, follows: bool) -> None:
    if follows:
        _seen(name, rel)
    with _intake():
        if follows:                                              # what it gained until now is its own
            try:
                _take_held(name, gen, doc, rel)
            except Unavailable:
                raise
            except (Exception, SystemExit) as e:                 # noqa: BLE001: history would be free to drop it
                raise Refused(f"its latest changes could not be copied first: {e}") from e
        with _db(write=True) as db:
            _there(db, doc)
            db.execute("UPDATE document SET trashed=CASE WHEN ? THEN COALESCE(trashed, ?) END WHERE id=?", (on, _now(), doc))
            if not on:                                           # its file under a new name is free to be followed, or to enter
                db.execute("DELETE FROM left_out WHERE generation=? AND kind='trash' AND of=?", (gen, doc))
    _taken.pop(doc, None)


def _seen(name: str, rel: str) -> None:
    """What the file holds now goes into its history, from where it is taken."""
    from . import doc_history
    with suppress(docs.Refused, OSError, SystemExit):
        if (now := docs.digest(name, rel)) is not None:
            doc_history.observe(name, {rel: now})


def purge(doc: str) -> None:
    """Delete a document in the trash for good. Backups made before still have it until they expire, and putting one back
    does not bring it back."""
    with _db(write=True) as db:
        _, trashed, _, gen, rel = _there(db, doc)
        if not trashed:
            raise Refused("move it to the trash first")
        names = [p for p, in db.execute("SELECT path FROM left_out WHERE generation=? AND kind='trash' AND of=?", (gen, doc))]
        _erase(db, doc, gen, rel)
        db.execute("INSERT INTO tombstone VALUES (?, ?)", (doc, _now()))
    _taken.pop(doc, None)
    from . import archive_about, doc_lead
    archive_about.forget()
    try:
        doc_lead.purged(gen, doc)
    except OSError as e:
        raise Unavailable(f"it was deleted, but a text of it that waited stays in {_root()} ({e})") from e
    try:
        _note_erased([f"{doc} {gen} {_path_sha(rel)}", *(f"{gen} {_path_sha(p)}" for p in names)])
    except OSError as e:                                         # the archive has it too: this is for a lost archive
        _log(f"archive: could not note a deletion beside it: {e}")
    from . import doc_search
    try:
        doc_search.forget()
    except OSError as e:
        raise Unavailable(f"it was deleted, but its text stays in {doc_search._path()} until the next search ({e})") from e


def _tombstones() -> Path:
    """What was deleted for good, a line each: also known once the archive is lost. Each has the document's id, the
    generation and digest of a path that must not enter by itself, or all three."""
    return _root() / "deleted"


def _note_erased(lines: list[str]) -> None:
    with _tombstones().open("a") as f:
        f.writelines(line + "\n" for line in lines)
        f.flush()
        fcntl.fcntl(f.fileno(), fcntl.F_FULLFSYNC)


def _erase(db, doc: str, gen: str, rel: str) -> None:
    section, = db.execute("SELECT section FROM document WHERE id=?", (doc,)).fetchone()
    for table in ("revision", "comment", "binding", "label", "link", "sorting"):
        db.execute(f"DELETE FROM {table} WHERE doc=?", (doc,))
    db.execute("DELETE FROM document WHERE id=?", (doc,))
    _unquote(db)
    db.execute("DELETE FROM blob WHERE sha NOT IN (SELECT sha FROM revision WHERE sha IS NOT NULL)")
    db.execute("DELETE FROM section WHERE id=? AND instance<>'' AND NOT EXISTS (SELECT 1 FROM document WHERE section=?) "
               "AND id NOT IN (SELECT section FROM intake)", (section, section))
    names = [p for p, in db.execute("SELECT path FROM left_out WHERE generation=? AND kind='trash' AND of=?", (gen, doc))]
    db.executemany("INSERT OR IGNORE INTO excluded VALUES (?, ?)", [(gen, _path_sha(p)) for p in (rel, *names)])
    db.execute("DELETE FROM left_out WHERE generation=? AND kind='trash' AND of=?", (gen, doc))


def _unquote(db) -> None:
    """Nothing of a document that is gone stays in the links to it."""
    db.execute("UPDATE link SET rev=NULL, exact='', prefix='', suffix='', start=0 "
               "WHERE rev IS NOT NULL AND target NOT IN (SELECT id FROM document)")


def moved(doc: str, path: str, _sure: tuple[str, str] | None = None) -> None:
    """The document's file is this one now: the operator says the instance moved it. `_sure`: nobody does, and it is only so
    for this last text in this section."""
    from . import doc_history
    rel = docs._rel(path)
    with _db() as db:
        _, trashed, name, gen, old = _there(db, doc)
    if trashed:
        raise Refused("take it out of the trash first")
    if generation(name) != gen:
        raise Refused(f"the {name} that wrote it was deleted")
    if docs.digest(name, old) is not None:
        raise Refused(f"{docs.DIR}/{old} is still there")
    if (now := docs.digest(name, rel)) is None:
        raise Missing(f"{docs.DIR}/{rel} is not there (any more)")
    doc_history.observe(name, {rel: now})
    with doc_history.lock(name, old):                            # nothing is dropped between the last version and the switch
        _move(name, gen, doc, old, rel, _sure)
    _take(name, gen, doc, rel)


def _move(name: str, gen: str, doc: str, old: str, rel: str, sure: tuple[str, str] | None = None) -> None:
    """Of the new place's history only what came with the document: another one may have had that path before."""
    from . import doc_history
    with _intake():
        if not _take_held(name, gen, doc, old):
            raise Busy("its last versions are still being copied: try again in a moment")
        with _db() as db:
            _, sha, _, at, _ = _head(db, doc)
            row = db.execute("SELECT epoch FROM binding WHERE doc=? AND path=?", (doc, old)).fetchone()
        if row is None:
            raise Busy("it was moved meanwhile: try again")
        same = [r for r in doc_history.rows(name, rel) if r["sha"] == sha]
        first = next((r for r in same if r["at"] >= at), same[-1] if same else None)
        if first is None:
            raise Refused(f"{docs.DIR}/{rel} never had this document's last text: add it to the archive as one of its own")
        epoch, rows, problem = _versions(name, rel, row[0] + 1, first["id"] - 1, ())
        with _db(write=True) as db:
            if db.execute("SELECT 1 FROM binding WHERE generation=? AND path=?", (gen, rel)).fetchone():
                raise Refused(f"{docs.DIR}/{rel} is already another document of the archive")
            there = sure and db.execute("SELECT section FROM document WHERE id=? AND trashed IS NULL", (doc,)).fetchone()
            if sure and (not there or sure != (_head(db, doc)[1], there[0]) or decided(db, gen, rel)):
                raise Busy("it changed meanwhile: it is looked at again")
            _put(db, doc, epoch, rows)
            db.execute("DELETE FROM left_out WHERE generation=? AND kind<>'folder' AND path=?", (gen, rel))
            db.execute("UPDATE binding SET path=?, epoch=?, legacy=?, problem=? WHERE doc=? AND path=?",
                       (rel, epoch, rows[-1][0]["id"], problem, doc, old))


# -- reading ----------------------------------------------------------------------------------------------------------
def _head(db, doc: str) -> tuple | None:
    """The newest version with a text: (n, sha, author, at, bytes)."""
    return db.execute("SELECT r.n, r.sha, r.author, r.at, b.bytes FROM revision r JOIN blob b ON b.sha=r.sha WHERE r.doc=? "
                      "ORDER BY r.n DESC LIMIT 1", (doc,)).fetchone()


def _blob(db, sha: str) -> bytes:
    row = db.execute("SELECT data FROM blob WHERE sha=?", (sha,)).fetchone()
    try:
        data = row and zlib.decompress(row[0])
    except zlib.error:
        data = None
    if docs.sha(data) != sha:
        raise Unavailable("a version in the archive is damaged: see `shaft archive backups`")
    return data


def _document(row: tuple, head: tuple, listings: dict[str, set[str]], moves: dict[str, str]) -> dict:
    doc, section, title, added, trashed, name, gen, rel, problem, versions, comments, private = row
    n, sha, author, at, size = head
    listing = listings.get(gen)
    file = "deleted" if listing is None else "there" if rel in listing else "gone"
    return {"id": doc, "section": section, "private": bool(private), "title": title, "instance": name, "path": rel, "file": file,
            "moved_to": moves.get(doc), "problem": problem or None, "trashed": trashed, "added": added, "sha": sha, "bytes": size,
            "at": at, "by": author, "versions": versions, "open_comments": comments}


_ROWS = """SELECT d.id, d.section, d.title, d.added, d.trashed, b.instance, b.generation, b.path, b.problem,
    (SELECT COUNT(*) FROM revision WHERE doc=d.id AND sha IS NOT NULL),
    (SELECT COUNT(*) FROM comment WHERE doc=d.id AND json_extract(body, '$.state')='open'),
    d.section IN (SELECT section FROM intake)
    FROM document d JOIN binding b ON b.doc=d.id"""


def _shown(db, where: str = "", args: tuple = ()) -> list[dict]:
    rows = db.execute(f"{_ROWS} {where}", args).fetchall()
    listings: dict[str, set[str]] = {}
    moves: dict[str, str] = {}
    for name, gen in {(r[5], r[6]) for r in rows}:
        if generation(name) == gen and (core.INSTANCES / name).is_dir():
            listing = docs.listing(name)
            listings[gen] = {d["path"] for d in listing}
            moves |= _moves(db, name, gen, listing)
    return [_document(r, _head(db, r[0]), listings, moves) for r in rows]


def listing() -> dict:
    """{"documents": the last changed first, the trash too, each with its `labels` and what archive_sort.shown says, "sections", "folders": {instance: [...]}, "backup"}."""
    from . import archive_about, archive_sort
    with _db() as db:
        found, labels = sorted(_shown(db), key=lambda d: d["at"], reverse=True), archive_about.labels(db)
        sorted_as = archive_sort.rows(db)
        for doc in found:
            doc["labels"] = labels.get(doc["id"], [])
            doc.update(archive_sort.shown(sorted_as.get(doc["id"]), doc["title"], doc["path"]))
        # instance: whose own it is, while that is there. own: the operator made it
        # private: documents enter it by themselves, and no grant given before that covers it
        sections = [{"id": i, "title": t, "instance": n if n and generation(n) == (of or g) else None, "own": not n, "private": bool(of)}
                    for i, t, n, g, of in db.execute("SELECT s.id, s.title, s.instance, s.generation, i.generation FROM section s "
                                                     "LEFT JOIN intake i ON i.section=s.id ORDER BY s.title, s.id")]
        kept: dict[str, list[str]] = {}
        for name in core.instance_names():
            if paths := _kept_folders(db, generation(name)):
                kept[name] = paths
    return {"documents": found, "sections": sections, "folders": kept, "backup": backup_state()}


def ids(name: str) -> dict[str, str]:
    """{path: id} of this instance's documents in the archive, the trash aside."""
    with _db() as db:
        return dict(db.execute("SELECT b.path, b.doc FROM binding b JOIN document d ON d.id=b.doc "
                               "WHERE b.generation=? AND d.trashed IS NULL", (generation(name),)).fetchall())


def keeps(name: str) -> bool:
    """Whether the archive keeps anything of this instance, the trash too, or a folder of it."""
    gen = _generation_file(name).removeprefix(DETACHED)
    with _db() as db:
        return bool(gen and db.execute("SELECT 1 FROM binding WHERE generation=? UNION ALL SELECT 1 FROM folder WHERE generation=?",
                                       (gen, gen)).fetchone())


def count(name: str) -> int:
    """How many documents of it the archive has once it is deleted: those in it, and those that enter as it goes."""
    there = (core.INSTANCES / name).is_dir()
    return len(ids(name)) + (len(_new(name, _generation_file(name).removeprefix(DETACHED), 0, True, True)) if there else 0)


def lost() -> list[dict]:
    """The documents only the archive still has, the trash aside: {id, instance, path, title, sha, at, file}, `file` as
    listing() tells it. Not one whose last text is in another file now: it was moved there, unless the operator is being
    asked whether it was."""
    with _db() as db:
        rows = db.execute("SELECT d.id, b.instance, b.generation, b.path FROM document d JOIN binding b "
                          "ON b.doc=d.id WHERE d.trashed IS NULL").fetchall()
    found = []
    for doc, name, gen, rel in rows:
        file = "gone" if generation(name) == gen and (core.INSTANCES / name).is_dir() else "deleted"
        if file == "gone":
            from . import doc_lead
            if rel in doc_lead.leading(name):                    # its copy comes back by itself
                continue
            try:
                os.stat(docs._path(name, rel))
                continue
            except (docs.Refused, FileNotFoundError, NotADirectoryError):
                pass
            except (OSError, SystemExit):                        # there but not readable, or its instance just went
                continue
            try:                                                 # what it held last may not be in yet
                _take(name, gen, doc, rel, wait=0.5)
            except (Exception, SystemExit) as e:                 # noqa: BLE001: what the archive has is found anyway
                _log(f"archive: {name}/{docs.DIR}/{rel} was not copied to the archive: {type(e).__name__}: {e}")
        found.append((doc, name, gen, rel, file))
    with _db() as db:
        out, listings = [], {}
        for doc, name, gen, rel, file in found:
            if not (title := db.execute("SELECT title FROM document WHERE id=? AND trashed IS NULL", (doc,)).fetchone()):
                continue
            _, sha, _, at, _ = _head(db, doc)
            if file == "gone":
                if name not in listings:
                    listing = docs.listing(name)
                    asked = {p for p, held in Rules(db, gen).held.items() if held == ("doubt", "moved")}       # maybe another one
                    listings[name] = {d["path"]: d["sha"] for d in listing if d["path"] not in asked}, _moves(db, name, gen, listing)
                shas, moves = listings[name]
                if shas.get(moves.get(doc)) == sha:
                    continue
            out.append({"id": doc, "instance": name, "path": rel, "title": title[0], "sha": sha, "at": at, "file": file})
    return out


def text(sha: str) -> str:
    """The text of a version, by the digest lost() gives."""
    return blob(sha).decode(errors="replace")


def blob(sha: str) -> bytes:
    """What a version holds, by its digest. Missing when the archive never had it."""
    with _db() as db:
        if not db.execute("SELECT 1 FROM revision WHERE sha=?", (sha,)).fetchone():
            raise Missing("the archive has no such version")
        return _blob(db, sha)


def had(doc: str, sha: str) -> bool:
    """Whether this document ever had this version."""
    with _db() as db:
        return bool(db.execute("SELECT 1 FROM revision WHERE doc=? AND sha=?", (doc, sha)).fetchone())


def numbered(doc: str, first: int, end: int) -> list[dict]:
    """The versions that doc_history numbered from `first` up to `end`, for when it has them no more: [{id, sha, by}]."""
    with _db() as db:
        return [{"id": i, "sha": sha, "by": by} for i, sha, by in db.execute(
            "SELECT r.legacy, r.sha, r.author FROM revision r JOIN binding b ON b.doc=r.doc AND b.epoch=r.epoch "
            "WHERE r.doc=? AND r.legacy>=? AND r.legacy<? ORDER BY r.n", (doc, first, end))]


def began_again(doc: str) -> bool:
    """Whether it had versions before those that doc_history numbers now."""
    with _db() as db:
        return bool(db.execute("SELECT 1 FROM revision r JOIN binding b ON b.doc=r.doc WHERE r.doc=? AND r.epoch<b.epoch",
                               (doc,)).fetchone())


def erased(ids: set[str]) -> set[str]:
    """Those of these documents that were deleted for good."""
    if not ids:
        return set()
    with _db() as db:
        return ids & {i for i, in db.execute("SELECT id FROM tombstone")}


def bound(gen: str) -> dict[str, str]:
    """{id: path} of the documents of this generation, the trash too."""
    with _db() as db:
        return dict(db.execute("SELECT doc, path FROM binding WHERE generation=?", (gen,)).fetchall())


def _catch_up(doc: str) -> None:
    """Before one document is shown: what its file holds now, when it still follows one."""
    with _db() as db:
        _, trashed, name, gen, rel = _there(db, doc)
    if trashed or generation(name) != gen or not (core.INSTANCES / name).is_dir():
        return
    try:
        _seen(name, rel)
        _take(name, gen, doc, rel, wait=1)
    except (Exception, SystemExit) as e:                         # noqa: BLE001: what the archive has is shown anyway
        _log(f"archive: {name}/{docs.DIR}/{rel} was not copied to the archive: {type(e).__name__}: {e}")


def read(doc: str) -> dict:
    """One document as listing() tells it, with its `text`, `links` and `threads` (as doc_comments.threads gives them)."""
    from . import archive_about, archive_sort
    _catch_up(doc)
    with _db() as db:
        if not (found := _shown(db, "WHERE d.id=?", (doc,))):
            raise Missing("there is no such document in the archive")
        text = _blob(db, found[0]["sha"]).decode(errors="replace")
        about = {"labels": archive_about.of(db, doc), "links": archive_about.links(db, doc),
                 **archive_sort.shown(archive_sort.rows(db, doc).get(doc), found[0]["title"], found[0]["path"])}
        threads, seen = [], {}
        for tid, body in db.execute("SELECT tid, body FROM comment WHERE doc=? ORDER BY path<>?, path, "
                                    "CAST(SUBSTR(tid, 2) AS INTEGER)", (doc, found[0]["path"])):
            seen[tid] = seen.get(tid, 0) + 1                     # an earlier comments file had numbers of its own
            threads.append({"id": tid if seen[tid] == 1 else f"{tid}-{seen[tid]}",
                            **{k: v for k, v in json.loads(body).items() if k != "source"}})
    return {**found[0], **about, "text": text, "threads": sorted(threads, key=lambda t: t["state"] != "open")}


def versions(doc: str) -> list[dict]:
    """Every version, the newest first, in the shape of doc_history.versions; `id` is its number in the archive."""
    _catch_up(doc)
    with _db() as db:
        _there(db, doc)
        rows = db.execute("SELECT r.n, r.sha, r.at, r.author, b.bytes, r.added, r.removed FROM revision r "
                          "JOIN blob b ON b.sha=r.sha WHERE r.doc=? ORDER BY r.n DESC", (doc,)).fetchall()
    return [dict(zip(("id", "sha", "at", "by", "bytes", "added", "removed"), r)) for r in rows]


def version(doc: str, n: int) -> dict:
    """One version, in the shape of doc_history.version."""
    from . import doc_history
    with _db() as db:
        rel = _there(db, doc)[4]
        row = db.execute("SELECT r.n, r.sha, r.at, r.author, b.bytes, r.added, r.removed FROM revision r "
                         "JOIN blob b ON b.sha=r.sha WHERE r.doc=? AND r.n=?", (doc, n)).fetchone()
        if row is None:
            raise Missing("there is no such version")
        before = db.execute("SELECT sha FROM revision WHERE doc=? AND n<? ORDER BY n DESC LIMIT 1", (doc, n)).fetchone()
        text = _blob(db, row[1]).decode(errors="replace")
        old = _blob(db, before[0]).decode(errors="replace") if before and before[0] else None
    return {**dict(zip(("id", "sha", "at", "by", "bytes", "added", "removed"), row)), "path": rel, "text": text,
            "changes": doc_history.changes(old, text), "first": old is None}


# -- backups ----------------------------------------------------------------------------------------------------------
def _kept() -> list[Path]:
    """The good backups, the newest first."""
    try:
        return sorted(_backups().glob("archive-*.db"), reverse=True)
    except OSError:
        return []


def _when(path: Path) -> datetime:
    return datetime.strptime(path.stem, "archive-%Y%m%d-%H%M%S")


def backup_state() -> dict:
    kept = _kept()
    at = _when(kept[0]) if kept else None
    try:
        size = _path().stat().st_size
    except OSError:
        size = 0
    return {"at": at and at.astimezone(timezone.utc).isoformat(timespec="seconds"), "kept": len(kept), "bytes": size}


def verify(path: Path) -> dict:
    """Read all of an archive file back: {"documents", "versions", "comments"}, or Refused with what is wrong."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            if (said := db.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                raise Refused(f"{path.name} is damaged: {said}")
            version, = db.execute("PRAGMA user_version").fetchone()
            if not 1 <= version <= SCHEMA:
                raise Refused(f"{path.name} is not an archive this SHAFT can read")
            with _nothing(version) as fresh:
                made = "SELECT name, sql FROM sqlite_master ORDER BY name"
                if db.execute(made).fetchall() != fresh.execute(made).fetchall():
                    raise Refused(f"{path.name} is damaged: a part of it is missing")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise Refused(f"{path.name} is damaged: some of its parts do not belong together")
            for sha, size, data in db.execute("SELECT sha, bytes, data FROM blob"):
                text = zlib.decompress(data)
                if docs.sha(text) != sha or len(text) != size:
                    raise Refused(f"{path.name} is damaged: a version does not read back as it was")
            for doc, in db.execute("SELECT id FROM document").fetchall():
                if _head(db, doc) is None or not db.execute("SELECT 1 FROM binding WHERE doc=?", (doc,)).fetchone():
                    raise Refused(f"{path.name} is damaged: a document is not whole")
            if not all(archive_folder.readable(body) for body, in db.execute("SELECT body FROM comment")):
                raise Refused(f"{path.name} is damaged: a comment does not read back")
            _fit(db)
            if not _joined(db):
                raise Refused(f"{path.name} is damaged: a label or a link is not whole")
            return {k: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for k, t in (("documents", "document"), ("versions", "revision"), ("comments", "comment"))}
    except (sqlite3.Error, zlib.error, OSError) as e:
        raise Refused(f"{path.name} cannot be read: {e}") from e


def _joined(db) -> bool:
    """Whether every label and link is whole, and a citation has a version with a text of the document it is to."""
    return (all(archive_folder.labelled(*row) for row in db.execute("SELECT kind, fold, name FROM label"))
            and not db.execute("SELECT 1 FROM label WHERE kind='topic' AND off=0 GROUP BY doc HAVING COUNT(*)>1").fetchone()
            and all(archive_folder.sorted_as(*row) for row in db.execute("SELECT title, about FROM sorting"))
            and all(archive_folder.linked(*row) for row in db.execute("SELECT kind, rev, exact, prefix, suffix, start, target IN (SELECT id FROM document) FROM link"))
            and not db.execute("SELECT 1 FROM link l WHERE (rev IS NOT NULL AND NOT EXISTS (SELECT 1 FROM revision "
                               "WHERE id=l.rev AND doc=l.target AND sha IS NOT NULL)) OR target=doc OR "
                               "target NOT IN (SELECT id FROM document UNION ALL SELECT id FROM tombstone)").fetchone())


def _sync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    finally:
        os.close(fd)


def _sync_folder(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _new_part(path: Path) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _copy_db(path: Path, to: Path) -> None:
    _new_part(to)
    with closing(_open(path)) as db, closing(sqlite3.connect(to)) as out:
        db.backup(out)


def backup(now: datetime | None = None) -> Path:
    """A copy of the archive as it is, which counts only once all of it was read back. Then the old ones go."""
    if not _path().exists():
        raise Refused("nothing is in the archive yet")
    clear_exports()
    folder, now = _backups(), now or datetime.now()
    folder.mkdir(mode=0o700, exist_ok=True)
    final = folder / f"archive-{now:%Y%m%d-%H%M%S}.db"
    with core.config_lock(folder):
        for left in folder.glob(".part-*"):                      # by a backup that was killed
            left.unlink(missing_ok=True)
        part = folder / f".part-{secrets.token_hex(6)}"
        try:
            with _held(fcntl.LOCK_SH):
                _clear_parts()
                _copy_db(_path(), part)
            counts = verify(part)
            _sync_file(part)
            os.replace(part, final)
            _sync_folder(folder)
        except (sqlite3.Error, OSError) as e:
            raise Unavailable(f"the archive could not be backed up: {e}") from e
        finally:
            for suffix in ("", "-journal"):
                part.with_name(part.name + suffix).unlink(missing_ok=True)
        days, weeks = {}, {}
        for path in _kept():
            days.setdefault(_when(path).date(), path)
            weeks.setdefault(_when(path).isocalendar()[:2], path)
        keep = {*list(days.values())[:DAILY], *list(weeks.values())[:WEEKLY]}
        for path in _kept():
            if path not in keep:
                path.unlink(missing_ok=True)
        for aside in _before().glob("restore-*"):                # what a restore replaced expires as the backups do
            with suppress(ValueError):
                if now - datetime.strptime(aside.name[8:23], "%Y%m%d-%H%M%S") >= timedelta(weeks=WEEKLY):
                    shutil.rmtree(aside)
    _log(f"archive backed up and read back: {counts['documents']} document(s), {counts['versions']} version(s)")
    return final


def _before() -> Path:
    return _root() / "before"


def _clear_parts() -> None:
    """Copies left by a restore that was killed. Its caller holds the archive, so none is being made."""
    for left in _root().glob(".part-*"):
        if not left.name.startswith(".part-export-"):            # clear_exports
            left.unlink(missing_ok=True)


def _erased(path: Path) -> tuple[set[str], set[tuple[str, str]]]:
    """What was deleted for good: (documents, (generation, digest of a path) that must not enter by itself)."""
    try:
        lines = [l.split() for l in _tombstones().read_text().splitlines()]
    except FileNotFoundError:
        lines = []
    ids = {l[0] for l in lines if len(l) in (1, 3)}
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            return ids | {i for i, in db.execute("SELECT id FROM tombstone")}, set(
                db.execute("SELECT generation, path_sha FROM excluded"))
    except sqlite3.Error:                                        # lost or damaged: the lines are all there is
        return ids, {(l[-2], l[-1]) for l in lines if len(l) in (2, 3)}


def _left_out(path: Path) -> tuple[list[tuple], list[tuple]]:
    """What is left out by now, and the folders kept, as far as the archive there can be read."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            _fit(db)
            return (db.execute("SELECT generation, kind, path, at, of FROM left_out").fetchall(),
                    db.execute("SELECT generation, path FROM folder").fetchall())
    except sqlite3.Error:
        return [], []


def _keep_out(db, left: list[tuple], kept: list[tuple]) -> None:
    """What is left out by now stays so in the backup put back. Of a folder, all in it, but for those kept in it by now."""
    if not left:
        return
    _widen(db, 3)
    db.executemany("DELETE FROM left_out WHERE generation=? AND path=? AND kind<>'folder'",
                   [(g, p) for g, kind, p, *_ in left if kind != "folder"])
    folders = {(g, p) for g, kind, p, *_ in left if kind == "folder"}

    def inside(row):
        return any(row[0] == g and (row[1] == p or _in(p, row[1])) for g, p in folders)

    db.executemany("DELETE FROM left_out WHERE generation=? AND path=? AND kind='in'",       # let in before the folder was left out
                   filter(inside, db.execute("SELECT generation, path FROM left_out WHERE kind='in'").fetchall()))
    db.executemany("INSERT OR IGNORE INTO left_out VALUES (?, ?, ?, ?, ?)", left)
    db.executemany("DELETE FROM folder WHERE generation=? AND path=?", filter(inside, db.execute("SELECT * FROM folder").fetchall()))
    db.executemany("INSERT OR IGNORE INTO folder VALUES (?, ?)", [*filter(inside, kept)])


def _check_backup(source: Path) -> dict:
    if source.exists() and not source.is_file():
        raise Refused(f"{source} is not a regular backup file.")
    return verify(source)


def restore(source: Path) -> dict:
    """Put a backup in the archive's place, without what was deleted for good since. What was there goes to
    archive/before/, for as long as a backup is kept; the documents then take in again what their files' histories still
    have."""
    source = Path(source)
    if source.is_dir():
        return restore_folder(source)
    from . import doc_lead
    _check_backup(source)
    with doc_lead.given_up(), _intake(60), _held(fcntl.LOCK_EX):
        _clear_parts()
        part = _root() / f".part-{secrets.token_hex(6)}"
        try:
            shutil.copyfile(source, part)
            part.chmod(0o600)
            path = _path()
            if path.exists():
                _set_mark()
                with suppress(sqlite3.Error, Unavailable), closing(_open(path)) as db:
                    db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()      # undo an interrupted write first
            with closing(_open(part)) as db:
                db.execute("BEGIN IMMEDIATE")
                _fit(db)
                _keep_erased(db, *_erased(path))
                _keep_out(db, *_left_out(path))
                gone = [i for i, in db.execute("SELECT id FROM tombstone")]
                barred = [f"{g} {s}" for g, s in db.execute("SELECT generation, path_sha FROM excluded")]
                db.execute("COMMIT")
            _note_erased([*gone, *barred])                       # what a backup of another Mac knows, should this one be lost
            counts = _swap(part)
        except sqlite3.Error as e:
            raise Unavailable(f"the backup could not be prepared: {e}") from e
        finally:
            _remove_part(part)
    _restored(source)
    return counts


def _keep_erased(db, ids: set[str], excluded: set[tuple[str, str]]) -> None:
    for doc, gen, rel in db.execute("SELECT doc, generation, path FROM binding").fetchall():
        if doc in ids:
            _erase(db, doc, gen, rel)
    db.executemany("INSERT OR IGNORE INTO tombstone VALUES (?, ?)", [(doc, _now()) for doc in sorted(ids)])
    db.executemany("INSERT OR IGNORE INTO excluded VALUES (?, ?)", sorted(excluded))
    _unquote(db)


def _remove_part(part: Path) -> None:
    for suffix in ("", "-journal"):
        part.with_name(part.name + suffix).unlink(missing_ok=True)


def _restored(source: Path) -> None:
    from . import archive_about
    archive_about.forget()
    _taken.clear()
    _comments.clear()
    _log(f"archive put back from {source.name}")


def _swap(part: Path) -> dict:
    counts = verify(part)
    _sync_file(part)
    path, journal = _path(), _path().with_name(_path().name + "-journal")
    _set_mark()
    if path.exists():
        aside = _before() / f"restore-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
        aside.mkdir(mode=0o700, parents=True)
        if journal.exists():
            os.link(journal, aside / journal.name)
        os.link(path, aside / path.name)
        for folder in (aside, aside.parent, _root()):
            _sync_folder(folder)
        if journal.exists():
            # Of a file nobody could read. It must go before the new file lands, and never leave the old one without it:
            # a stop here leaves a missing archive.
            path.unlink()
            _sync_folder(_root())
    journal.unlink(missing_ok=True)
    _sync_folder(_root())
    from . import archive_access, doc_lead
    archive_access.forget_grants()                               # what comes back may be what the operator took away since
    doc_lead.forget()                                            # first: stopped in between, the files have it all
    os.replace(part, path)
    _sync_folder(_root())
    return counts


# -- portable folders -------------------------------------------------------------------------------------------------
def _export_destination(folder: Path) -> Path:
    """Where no instance reads: the sandbox closes the operator's own places, and opens some folders inside them."""
    from . import sandbox
    folder = Path(folder).expanduser()
    if os.path.lexists(folder):
        raise Refused(f"{folder} already exists.")
    if not folder.parent.is_dir():
        raise Refused(f"{folder.parent} must be an existing folder.")
    resolved = folder.resolve()
    parents = [parent.stat() for parent in resolved.parents]

    def inside(root):
        root = Path(root).resolve()
        if resolved.is_relative_to(root):
            return True
        try:
            st = root.stat()
        except FileNotFoundError:
            # A grant may name a vanished folder that this export would recreate on a case-insensitive disk.
            names = [unicodedata.normalize("NFC", str(p)).casefold() for p in (resolved, root)]
            return names[0] == names[1]
        return any(os.path.samestat(st, parent) for parent in parents)

    if any(inside(root) for root in (core.PROJECT, core.INSTANCES, core.SUP_DIR, core.RUNTIME)):
        raise Refused(f"{folder} is inside SHAFT's own folders; choose another place.")
    if any(inside(core.HOME / "Library" / cloud) for cloud in ("CloudStorage", "Mobile Documents")):
        raise Refused(f"{folder} is in a cloud drive, where an instance with access to that drive could read it; "
                      "choose a folder that stays on this Mac or on another disk.")
    for name in core.instance_names():
        if any(inside(shared) for shared in core.shared_folders(name).values()):
            raise Refused(f"{folder} is inside a folder shared with {name}; choose another place.")
    if not any(inside(root) for root in (core.HOME, *sandbox.OUTSIDE_HOME)) and not inside(sandbox.user_folder()):
        raise Refused(f"instances could read {folder}; choose a place in your home folder or on another disk.")
    return resolved


@contextmanager
def _export_snapshot():
    if not _started():
        with _nothing() as db:
            yield db
        return
    part = _root() / f".part-export-{secrets.token_hex(8)}"
    try:
        with _held(fcntl.LOCK_SH):
            if not _filled():
                raise Unavailable("the archive's file is gone or empty; put a backup back first.")
            _copy_db(_path(), part)
        verify(part)
        with closing(sqlite3.connect(f"{part.resolve().as_uri()}?mode=ro", uri=True)) as db:
            _fit(db)
            yield db
    finally:
        _remove_part(part)


def _export_rows(db) -> dict:
    db.row_factory = sqlite3.Row

    def rows(table, order):
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}")]

    documents = {d["id"]: dict(d, revisions=[], comments=[]) for d in rows("document", "id")}
    for b in rows("binding", "doc"):
        documents[b["doc"]]["binding"] = b
    for c in rows("comment", "doc, tid, path"):
        documents[c["doc"]]["comments"].append(c)
    for row in db.execute("SELECT r.*, b.bytes AS size FROM revision r LEFT JOIN blob b ON r.sha=b.sha "
                          "ORDER BY r.doc, r.n"):
        rev = dict(row)
        documents[rev["doc"]]["revisions"].append(dict(rev, file=archive_folder._history(rev)))
    version, entering = 1, {}
    intake, left = rows("intake", "section"), rows("left_out", "generation, kind, path")
    sorting = {row["doc"]: row for row in rows("sorting", "doc")}
    topics = sorting or db.execute("SELECT 1 FROM label WHERE kind='topic'").fetchone()
    if intake or left or topics:
        version, entering = 4 if topics else 3, dict(intake=intake, left_out=left)
    if topics:
        for doc in documents.values():
            doc["sorting"] = sorting.get(doc["id"], {})
    if version > 1 or db.execute("SELECT 1 FROM label UNION ALL SELECT 1 FROM link").fetchone():
        version = max(version, 2)
        for doc in documents.values():
            doc.update(labels=[], links=[])
        for table, order in (("label", "doc, kind, fold"), ("link", "doc, at, id")):
            for row in rows(table, order):
                documents[row["doc"]][table + "s"].append(row)
    return dict(format=archive_folder.FORMAT, version=version, exported=_now(),
                sections=rows("section", "id"), documents=list(documents.values()),
                folders=rows("folder", "generation, path"),
                excluded_paths=rows("excluded", "generation, path_sha"), deleted=rows("tombstone", "id"), **entering)


def _publish_export(part: Path, folder: Path) -> None:
    """Under its name all at once. Making the folder first is what never replaces one: a folder takes the place only of
    an empty one. It works on every disk, as macOS's exclusive rename does not."""
    folder.mkdir(mode=0o700)
    try:
        os.rename(part, folder)
    except OSError:
        with suppress(OSError):
            folder.rmdir()
        raise
    try:
        _sync_folder(folder.parent)
    except OSError:
        os.rename(folder, part)
        raise


@contextmanager
def _exporting():
    """One export at a time, in any process: what the one before left, killed, is then nobody's."""
    def clear():
        if (folder := _root() / "download").exists():
            shutil.rmtree(folder)
        for left in _root().glob(".part-export-*"):
            left.unlink(missing_ok=True)

    with _locked("export", fcntl.LOCK_EX, 0, "another export of the archive is going on: try again when it is over"):
        try:
            clear()
        except OSError as e:
            raise Unavailable(f"what an earlier export left could not be removed ({e}).") from e
        try:
            yield
        finally:
            try:
                clear()
            except OSError as e:                # the export itself went well, or has its own error to tell
                core.log(f"archive: the export's own copies could not be removed: {e}")


def clear_exports() -> None:
    """The copies in clear of an export that was killed, never of one going on."""
    try:
        if _root().is_dir():
            with _exporting():
                pass
    except Busy:
        pass
    except (Unavailable, OSError) as e:         # never in the way of the web server's start or the backup
        core.log(f"archive: {e}")


def _need_room(folder: Path, times: int) -> None:
    """Refuse before anything is written. `times`: how many copies of the exported folder there are at once."""
    with _db() as db:
        files, size = db.execute("SELECT COUNT(*), COALESCE(SUM(b.bytes), 0) FROM revision r JOIN blob b ON b.sha=r.sha").fetchone()
        docs_, last = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(b.bytes), 0) FROM document d JOIN blob b ON b.sha=(SELECT sha FROM revision "
            "WHERE doc=d.id AND sha IS NOT NULL ORDER BY n DESC LIMIT 1)").fetchone()
        said, = db.execute("SELECT COALESCE(SUM(LENGTH(CAST(body AS BLOB))), 0) FROM comment").fetchone()
    # A comment is escaped twice in the manifest; each file takes whole blocks, and a row of the manifest.
    need = times * (size + last + 8 * said + (4096 + os.statvfs(folder).f_frsize) * (files + docs_))
    own, wanted = _root().stat().st_dev, {}
    for place, more in ((_root(), _path().stat().st_size if _path().exists() else 0), (folder, need)):
        dev = place.stat().st_dev
        wanted[dev] = place, wanted.get(dev, (place, 0))[1] + more
    for dev, (place, more) in wanted.items():
        if shutil.disk_usage(place).free < more + (KEEP_FREE if dev == own else 0):
            raise Refused(f"there is not enough free space: the export takes up to {more / 10 ** 9:.1f} GB"
                          + (f", and {KEEP_FREE / 10 ** 9:.0f} GB must stay free on this disk." if dev == own else "."))


def _take_all_in() -> None:
    """What the files hold now, also when nothing has noticed the change yet."""
    with _db() as db:
        bound = db.execute("SELECT b.instance, b.generation, b.path FROM binding b JOIN document d ON d.id=b.doc "
                           "WHERE d.trashed IS NULL").fetchall()
    for name, gen, rel in bound:
        if generation(name) == gen:
            _seen(name, rel)
    for name in core.instance_names():
        sync(name)


def _fill(folder: Path) -> dict:
    with _export_snapshot() as db:
        archive_folder.write(folder, _export_rows(db), lambda sha: _blob(db, sha))
    return check_folder(folder)


def export(folder: Path) -> dict:
    """Take in what is new, then publish a consistent copy of the archive as a checked folder."""
    try:
        folder = _export_destination(folder)
        with _exporting():
            _take_all_in()
            _need_room(folder.parent, 1)
            stem = os.fsencode(folder.name)[:220].decode(errors="ignore")
            part = folder.with_name(f"{stem} (unfinished {secrets.token_hex(4)})")   # in sight, if a kill leaves it
            archive_folder._mkdir(part)
            try:
                counts = _fill(part)
                _export_destination(folder)
                _publish_export(part, folder)
                return counts
            finally:
                if part.exists():
                    shutil.rmtree(part)
    except FileExistsError as e:
        raise Refused(f"{e.filename} already exists.") from e
    except (OSError, sqlite3.Error) as e:
        raise Unavailable(f"the archive could not be exported ({e}).") from e


@contextmanager
def export_zip():
    """The same folder as a ZIP: (its name, the open file, its size), there for as long as it is being downloaded."""
    with _exporting():
        try:
            _take_all_in()
            _need_room(_root(), 2)
            root = _root() / "download"
            folder = root / f"SHAFT archive {datetime.now():%Y-%m-%d}"
            path = folder.with_suffix(".zip")
            archive_folder._mkdir(root)
            archive_folder._mkdir(folder)
            _fill(folder)
            archive_folder._write(path, b"")
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zipped:
                for entry in (folder, *sorted(folder.rglob("*"))):
                    zipped.write(entry, entry.relative_to(root))
            shutil.rmtree(folder)
            length = path.stat().st_size
            file = path.open("rb")
        except (OSError, sqlite3.Error) as e:
            raise Unavailable(f"the archive's ZIP could not be prepared ({e}).") from e
        with file:
            yield path.name, file, length


def _insert_rows(db, rows: dict, text=None) -> None:
    def insert(table, entries):
        keys = archive_folder.SCALARS[table]
        cols = ", ".join(keys)
        params = ", ".join(":" + k for k in keys)
        db.executemany(f"INSERT INTO {table} ({cols}) VALUES ({params})", entries)

    insert("section", rows["sections"])
    for table in ("intake", "left_out"):
        insert(table, rows.get(table, []))
    insert("folder", rows["folders"])
    insert("excluded", rows["excluded_paths"])
    insert("tombstone", rows["deleted"])
    shas = set()
    for doc in rows["documents"]:
        insert("document", [doc])
        insert("binding", [doc["binding"]])
        insert("comment", doc["comments"])
        for rev in doc["revisions"]:
            sha = rev["sha"]
            if sha is not None and sha not in shas:
                db.execute("INSERT INTO blob VALUES (?, ?, ?)",
                           (sha, rev["size"], zlib.compress(text(sha)) if text is not None else b""))
                shas.add(sha)
        insert("revision", doc["revisions"])
        insert("label", doc.get("labels", []))
        insert("link", doc.get("links", []))
        insert("sorting", [row] if (row := doc.get("sorting")) else [])


def _read_folder(folder: Path) -> tuple:
    try:
        rows, text = archive_folder.read(folder)
        with _nothing(rows["version"]) as db:
            db.execute("PRAGMA foreign_keys=ON")
            _fit(db)
            _insert_rows(db, rows)
    except (archive_folder.Invalid, OSError) as e:
        raise Refused(str(e)) from e
    except (sqlite3.Error, RecursionError) as e:
        raise Refused(f"manifest.json has rows that do not fit together ({e}).") from e
    return rows, text


def _folder_counts(rows: dict, ids: set[str] | frozenset[str] = frozenset()) -> dict:
    documents = [d for d in rows["documents"] if d["id"] not in ids]
    return {"documents": len(documents), "versions": sum(len(d["revisions"]) for d in documents),
            "comments": sum(len(d["comments"]) for d in documents),
            **({k: sum(len(d[k]) for d in documents) for k in ("labels", "links")} if rows["version"] > 1 else {}),
            "documents with missing changes": sum(bool(d["binding"]["problem"]) for d in documents)}


def check_folder(folder: Path) -> dict:
    rows, _ = _read_folder(folder)
    return _folder_counts(rows)


def _restore_target() -> int:
    path = _path()
    try:
        if os.path.lexists(path.with_name(path.name + "-wal")):
            raise Refused("the archive's journal cannot be checked safely.")
        if not stat.S_ISREG(path.lstat().st_mode):
            raise Refused("the archive file cannot be checked safely.")
        from . import archive_intake
        documents = verify(path)["documents"]
        if documents:
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
                _fit(db)
                documents -= archive_intake.refillable(db)
        return documents
    except FileNotFoundError:
        return 0
    except (Refused, OSError) as e:
        raise Unavailable("the archive here cannot be read; put a backup back or move archive.db away first.") from e


def _without_erased(rows: dict) -> tuple[dict, set[str], set[tuple[str, str]]]:
    """What of a folder would come in, and what was deleted for good: the folder's own, and here."""
    ids, excluded = _erased(_path())
    counts = _folder_counts(rows, ids)
    counts["left out because deleted here"] = len(rows["documents"]) - counts["documents"]
    return counts, ids, excluded


def _restore_preview(folder: Path) -> tuple[dict, int]:
    rows, _ = _read_folder(folder)
    return _without_erased(rows)[0], _restore_target()


def restore_folder(source: Path) -> dict:
    """Put an exported folder in the place of an archive without documents, which keeps the folders it follows and what
    is left out. One with only documents that entered by themselves, and will again, counts as one without."""
    from . import doc_lead
    rows, text = _read_folder(source)
    try:
        with doc_lead.given_up(), _intake(60), _held(fcntl.LOCK_EX):
            if count := _restore_target():
                raise Refused(f"the archive here already has {count} document(s).")
            _clear_parts()
            counts, ids, excluded = _without_erased(rows)
            followed, left = [], []
            if _path().exists():
                with closing(_open(_path())) as db:
                    _fit(db)
                    followed = db.execute("SELECT generation, path FROM folder").fetchall()
                    left = db.execute("SELECT * FROM left_out").fetchall()
                # It was read, so what is left of a journal is none of its own: the new file takes its place at once
                _path().with_name(_path().name + "-journal").unlink(missing_ok=True)
            gone = set()                                         # an instance's section goes with its last document: _erase
            for doc in rows["documents"]:
                if doc["id"] in ids:
                    gone.add(doc["section"])
                    excluded.add((doc["binding"]["generation"], _path_sha(doc["binding"]["path"])))
            rows["documents"] = [d for d in rows["documents"] if d["id"] not in ids]
            gone -= {d["section"] for d in rows["documents"]}
            private = {i["section"] for i in rows.get("intake", [])}
            rows["sections"] = [s for s in rows["sections"] if s["id"] not in gone or not s["instance"] or s["id"] in private]
            part = _root() / f".part-{secrets.token_hex(6)}"
            try:
                _new_part(part)
                with closing(_open(part)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    _make(db, rows["version"])
                    _fit(db)
                    _insert_rows(db, rows, text)
                    db.executemany("INSERT OR IGNORE INTO folder VALUES (?, ?)", followed)
                    _keep_out(db, left, followed)
                    _keep_erased(db, ids, excluded)
                    db.execute("COMMIT")
                _note_erased([d["id"] for d in rows["deleted"]] +
                             [f"{e['generation']} {e['path_sha']}" for e in rows["excluded_paths"]])
                _swap(part)
            finally:
                _remove_part(part)
    except archive_folder.Invalid as e:
        raise Refused(str(e)) from e
    except (OSError, sqlite3.Error) as e:
        raise Unavailable(f"the archive could not be restored ({e}).") from e
    _restored(source)
    return counts


# -- the scheduler ----------------------------------------------------------------------------------------------------
_retry = {"sync": 0.0, "backup": 0.0}


def _warn(kind: str, title: str, text: str) -> None:
    """Tell the operator, once a day for each kind."""
    from .autonomy import _write_json
    from .broker import notify_provider
    path, today = _root() / "warned.json", datetime.now().date().isoformat()
    try:
        said = json.loads(path.read_text())
    except (OSError, ValueError):
        said = {}
    if said.get(kind) != today:
        _write_json(path, {**said, kind: today})
        notify_provider(title, text, "archive", core.log)


def backup_due(now: datetime) -> bool:
    last = now.replace(hour=BACKUP_HOUR, minute=0, second=0, microsecond=0)
    last -= timedelta(days=now < last)
    kept = _kept()
    return _path().exists() and (not kept or _when(kept[0]) < last)


def tick(children: dict, start, now: datetime | None = None) -> None:
    """Every turn of the scheduler: what changed, and the night's backup as a child of its own. Never raises."""
    now = now or datetime.now()
    try:
        from . import archive_intake, archive_sort
        if not _started():
            archive_intake.fill()
            return
        if time.monotonic() >= _retry["sync"]:
            _retry["sync"] = time.monotonic() + 600              # until all of it went well
            for name in core.instance_names():
                sync(name)
            _retry["sync"] = 0.0
            archive_intake.fill()
            archive_sort.tick(children, start)
        if not _filled():
            return
        if backup_due(now) and "archive backup" not in children and time.monotonic() >= _retry["backup"]:
            _retry["backup"] = time.monotonic() + 3600
            children["archive backup"] = (start(["archive", "backup"]), time.monotonic())
        kept = _kept()
        since = _when(kept[0]) if kept else datetime.fromtimestamp(_path().stat().st_birthtime)
        if now - since > STALE:
            _warn("stale", "The document archive has no recent backup",
                  f"The last good one is from {since:%d %B}. `shaft archive backup` says what is wrong.")
        if _path().stat().st_size > BIG_BYTES:
            _warn("big", "The document archive is over 5 GB", "Everything is still kept. Delete what you no longer need.")
    except (Exception, SystemExit) as e:                         # noqa: BLE001: the scheduler's loop goes on
        _log(f"archive: {type(e).__name__}: {e}")
        if isinstance(e, Busy):
            _retry["sync"] = min(_retry["sync"], time.monotonic() + 5)
        elif isinstance(e, Unavailable):
            with suppress(Exception):
                _warn("closed", "The document archive cannot be used", str(e))


WHY_OUT = {"left_out": "you left it out", "deleted": "you deleted it for good", "trash": "its document is in the trash",
           "big": "over 256 KB",
           "name": "its name has symbols such as & or #, or it is over eight levels deep: it is no document until it is renamed or moved"}
DOUBT = {"left_out": "one you left out", "deleted": "one you deleted for good", "trash": "one that is in the trash",
         "moved": "one of a section you chose, whose file is gone"}


# -- shaft archive ----------------------------------------------------------------------------------------------------
def command(action: str | None, args: list[str], off: bool = False, yes: bool = False, dry_run: bool = False, seen: str = "") -> int:
    usage = {"add": (2, 2), "folder": (1, 2), "out": (1, 2), "intake": (0, 0), "sort": (0, 0), "show": (1, 1), "versions": (1, 2), "trash": (1, 1), "untrash": (1, 1),
             "lead": (2, 2), "release": (0, 2), "proposals": (1, 2), "accept": (2, 2), "discard": (2, 2),
             "access": (1, 3), "sections": (0, 0), "section": (1, 2), "move": (2, 2), "delete": (1, 1), "moved": (2, 2), "export": (1, 1), "check": (0, 1), "restore": (1, 1)}
    low, high = usage.get(action, (0, 0))
    if not low <= len(args) <= high or dry_run and (action != "restore" or yes) \
            or seen and action != "move":
        print("see `shaft archive --help`", file=sys.stderr)
        return 2
    try:
        return _command(action or "list", args, off, yes, dry_run, seen)
    except (Refused, docs.Refused) as e:
        print(e, file=sys.stderr)
        return 1


def _command(action: str, args: list[str], off: bool, yes: bool, dry_run: bool, token: str) -> int:
    if action == "list":
        found = listing()
        for d in found["documents"]:
            state = "in the trash" if d["trashed"] else {"there": "", "gone": "its file is gone", "deleted":
                                                         "its instance was deleted"}[d["file"]]
            print(f"{d['id']}  {d['instance']}/{d['path']}  {d['versions']} version(s), last {d['at'][:10]}"
                  + (f", {state}" if state else "") + (f"; the same text is at {d['moved_to']}" if d["moved_to"] else "")
                  + (f"; {d['problem']}" if d["problem"] else ""))
        for name, paths in found["folders"].items():
            print(f"{name}: new documents enter by themselves from " + ", ".join(f"{docs.DIR}/{p}".rstrip("/") for p in paths))
        if not found["documents"]:
            print("the archive is empty")
    elif action == "add":
        print(add(*args))
    elif action == "folder":
        n = keep_folder(args[0], args[1] if len(args) > 1 else "", not off)
        print("new documents there no longer enter by themselves" if off else f"{n} document(s) added; new ones enter by themselves")
        from .archive_access import sees_new
        if not off and (seen := sees_new(args[0])):
            print("seen at once by: " + ", ".join(f"{r['instance']} ({r['level']})" for r in seen))
    elif action == "out":
        from . import archive_intake
        name, path = args[0], args[1] if len(args) > 1 else ""
        kind = "document" if path.endswith(".md") else "folder"
        gone = archive_intake.leave_out(name, kind, path, not off, yes)
        print("it enters by itself again" if off else "it stays out from now on; " + (
            f"{gone} document(s) went to the trash" if yes else "what is in the archive stays there (--yes: to the trash)"))
    elif action == "intake":
        from . import archive_intake
        state = archive_intake.state()
        if state["low_space"]:
            print("less than 10 GB is free on this disk: no new document enters until there is more room")
        for one in state["instances"]:
            print(f"{one['instance']}: {one['archived']} of {one['documents']} in the archive, {one['waiting']} still to enter"
                  + ("" if one["enters"] else "; left out"))
            for d in one["out"]:
                print(f"  {d['path']}: " + (f"it may be {DOUBT[d['of']]}, under a new name; to let it in: "
                                            f"shaft archive out {one['instance']} {d['path']} --off" if d["why"] == "doubt"
                                            else WHY_OUT.get(d["why"], d["text"])))
        from . import archive_sort
        sorting = archive_sort.state()
        print(f"{sorting['waiting']} still to sort by topic")
        for one in sorting["held"]:
            print(f"  {one['instance']}: {one['why']}")
    elif action == "sort":
        from . import archive_sort
        print(f"{archive_sort.run_within()} document(s) read")
    elif action == "show":
        sys.stdout.write(read(args[0])["text"])
    elif action == "versions" and len(args) == 2:
        if not args[1].isdecimal():
            raise Refused("name a version by its number")
        sys.stdout.write(version(args[0], int(args[1]))["text"])
    elif action == "versions":
        for v in versions(args[0]):
            print(f"{v['id']:>5}  {v['at']}  {v['by']}  +{v['added']} -{v['removed']}")
    elif action in ("trash", "untrash"):
        trash(args[0], action == "trash")
        print("in the trash" if action == "trash" else "out of the trash")
    elif action == "delete":
        if not yes:
            raise Refused("this deletes the document and all its versions for good: add --yes")
        purge(args[0])
        print("deleted for good; backups made before still have it until they expire, and putting one back does not bring it back")
    elif action in ("access", "sections", "section", "move"):
        _access_command(action, args, off, yes, token)
    elif action in ("lead", "release", "proposals", "accept", "discard"):
        _lead_command(action, args, yes)
    elif action == "moved":
        moved(*args)
        print("it follows that file now")
    elif action == "backup":
        print(backup())
    elif action == "backups":
        for path in _kept():
            print(path)
    elif action == "export":
        _print_counts("exported", export(Path(args[0])))
    elif action == "check":
        if args:
            counts = check_folder(Path(args[0]).expanduser())
        else:
            with _held(fcntl.LOCK_SH):
                counts = verify(_path())
        _print_counts("everything reads back", counts)
    elif action == "restore":
        source = Path(args[0]).expanduser()
        if dry_run:
            if source.is_dir():
                counts, current = _restore_preview(source)
                _print_counts("the folder would bring in", counts)
                print(f"the archive here already has {current} document(s)" if current else "the archive here is empty")
            else:
                _print_counts("everything reads back", _check_backup(source))
        else:
            if not yes:
                raise Refused("this puts a copy in the archive's place (what is there now is kept aside); add --yes")
            counts = restore(source)
            for name in core.instance_names():
                sync(name)
            _print_counts("restored", counts)
    return 0


def _access_command(action: str, args: list[str], off: bool, yes: bool, token: str) -> None:
    from . import archive_access as aa
    if action == "sections":
        held = aa.everyone()
        for s in aa.sections():
            print(f"{s['id']}  {s['title']}  {s['documents']} document(s)  " + (", ".join(
                f"{r['instance']}: {r['level']}" for r in aa.readers(held, s["id"], s["private"])) or "no other instance sees it"))
    elif action == "section" and off:
        aa.delete_section(args[0])
        print("deleted")
    elif action == "section" and len(args) == 2:
        aa.rename_section(*args)
        print("renamed")
    elif action == "section":
        print(aa.create_section(args[0]))
    elif action == "move":
        seen = aa.move_preview(*args)
        for label, key in (("will see it", "gains"), ("will no longer see it", "loses"), ("will have another access", "changes"),
                           ("will still see it", "stays")):
            if seen[key]:
                print(f"{label}: " + ", ".join(f"{r['instance']} ({r['level']})" for r in seen[key]))
        if seen["keeps_file"]:
            print(f"{seen['keeps_file']} wrote it and keeps its file, with what is changed in it later")
        if not (yes and token == seen["token"]):
            raise Refused(("this changed since you looked: " if token and token != seen["token"] else "") + f"to move {seen['title']!r} to {seen['to']} as said here: "
                          f"shaft archive move {' '.join(args)} --yes --seen {seen['token']}")
        aa.move(*args, token)
        print("moved")
    else:
        name, *rest = args
        if len(rest) == 1:
            raise Refused("say what it may do: read, propose, write or off")
        if rest:
            aa.change_access(name, {"everything": aa.ALL, "all": aa.BEFORE, aa.ALL: aa.BEFORE}.get(rest[0], rest[0]), None if rest[1] == "off" else rest[1])
        now = aa.access(name)
        print(f"the whole archive, with the sections made later: {now['all'] or 'no'}")
        if now["all"]:
            whose = ", ".join(f"{c['instance']} ({c['documents']})" for c in now["covers"])
            print(f"  with what enters by itself, of {whose} and every instance made later" if now["everything"] else
                  f"  not what enters by itself. To give that too, of {whose} and every instance made later: "
                  f"shaft archive access {name} everything {now['all']}")
        for s in now["sections"]:
            print(f"{s['id']}  {s['title']}: {s['level'] or 'no'}" + (
                "; new documents enter it by themselves from " + ", ".join(f"{docs.DIR}/{p}".rstrip("/") for p in s["keeps"]) if s["keeps"] else ""))


def _lead_command(action: str, args: list[str], everything: bool) -> None:
    from . import doc_lead
    if action == "lead":
        doc_lead.lead(*args)
        print("the archive's version counts now; the file is the instance's copy")
    elif action == "release" and len(args) < 2:
        if not everything:
            raise Refused("this gives every document back to its file: add --yes")
        left = []
        for name in args or core.instance_names():
            for rel in doc_lead.leading(name):
                try:
                    doc_lead.release(name, rel)
                    print(f"{name}/{rel} follows its file again")
                except docs.Refused as e:
                    left.append(str(e))
        if left:
            raise Refused("\n".join(left))
    elif action == "release":
        doc_lead.release(*args)
        print("it follows its file again")
    elif action == "proposals" and len(args) == 2:
        sys.stdout.write(doc_lead.proposal_text(*args).decode(errors="replace"))
    elif action == "proposals":
        for p in doc_lead.proposals(args[0]):
            print(f"{p['id']}  {p['path']}  {p['at']}  " + (f"{p['by']}: " if p["by"] else "") + p["why"])
    elif action == "accept":
        n = doc_lead.accept(*args)
        print("it is the document's last version now" + (f"; it replaced {n} piece(s) written since" if n else ""))
    else:
        doc_lead.discard(*args)
        print("discarded")


def _print_counts(label: str, counts: dict) -> None:
    print(label + ": " + ", ".join(f"{n} {k}" for k, n in counts.items()))

"""Every document of every instance enters the archive by itself: those there are and the new ones, but for what the operator
leaves out. docs/architecture.md, "What enters by itself".

The scheduler takes in a few at a time (fill), the last changed first. Each is one transaction, so a stop costs nothing: the
next turn goes on from what the archive has. It only reads the instances' files.

An instance's documents enter a section of its own that no grant made before covers, not even one of the whole archive: entering
by itself never widens who sees a document (archive_access.BEFORE)."""
from __future__ import annotations

import json
import time

from . import archive, core, docs

BUDGET_S = 0.5                     # of each turn of the scheduler (30 s): a started document is finished
REST_S = 60                        # an instance with nothing to take in is looked at again after this long

_next: dict[str, float] = {}       # instance -> when to look at it again
_last = ""                         # the instance served last: the one after it goes first


def start() -> None:
    """From here on documents enter by themselves. The grants of the whole archive there are do not cover them: first those
    are marked so, then the archive begins."""
    from . import archive_access
    with core.config_lock(archive._root() / "intake"):           # a second one beginning would undo what was confirmed since
        with archive._db() as db:
            if archive.Rules(db, "").auto:
                return
        archive_access.keep_to_before()
        with archive._db(write=True) as db:
            archive._widen(db, 3)


def section(db, name: str, gen: str) -> str:
    """The instance's own section, made with its first document. Its `generation` only stands in: the real one may have a
    section from before, which others may have been given."""
    if row := db.execute("SELECT section FROM intake WHERE generation=?", (gen,)).fetchone():
        return row[0]
    ident = archive._id("sec")
    db.execute("INSERT INTO section VALUES (?, ?, ?, ?)", (ident, archive._own_title(db, name), name, archive._id("gen")))
    db.execute("INSERT INTO intake VALUES (?, ?)", (ident, gen))
    return ident


def fill(budget: float = BUDGET_S) -> None:
    """Take in what is due, for about this many seconds."""
    global _last
    until = time.monotonic() + budget
    names = core.instance_names()
    after = [n for n in names if n > _last]
    for name in after + [n for n in names if n <= _last]:
        if time.monotonic() < _next.get(name, 0):
            continue
        _last = name
        _next[name] = time.monotonic() + REST_S
        _fill(name, until)
        if time.monotonic() >= until:
            break


def _fill(name: str, until: float) -> None:
    gen = archive._generation_file(name)
    if gen.startswith(archive.DETACHED):                         # being deleted
        return
    if gen:
        _follow(name, gen, until)
    if not (new := archive._new(name, gen, archive.CALM_S, False, True)):
        return
    start()
    gen = gen or archive._need_generation(name)
    try:
        archive._enter(name, gen, new, until=until)
    finally:
        _note(name, gen)
    if len(new) > 1 and time.monotonic() >= until:
        _next[name] = 0.0                                        # there may be more


def _follow(name: str, gen: str, until: float) -> None:
    """A document whose file the instance moved goes on with it: the same text, in a folder whose documents enter."""
    with archive._db() as db:
        rules = archive.Rules(db, gen)
        if not rules.auto:
            return
        listing = docs.listing(name)
        places = archive._moved_whole(db, name, gen, listing)
    calm = {d["path"] for d in listing if abs(time.time() - d["mtime"]) >= archive.CALM_S}
    for doc, rel in places.items():
        if rel in calm and rules.enters(rel):
            try:
                archive.moved(doc, rel)
            except archive.Unavailable:
                raise
            except (archive.Refused, docs.Refused, OSError) as e:      # the operator can still say so
                archive._log(f"archive: {name}/{docs.DIR}/{rel} could not be followed: {e}")
            if time.monotonic() >= until:
                break


# -- what stays out ---------------------------------------------------------------------------------------------------
def leave_out(name: str, kind: str, path: str, on: bool, trash: bool = False) -> int:
    """The operator leaves out a folder ("" is the whole instance) or one document: nothing of it enters by itself from now
    on. What is in stays, or with `trash` goes there. Off: it enters again. How many went to the trash."""
    if kind not in ("folder", "document"):
        raise archive.Refused("leave out a folder or a document")
    path = docs.folder(path) if kind == "folder" else docs._rel(path)
    gen = archive._need_generation(name)
    start()
    with archive._db(write=True) as db:
        if on:
            db.execute("INSERT OR IGNORE INTO left_out VALUES (?, ?, ?, ?)", (gen, kind, path, archive._now()))
            if kind == "folder":                                 # folders kept in it were kept before: all of it stays out
                db.executemany("DELETE FROM folder WHERE generation=? AND path=?", [
                    (gen, p) for p, in db.execute("SELECT path FROM folder WHERE generation=?", (gen,)).fetchall()
                    if p == path or archive._in(path, p)])
        else:
            db.execute("DELETE FROM left_out WHERE generation=? AND kind=? AND path=?", (gen, kind, path))
            if kind == "folder" and not archive.Rules(db, gen).of(path):       # one around it is left out: this one is not
                db.execute("INSERT OR IGNORE INTO folder VALUES (?, ?)", (gen, path))
    _next.pop(name, None)
    gone = 0
    if on and trash:
        for rel, doc in archive.ids(name).items():
            if rel == path if kind == "document" else archive._in(path, rel):
                archive.trash(doc)
                gone += 1
    return gone


def refillable(db) -> int:
    """How many documents would enter again by themselves, whole, were the archive empty: with nothing on them that only the
    archive has."""
    rows = db.execute("SELECT d.id, b.instance, b.generation, b.path FROM document d JOIN binding b ON b.doc=d.id "
                      "JOIN intake i ON i.section=d.section AND i.generation=b.generation WHERE d.trashed IS NULL "
                      "AND NOT EXISTS (SELECT 1 FROM label WHERE doc=d.id AND by<>'@auto') "
                      "AND NOT EXISTS (SELECT 1 FROM sorting WHERE doc=d.id AND fixed=1) "
                      "AND NOT EXISTS (SELECT 1 FROM link WHERE doc=d.id OR target=d.id)").fetchall()
    return sum(_whole(db, *row) for row in rows)


def _whole(db, doc: str, name: str, gen: str, rel: str) -> bool:
    """Whether the instance still has all of this document: its file, every version and every comment."""
    from . import doc_history, doc_lead
    if archive.generation(name) != gen or not archive.Rules(db, gen, True).enters(rel):
        return False
    try:
        if docs.digest(name, rel) is None or rel in doc_lead.leading(name) or any(p["doc"] == doc for p in doc_lead.waiting(gen)):
            return False
        have = {(v["id"], v["at"]) for v in doc_history.rows(name, rel)}
        threads = archive._threads(name, rel) or {}
    except (OSError, ValueError, docs.Refused, core.TooBig):
        return False
    return (have.issuperset(db.execute("SELECT legacy, at FROM revision WHERE doc=?", (doc,)))
            and all(path == rel and tid in threads and archive._posts(body) <= archive._posts(threads[tid])
                    for tid, path, body in db.execute("SELECT tid, path, body FROM comment WHERE doc=?", (doc,))))


# -- how far it is ----------------------------------------------------------------------------------------------------
def _notes():
    return archive._root() / "refused.json"


def _read_notes() -> dict:
    try:
        found = json.loads(_notes().read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _note(name: str, gen: str) -> None:
    """Why some did not enter, for state(), which another process asks for."""
    with archive._db() as db:
        bound = {p for p, in db.execute("SELECT path FROM binding WHERE generation=?", (gen,))}
    now = {d["path"]: [d["sha"], archive._told[gen, d["path"]]] for d in docs.listing(name)
           if (gen, d["path"]) in archive._told and d["path"] not in bound}
    was = _read_notes()
    if now != was.get(gen, {}):
        core.safe_write_bytes(archive._root(), "refused.json",
                              json.dumps({g: v for g, v in {**was, gen: now}.items() if v}).encode())


def state() -> dict:
    """{"on": whether documents enter by themselves yet, "sorting": archive_sort.state(), "instances": [{instance, documents, archived, waiting, enters, out}]}.
    `enters`: new documents do, where no folder says otherwise. `out`: [{path, title, why, text}] of those that stay out,
    why: left_out, deleted, trash, big, or failed, which `text` tells."""
    from . import archive_sort
    found, notes = [], _read_notes()
    with archive._db() as db:
        on = archive.Rules(db, "").auto
        for name in core.instance_names():
            gen = archive.generation(name)
            rules = archive.Rules(db, gen, True)
            bound = dict(db.execute("SELECT b.path, d.trashed FROM binding b JOIN document d ON d.id=b.doc WHERE b.generation=?", (gen,)))
            listing, told = docs.listing(name), notes.get(gen, {})
            trash = archive._from_trash(db, gen, listing)
            one = {"instance": name, "documents": len(listing), "archived": 0, "waiting": 0, "enters": rules.of(""), "out": []}
            for d in listing:
                rel, why, text = d["path"], "", None
                if rel in bound and not bound[rel]:
                    one["archived"] += 1
                    continue
                if rel in bound:
                    why = "trash"
                elif archive._path_sha(rel) in rules.gone:
                    why = "deleted"
                elif not rules.enters(rel):
                    why = "left_out"
                elif rel in trash:
                    why = "trash"
                elif d["sha"] == "too-big":
                    why = "big"
                elif told.get(rel, [None])[0] == d["sha"]:
                    why, text = "failed", told[rel][1]
                if why:
                    one["out"].append({"path": rel, "title": d["title"], "why": why, "text": text})
                else:
                    one["waiting"] += 1
            one["left_out"] = [{"kind": k, "path": p} for k, p in db.execute(
                "SELECT kind, path FROM left_out WHERE generation=? ORDER BY kind DESC, path", (gen,))]
            found.append(one)
    return {"on": on, "sorting": archive_sort.state(), "instances": found}

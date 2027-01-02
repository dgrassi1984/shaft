"""Every document of every instance enters the archive by itself: those there are and the new ones, but for what the operator
leaves out. docs/architecture.md, "What enters by itself".

The scheduler takes in a few at a time (fill), the last changed first. Each is one transaction, so a stop costs nothing: the
next turn goes on from what the archive has. It only reads the instances' files.

An instance's documents enter a section of its own that no grant made before covers, not even one of the whole archive: entering
by itself never widens who sees a document (archive_access.BEFORE)."""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from . import archive, core, doc_history, docs

BUDGET_S = 0.5                     # of each turn of the scheduler (30 s): a started document is finished
EMPTY = docs.sha(b"")
SHORT = 30                         # three words in a row are too much to ask of a text with fewer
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


def fill(budget: float | None = None) -> None:
    """Take in what is due, for about this many seconds (BUDGET_S)."""
    global _last
    until = time.monotonic() + (BUDGET_S if budget is None else budget)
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
        _see(name, gen)
        _follow(name, gen, until)
    if archive.low_space():
        return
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
    """A document whose file the instance moved goes on with it: the same text, in a folder whose documents enter. Where
    others may read its section, a text that two files may well share proves nothing: the operator decides."""
    with archive._db() as db:
        auto, rules = archive.Rules(db, gen).auto, archive.Rules(db, gen, True)
        listing = docs.listing(name)
        places = archive._moved_whole(db, name, gen, listing)
        if not places:
            return
        last = {doc: (archive._head(db, doc)[1], db.execute("SELECT section FROM document WHERE id=?", (doc,)).fetchone()[0]) for doc in places}
        sure = {doc for doc, rel in places.items() if _own(db, doc, gen) or _only(db, name, gen, listing, doc, rel)}
    if not auto:                                                 # an archive from before this, with nothing else to take in
        start()
    calm = {d["path"]: d for d in listing if abs(time.time() - d["mtime"]) >= archive.CALM_S}
    out = outside(name, gen)
    for doc, rel in places.items():
        if rel in calm and rules.enters(rel) and not known(name, gen, calm[rel], out):       # one that is out may say the same
            if doc not in sure:
                with archive._db(write=True) as db:
                    if not archive.decided(db, gen, rel):
                        db.execute("INSERT OR IGNORE INTO left_out VALUES (?, 'doubt', ?, ?, 'moved')", (gen, rel, archive._now()))
                continue
            try:
                archive.moved(doc, rel, last[doc])
            except archive.Busy:                                 # it is looked at again at the next turn, and the rest goes on
                continue
            except archive.Unavailable:
                raise
            except (archive.Refused, docs.Refused, OSError) as e:      # the operator can still say so
                archive._log(f"archive: {name}/{docs.DIR}/{rel} could not be followed: {e}")
            if time.monotonic() >= until:
                break


def _own(db, doc: str, gen: str) -> bool:
    """Whether it is in the instance's own section, where the file would enter all the same."""
    return db.execute("SELECT 1 FROM document d JOIN intake i ON i.section=d.section WHERE d.id=? AND i.generation=?", (doc, gen)).fetchone() is not None


def _only(db, name: str, gen: str, listing: list[dict], doc: str, rel: str) -> bool:
    """Whether this file's text is long, of no other file, and of no other document whose file is gone."""
    gone = archive._missing(db, gen, listing)
    return [d["path"] for d in listing if d["sha"] == gone[doc]] == [rel] and list(gone.values()).count(gone[doc]) == 1 \
        and len((docs.raw(name, rel) or b"").split()) >= SHORT


def _see(name: str, gen: str) -> None:
    """The texts of the documents that are out go into their history, by which they are known under another name (known)."""
    with archive._db() as db:
        rules = archive.Rules(db, gen, True)
        trashed = {p for p, in db.execute("SELECT b.path FROM binding b JOIN document d ON d.id=b.doc "
                                          "WHERE b.generation=? AND d.trashed IS NOT NULL", (gen,))}
    doc_history.observe(name, {d["path"]: d["sha"] for d in docs.listing(name) if d["path"] in trashed or not rules.enters(d["path"])})


# -- what stays out ---------------------------------------------------------------------------------------------------
@dataclass
class Gone:
    """A document that is out, whose file is no longer there: maybe it has another name now."""
    why: str                                                     # left_out, folder (in one left out), deleted, trash or doubt
    of: str                                                      # as in the table left_out
    last: tuple[str, str]                                        # its last text, (sha, at)
    shas: set[str]
    read: Callable[[], bytes]
    found: bool = False                                          # a file with its last text: another one is a copy
    _words: tuple[set, set] | None = None

    def like(self, words: tuple[set, set]) -> bool:
        """Whether one of the two has half of the other: of its words in threes, or of its words where it is short."""
        if self._words is None:
            try:
                self._words = _words(self.read())
            except (OSError, ValueError, archive.Refused):       # of its text nothing can be told
                self._words = set(), set()
        a, b = (pair[min(len(words[0]), len(self._words[0])) < SHORT] for pair in (words, self._words))
        return bool(a and b) and 2 * len(a & b) >= min(len(a), len(b))


def _words(data: bytes) -> tuple[set, set]:
    """Three words in a row, each time, and each word."""
    words = data.decode(errors="replace").split()
    return {tuple(words[i:i + 3]) for i in range(len(words) - 2)}, set(words)


def outside(name: str, gen: str) -> tuple[list[Gone], dict[str, str]]:
    """The documents of an instance that are out: those whose file is gone, and {text: why} of the others."""
    there = {d["path"]: d["sha"] for d in docs.listing(name)}
    gone, here = [], {}
    with archive._db() as db:
        rules = archive.Rules(db, gen, True)
        bound = {}
        for doc, rel, trashed in db.execute("SELECT b.doc, b.path, d.trashed FROM binding b JOIN document d ON d.id=b.doc "
                                            "WHERE b.generation=?", (gen,)).fetchall():
            bound[rel] = trashed
            if trashed and (rows := db.execute("SELECT sha, at FROM revision WHERE doc=? AND sha IS NOT NULL ORDER BY n", (doc,)).fetchall()):
                if rel in there:
                    here[rows[-1][0]] = "trash"
                else:
                    since = [r for r in _texts(doc_history._folder(name, rel)) if r["at"] >= rows[-1][1]]      # it went on changing
                    last, read = (((since[-1]["sha"], since[-1]["at"]), partial(doc_history.blob, name, rel, since[-1]["sha"]))
                                  if since else (rows[-1], partial(_archived, rows[-1][0])))
                    gone.append(Gone("trash", doc, last, {s for s, _ in rows} | {r["sha"] for r in since}, read))

    def why(rel: str) -> tuple[str, str]:
        if rel in bound:
            return ("trash" if bound[rel] else "", "")
        if archive._path_sha(rel) in rules.gone:
            return "deleted", ""
        if rel in rules.out:
            return "left_out", ""
        if rel in rules.held:
            return rules.held[rel]
        return ("" if rules.of(rel.rpartition("/")[0]) or rel in rules.let else "folder", "")

    for rel, sha in there.items():
        if sha not in ("too-big", EMPTY) and (found := why(rel))[0] and found[1] != "moved":     # a copy of that one is free to enter
            here.setdefault(sha, _how(*found))
    root, seen = doc_history._root(name), {doc_history._folder(name, rel).name for rel in there}
    for folder in root.iterdir() if root.is_dir() else ():
        if folder.name in seen or not folder.is_dir():
            continue
        rows = _texts(folder)
        if rows and (rel := rows[-1]["path"]) not in bound and (found := why(rel))[0]:
            gone.append(Gone(*found, (rows[-1]["sha"], rows[-1]["at"]), {r["sha"] for r in rows},
                             partial(doc_history.blob, name, rel, rows[-1]["sha"])))
    return gone, here


def _texts(folder) -> list[dict]:
    try:
        return [r for r in doc_history._index(folder) if r["sha"] not in ("none", EMPTY)]
    except (OSError, ValueError, KeyError, TypeError) as e:      # one damaged history never stops the others
        archive._log(f"archive: the history in {folder.name} cannot be read: {type(e).__name__}")
        return []


def _archived(sha: str) -> bytes:
    with archive._db() as db:
        return archive._blob(db, sha)


def _how(why: str, of: str) -> str:
    return of if why == "doubt" else "left_out" if why == "folder" else why


def known(name: str, gen: str, d: dict, outside: tuple[list[Gone], dict[str, str]], outs: set | None = None) -> bool:
    """Whether this new file is, or may be, a document that is out: then it stays out too, and it is written down, so that
    it does also once its text or the other's history has changed. Certain is the last text of one whose file is gone.
    Where it is not, the operator decides: an older text, a copy, or half of the words. What it writes down is added to
    `outs` (archive._outs): only what the operator says meanwhile is news there."""
    rel, sha = d["path"], d["sha"]
    with archive._db() as db:
        if sha in ("too-big", EMPTY) or rel in archive.Rules(db, gen, True).let:
            return False
    gone, here = outside
    rows = doc_history.rows(name, rel)
    mine = {sha, *(r["sha"] for r in rows)}
    sure = next((g for g in gone if not g.found and (g.last[0] == sha or any(r["sha"] == g.last[0] and r["at"] >= g.last[1] for r in rows))), None)
    if sure:
        sure.found = True
        kind, of = {"left_out": ("document", ""), "folder": ("doubt", "left_out")}.get(sure.why, (sure.why, sure.of))
    else:
        maybe = next((_how(g.why, g.of) for g in gone if mine & g.shas), here.get(sha))
        if not maybe and gone and (data := docs.raw(name, rel)):
            words = _words(data)
            maybe = next((_how(g.why, g.of) for g in gone if g.like(words)), None)
        if not maybe:
            return False
        kind, of = "doubt", maybe
    with archive._db(write=True) as db:
        if said := archive.decided(db, gen, rel):                # by the operator, while this was being looked at
            return said == "out"
        if kind == "deleted":
            db.execute("INSERT OR IGNORE INTO excluded VALUES (?, ?)", (gen, archive._path_sha(rel)))
        else:
            db.execute("INSERT OR IGNORE INTO left_out VALUES (?, ?, ?, ?, ?)", (gen, kind, rel, archive._now(), of))
    if outs is not None and kind in ("deleted", "document"):
        outs.add(("gone", archive._path_sha(rel)) if kind == "deleted" else (kind, rel))
    if kind == "deleted":
        archive._note_erased([f"{gen} {archive._path_sha(rel)}"])
    return True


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
            if kind == "document":
                db.execute("DELETE FROM left_out WHERE generation=? AND kind<>'folder' AND path=?", (gen, path))
            db.execute("INSERT OR IGNORE INTO left_out VALUES (?, ?, ?, ?, '')", (gen, kind, path, archive._now()))
            if kind == "folder":                                 # folders kept in it were kept before: all of it stays out
                db.executemany("DELETE FROM folder WHERE generation=? AND path=?", [
                    (gen, p) for p, in db.execute("SELECT path FROM folder WHERE generation=?", (gen,)).fetchall()
                    if p == path or archive._in(path, p)])
                db.executemany("DELETE FROM left_out WHERE generation=? AND kind='in' AND path=?", [   # so was what was let in
                    (gen, p) for p, in db.execute("SELECT path FROM left_out WHERE generation=? AND kind='in'", (gen,)).fetchall()
                    if archive._in(path, p)])
        else:
            db.execute("DELETE FROM left_out WHERE generation=? AND (kind='folder')=? AND path=?", (gen, kind == "folder", path))
            if kind == "document":
                db.execute("DELETE FROM excluded WHERE generation=? AND path_sha=?", (gen, archive._path_sha(path)))
                db.execute("INSERT INTO left_out VALUES (?, 'in', ?, ?, '')", (gen, path, archive._now()))
            if kind == "folder" and not archive.Rules(db, gen).of(path):       # one around it is left out: this one is not
                db.execute("INSERT OR IGNORE INTO folder VALUES (?, ?)", (gen, path))
    if on:
        _see(name, gen)                                          # at once: it may have another name by the next turn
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
    """{"on": whether documents enter by themselves yet, "low_space": none does until there is more room, "sorting": archive_sort.state(),
    "instances": [{instance, documents, archived, waiting, enters, out}]}.
    `enters`: new documents do, where no folder says otherwise. `out`: [{path, title, why, text, of}] of those that stay out,
    why: left_out, deleted, trash, big, name (docs.misnamed), failed, which `text` tells, or doubt: it may be one that is left_out, deleted or in
    the trash (`of`) under a new name, or one in a section others may read whose file is gone (`of` is moved), and the
    operator decides."""
    from . import archive_sort
    found, notes = [], _read_notes()
    with archive._db() as db:
        on = archive.Rules(db, "").auto
        for name in core.instance_names():
            gen = archive.generation(name)
            rules = archive.Rules(db, gen, True)
            bound = dict(db.execute("SELECT b.path, d.trashed FROM binding b JOIN document d ON d.id=b.doc WHERE b.generation=?", (gen,)))
            listing, told, wrong = docs.listing(name), notes.get(gen, {}), docs.misnamed(name)
            one = {"instance": name, "documents": len(listing) + len(wrong), "archived": 0, "waiting": 0, "enters": rules.of(""),
                   "out": [{"path": rel, "title": Path(rel).name, "why": "name", "text": None, "of": None} for rel in wrong]}
            for d in listing:
                rel, why, text, of = d["path"], "", None, None
                if rel in bound and not bound[rel]:
                    one["archived"] += 1
                    continue
                if rel in bound:
                    why = "trash"
                elif archive._path_sha(rel) in rules.gone:
                    why = "deleted"
                elif rel in rules.held:
                    why, of = rules.held[rel]
                    of = of if why == "doubt" else None
                elif not rules.enters(rel):
                    why = "left_out"
                elif d["sha"] == "too-big":
                    why = "big"
                elif rel.startswith(docs.DIR + "/"):             # its path reads as that of the document one folder up
                    why, text = "failed", f"it is in a {docs.DIR}/ folder inside {docs.DIR}/: it enters once it is moved out of there"
                elif told.get(rel, [None])[0] == d["sha"]:
                    why, text = "failed", told[rel][1]
                if why:
                    one["out"].append({"path": rel, "title": d["title"], "why": why, "text": text, "of": of})
                else:
                    one["waiting"] += 1
            one["left_out"] = [{"kind": k, "path": p} for k, p in db.execute(
                "SELECT kind, path FROM left_out WHERE generation=? AND kind IN ('folder', 'document') ORDER BY kind DESC, path", (gen,))]
            found.append(one)
    return {"on": on, "low_space": archive.low_space(), "sorting": archive_sort.state(), "instances": found}

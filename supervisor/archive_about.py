"""What describes a document of the archive, and what joins two. docs/architecture.md, "Labels, links and citations".

A label is a topic, a collection, a tag, a person or a date. A document has one topic at most; archive_sort gives it, and the
operator may give another. A collection is the documents that have its label. A link goes from a
document to another; a citation is a link with the words cited and the very version they were in, which it never leaves.
None of it gives anybody access: archive_access decides what an instance sees and may change, and passes its rows here.

The operator's hand wins. What they took away stays as a row that is `off`, and no instance puts it back; what they put
there, no instance takes away."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import date

from . import archive, archive_folder, comment_place, doc_search, web_md

OPERATOR = "operator"
AUTO = "@auto"                     # archive_sort: never an instance's name
MOST = 50                          # labels of one kind on a document, and ten times as many links
FOLLOW_S = 3.0                     # what one look for where a passage is today may take; the next goes on from there
FOUND = 100                        # documents a search gives, the last changed first
NO_LINK = "there is no such link"


class Kept(archive.Refused):
    """An instance may not undo this: the operator did it, or another instance."""


# -- labels -----------------------------------------------------------------------------------------------------------
def clean(kind, name) -> tuple[str, str, str]:
    """(kind, fold, name) as kept, or Refused."""
    if kind not in archive_folder.LABELS:
        raise archive.Refused(f"a label is one of: {', '.join(archive_folder.LABELS)}")
    name = " ".join(name.split()) if isinstance(name, str) else ""
    fold = archive_folder._key(name)
    if not archive_folder.labelled(kind, fold, name):
        raise archive.Refused("a date is YYYY, YYYY-MM or YYYY-MM-DD" if kind == "date" else
                              f"the name of a {kind} has 1 to {archive_folder.MAX_NAME} characters, on one line")
    return kind, fold, name


def labels(db, where: str = "", args: tuple = ()) -> dict[str, list[dict]]:
    """{document: [{kind, name, by}]}."""
    found: dict[str, list[dict]] = {}
    for doc, kind, name, by in db.execute(f"SELECT doc, kind, name, by FROM label WHERE off=0 {where} ORDER BY kind, fold", args):
        found.setdefault(doc, []).append({"kind": kind, "name": name, "by": by})
    return found


def of(db, doc: str) -> list[dict]:
    return labels(db, "AND doc=?", (doc,)).get(doc, [])


def put(db, doc: str, label: tuple[str, str, str], by: str) -> None:
    kind, fold, name = label
    row = db.execute("SELECT off, by FROM label WHERE doc=? AND kind=? AND fold=?", (doc, kind, fold)).fetchone()
    if by != OPERATOR:
        if row and row[0]:
            raise Kept(f"the operator took {name} off this document")
        if row:
            return
    if (row is None or row[0]) and db.execute("SELECT COUNT(*) FROM label WHERE doc=? AND kind=? AND off=0",
                                              (doc, kind)).fetchone()[0] >= MOST:
        raise archive.Refused(f"a document has at most {MOST} labels of one kind")
    if kind == "topic":
        if not archive.Rules(db, "").auto:                       # version 4 has 3 in it: archive_intake.start() comes first
            raise archive.Refused("documents do not enter by themselves yet")
        archive._widen(db, 4)
        db.execute("DELETE FROM label WHERE doc=? AND kind='topic' AND off=0 AND fold<>?", (doc, fold))
    archive._widen(db, 2)
    if by == OPERATOR and (spelt := db.execute("SELECT name FROM label WHERE kind=? AND fold=? AND by=? AND off=0 LIMIT 1",
                                               (kind, fold, OPERATOR)).fetchone()):
        name, = spelt
    db.execute("INSERT INTO label VALUES (?, ?, ?, ?, ?, ?, 0) ON CONFLICT DO UPDATE SET "
               "name=excluded.name, by=excluded.by, at=excluded.at, off=0", (doc, kind, fold, name, by, archive._now()))


def take_off(db, doc: str, label: tuple[str, str, str], by: str) -> None:
    kind, fold, name = label
    key = (doc, kind, fold)
    if by == OPERATOR:
        db.execute("UPDATE label SET off=1, by=?, at=? WHERE doc=? AND kind=? AND fold=? AND off=0", (by, archive._now(), *key))
    elif row := db.execute("SELECT by FROM label WHERE doc=? AND kind=? AND fold=? AND off=0", key).fetchone():
        if row[0] != by:
            who = {OPERATOR: "the operator", AUTO: "the archive itself"}.get(row[0], "another instance")
            raise Kept(f"{who} put {name} on this document")
        db.execute("DELETE FROM label WHERE doc=? AND kind=? AND fold=?", key)


def _begun(labels: list[tuple[str, str, str]]) -> None:
    if any(kind == "topic" for kind, *_ in labels):
        from . import archive_intake
        archive_intake.start()


def change_labels(doc: str, add: list[tuple], remove: list[tuple]) -> list[dict]:
    """The operator's: [(kind, name)] to put on a document and to take off it."""
    add, remove = [clean(*one) for one in add], [clean(*one) for one in remove]
    _begun(add)
    with archive._db(write=True) as db:
        archive._there(db, doc)
        for one in remove:
            take_off(db, doc, one, OPERATOR)
        for one in add:
            put(db, doc, one, OPERATOR)
        return of(db, doc)


def rename(kind: str, name: str, to: str | None) -> int:
    """Another name for a label on every document that has it, or (None) off all of them. How many had it. One of them that the
    operator took the new name off stays without it, and no instance brings the old one back where it was."""
    kind, old, _ = clean(kind, name)
    if kind == "date":
        raise archive.Refused("a date is changed on each document")
    new = clean(kind, to) if to is not None else None
    _begun([new] if new else [])
    with archive._db(write=True) as db:
        had = [d for d, in db.execute("SELECT doc FROM label WHERE kind=? AND fold=? AND off=0", (kind, old))]
        if not had:
            return 0
        if new and new[1] == old:
            db.execute("UPDATE label SET name=?, by=?, at=? WHERE kind=? AND fold=? AND off=0",
                       (new[2], OPERATOR, archive._now(), kind, old))
            return len(had)
        for doc in had:
            take_off(db, doc, (kind, old, name), OPERATOR)
            if new and not db.execute("SELECT 1 FROM label WHERE doc=? AND kind=? AND fold=? AND off=1", (doc, *new[:2])).fetchone():
                put(db, doc, new, OPERATOR)
        return len(had)


def period(text: str) -> tuple[date, date]:
    """The first and the last day of a date label, or of two with .. between them."""
    first, _, last = text.partition("..")
    days = []
    for one in (first, last or first):
        clean("date", one)
        days.append([int(part) for part in one.split("-")])
    (y, *rest), end = days
    start = date(y, *(rest + [1, 1])[:2])
    year, month = end[0], end[1] if len(end) > 1 else 12
    if len(end) == 3:
        stop = date(*end)
    else:
        stop = date.fromordinal(date(year + month // 12, month % 12 + 1, 1).toordinal() - 1) if (year, month) != (9999, 12) else date.max
    if stop < start:
        raise archive.Refused("the first date is after the last")
    return start, stop


def within(mine: list[dict], at: str, asked: tuple[date, date]) -> bool:
    """Whether a document is of this period: one of its dates is, or its last change when it has none."""
    spans = [period(one["name"]) for one in mine if one["kind"] == "date"] or [(date.fromisoformat(at[:10]),) * 2]
    return any(start <= asked[1] and asked[0] <= stop for start, stop in spans)


# -- links ------------------------------------------------------------------------------------------------------------
def _passage(db, sha: str, given: dict) -> dict:
    """The words given, as they are in this version and only if it is clear which ones they are."""
    exact = given.get("exact")
    if not isinstance(exact, str) or not exact.strip() or len(exact) > archive_folder.MAX_WORDS:
        raise archive.Refused(f"a citation has 1 to {archive_folder.MAX_WORDS} characters")
    around = {k: v for k in ("prefix", "suffix") if isinstance(v := given.get(k, ""), str)}
    at = given.get("start", 0)
    at = at if type(at) is int and at > 0 else 0
    page = comment_place.page(archive._blob(db, sha).decode(errors="replace"))
    span = comment_place.find(page, {"exact": exact, **around, "start": at})
    if span and not at and comment_place.find(page, {"exact": exact, **around, "start": 2 * len(page.text)}) != span:
        span = span._replace(how="near")                         # no place was given, and there is more than one
    if span is None:
        raise archive.Refused("these words are not in that version")
    if span.how != "same":
        raise archive.Refused("these words are there more than once: cite some more of what is around them")
    shown = comment_place.shown(page, span, {"exact": exact, **around})
    return {k: shown[k] for k in ("exact", "prefix", "suffix", "start")}


def join(db, doc: str, target: str, kind: str, by: str, rev: str = "", given: dict | None = None, seen: set[str] | None = None) -> str:
    """A link from a document to another, or the one that is there already. `rev`: the version cited, with the words `given`.
    `seen`: the documents its writer may read; nothing is said of another."""
    if kind not in archive_folder.LINKS:
        raise archive.Refused(f"a link is one of: {', '.join(archive_folder.LINKS)}")
    if doc == target:
        raise archive.Refused("a document is not linked to itself")
    if (kind == "cites") != (given is not None):
        raise archive.Refused("a citation has the words cited, and only a citation")
    words = {"exact": "", "prefix": "", "suffix": "", "start": 0}
    if given is not None:
        sha = db.execute("SELECT sha FROM revision WHERE id=? AND doc=? AND sha IS NOT NULL", (rev, target)).fetchone()
        if sha is None:
            raise archive.Missing("there is no such version")
        words = _passage(db, sha[0], given)
    same = db.execute("SELECT id, off, rev, start, by FROM link WHERE kind=? AND exact=? AND (doc=? AND target=? OR kind='related' AND "
                      "doc=? AND target=?) ORDER BY off, rev IS NOT ?", (kind, words["exact"], doc, target, target, doc, rev or None)).fetchall()
    if by != OPERATOR:
        if one := next((s for s in same if s[1:4] == (0, rev or None, words["start"])), None):
            return one[0]
        if any(off for _, off, *_ in same):
            raise Kept("the operator took this link away")
        # Also its own of another version: doing it again adds nothing. In one version the same words elsewhere are another
        if one := next((s for s in same if s[2] != (rev or None) and s[4] == by), None):
            return one[0]
        if len(links(db, doc, seen)) >= 10 * MOST:
            raise archive.Refused("this document has too many links")
    elif one := next((s for s in same if s[2:4] == (rev or None, words["start"])), None):
        db.execute("UPDATE link SET by=?, off=0 WHERE id=?", (by, one[0]))
        return one[0]
    archive._widen(db, 2)
    ident = archive._id("lnk")
    db.execute("INSERT INTO link VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
               (ident, doc, target, kind, rev or None, *words.values(), by, archive._now()))
    return ident


def part(db, link: str, by: str) -> None:
    """Take a link away. Whoever calls has seen that it may be seen and changed."""
    row = db.execute("SELECT by FROM link WHERE id=? AND off=0", (link,)).fetchone()
    if row is None:
        raise archive.Missing(NO_LINK)
    if by == OPERATOR:
        db.execute("UPDATE link SET off=1, by=?, at=? WHERE id=?", (by, archive._now(), link))
    elif row[0] != by:
        raise Kept(f"{'the operator' if row[0] == OPERATOR else 'another instance'} made this link")
    else:
        db.execute("DELETE FROM link WHERE id=?", (link,))


def links(db, doc: str, seen: set[str] | None = None) -> list[dict]:
    """Those from a document and to it, the last made first. `seen`: only those whose other end is one of these."""
    found = []
    for ident, source, target, kind, n, exact, by, at, title, trashed in db.execute(
            "SELECT l.id, l.doc, l.target, l.kind, r.n, l.exact, l.by, l.at, d.title, d.trashed FROM link l LEFT JOIN document d "
            "ON d.id=CASE WHEN l.doc=? THEN l.target ELSE l.doc END LEFT JOIN revision r ON r.id=l.rev WHERE l.off=0 AND (l.doc=? OR l.target=?) ORDER BY l.at DESC, l.id",
            (doc, doc, doc)):
        other = target if source == doc else source
        if seen is None or other in seen:
            found.append({"id": ident, "kind": kind, "way": "out" if source == doc else "in", "document": other, "title": title,
                          "deleted": title is None, "trashed": trashed is not None, "by": by, "at": at, "version": n, "words": exact or None})
    return found


def link(doc: str, target: str, kind: str, sha: str = "", given: dict | None = None) -> str:
    """The operator's. A citation is of the version they have before them: `sha`, the last one still."""
    from . import archive_access
    if given is not None:
        archive._catch_up(target)
    with archive._db(write=True) as db:
        for one in (doc, target):
            archive._there(db, one)
        rev = ""
        if given is not None:
            rev, now = db.execute("SELECT id, sha FROM revision WHERE doc=? AND sha IS NOT NULL ORDER BY n DESC LIMIT 1", (target,)).fetchone()
            if now != sha:
                raise archive_access.Stale("the document changed since you looked")
        return join(db, doc, target, kind, OPERATOR, rev, given)


def unlink(ident: str) -> None:
    with archive._db(write=True) as db:
        part(db, ident, OPERATOR)


# -- citations --------------------------------------------------------------------------------------------------------
_followed: OrderedDict[str, tuple] = OrderedDict()               # {link: (version, its page, where the passage is in it)}
_guard = threading.Lock()
_age = 0                                                         # how many times all of it was forgotten


def forget() -> None:
    """After a deletion for good or a restore: no text of before stays here, nor is put back by a look going on."""
    global _age
    with _guard:
        _age += 1
        _followed.clear()


def _today(link: str, rows: list[tuple[str, str]], anchor: dict, age: int) -> dict:
    """Where the words cited are in the last of these versions (id, sha), the first being the one cited: {how, exact}. From
    one version to the next, as a comment's place. "unknown" also while there are more of them than one look goes through:
    the next goes on."""
    until = time.monotonic() + FOLLOW_S
    with _guard:
        kept = _followed.get(link)
    at = next((i for i, row in enumerate(rows) if kept and row[0] == kept[0]), None)
    if at is None:
        at, page = 0, comment_place.page(archive.text(rows[0][1]))
        span = comment_place.find(page, anchor)
    else:
        _, page, span = kept
    for i in range(at + 1, len(rows)):
        if time.monotonic() > until:
            break
        if rows[i][1] != rows[i - 1][1]:
            new = comment_place.page(archive.text(rows[i][1]))
            span, page = comment_place.follow(span, [page, new], anchor), new
        at = i
    with _guard:
        if age == _age:
            _followed[link] = rows[at][0], page, span
            _followed.move_to_end(link)
            while len(_followed) > 20:
                _followed.popitem(last=False)
    if at + 1 < len(rows) or span is None:
        return {"how": "unknown", "exact": None}
    shown = comment_place.shown(page, span, anchor)
    return {"how": shown["how"], "exact": None if shown["how"] == "removed" else shown["exact"]}


def cited(ident: str, sees: Callable[[object], set[str]] | None = None) -> dict:
    """A citation: the version cited, whole, the words in it, and where they are today. `sees`: the documents its reader may
    read, asked again each time the archive is opened."""
    def one(db) -> tuple:
        row = db.execute("SELECT l.doc, d.title, l.target, t.title, t.trashed, l.rev, l.exact, l.prefix, l.suffix, l.start, "
                         "r.n, r.sha, r.at, r.author FROM link l JOIN document d ON d.id=l.doc JOIN document t ON t.id=l.target "
                         "JOIN revision r ON r.id=l.rev WHERE l.id=? AND l.off=0", (ident,)).fetchone()
        if row is None or sees and not {row[0], row[2]} <= sees(db):
            raise archive.Missing(NO_LINK)
        return row
    with archive._db() as db:
        target = one(db)[2]
    archive._catch_up(target)
    age = _age
    with archive._db() as db:
        doc, title, target, name, trashed, rev, *words, n, sha, at, by = one(db)
        text = archive._blob(db, sha).decode(errors="replace")
        rows = db.execute("SELECT id, sha FROM revision WHERE doc=? AND sha IS NOT NULL AND n>=? ORDER BY n", (target, n)).fetchall()
    anchor = dict(zip(("exact", "prefix", "suffix", "start"), words))
    return {"link": ident, "from": {"id": doc, "title": title}, "document": {"id": target, "title": name, "trashed": trashed is not None},
            "version": {"id": n, "at": at, "by": by}, "text": text, "anchor": anchor, "changed": rows[-1][1] != sha,
            "now": _today(ident, rows, anchor, age)}


# -- the operator's search --------------------------------------------------------------------------------------------
def find(q: str) -> list[dict]:
    """[{id, passages}] of the documents out of the trash with every word in the title or the text, the last changed first."""
    words = list(dict.fromkeys(w for t in q.split() if (w := doc_search._fold(t))))
    phrase, found = " ".join(words), []
    if not words:
        return []
    with archive._db() as db:
        rows = []
        for doc, title in db.execute("SELECT d.id, d.title || ' ' || COALESCE(s.title || ' ' || s.about, '') FROM document d "
                                     "LEFT JOIN sorting s ON s.doc=d.id WHERE d.trashed IS NULL").fetchall():
            if head := archive._head(db, doc):
                rows.append((head[3], doc, head[1], doc_search._fold(title)))
        for _, doc, sha, title in sorted(rows, reverse=True):
            text = archive._blob(db, sha).decode(errors="replace")
            whole = doc_search._fold(text)
            if any(w not in title and w not in whole for w in words):
                continue
            shown, _ = web_md.anchor_text(text)
            hits = sorted(doc_search._matches(doc_search._BREAK.split(doc_search._fold(shown)), words, phrase))[:3]
            found.append({"id": doc, "passages": [{k: p[k] for k in ("before", "match", "after")}
                                                  for p in doc_search._passages(shown, hits)]})
            if len(found) == FOUND:
                break
    return found

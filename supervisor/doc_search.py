"""Local full-text search of the documents as shown, in a disposable SQLite index: the instances' files, and what only
the archive still has."""
from contextlib import closing, contextmanager, suppress
from datetime import datetime
import fcntl
import heapq
import os
import re
import sqlite3
import threading
import unicodedata

from . import archive, core, docs, web_md

_VERSION = 1
# Taking a text out leaves no trace of it, and costs far more than adding one: past this many, a new index is quicker.
_MAX_TAKEN = 20
_lock = threading.Lock()
_BREAK = re.compile(r"[\n\t]")
_SPACE = re.compile("[ \u00a0]+")
# JavaScript's \s, as used by the editor's find engine.
_FIND_SPACE = re.compile(r"[\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")
_RECORDS = """CREATE TABLE records (
    id INTEGER PRIMARY KEY, instance TEXT, kind TEXT, path TEXT, sha TEXT, title TEXT, text TEXT,
    UNIQUE (kind, instance, path)
)"""


class _OldIndex(Exception):
    """The index is to be made again from the documents."""


def _log(message):
    with suppress(OSError):
        core.log(message)


@contextmanager
def _index(path):
    # The lock file stays put across rebuilds, so another process cannot use an unlinked database.
    with _lock:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def _run(path, operation):
    for attempt in range(2):
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            empty = os.fstat(fd).st_size == 0
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        try:
            with closing(sqlite3.connect(path, timeout=5)) as db, db:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
                version, = db.execute("PRAGMA user_version").fetchone()
                if empty:
                    db.execute(_RECORDS)
                    db.execute("CREATE VIRTUAL TABLE folded USING fts5(title, body, tokenize='trigram case_sensitive 1')")
                    # Without it a deleted text's trigrams stay in the file until a merge (secure_delete is for rows).
                    db.execute("INSERT INTO folded(folded, rank) VALUES ('secure-delete', 1)")
                    db.execute(f"PRAGMA user_version={_VERSION}")
                elif version != _VERSION:
                    raise _OldIndex(f"schema version {version}")
                return operation(db)
        except (_OldIndex, sqlite3.DatabaseError) as e:
            code = getattr(e, "sqlite_errorcode", 0) & 255
            # SQLITE_ERROR: the statements are fixed, so it is the file that lacks a table they name.
            if attempt or (isinstance(e, sqlite3.DatabaseError) and code not in
                           (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_ERROR)):
                raise
            _log(f"document search: rebuilding index ({e})")
            _unlink(path)


def _unlink(path):
    for suffix in ("", "-journal", "-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def _path():
    return core.SUP_DIR / "web" / "doc-search" / "index.sqlite3"


def _drop(db, ident):
    db.execute("DELETE FROM folded WHERE rowid=?", (ident,))
    db.execute("DELETE FROM records WHERE id=?", (ident,))


def forget() -> None:
    """After an instance's folder goes: no text of it stays. The next search makes the whole index again, in seconds.
    Raises OSError when the file cannot go."""
    path = _path()
    if path.parent.exists():
        with _index(path):
            _unlink(path)


def _unaccent(text: str) -> str:
    if text.isascii():
        return text.lower()
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.category(c).startswith("M")).casefold()


def _fold(text: str) -> str:
    return _SPACE.sub(" ", _unaccent(text))


def _sync(db, only=""):
    """Bring the index up to the files and to what only the archive still has: {row: its document}, and how many were
    `skipped`, of `only` alone when it is named. An archived document's row has its archive id as its path."""
    old = {}
    for ident, name, path, sha, title in db.execute(
            "SELECT id, instance, path, sha, title FROM records WHERE kind='document'"):
        old.setdefault(name, {})[path] = (ident, sha, title)

    found, skipped, count = {}, 0, 0

    def taking():
        nonlocal count
        count += 1
        if count > _MAX_TAKEN:
            raise _OldIndex(f"more than {_MAX_TAKEN} documents gone or changed")

    def drop(ident):
        taking()
        _drop(db, ident)

    def put(ident, name, kind, path, sha, title, shown):
        if ident is None:
            ident = db.execute("INSERT INTO records(instance, kind, path, sha, title, text) VALUES (?, ?, ?, ?, ?, ?)",
                               (name, kind, path, sha, title, shown)).lastrowid
        else:
            taking()
            db.execute("UPDATE records SET sha=?, title=?, text=? WHERE id=?", (sha, title, shown, ident))
            db.execute("DELETE FROM folded WHERE rowid=?", (ident,))
        db.execute("INSERT INTO folded(rowid, title, body) VALUES (?, ?, ?)", (ident, _fold(title), _fold(shown)))
        return ident

    def rename(ident, title):
        taking()
        db.execute("UPDATE records SET title=? WHERE id=?", (title, ident))
        db.execute("UPDATE folded SET title=? WHERE rowid=?", (_fold(title), ident))

    for name in core.instance_names():
        previous = old.pop(name, {})

        def skip(path, error):
            nonlocal skipped
            skipped += only in ("", name)
            _log(f"{name}: document search skipped {path}: {error}")

        try:
            listing = docs._listing(name, unreadable=skip)
        except (Exception, SystemExit) as e:
            _log(f"{name}: could not list documents for search: {e}")
            skipped += max(1, len(previous)) if only in ("", name) else 0      # never an answer of "nothing there"
            listing = []
        for doc in listing:
            path, title, sha = doc["path"], doc["title"], doc["sha"]
            ident, old_sha, old_title = previous.pop(path, (None, None, None))
            if sha == "too-big" or doc["bytes"] > docs.MAX_BYTES:
                skipped += only in ("", name)      # not logged: every search meets it again
                if ident is not None:
                    drop(ident)
                continue
            if sha != old_sha:
                try:
                    source, sha = docs.read(name, f"{docs.DIR}/{path}")
                    if source is None:
                        raise docs.Missing("document disappeared or could not be opened")
                    shown, _ = web_md.anchor_text(source)
                except (Exception, SystemExit) as e:
                    skip(path, e)
                    if ident is not None:
                        drop(ident)
                    continue
                ident = put(ident, name, "document", path, sha, title, shown)
            elif title != old_title:
                rename(ident, title)
            found[ident] = {"instance": name, "path": path, "mtime": doc["mtime"]}
        for ident, _, _ in previous.values():
            drop(ident)
    for previous in old.values():
        for ident, _, _ in previous.values():
            drop(ident)

    missed = 0
    try:
        lost = archive.lost()
    except (Exception, SystemExit) as e:       # its rows stay as they are, and none is an answer
        _log(f"document search left the archive out: {e}")
        return found, skipped, 1
    kept = {path: (ident, sha, title) for ident, path, sha, title in db.execute(
        "SELECT id, path, sha, title FROM records WHERE kind='archive'")}
    for doc in lost:
        ident, old_sha, old_title = kept.pop(doc["id"], (None, None, None))
        listed = not only or (doc["instance"] == only and doc["file"] == "gone")      # not an earlier one of that name
        if doc["sha"] != old_sha:
            try:
                shown, _ = web_md.anchor_text(archive.text(doc["sha"]))
            except (Exception, SystemExit) as e:
                _log(f"document search skipped the archive's {doc['id']}: {e}")
                missed += listed
                if ident is not None:
                    drop(ident)
                continue
            ident = put(ident, doc["instance"], "archive", doc["id"], doc["sha"], doc["title"], shown)
        elif doc["title"] != old_title:
            rename(ident, doc["title"])
        if listed:
            found[ident] = {"instance": doc["instance"], "path": doc["path"], "archive": doc["id"],
                            "mtime": datetime.fromisoformat(doc["at"]).timestamp()}
    for ident, _, _ in kept.values():
        drop(ident)
    return found, skipped, missed


def _literal(line, start, stop):
    """Map a folded span back to just this passage's original line, including attached marks."""
    spans = []
    space = False
    for i, char in enumerate(line):
        part = _unaccent(char)
        if not part and spans:
            spans[-1] = (spans[-1][0], i + 1)
        for folded in part:
            is_space = folded in " \u00a0"
            if is_space and space:
                spans[-1] = (spans[-1][0], i + 1)
            else:
                spans.append((i, i + 1))
            space = is_space
        if len(spans) > stop:
            break
    end = spans[stop - 1][1]
    while end < len(line) and not _unaccent(line[end]):
        end += 1
    return spans[start][0], end


def _find_fold(text):
    # Lowercasing one character at a time in find.js keeps capital sigma from becoming final sigma.
    return _FIND_SPACE.sub(" ", text).replace("Σ", "σ").lower()


def _find_count(line, needle):
    # Dotted capital I is the only Unicode lowercase expansion. The editor cannot select half of it.
    if "İ" not in line:
        return _find_fold(line).count(needle)
    line = _FIND_SPACE.sub(" ", line)
    middles = {match.start() + i + 1 for i, match in enumerate(re.finditer("İ", line))}
    folded = _find_fold(line)
    count, end = 0, 0
    while (start := folded.find(needle, end)) != -1:
        end = start + len(needle)
        if start in middles or end in middles:
            end = start + 1
        else:
            count += 1
    return count


def _context(text, before):
    if len(text) <= 80:
        return text
    if before:
        if text[-81].isspace() or text[-80].isspace():
            return text[-80:]
        return re.sub(r"^\S+", "", text[-80:])
    if text[80].isspace() or text[79].isspace():
        return text[:80]
    return re.sub(r"\S+$", "", text[:80])


def _passages(body, best):
    lines = _BREAK.split(body)
    passages = []
    for _, _, i, start, size in best:
        line = lines[i]
        start, stop = _literal(line, start, start + size)
        match = line[start:stop]
        needle = _find_fold(match)
        occurrence = sum(_find_count(lines[j], needle) for j in range(i))
        occurrence += _find_count(line[:start], needle)
        passages.append({"before": _context(line[:start], True), "match": match,
                         "after": _context(line[stop:], False), "occurrence": occurrence})
    return passages


def _matches(lines, terms, phrase):
    for i, line in enumerate(lines):
        hits = [(pos, len(term)) for term in terms if (pos := line.find(term)) != -1]
        if hits:
            start = line.find(phrase)
            whole = start != -1
            start, size = (start, len(phrase)) if whole else min(hits, key=lambda hit: hit[0])
            yield (not whole, -len(hits), i, start, size)


def _search(db, q, limit, instance, archived):
    found, skipped, missed = _sync(db, instance)
    skipped += missed if archived else 0
    words = [word for term in q.split() if (word := _fold(term))]
    phrase = _SPACE.sub(" ", " ".join(words))
    terms = tuple(dict.fromkeys(words))
    # Bind an FTS expression made only of quoted literals. A shorter term has no trigram.
    match = " AND ".join('"' + term.replace('"', '""') + '"' for term in terms if len(term) >= 3 and "\0" not in term)
    sql = ("SELECT r.id, r.title, r.sha, f.title, f.body FROM folded f "
           "JOIN records r ON r.id=f.rowid WHERE (r.kind='document' OR ?) AND (? = '' OR r.instance=?)")
    rows = db.execute(sql + (" AND folded MATCH ?" if match else ""),
                      (archived, instance, instance, *([match] if match else [])))
    ranked = []
    for ident, title, sha, folded_title, folded_body in rows:
        if ident not in found or any(term not in folded_title and term not in folded_body for term in terms):
            continue
        hits = list(_matches(_BREAK.split(folded_body), terms, phrase))
        if not hits:
            continue
        best = heapq.nsmallest(3, hits)
        if not best[0][0] or -best[0][1] == len(terms):      # the phrase, or every word at once: not single words too
            best = [hit for hit in best if hit[:2] == best[0][:2]]
        rank = (0 if all(term in folded_title for term in terms) else 1 if not best[0][0]
                else 2 if -best[0][1] == len(terms) else 3)
        result = {**found[ident], "title": title, "sha": sha, "matches": len(hits)}
        ranked.append(((rank, -result["mtime"], result["instance"], result["path"], ident), ident, result, best))
    results = []
    for _, ident, result, best in heapq.nsmallest(limit, ranked):
        body, = db.execute("SELECT text FROM records WHERE id=?", (ident,)).fetchone()
        result["passages"] = _passages(body, best)
        results.append(result)
    return {"q": q, "results": results, "total": len(ranked), "skipped": skipped}


def search(q: str, limit: int, instance: str = "", archived: bool = False) -> dict:
    """The documents that hold every word of `q`, in one instance or ("") in all, and when `archived` those only the
    archive still has: as GET /app/v1/search/docs answers."""
    path = _path()
    with _index(path):
        return _run(path, lambda db: _search(db, q, limit, instance, archived))

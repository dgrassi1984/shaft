"""Search over everything I remember — journal, facts, notes, skills, conversations.

Two rankings fused (reciprocal rank fusion): BM25 over words, and the meaning of each chunk as a vector from
SHAFT's local embedding service (SHAFT_EMBED_URL), so a memory written in other words — or in the other
language — is still found. Vectors are cached per chunk in .tmp/memory-index.bin and computed only for new
chunks. Without the service, search is BM25 only. Every search_memory result says which it was (mode). Each hit carries its source
(journal entry heading, file, or conversation timestamp) so I can cite it.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import heapq
import fcntl
import json
import math
import os
import operator
import re
import sys
import struct
import tempfile
import urllib.request
from array import array
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import zip_longest
from pathlib import Path

from . import clock, surprises
from .facts import SOURCE

VERDICTS = "memory/verdicts.jsonl"   # the judge's verdicts, as my sleeps received them

WORD = re.compile(r"[a-zA-ZÀ-ÿ0-9]{2,}")
STOP = set("the and for that this with you are was have not but from they his her she him its our "
           "what when who will would there their about which into can all one had has were been "
           "di che il la le lo gli una per con non sono del della".split())
CHUNK = 900
HIT_CHARS = 1200     # how much of a passage a search shows: a piece of a long message is never longer
# How a message begins that a page of mine proposed and the operator sent: its words are the page's (the supervisor's
# page_message.HEAD).
PAGE_WROTE = "[The operator pressed a button on the page of "
INDEX = Path(".tmp") / "memory-index.json"   # derived from my memory; rebuilt if missing
BINARY_INDEX = INDEX.with_suffix(".bin")
CORPUS_CACHE = Path(".tmp/memory-corpus")
CORPUS_FORMAT = 4     # what the cached passages of a file are made of: another number makes them again
_VECTOR_RECORD = struct.Struct("<20sI")  # SHA1 bytes, number of native float32 values
RRF_K = 60                                    # reciprocal rank fusion constant (the usual 60)
semantic_error = ""                           # why the last search was words-only, if it was
mode = ""                                     # how the last search ranked: "words + meaning", "words only: <why>"


@dataclass
class Hit:
    source: str
    text: str
    score: float


def _tokens(text: str) -> list[str]:
    return [w for w in (m.lower() for m in WORD.findall(text)) if w not in STOP]


def _chunks(text: str) -> list[str]:
    paras, out, cur = re.split(r"\n\s*\n", text), [], ""
    for p in paras:
        if cur and len(cur) + len(p) > CHUNK:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return [c.strip() for c in out if c.strip()]


def _pieces(text: str, size: int = HIT_CHARS) -> list[str]:
    """A message whole when it fits, otherwise all of it in pieces of at most `size`, cut between paragraphs or words.
    A long message was indexed by its first 1,800 characters only: what was said after them could not be found."""
    if len(text) <= size:
        return [text]
    out = []
    for chunk in _chunks(text):
        while len(chunk) > size:
            at = max(chunk.rfind(" ", size // 2, size), chunk.rfind("\n", size // 2, size))
            at = at if at > 0 else size
            out.append(chunk[:at].strip())
            chunk = chunk[at:].strip()
        if chunk:
            out.append(chunk)
    return out


def _backup(path: Path) -> bool:
    """In a folder I named as a backup: copies of notes I still have, or meant to put away. read_file opens them."""
    return any("backup" in part.casefold() for part in path.parts[:-1])


def verdict_rows(root: Path) -> list[dict]:
    """The judge's verdicts my sleeps received from the supervisor's record (memory/verdicts.jsonl, appended by
    sleep.py): joined to my cycles by their time, so a recalled cycle carries the judge's word, not mine (A3)."""
    path = root / VERDICTS
    rows = []
    for line in path.read_text().split("\n") if path.exists() else []:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("episode_ts"), str):
            rows.append(row)
    return rows


@dataclass
class _File:
    revision: tuple
    docs: list[tuple[str, str]]
    rows: list[dict] | None
    words: tuple
    fold_rows: list[dict]
    size: int = 0          # an episode file's bytes read so far, all whole lines; 0: read it whole next time
    digest: str = ""       # sha1 of those bytes: while they are still the file's first ones, only the rest is read
    shard_size: int = 0    # `size` when its shard was last written
    fold: object = field(default_factory=object)   # another object whenever fold_rows changed


# One instance per process; changing roots drops the previous instance's derived state.
_corpus_root: Path | None = None
_files: dict[Path, _File] = {}
_surprise_revision: tuple = ()
_surprise_docs: list[tuple[str, str]] = []
_surprise_words: tuple = ([], {})
_surprise_expiry: datetime | None = None
_surprise_folded: datetime | None = None
_correction_revision = None
_correction_docs: list[tuple[str, str]] = []
_correction_words: tuple = ([], {})
_vector_root: Path | None = None
_vector_revision: tuple | None = None
_snapshot: tuple = ()
_snapshot_docs: list[tuple[str, str]] = []
_snapshot_expiry: datetime | None = None
_lexical_docs = None
_lexical = None
_decoded: dict[str, array] = {}
_vector_end = 0
_vector_records = 0
_vector_version = 0
_vector_texts: list[str] = []
_vector_keys: list[str] = []
_vector_live: set[str] = set()
_vector_ordered: list[array] = []


def _revision(path: Path) -> tuple:
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino


def _atomic_write(path: Path, write) -> tuple:
    """Readers see one complete generation, including with concurrent writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as f:
        temporary = Path(f.name)
        try:
            write(f)
            f.flush()
            temporary.replace(path)
            stat = os.fstat(f.fileno())
            return path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino
        finally:
            temporary.unlink(missing_ok=True)


def _word_index(docs):
    """Each document's length, and for each word "document count document count …". Text and not lists of numbers: the
    first search of a process reads every word of every file, and needs those of the question only."""
    lengths, postings = [], {}
    for i, (_, text) in enumerate(docs):
        tokens = _tokens(text)
        lengths.append(len(tokens))
        for word, count in Counter(tokens).items():
            postings.setdefault(word, []).append(f"{i} {count}")
    return lengths, {word: " ".join(rows) for word, rows in postings.items()}


def _posted(rows: str, start: int = 0) -> list[tuple[int, int]]:
    numbers = [int(n) for n in rows.split()]
    return [(i + start, count) for i, count in zip(numbers[::2], numbers[1::2])]


def _more_words(words, docs, start: int) -> tuple:
    """`words` (_word_index of the first `start` docs) with those of `docs`, which follow them. `words` stays as it was: a search
    interrupted here (a voice turn stopped by a new one) must find it whole the next time."""
    lengths, postings = words
    more_lengths, more = _word_index(docs)
    postings = dict(postings)
    for word, rows in more.items():
        rows = " ".join(f"{i} {count}" for i, count in _posted(rows, start))
        postings[word] = f"{postings[word]} {rows}" if word in postings else rows
    return [*lengths, *more_lengths], postings


def _episode_rows(raw: bytes) -> list[dict]:
    """One record a line. Only "\\n" ends one: splitlines also cuts at U+2028 and the like, which a message may hold, and
    such a record was then never found."""
    rows = []
    for line in raw.decode(errors="replace").split("\n"):
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            rows.append(rec)
    return rows


def _fold_rows(rows: list[dict]) -> list[dict]:
    """What the surprise fold reads: it ignores talk records and never reads tool payloads."""
    return [{k: row[k] for k in ("kind", "ts", "intent", "finish", "closed") if k in row}
            for row in rows if row.get("kind") in ("live", "sleep")]


SHARD_STEP = 1_000_000   # an episode file's shard is written again once this many bytes were added to the file


def _file_docs(root: Path, path: Path, verdicts: dict, rows: list[dict]) -> list[tuple[str, str]]:
    docs = []
    rel = path.relative_to(root).as_posix()
    name = path.name
    if rel == "memory/journal.md":
        for block in path.read_text().split("\n---\n"):
            block = block.strip()
            if block.startswith("## "):
                head, _, body = block.partition("\n")
                for chunk in _chunks(body) or [""]:
                    docs.append((f"journal {head[3:].strip()}", f"{head}\n{chunk}"))
    elif rel in ("memory/facts.md", "memory/facts-archive.md"):
        for line in path.read_text().splitlines():
            if not line.startswith("- "):
                continue
            tag = SOURCE.search(line)
            label = "fact" if name == "facts.md" else "memory/facts-archive.md"
            label += f", src {tag[1] if tag else 'unknown'}"
            date = re.match(r"- \[(\d{4}-\d{2}-\d{2})(?: \d{2}:\d{2})?\]", line)
            if date:
                try:
                    age = (clock.now().date() - datetime.fromisoformat(date[1]).date()).days
                    label += f", {age} days old"
                except ValueError:
                    pass
            docs.append((label, line[2:]))
    elif rel == "memory/digests.md":
        for chunk in _chunks(path.read_text(errors="replace")):
            docs.append(("memory/digests.md", chunk))
    elif rel.startswith("memory/episodes/"):
        for rec in rows:
            if rec.get("kind") == "talk" and rec.get("content"):
                who = (rec.get("speaker") or "the operator") if rec.get("role") == "user" else "me"
                if who == "the operator" and rec["content"].startswith(PAGE_WROTE):   # every piece says so, not the first
                    who = "a page of mine, sent by the operator"
                docs += [(f"conversation {rec.get('ts', '')} ({who})", piece) for piece in _pieces(rec["content"])]
            elif rec.get("kind") == "live":
                # Never re-index finish.what_happened or finish.learned: my prose can repeat confabulation.
                intent = rec.get("intent") or {}
                verdict = verdicts.get(rec.get("ts"))
                judged = "Not judged yet"
                if verdict:
                    if verdict.get("left_out"):
                        judged = "Not judged: left out by the judge's sampling"
                    else:
                        judged = (f"Judge: criterion met {verdict.get('criterion_met')}; "
                                  f"claim supported {verdict.get('claim_supported')}; "
                                  f"failure: {verdict.get('failure_mode')}")
                        if verdict.get("second_criterion_met") is not None:
                            judged += f"; second judge: {verdict['second_criterion_met']}"
                lines = [f"Goal: {str(intent.get('goal', ''))[:400]}",
                         f"Success criterion: {str(intent.get('success_criterion', ''))[:400]}",
                         judged,
                         f"Ended by: {rec.get('ended_by', '')}; steps: {rec.get('steps', '')}"]
                for entry in rec.get("tools", []):
                    result = str(entry.get("result", ""))
                    # agent.NOT_RUN, kept literal to avoid importing the agent through its toolbox.
                    if result.startswith("ERROR") or result == "(repeat: not run)":
                        lines.append(f"Flagged/refused call {entry.get('tool', '?')}: {result[:160]}")
                docs.append((f"cycle {rec.get('ts', '')}", "\n".join(lines)[:CHUNK * 2]))
    else:
        try:
            text = path.read_text(errors="replace")
        except OSError as e:   # an unreadable note (including my briefing) must not stop automatic recall
            text = f"(could not be read: {type(e).__name__}: {e})"
        for chunk in _chunks(text):
            docs.append((path.relative_to(root).as_posix(), chunk))
    return docs


def corpus(root: Path) -> list[tuple[str, str]]:
    global _corpus_root, _surprise_revision, _surprise_docs, _surprise_expiry, _correction_revision, _correction_docs
    global _surprise_words, _surprise_folded, _correction_words
    global _snapshot, _snapshot_docs, _snapshot_expiry, _lexical_docs, _lexical
    root = root.resolve()
    if root != _corpus_root:
        _files.clear()
        _surprise_revision = ()
        _correction_revision, _correction_docs, _correction_words = None, [], ([], {})   # another root's corrections are not mine
        _corpus_root = root
    paths = [root / "memory" / name for name in ("journal.md", "facts.md", "facts-archive.md", "digests.md")]
    for folder in ("notes", "skills", "memory/people"):
        paths.extend(p for p in sorted((root / folder).rglob("*.md")) if not _backup(p.relative_to(root)))
    episodes = sorted((root / "memory" / "episodes").glob("*.jsonl"))
    paths.extend(episodes)
    episode_paths = set(episodes)
    revisions = {}
    for path in paths:
        try:
            revisions[path] = _revision(path)
        except FileNotFoundError:
            pass
    verdict_path = root / VERDICTS
    verdict_revision = _revision(verdict_path) if verdict_path.exists() else None
    from . import corrections   # it imports tools, which imports this module
    try:   # one stat: a ledger missing or unreadable is no corrections, never a failed search or recall
        correction_revision = _revision(root / corrections.FILE)
    except OSError:
        correction_revision = None
    now = clock.now()
    day = now.date()
    # Include all sources, their order, verdicts and the day. Expiry can happen within a day.
    snapshot = (str(root), repr((revisions, verdict_revision, correction_revision, day)))
    if (snapshot == _snapshot and (_snapshot_expiry is None or now <= _snapshot_expiry)
            and (_surprise_folded is None or now >= _surprise_folded)):
        return _snapshot_docs.copy()
    # An interrupted build must be done again whatever the files say next: each part gives up its mark before it changes.
    _snapshot = ()
    verdicts = None
    docs = []
    for path, revision in revisions.items():
        is_episode = path in episode_paths
        # Verdicts annotate cycles; fact ages and surprise expiry depend on the day as well as the files.
        key = (revision, verdict_revision if is_episode else None,
               day if path.name in ("facts.md", "facts-archive.md") else None)
        cached = _files.get(path)
        shard = root / CORPUS_CACHE / (hashlib.sha1(str(path.relative_to(root)).encode()).hexdigest() + ".json")
        if cached is None:
            try:
                saved = json.loads(shard.read_text())
            except (OSError, ValueError):
                saved = {}
            if saved.get("format") != CORPUS_FORMAT:
                saved = {}
            if saved.get("revision") == repr(key) or (is_episode and saved.get("size")
                                                      and saved.get("verdicts") == repr(verdict_revision)):
                # An episode file that has grown since keeps an older key here: what was added is read below.
                cached = _File(key if saved["revision"] == repr(key) else (None, key[1], None),
                               [tuple(doc) for doc in saved["docs"]], None, saved["words"], saved["fold_rows"],
                               saved.get("size", 0), saved.get("digest", ""), saved.get("size", 0))
                _files[path] = cached
        if cached is None or cached.revision != key:
            raw = path.read_bytes() if is_episode else b""
            if is_episode and verdicts is None:
                verdicts = {row["episode_ts"]: row for row in verdict_rows(root)}
            more = (surprises.added(raw, (cached.size, cached.digest))
                    if is_episode and cached and cached.revision[1] == key[1] else None)
            if more is not None:
                rows = _episode_rows(more)
                added = _file_docs(root, path, verdicts or {}, rows)
                folded = _fold_rows(rows)
                cached = _File(key, cached.docs + added, None if cached.rows is None else cached.rows + rows,
                               _more_words(cached.words, added, len(cached.docs)), cached.fold_rows + folded,
                               *surprises.whole_lines(raw), cached.shard_size,
                               object() if folded else cached.fold)
            else:
                rows = []
                if is_episode:
                    # The same bytes, not the same stat: a line may have been added since that was taken.
                    rows = (cached.rows if cached and cached.rows is not None and cached.size
                            and surprises.whole_lines(raw) == (cached.size, cached.digest) else _episode_rows(raw))
                file_docs = _file_docs(root, path, verdicts or {}, rows)
                cached = _File(key, file_docs, rows, _word_index(file_docs), _fold_rows(rows),
                               *surprises.whole_lines(raw))
            _files[path] = cached   # in one step: an interrupted search leaves the file as it was, or as it is
            if not cached.shard_size or not cached.size or cached.size - cached.shard_size > SHARD_STEP:
                saved = {"format": CORPUS_FORMAT, "revision": repr(key), "docs": cached.docs, "words": cached.words,
                         "fold_rows": cached.fold_rows, "verdicts": repr(verdict_revision), "size": cached.size,
                         "digest": cached.digest}
                try:
                    _atomic_write(shard, lambda f: f.write(json.dumps(saved).encode()))
                    cached.shard_size = cached.size
                except OSError:
                    pass  # A read-only .tmp must not prevent corpus reading.
        docs.extend(cached.docs)
    for path in _files.keys() - revisions.keys():
        del _files[path]
    surprise_revision = (tuple(_files[p].fold for p in episodes if p in revisions), day)
    if (surprise_revision != _surprise_revision
            or _surprise_expiry is not None and now > _surprise_expiry
            or _surprise_folded is not None and now < _surprise_folded):   # the clock went back: expired may be open
        _surprise_revision = ()
        items = surprises.fold([row for p in episodes if p in revisions for row in _files[p].fold_rows], now)
        _surprise_docs = [(f"surprise {it['id']} ({it['opened'][:16]})", surprises.text(it)) for it in items.values()]
        _surprise_words = _word_index(_surprise_docs)
        _surprise_expiry = min((it["opened_at"] + timedelta(days=surprises.EXPIRE_DAYS)
                                for it in items.values() if it["status"] == "open"), default=None)
        _surprise_folded, _surprise_revision = now, surprise_revision
    if correction_revision != _correction_revision:   # open and closed, so a closed one is still found (#11)
        _correction_revision = ()
        try:
            _correction_docs = [corrections.doc(it) for it in corrections.fold(root).values()]
        except (OSError, ValueError) as e:   # a broken ledger must not stop search or recall
            _correction_docs = [("correction ledger", f"(my corrections could not be read: {type(e).__name__}: {e})")]
        _correction_words = _word_index(_correction_docs)
        _correction_revision = correction_revision
    _snapshot_docs = docs + _surprise_docs + _correction_docs
    _lexical = [*(_files[p].words for p in revisions), _surprise_words, _correction_words]
    _lexical_docs = _snapshot_docs
    _snapshot, _snapshot_expiry = snapshot, _surprise_expiry   # last: until here an interrupted build is done again
    return _snapshot_docs.copy()


def _bm25(docs: list[tuple[str, str]], query: str) -> list[int]:
    """Indexes of the docs with any query word, best first."""
    q = _tokens(query)
    if not docs or not q:
        return []
    global _lexical_docs, _lexical
    if docs is not _lexical_docs and docs != _lexical_docs:
        _lexical_docs, _lexical = docs, [_word_index(docs)]
    n, avg = len(docs), sum(sum(lengths) for lengths, _ in _lexical) / len(docs) or 1
    k1, b = 1.5, 0.75
    # Look up only the query words a file holds (#200: asking every file for every word was slow on long queries).
    words, found, offset = Counter(q), {}, 0
    for lengths, postings in _lexical:
        for w in postings.keys() & words.keys():
            found.setdefault(w, []).append((offset, lengths, _posted(postings[w])))
        offset += len(lengths)
    scored = {}
    for w, times in words.items():   # a word the query repeats weighs as often, scored once
        held = found.get(w, ())
        df = sum(len(rows) for _, _, rows in held)
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for offset, lengths, rows in held:
            for i, tf in rows:
                score = times * idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * lengths[i] / avg))
                index = i + offset
                scored[index] = scored.get(index, 0.0) + score
    return [i for _, i in sorted(((score, i) for i, score in scored.items() if score > 0), reverse=True)]


def _embed(texts: list[str], query: bool) -> list[list[float]]:
    url = os.environ.get("SHAFT_EMBED_URL")
    if not url:
        raise RuntimeError("no embedding service (SHAFT_EMBED_URL is not set)")
    out: list[list[float]] = []
    for i in range(0, len(texts), 32):
        req = urllib.request.Request(url, data=json.dumps({"input": texts[i:i + 32],
                                                           "input_type": "query" if query else "document"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            out += [d["embedding"] for d in sorted(json.load(resp)["data"], key=lambda d: d["index"])]
    return out


def _read_vectors(path: Path) -> None:
    """Read a generation or just its appended records; ignore an incomplete final record."""
    global _vector_revision, _vector_end, _vector_records, _vector_version
    revision = _revision(path) if path.exists() else None
    if revision == _vector_revision:
        return
    incremental = (_vector_version == 2 and revision and _vector_revision
                   and revision[4] == _vector_revision[4] and revision[2] > _vector_end)
    if not incremental:
        _decoded.clear()
        _vector_end = _vector_records = _vector_version = 0
    if revision:
        with path.open("rb") as f:
            # Bind the revision to this descriptor, not a concurrently replaced pathname.
            stat = os.fstat(f.fileno())
            revision = (path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino)
            if incremental and revision[4] != _vector_revision[4]:
                _decoded.clear()
                _vector_end = _vector_records = _vector_version = 0
                incremental = False
            if incremental:
                f.seek(_vector_end)
            else:
                header = json.loads(f.readline())
                if header["byteorder"] != sys.byteorder or header["version"] not in (1, 2):
                    raise ValueError("unsupported memory index format")
                _vector_version = header["version"]
                if _vector_version == 1:
                    for key, size in header["vectors"]:
                        vec = array("f")
                        vec.fromfile(f, size)
                        _decoded[key] = vec
                    _vector_records = len(_decoded)
                    _vector_end = f.tell()
                    _vector_revision = revision
                    return
                _vector_end = f.tell()
            while _vector_end + _VECTOR_RECORD.size <= stat.st_size:
                record = f.read(_VECTOR_RECORD.size)
                if len(record) != _VECTOR_RECORD.size:
                    break
                raw_key, size = _VECTOR_RECORD.unpack(record)
                end = _vector_end + _VECTOR_RECORD.size + size * 4
                if end > stat.st_size:
                    break
                payload = f.read(size * 4)
                if len(payload) != size * 4:
                    break
                vec = array("f")
                vec.frombytes(payload)
                _decoded[raw_key.hex()] = vec
                _vector_end = end
                _vector_records += 1
    _vector_revision = revision


def _load_vectors(path: Path) -> None:
    global _vector_revision, _vector_end, _vector_records, _vector_version
    try:
        _read_vectors(path)
    except (OSError, ValueError, EOFError, KeyError, TypeError):
        _decoded.clear()
        _vector_end = _vector_records = _vector_version = 0
        _vector_revision = _revision(path) if path.exists() else None


def _write_vector(f, key: str, vec: array) -> None:
    f.write(_VECTOR_RECORD.pack(bytes.fromhex(key), len(vec)))
    f.write(vec.tobytes())


def _vectors(root: Path, texts: list[str]) -> list[array]:
    """Reuse known vectors; serialize migration, append and compaction with one stable lockfile."""
    global _vector_root, _vector_revision, _vector_end, _vector_records, _vector_version
    global _vector_texts, _vector_keys, _vector_live, _vector_ordered
    root = root.resolve()
    path, legacy = root / BINARY_INDEX, root / INDEX
    if root != _vector_root:
        _decoded.clear()
        _vector_root, _vector_revision = root, None
        _vector_end = _vector_records = _vector_version = 0
        _vector_texts, _vector_keys, _vector_live, _vector_ordered = [], [], set(), []
    revision = _revision(path) if path.exists() else None
    if (revision == _vector_revision and _vector_version == 2 and texts == _vector_texts
            and len(_vector_ordered) == len(texts)):
        return _vector_ordered.copy()
    _vector_ordered = []
    if texts != _vector_texts:
        _vector_texts = []           # until its keys are ready, so an interrupted search makes them again
        _vector_keys = [hashlib.sha1(t.encode()).hexdigest() for t in texts]
        _vector_live = set(_vector_keys)
        _vector_texts = texts.copy()
    _load_vectors(path)
    missing = _vector_live - _decoded.keys()
    dead = _vector_records - len(_vector_live & _decoded.keys())
    if missing or _vector_version != 2 or dead > _vector_records * 0.25 or legacy.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # Lock a separate inode: compaction atomically replaces the data file.
        try:
            with path.with_suffix(".lock").open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                _load_vectors(path)  # another writer may have supplied the missing keys
                if _vector_version == 0:
                    try:
                        encoded = json.loads(legacy.read_text()) if legacy.exists() else {}
                    except (OSError, ValueError):
                        encoded = {}
                    for key, value in encoded.items():
                        if key not in _vector_live:
                            continue
                        vec = array("f")
                        vec.frombytes(base64.b64decode(value))
                        _decoded[key] = vec
                missing = sorted({k: t for k, t in zip(_vector_keys, texts) if k not in _decoded}.items())
                added = {k: array("f", v) for (k, _), v in
                         zip(missing, _embed([t for _, t in missing], query=False))} if missing else {}
                _decoded.update(added)
                # A short embedding response must fail before replacing or deleting a cache.
                _vector_ordered = [_decoded[k] for k in _vector_keys]
                # Dead keys are retained between compactions, including temporarily removed chunks.
                dead = _vector_records - len(_vector_live & (_decoded.keys() - added.keys()))
                if _vector_version != 2 or dead > _vector_records * 0.25:
                    kept = {k: v for k, v in _decoded.items() if k in _vector_live}
                    def write(f):
                        f.write(json.dumps({"version": 2, "byteorder": sys.byteorder}).encode() + b"\n")
                        for key, vec in kept.items():
                            _write_vector(f, key, vec)
                        f.flush()
                        os.fsync(f.fileno())
                    _vector_revision = _atomic_write(path, write)
                    _decoded.clear()
                    _decoded.update(kept)
                    _vector_version, _vector_records = 2, len(kept)
                    _vector_end = _vector_revision[2]
                elif added or _vector_end != _vector_revision[2]:
                    with path.open("r+b") as f:
                        f.truncate(_vector_end)  # discard a crashed writer's incomplete final record
                        f.seek(_vector_end)
                        for key, vec in added.items():
                            _write_vector(f, key, vec)
                        f.flush()
                        os.fsync(f.fileno())
                        stat = os.fstat(f.fileno())
                        _vector_revision = (path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino)
                        _vector_end = stat.st_size
                        _vector_records += len(added)
                # Only a complete, flushed new generation permits removing the migration source.
                legacy.unlink(missing_ok=True)
        except Exception:
            # Do not serve vectors from a failed append or replacement on a later retry.
            _decoded.clear()
            _vector_ordered = []
            _vector_revision = None
            _vector_end = _vector_records = _vector_version = 0
            raise
    _vector_ordered = [_decoded[k] for k in _vector_keys]
    return _vector_ordered.copy()


_last_query: tuple | None = None


def _query_vector(query: str) -> list[float]:
    """One embedding call per query: automatic recall and the corrections added to the same message ask for it
    twice in a row (#11). Kept for the same service only (and the same _embed, which tests replace)."""
    global _last_query
    key = (query, os.environ.get("SHAFT_EMBED_URL"), _embed)
    if _last_query is None or _last_query[0] != key:
        _last_query = (key, _embed([query], query=True)[0])
    return _last_query[1]


try:   # macOS's own dot product: 66,000 memories in 0.05 s, against 1.5 s one by one in Python (2026-12-26)
    _sdot = ctypes.CDLL("/System/Library/Frameworks/Accelerate.framework/Accelerate").cblas_dsdot
    _sdot.restype = ctypes.c_double
    _sdot.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
except (OSError, AttributeError):
    _sdot = None


def _scores(qv: list[float], vecs: list[array]) -> list[tuple[float, int]]:
    """(score, index) of every vector. _sdot multiplies and adds in double precision but reads float32: what the query
    loses to that, if anything, is multiplied apart and added, so that the order is the one of the exact products."""
    def exact(v):
        return math.sumprod(qv, v) if len(qv) == len(v) else sum(map(operator.mul, qv, v))
    n = len(qv)
    if _sdot is None or any(len(v) != n or v.typecode != "f" for v in vecs):
        return [(exact(v), i) for i, v in enumerate(vecs)]
    q = (ctypes.c_float * n)(*qv)
    if not all(map(math.isfinite, q)):
        return [(exact(v), i) for i, v in enumerate(vecs)]
    scores = [_sdot(n, q, 1, v.buffer_info()[0], 1) for v in vecs]
    lost = (ctypes.c_float * n)(*map(operator.sub, qv, q))
    if any(lost):
        scores = [score + _sdot(n, lost, 1, v.buffer_info()[0], 1) for score, v in zip(scores, vecs)]
    return [(score, i) for i, score in enumerate(scores)]


def _semantic(root: Path, docs: list[tuple[str, str]], query: str, top: int) -> list[int]:
    """Indexes of the docs closest in meaning to the query, best first (vectors are unit length: dot = cosine)."""
    global semantic_error
    try:
        qv = _query_vector(query)
        vecs = _vectors(root, [text for _, text in docs])
    except Exception as e:   # the service down or broken: words only, and say so
        semantic_error = f"{type(e).__name__}: {e}"
        print(f"memory search: words only — semantic search unavailable ({semantic_error})", file=sys.stderr)
        return []
    semantic_error = ""
    sims = _scores(qv, vecs)
    if 0 < top < len(sims):
        cutoff = heapq.nlargest(top, sims)[-1][0]
        sims = [(score, i) for score, i in sims if score >= cutoff - 1e-12]
    sims.sort(reverse=True)
    # sumprod keeps extended-precision products. Resolve rounding-level ties with the
    # original float products so tie-breaking stays identical for unit vectors.
    close = set()
    for (left, i), (right, j) in zip(sims, sims[1:]):
        if abs(left - right) <= 1e-12:
            close.update((i, j))
    if close:
        sims = sorted(((sum(map(operator.mul, qv, vecs[i])) if i in close else score, i)
                       for score, i in sims), reverse=True)
    return [i for _, i in sims[:top]]


_ranked: tuple | None = None


def _rankings(root: Path, docs: list[tuple[str, str]], query: str) -> tuple[list[int], list[int]]:
    """Every document by words and by meaning, best first. The last answer is kept while nothing I remember changes:
    automatic recall and the corrections rank the same message twice in a row, and a spoken message is ranked while
    it is still being said (talk.prepare). Its words decide, not its commas, stops or capitals: the transcriber adds
    those last. A ranking by words only (the embedding service failed) is never kept."""
    global _ranked
    words = " ".join(re.findall(r"\w+|[^\w\s.,;:!?…'\"’]", query)).lower()      # "C++" is not "C#"
    key = (_snapshot, _snapshot_expiry, words, os.environ.get("SHAFT_EMBED_URL"), _embed)
    if _ranked is not None and _ranked[0] == key:
        return _ranked[1]
    found = _bm25(docs, query), _semantic(root, docs, query, len(docs))
    _ranked = (key, found) if not semantic_error else None
    return found


def search(root: Path, query: str, k: int = 5, where=None, agree: bool = False, meaning: float = 1,
           chars: int | None = HIT_CHARS) -> list[Hit]:
    """`where(source)`: only documents whose source it accepts, ranked among themselves (search_corrections).
    `agree`: only those that words and meaning both put among their first k, which can be none.
    `meaning`: how much the ranking by meaning weighs beside the one by words. The same text is one hit, however many
    files hold a copy of it, under the operator's name when he said it. `chars`: how much of a passage a hit holds."""
    global mode
    mode = ""                                 # nothing searched: no claim either way
    root = Path(root)
    docs = corpus(root)
    if not docs or not query.strip():
        return []
    rankings = _rankings(root, docs, query)
    if where is not None:
        rankings = tuple([i for i in ranking if where(docs[i][0])] for ranking in rankings)
    shown_as: dict[str, str] = {}
    rankings = tuple(_unlike(docs, ranking, shown_as, max(50, k)) for ranking in rankings)
    fused: dict[str, float] = {}
    for ranking, weight in ((rankings[0][:50], 1), (rankings[1][:50], meaning)):
        for rank, text in enumerate(ranking):
            fused[text] = fused.get(text, 0.0) + weight / (RRF_K + rank + 1)
    if agree and not semantic_error:
        both = set(rankings[0][:k]) & set(rankings[1][:k])
        fused = {text: score for text, score in fused.items() if text in both}
    mode = f"words only: semantic search is unavailable — {semantic_error}" if semantic_error else "words + meaning"
    best = sorted(fused.items(), key=lambda kv: -kv[1])[:k]
    return [Hit(shown_as[text], text[:chars], round(score * 1000, 2)) for text, score in best]


def _unlike(docs: list[tuple[str, str]], ranking: list[int], shown_as: dict[str, str], k: int) -> list[str]:
    """The first `k` different texts of a ranking, so copies of one do not fill it. `shown_as`: the source each text is
    shown under, the operator's own when he said it."""
    out: dict[str, None] = {}
    for i in ranking:
        source, text = docs[i]
        if text not in out:
            if len(out) == k:
                break
            out[text] = None
        if text not in shown_as or OPERATOR_SAID.search(source) and not OPERATOR_SAID.search(shown_as[text]):
            shown_as[text] = source
    return list(out)


def _query_hits(root: Path, queries: list[str], shown: str, k: int):
    """Interleave independent rankings, skipping shown text, repeated sources and near-identical passages.

    Words and meaning must agree on a passage: a search always has a best answer, and for a message I hold nothing
    about it was four unrelated passages. On 60 past inboxes of one instance (2026-12-28) that took the relevant share
    from 45% to about 70% and kept three quarters of the relevant passages."""
    rankings = [search(root, query, k=k, agree=True) for query in queries if query.strip()]
    shown_flat = " ".join(shown.split()).casefold()
    sources, passages = set(), set()
    for row in zip_longest(*rankings):
        for hit in row:
            if hit is None or hit.source in sources:   # one passage per file or cycle, but every fact is its own
                continue
            probe = " ".join(hit.text.split()).casefold()[:120]
            if not probe or probe in passages or probe in shown_flat:
                continue
            if ", src " not in hit.source:
                sources.add(hit.source)
            passages.add(probe)
            yield hit


OPERATOR_SAID = re.compile(r"^conversation .*\(the operator\)$|^fact, src operator\b")


def _excerpt(text: str, query: set[str], width: int = 400) -> str:
    """The `width` characters of a passage that hold most of the query's words; its start when none does better."""
    text = " ".join(text.split())
    if len(text) <= width:
        return text
    starts = [0]
    for word in WORD.finditer(text):
        if word[0].lower() in query and word.start() > starts[-1] + width // 8:   # a little of what leads to the word
            at = max(0, min(word.start() - width // 8, len(text) - width))
            starts.append(text.rfind(" ", at, word.start()) + 1 or at)
    start = max(starts[:200], key=lambda at: len(query.intersection(_tokens(text[at:at + width]))))   # the first of equals
    return ("…" if start else "") + text[start:start + width] + ("…" if start + width < len(text) else "")


def _recall_message(root: Path, query: str, shown: str, k: int, max_chars: int, own: int = 2) -> list[str]:
    """What I remember about a message someone just wrote: `k` short excerpts, each around the message's own words, with
    `own` places kept for what the operator said himself. A message is a sentence, not a list of keywords, so the
    ranking by meaning weighs double here."""
    hits, seen = [], set()
    for hit in search(root, query, k=50, meaning=2, chars=None):
        probe = " ".join(hit.text.split()).casefold()
        if probe and probe not in seen and hit.text.strip()[:120] not in shown:
            seen.add(probe)
            hits.append(hit)
    kept = [i for i, hit in enumerate(hits) if OPERATOR_SAID.search(hit.source)][:min(own, k)]
    kept += [i for i in range(len(hits)) if i not in kept][:max(0, k - len(kept))]
    words, picked = set(_tokens(query)), []
    for i in sorted(kept):
        line = f"- [{hits[i].source}] {_excerpt(hits[i].text, words)}"
        if len(line) <= max_chars:
            max_chars -= len(line)
            picked.append(line)
    return picked


def recall(root: Path, query: str | list[str], shown: str = "", k: int | None = None,
           max_chars: int | None = None) -> str:
    """Recall material absent from my context: for one message up to 10 excerpts, for a list (a cycle's messages) up to
    4, sharing one budget across independently ranked queries."""
    if isinstance(query, str):
        picked = _recall_message(Path(root), query, shown, k or 10, max_chars or 5000)
    else:
        picked = _recall_list(Path(root), query, shown, k or 4, max_chars or 1800)
    if not picked:
        return ""
    return ("\n\n---\n(Recalled automatically from my memory for this — possibly relevant, possibly not; "
            "search_memory finds more:)\n" + "\n".join(picked))


def _recall_list(root: Path, queries: list[str], shown: str, k: int, max_chars: int) -> list[str]:
    picked, used = [], 0
    for h in _query_hits(root, queries, shown, k + 8):
        piece = " ".join(h.text.split())
        piece = piece[:400] + ("…" if len(piece) > 400 else "")
        if used + len(piece) > max_chars:
            break
        picked.append(f"- [{h.source}] {piece}")
        used += len(piece)
        if len(picked) >= k:
            break
    return picked

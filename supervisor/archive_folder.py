"""The portable document archive, without its database or any live instance state."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from . import core, docs

FORMAT = "shaft-document-archive"
VERSION = 4                        # written as 1 to 3 while nothing in it needs more (archive.SCHEMA): an older SHAFT reads that
MAX_TEXT = 64 * 1024 ** 2             # over all that one document's history may hold
MAX_MANIFEST = 1024 ** 3
MANIFEST = "manifest.json"
SUMS = "SHA256SUMS"
HUMAN = ("README.md", "excluded.json")
FINDER = (".DS_Store", "Icon\r", "__MACOSX")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SHA = re.compile(r"[0-9a-f]{64}")
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
SCALARS = {
    "section": dict(id="sec", title="str", instance="owner", generation="holder"),
    "document": dict(id="doc", section="sec", title="str", added="time", trashed="?time"),
    "revision": dict(id="rev", doc="doc", n="int", epoch="int", legacy="int", sha="?sha",
                     author="str", at="time", added="int", removed="int"),
    "binding": dict(doc="doc", instance="name", generation="gen", path="path",
                    epoch="int", legacy="int", problem="str"),
    "comment": dict(doc="doc", tid="tid", path="str", body="str"),
    "folder": dict(generation="gen", path="folder"),
    "excluded": dict(generation="gen", path_sha="sha"),
    "tombstone": dict(id="doc", at="time"),
    "intake": dict(section="sec", generation="gen"),
    "left_out": dict(generation="gen", kind="leave", path="str", at="time", of="str"),
    "label": dict(doc="doc", kind="label", fold="str", name="str", by="str", at="time", off="flag"),
    "link": dict(id="lnk", doc="doc", target="doc", kind="link", rev="?rev", exact="str", prefix="str", suffix="str",
                 start="int", by="str", at="time", off="flag"),
    "sorting": dict(doc="doc", sha="?sha", rules="int", tries="int", title="str", about="str", working="flag", fixed="flag", at="time"),
}
LABELS = ("topic", "collection", "tag", "person", "date")
LEAVES = {"folder": "folder", "document": "path", "trash": "path", "doubt": "path", "in": "path"}
LINKS = ("related", "revises", "cites")
DATE = re.compile(r"[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?")
MAX_NAME = 80
MAX_ABOUT = 300
MAX_WORDS = 2000                   # as a comment's passage
README = """# SHAFT document archive

Open the Markdown files in documents and trash in a text editor. Each shows
the last version that had text, even if the original file was later deleted.
The history folder has every version with text and any saved comments.
There, about.md has a document's labels and its links to others, if any.
Open excluded.json in a text editor to see which documents have changes
the archive could not take in.

Keep the whole folder to restore it. Run `shaft archive check FOLDER` to
check it and `shaft archive restore FOLDER --dry-run` to preview a restore.
Run `shaft archive restore FOLDER --yes` to put it into an empty archive.
From inside the folder, `shasum -a 256 -c SHA256SUMS` checks for damage.
It cannot tell you who made the folder. If another Mac says "Permission
denied", run `chmod -R u+rwX FOLDER` there.
"""


class Invalid(ValueError):
    pass


def _nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def _key(name: str) -> str:
    return _nfc(name).casefold()


def _title(title: str) -> str:
    clean = "".join("-" if c in '/\\:*?"<>|' else c for c in title
                    if unicodedata.category(c) not in {"Cc", "Cf", "Zl", "Zp"})
    clean = _nfc(clean).rstrip(". ")
    if clean.lower().endswith(".md"):
        clean = clean[:-3]
    return clean.strip(". ").encode()[:150].decode(errors="ignore").rstrip(". ") or "untitled"


def _names(rows: list[dict], suffix: str = "") -> dict[str, str]:
    stems = {row["id"]: _title(row["title"]) for row in rows}
    depth = dict.fromkeys(stems, int(bool(suffix)))
    while True:
        names = {i: stem + ("", f" [{i[-8:]}]", f" [{i}]")[depth[i]] + suffix for i, stem in stems.items()}
        count = Counter(map(_key, names.values()))
        collisions = [i for i, name in names.items() if count[_key(name)] > 1 and depth[i] < 2]
        if not collisions:
            return names
        for i in collisions:
            depth[i] += 1


def _latest(rows: dict):
    sections = _names(rows["sections"])
    groups: dict[str, list[dict]] = {}
    for doc in rows["documents"]:
        parent = ("trash/" if doc["trashed"] else "documents/") + sections[doc["section"]]
        groups.setdefault(parent, []).append(doc)
    for parent, documents in groups.items():
        names = _names(documents, ".md")
        for doc in documents:
            head = next(r for r in reversed(doc["revisions"]) if r["sha"] is not None)
            yield f"{parent}/{names[doc['id']]}", head


def _history(revision: dict) -> str | None:
    return None if revision["sha"] is None else f"history/{revision['doc']}/{revision['n']}.md"


def excluded(rows: dict) -> list[dict]:
    return [{"id": b["doc"], "instance": b["instance"], "path": b["path"], "why": b["problem"]}
            for doc in rows["documents"] if (b := doc["binding"])["problem"]]


def _json(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _comments(doc: dict) -> bytes:
    lines = ["# Comments\n"]
    for row in doc["comments"]:
        thread = json.loads(row["body"])
        lines.append(f"## {row['tid']} ({thread['state']})\n")
        lines.extend(f"{p['by']} · {p['ts']}\n\n{p['text']}\n" for p in thread["posts"])
    return "\n".join(lines).encode(errors="backslashreplace")


def labelled(kind: str, fold: str, name: str) -> bool:
    """Whether this is a label as archive_about keeps them."""
    if kind not in LABELS or not 0 < len(name) <= MAX_NAME or not name.isprintable() or " ".join(name.split()) != name \
            or fold != _key(name):
        return False
    if kind != "date":
        return True
    try:
        return bool(DATE.fullmatch(name) and date.fromisoformat((name + "-01-01")[:10]))
    except ValueError:
        return False


def sorted_as(title: str, about: str) -> bool:
    """Whether a document's readable title and what it says in short are as archive_sort keeps them: one line, or nothing."""
    return all(len(text) <= most and " ".join(text.split()) == text and (not text or text.isprintable())
               for text, most in ((title, MAX_NAME), (about, MAX_ABOUT)))


def linked(kind: str, rev: str | None, exact: str, prefix: str, suffix: str, start: int, there: bool) -> bool:
    """Whether a link says what one of its kind does: only a citation has words, and none of a document that is gone."""
    return (kind in LINKS and bool(exact.strip()) == (rev is not None) == (kind == "cites" and there)
            and len(exact) <= MAX_WORDS and (rev is not None or not (prefix or suffix or start)))


def _about(doc: dict, titles: dict[str, str]) -> bytes:
    lines = ["# Labels and links\n"]
    lines += [f"{text}\n" for key in ("title", "about") if (text := (doc.get("sorting") or {}).get(key))]
    lines += [f"- {row['kind']}: {row['name']}" for row in doc["labels"] if not row["off"]]
    for row in doc["links"]:
        if not row["off"]:
            lines.append(f"- {row['kind']}: {titles.get(row['target'], 'a document deleted for good')} ({row['target']})")
            if row["exact"]:
                lines += [f"  > {line}" for line in row["exact"].splitlines()]
    return ("\n".join(lines) + "\n").encode()


def _has_about(doc: dict) -> bool:
    return bool(doc.get("labels") or doc.get("links") or (row := doc.get("sorting")) and (row["title"] or row["about"]))


def _mkdir(path: Path) -> None:
    path.mkdir(mode=0o700)
    try:
        path.chmod(0o700)
    except BaseException:
        path.rmdir()
        raise


def _write(path: Path, data: bytes) -> None:
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def write(folder: Path, rows: dict, text: Callable[[str], bytes]) -> None:
    """Write into an empty staging directory owned by the caller."""
    sums = {}
    made = {folder}

    def put(name, data):
        path = folder / name
        for parent in reversed(path.parents):
            if parent.is_relative_to(folder) and parent not in made:
                _mkdir(parent)
                made.add(parent)
        _write(path, data)
        sums[name] = hashlib.sha256(data).hexdigest()

    put("README.md", README.encode())
    put("excluded.json", _json(excluded(rows)))
    titles = {doc["id"]: doc["title"] for doc in rows["documents"]}
    for doc in rows["documents"]:
        for revision in doc["revisions"]:
            if (name := _history(revision)) is not None:
                put(name, text(revision["sha"]))
        if doc["comments"]:
            put(f"history/{doc['id']}/comments.md", _comments(doc))
        if _has_about(doc):
            put(f"history/{doc['id']}/about.md", _about(doc, titles))
    for name, head in _latest(rows):
        put(name, text(head["sha"]))
    put(MANIFEST, _json(rows))
    _write(folder / SUMS, "".join(f"{sha}  {name}\n" for name, sha in sorted(sums.items())).encode())
    for directory in sorted(made, key=lambda p: len(p.parts), reverse=True):
        fd = os.open(directory, DIR_FLAGS)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def _directory(path: Path, parent: int | None = None):
    parts = path.parts
    fd = None
    try:
        for part in parts:
            try:
                child = os.open(part, DIR_FLAGS, dir_fd=fd if fd is not None else parent)
            except OSError as e:
                raise Invalid(f"{str(path)!r} could not be opened as a real folder ({e.strerror}).") from e
            if fd is not None:
                os.close(fd)
            fd = child
        yield fd if fd is not None else parent
    finally:
        if fd is not None:
            os.close(fd)


def _regular(st) -> bool:
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _inventory(fd: int, prefix: str = "") -> tuple[dict[str, str], set[str]]:
    files, folders, seen = {}, set(), set()
    with os.scandir(fd) as entries:
        for entry in entries:
            name = _nfc(entry.name)
            path = prefix + name
            if name in FINDER or name.startswith("._"):          # never opened
                continue
            if _key(name) in seen:
                raise Invalid(f"{path!r} has the same name as another entry.")
            seen.add(_key(name))
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as e:
                raise Invalid(f"{path!r} could not be checked ({e.strerror}).") from e
            if stat.S_ISDIR(st.st_mode):
                if path.count("/") >= 2:
                    raise Invalid(f"{path!r} is an extra folder.")
                with _directory(Path(entry.name), fd) as child:
                    subfiles, subfolders = _inventory(child, path + "/")
                files.update({p: entry.name + "/" + actual for p, actual in subfiles.items()})
                folders.update(subfolders | {path})
            elif not _regular(st):
                raise Invalid(f"{path!r} must be a regular file with no other links.")
            else:
                files[path] = entry.name
    return files, folders


@contextmanager
def _file(fd: int, actual: str, name: str):
    path = Path(actual)
    try:
        with _directory(path.parent, fd) as parent:
            raw = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(raw, "rb") as file:
            st = os.fstat(file.fileno())
            if not _regular(st):
                raise Invalid(f"{name!r} must be a regular file with no other links.")
            yield file, st.st_size
    except OSError as e:
        raise Invalid(f"{name!r} could not be read ({e.strerror}).") from e


def _bytes(fd: int, actual: str, name: str, limit: int, expected: int | None = None) -> bytes:
    with _file(fd, actual, name) as (file, size):
        if size > limit or expected is not None and size != expected:
            raise Invalid(f"{name!r} has the wrong size.")
        data = file.read(size + 1)
        if len(data) != size:
            raise Invalid(f"{name!r} changed while it was read.")
        return data


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"{key!r} is repeated")
        result[key] = value
    return result


def _constant(value):
    raise ValueError(f"{value} is not a JSON value")


def _bad(field: str):
    raise Invalid(f"{MANIFEST}: {field} is missing or incorrect.")


def _valid(value, kind: str) -> bool:
    if kind.startswith("?"):
        return value is None or _valid(value, kind[1:])
    if kind == "int":
        return type(value) is int and 0 <= value <= 2 ** 63 - 1
    if kind == "flag":
        return type(value) is int and value in (0, 1)
    if not isinstance(value, str):
        return False
    try:
        value.encode()
        if kind == "time":
            return bool(datetime.fromisoformat(value))
        if kind in ("path", "folder"):                           # as stored, which docs' own checks would read again
            parts = value.split("/") if value or kind == "path" else []
            return (len(parts) <= (4 if kind == "path" else 3) and all(map(docs.NAME.fullmatch, parts))
                    and (kind == "folder" or value.endswith(".md")))
    except ValueError:
        return False
    if kind == "str":
        return True
    if kind == "holder":                                         # of a section the operator made, its own id
        return _valid(value, "gen") or _valid(value, "sec")
    if kind == "owner" and not value:
        return True
    if kind in ("name", "owner"):
        return bool(core.NAME_RE.fullmatch(value))
    if kind in ("label", "link", "leave"):
        return value in {"label": LABELS, "link": LINKS, "leave": LEAVES}[kind]
    if kind == "tid":
        return bool(re.fullmatch(r"c[1-9][0-9]{0,8}", value))
    if kind == "sha":
        return bool(SHA.fullmatch(value))
    return bool(re.fullmatch(kind + "_" + UUID, value))


def _shape(row, fields: dict, where: str) -> None:
    if not isinstance(row, dict):
        _bad(where)
    if row.keys() != fields.keys():
        _bad(f"{where} field {min(row.keys() ^ fields.keys())!r}")
    for key, kind in fields.items():
        value = row[key]
        if not (isinstance(value, list) if kind == "list" else isinstance(value, dict) if kind == "dict"
                else _valid(value, kind)):
            _bad(f"{where} field {key!r}")


def _list(rows: list, table: str, **extra) -> None:
    for row in rows:
        _shape(row, SCALARS[table] | extra, table)


def _manifest(data: bytes) -> dict:
    try:
        rows = json.loads(data.decode(), object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError) as e:
        raise Invalid(f"{MANIFEST} could not be read ({e}).") from e
    if (isinstance(rows, dict) and rows.get("format") == FORMAT
            and type(rows.get("version")) is int and rows["version"] > VERSION):
        raise Invalid(f"{MANIFEST} was made by a newer SHAFT.")
    _shape(rows, dict(format="str", version="int", exported="time", sections="list", documents="list",
                      folders="list", excluded_paths="list", deleted="list", **(
                          dict(intake="list", left_out="list") if isinstance(rows, dict) and rows.get("version") in (3, 4) else {})), "archive")
    if rows["format"] != FORMAT or not 1 <= rows["version"] <= VERSION:
        _bad("format or version")
    for table in ("intake", "left_out") if rows["version"] > 2 else ():
        _list(rows[table], table)
    if not all(_valid(row["path"], LEAVES[row["kind"]]) for row in rows.get("left_out", [])):
        _bad("left_out path")
    _list(rows["sections"], "section")
    _list(rows["folders"], "folder")
    _list(rows["excluded_paths"], "excluded")
    _list(rows["deleted"], "tombstone")
    _list(rows["documents"], "document", binding="dict", comments="list", revisions="list",
          **(dict(labels="list", links="list") if rows["version"] > 1 else {}), **(dict(sorting="dict") if rows["version"] > 3 else {}))
    return rows


def readable(body: str) -> bool:
    """Whether a thread has what the apps and the web need to show it."""
    try:
        t = json.loads(body)
        for when in (t["created"], *(p["ts"] for p in t["posts"])):
            datetime.fromisoformat(when)
        return (isinstance(t["posts"], list) and (t["anchor"] is None or isinstance(t["anchor"], dict))
                and all(isinstance(t[k], str) for k in ("doc", "by", "state", "sha"))
                and all(isinstance(p[k], str) for p in t["posts"] for k in ("pid", "by", "text")))
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def _references(rows: dict) -> None:
    sections = {s["id"]: s for s in rows["sections"]}
    documents, revisions = {d["id"] for d in rows["documents"]}, set()
    if any(s["generation"] != s["id"] if not s["instance"] else not _valid(s["generation"], "gen") for s in rows["sections"]):
        _bad("section")
    if any(not sections.get(i["section"], {}).get("instance") for i in rows.get("intake", [])):
        _bad("intake section")
    if len(sections) != len(rows["sections"]) or len(documents) != len(rows["documents"]):
        _bad("section or document ID")
    if documents.intersection(d["id"] for d in rows["deleted"]):
        _bad("deleted document ID")
    sizes = {}
    for doc in rows["documents"]:
        binding = doc["binding"]
        _shape(binding, SCALARS["binding"], "binding")
        _list(doc["comments"], "comment")
        _list(doc["revisions"], "revision", size="?int", file="?str")
        section = sections.get(doc["section"])
        if section is None:                                      # not its instance's own: the operator may have moved it
            _bad("document section")
        if binding["doc"] != doc["id"] or any(c["doc"] != doc["id"] for c in doc["comments"]):
            _bad("binding or comment document")
        if not all(readable(c["body"]) for c in doc["comments"]):
            raise Invalid(f"{MANIFEST} has a comment that cannot be read.")
        if not any(r["sha"] is not None for r in doc["revisions"]):
            _bad("document text")
        for n, rev in enumerate(doc["revisions"], 1):
            if rev["id"] in revisions or rev["doc"] != doc["id"] or rev["n"] != n:
                _bad("revision ID, document or number")
            revisions.add(rev["id"])
            if rev["file"] != _history(rev):
                _bad("revision file")
            sha, size = rev["sha"], rev["size"]
            if sha is None:
                if size is not None:
                    _bad("deleted revision size")
            elif size is None or size > MAX_TEXT or sizes.setdefault(sha, size) != size:
                _bad(f"size of {rev['file']!r}")
    texts = {d["id"]: {r["id"] for r in d["revisions"] if r["sha"] is not None} for d in rows["documents"]}
    deleted, links = {d["id"] for d in rows["deleted"]}, set()
    for doc in rows["documents"] if rows["version"] > 1 else []:
        _list(doc["labels"], "label")
        _list(doc["links"], "link")
        if any(r["doc"] != doc["id"] for r in (*doc["labels"], *doc["links"])):
            _bad("label or link document")
        if not all(labelled(r["kind"], r["fold"], r["name"]) for r in doc["labels"]):
            _bad("label")
        if sum(r["kind"] == "topic" and not r["off"] for r in doc["labels"]) > 1:
            _bad("topic")
        if row := doc.get("sorting"):
            _shape(row, SCALARS["sorting"], "sorting")
            if row["doc"] != doc["id"] or not sorted_as(row["title"], row["about"]):
                _bad("sorting")
        for row in doc["links"]:
            there = row["target"] in texts
            if row["id"] in links or row["target"] == doc["id"] or not there and row["target"] not in deleted \
                    or not linked(*(row[k] for k in ("kind", "rev", "exact", "prefix", "suffix", "start")), there) \
                    or row["rev"] is not None and row["rev"] not in texts[row["target"]]:
                _bad("link")
            links.add(row["id"])


def _expect(rows: dict) -> dict:
    expected = dict.fromkeys((*HUMAN, MANIFEST))
    for doc in rows["documents"]:
        if doc["comments"]:
            expected[f"history/{doc['id']}/comments.md"] = None
        if _has_about(doc):
            expected[f"history/{doc['id']}/about.md"] = None
        for rev in doc["revisions"]:
            if (name := _history(rev)) is not None:
                expected[name] = rev
    expected.update(_latest(rows))
    return expected


def _exact(found, expected) -> None:
    extra = found.keys() - expected.keys()
    missing = expected.keys() - found.keys()
    if extra or missing:
        name = min(extra or missing)
        raise Invalid(f"{name!r} is {'extra' if extra else 'missing'}.")


def _sums(fd: int, files: dict, expected: dict) -> dict:
    sums = {}
    with _file(fd, files[SUMS], SUMS) as (file, _):
        while line := file.readline(1024):
            try:
                sha, sep, path = line.decode().removesuffix("\n").partition("  ")
            except UnicodeError:
                sep = ""
            if not sep or not line.endswith(b"\n") or not SHA.fullmatch(sha):
                raise Invalid(f"{SUMS} has a line that cannot be read.")
            path = _nfc(path)
            if path in sums:
                raise Invalid(f"{SUMS} lists {path!r} twice.")
            if path not in expected:
                raise Invalid(f"{SUMS} has an extra line for {path!r}.")
            sums[path] = sha
    if missing := expected.keys() - sums.keys():
        raise Invalid(f"{SUMS} is missing a line for {min(missing)!r}.")
    return sums


def _digest(fd: int, actual: str, name: str) -> str:
    with _file(fd, actual, name) as (file, size):
        sha = hashlib.sha256()
        while size:
            chunk = file.read(min(size, 64 * 1024))
            if not chunk:
                break
            sha.update(chunk)
            size -= len(chunk)
        if size or file.read(1):
            raise Invalid(f"{name!r} changed while it was read.")
        return sha.hexdigest()


def _text(fd: int, files: dict, name: str, rev: dict) -> bytes:
    data = _bytes(fd, files[name], name, MAX_TEXT, rev["size"])
    if hashlib.sha256(data).hexdigest() != rev["sha"]:
        raise Invalid(f"{name!r} does not match its version in {MANIFEST}.")
    return data


def read(folder: Path) -> tuple[dict, Callable[[str], bytes]]:
    """Check all the files and return the rows and a reader that checks each version again."""
    folder = Path(folder).absolute()
    folder = folder.parent.resolve() / folder.name               # /tmp is a link; the folder itself never is
    with _directory(folder) as fd:
        try:
            files, folders = _inventory(fd)
        except OSError as e:
            raise Invalid(f"{str(folder)!r} could not be listed ({e.strerror}).") from e
        for name in (MANIFEST, SUMS):
            if name not in files:
                raise Invalid(f"{name!r} is missing.")
        manifest = _bytes(fd, files[MANIFEST], MANIFEST, MAX_MANIFEST)
        rows = _manifest(manifest)
        manifest_sha = hashlib.sha256(manifest).hexdigest()
        del manifest
        _references(rows)
        expected = _expect(rows)
        _exact(files, expected | {SUMS: None})
        parents = {str(p): None for name in expected for p in Path(name).parents if p != Path(".")}
        _exact(dict.fromkeys(folders), parents)
        sums = _sums(fd, files, expected)
        for name, rev in expected.items():
            if name == MANIFEST:
                digest = manifest_sha
            elif rev is None:
                digest = _digest(fd, files[name], name)
            else:
                _text(fd, files, name, rev)
                digest = rev["sha"]
            if sums[name] != digest:
                raise Invalid(f"{name!r} does not match {SUMS}.")
    versions = {rev["sha"]: (name, rev.copy()) for name, rev in expected.items()
                if rev is not None and name == _history(rev)}

    def text(sha: str) -> bytes:
        name, rev = versions[sha]
        with _directory(folder) as fd:
            return _text(fd, files, name, rev)

    return rows, text

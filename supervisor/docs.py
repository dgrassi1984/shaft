"""An instance's documents: Markdown files in its notes/docs/, which the web chat shows beside the
conversation, live, and the operator can edit. Stdlib only.

No supervisor tool writes them for the instance: it writes them with the write_file it has, as any note. The operator's
edits go through `shaft docs <name> set` (the web UI runs it), a compare-and-set on the sha they saw, so an edit never
silently overwrites a write the instance made meanwhile. notes/ is the instance's mind: its next run commits the edit
with the rest of it, and the instance hears of it as a diff in their next message and before its next cycle. Earlier
versions are in doc_history.
"""
from __future__ import annotations

import difflib
import fcntl
import hashlib
import os
import re
import stat
import sys
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

from . import core, display_names, order
from .core import TooBig, UnsafePath, _read_upto, config_lock, contained, instance_root, log, open_beneath, read_beneath, safe_write_bytes

DIR = "notes/docs"
MAX_BYTES = 256 * 1024
DEPTH = 8                          # folders and file of a document's path
LETTERS = r"\w\u0300-\u1fff"       # for a regex that finds a path in a text: \w has no vowel signs or accents of their own
# Letters and marks that show nothing: two names that look the same would be two documents
UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U00013441\U00013442\U000e0100-\U000e01ef]")
BRACKETS = re.compile(r"[^()]*(?:\([^()]*\)[^()]*)*")        # each closed, none in another: else a Markdown link ends early


class Refused(Exception):
    pass


class Missing(Refused):
    pass


def nfc(text: str) -> str:
    """Each accented letter as one character. macOS keeps a file's name as it was written, one character or a letter and its
    accent, and finds the file by either: everything SHAFT keeps of a document goes by this one."""
    return unicodedata.normalize("NFC", text)


def plain(name: str) -> bool:
    """Whether it may be one part of a document's path: letters of any alphabet, digits, space, . _ - , apostrophes and
    closed round brackets, each letter as nfc() has it. No hidden file, no separator."""
    return name == nfc(name) and name[:1].isalnum() and not UNSEEN.search(name) and bool(BRACKETS.fullmatch(name)) and all(
        c in " _.-,'’()" or unicodedata.category(c)[0] in "LMN" for c in name)


def _rel(path: str) -> str:
    """A document's path inside notes/docs/, checked: Markdown, plain names, no way out of the folder. The one a document
    goes by everywhere, however its name came (nfc)."""
    p = nfc(str(path)).strip().removeprefix(DIR + "/")
    parts = p.split("/")
    if not p.endswith(".md") or not all(map(plain, parts)) or len(parts) > DEPTH:
        raise Refused(f"{path!r}: a document is a .md file under {DIR}/, named with letters, digits, space, . _ - , ' ( ), "
                      f"at most {DEPTH} levels deep")
    return p


def folder(path: str) -> str:
    """A folder inside notes/docs/ ("" is notes/docs/ itself), checked as _rel checks a document's: a document in it
    still fits the levels."""
    p = nfc(str(path)).strip("/ \t\n")
    p = "" if p == DIR else p.removeprefix(DIR + "/")
    parts = p.split("/") if p else []
    if not all(map(plain, parts)) or len(parts) >= DEPTH:
        raise Refused(f"{path!r}: a folder under {DIR}/ is named with letters, digits, space, . _ - , ' ( ), at most {DEPTH - 1} deep")
    return p


def _path(name: str, rel: str, create: bool = False) -> Path:
    root = instance_root(name)
    try:
        if create:
            contained(root, *Path(DIR, rel).parent.parts).mkdir(parents=True, exist_ok=True)
        return contained(root, *Path(DIR, rel).parts)      # refuses a link anywhere on the way, and leaving the folder
    except UnsafePath as e:
        raise Refused(f"{DIR}/{rel}: {e}") from None


def _kb(n: int) -> str:
    """A size in a refusal, rounded up: a document 1 byte over the limit never reads as the limit itself."""
    return f"{-(-n // 1024)} KB"


def sha(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "none"


class TooMuch(Exception):
    """Two texts that would take too long to compare."""


def in_time(until: float | None) -> None:
    if until is not None and time.monotonic() > until:
        raise TooMuch


class _Until(difflib.SequenceMatcher):
    until = float("inf")

    def find_longest_match(self, *args):                          # one for each part that stayed: thousands in a long text
        in_time(self.until)
        return super().find_longest_match(*args)


def changes(a: list[str], b: list[str], until: float | None = None) -> list[tuple]:
    """difflib's opcodes. With `until` (time.monotonic), TooMuch is raised past it, and at once where parts that repeat
    would make a single step long: every pair of equal ones is looked at."""
    matcher = _Until(None, a, b, autojunk=False)
    if until is not None:
        there, matcher.until = Counter(b), until
        if sum(k * there[x] for x, k in Counter(a).items()) > MAX_PAIRS:
            raise TooMuch
    return matcher.get_opcodes()


def merge3(base: str, theirs: str, mine: str, until: float | None = None) -> tuple[str, list[str]]:
    """Merge line edits, resolving overlaps by token and keeping mine in any remaining conflict. `until`: see changes."""
    if base == theirs or theirs == mine:
        return mine, []
    if base == mine:
        return theirs, []
    added, their_new = [], {}
    if "[^" in theirs:
        from .web_md import _merge_footnotes
        base, theirs, mine, added, their_new = _merge_footnotes(base, theirs, mine)
    dropped: list[str] = []
    merged = _merge_parts(base.splitlines(keepends=True), theirs.splitlines(keepends=True),
                          mine.splitlines(keepends=True), dropped, by_line=True, their_new=set(their_new), until=until)
    # A note goes with its last reference: the operator deleted the text it was on.
    was, now = (theirs.casefold(), merged.casefold()) if their_new else ("", "")
    for label, note in their_new.items():
        in_time(until)
        ref = f"{REF}{label}{REF_END}"
        if ref in was and ref not in now and not any(f"[^{label}]" in other.casefold() for other in added if other != note):
            added.remove(note)
            dropped.append(note.strip())
    merged, *dropped = (_REF.sub(r"[^\1]", text) for text in (merged, *dropped))
    if added:
        from .web_md import _append_footnotes
        merged = _append_footnotes(merged, added)
    return merged, dropped


# A footnote reference while two texts are merged: one token, and never the same characters in a code block.
MAX_PAIRS = 8_000_000
REF, REF_END = "\ue002", "\ue003"
_REF = re.compile(f"{REF}([^{REF}{REF_END}]*){REF_END}")
_TOKEN = re.compile(rf"{_REF.pattern.replace('(', '(?:')}|\s+|\w+|[^\w\s]")


def _merge_parts(base: list[str], theirs: list[str], mine: list[str], dropped: list[str], *,
                 by_line: bool, their_new: set[str], until: float | None) -> str:
    mine_refs = set()
    if their_new and not by_line:
        mine_refs = {token[1:-1].casefold() for token in mine if token[0] == REF}
    hunks = []
    for side, parts in enumerate((theirs, mine)):
        for tag, start, end, lo, hi in changes(base, parts, until):
            if tag != "equal":
                hunks.append((start, end, side, parts[lo:hi]))
    hunks.sort()

    merged = []
    cursor = i = 0
    while i < len(hunks):
        start, end, _, _ = hunks[i]
        j = i + 1
        while j < len(hunks):
            lo, hi, _, _ = hunks[j]
            prev_lo, prev_hi, _, _ = hunks[j - 1]
            # Insertions meet edits on either boundary, and can join two adjacent edits.
            if lo >= end and not (lo == end and (lo == hi or prev_lo == prev_hi == lo)):
                break
            end = max(end, hi)
            j += 1

        versions = []
        for side in range(2):
            parts = []
            pos = start
            for lo, hi, hunk_side, replacement in hunks[i:j]:
                if hunk_side == side:
                    parts.extend(base[pos:lo])
                    parts.extend(replacement)
                    pos = hi
            parts.extend(base[pos:end])
            versions.append(parts)
        current, operator = versions
        original = base[start:end]
        merged.extend(base[cursor:start])
        if operator == original:
            merged.extend(current)
        elif current == original or current == operator:
            merged.extend(operator)
        elif by_line:
            tokens = [_TOKEN.findall("".join(parts)) for parts in (original, current, operator)]
            merged.append(_merge_parts(*tokens, dropped, by_line=False, their_new=their_new, until=until))
        elif not their_new or not "".join(operator).strip():
            merged.extend(operator)
            dropped.append("".join(current))
        else:
            merged.extend(operator)
            remaining = []
            kept = set()
            for token in current:
                label = token[1:-1].casefold() if token[0] == REF else ""
                if label in their_new or label in mine_refs:
                    if label not in mine_refs and label not in kept:
                        merged.append(token)
                    kept.add(label)
                else:
                    remaining.append(token)
            operator_text = [token for token in operator if token[0] != REF]
            if not kept or remaining not in (original, operator_text):
                dropped.append("".join(remaining))
        cursor, i = end, j
    merged.extend(base[cursor:])
    return "".join(merged)


def read(name: str, path: str) -> tuple[str | None, str]:
    """(its text, or None when there is no such document; its sha256, "none" then)."""
    data, digest = read_bytes(name, path)
    return None if data is None else data.decode(errors="replace"), digest


def _led(name: str, rel: str) -> tuple[str, bytes] | None:
    """(sha, bytes) of the version that counts, when it is the archive's: the file is then the instance's copy."""
    from . import doc_lead
    return doc_lead.head(name, rel) if rel in doc_lead.leading(name) else None


def read_bytes(name: str, path: str) -> tuple[bytes | None, str]:
    rel = _rel(path)
    p = _path(name, rel)
    if led := _led(name, rel):
        return led[1], led[0]
    if p.is_symlink() or not p.is_file():
        return None, "none"
    try:                                          # opened with no link followed: nothing swapped in after the check
        data = read_beneath(instance_root(name), Path(DIR, rel).parts, MAX_BYTES)
    except ValueError:
        raise Refused(f"{DIR}/{rel} is {_kb(p.stat().st_size)}: too big to show or edit here (at most "
                      f"{_kb(MAX_BYTES)})") from None
    except (UnsafePath, FileNotFoundError):
        return None, "none"
    return data, sha(data)


def sharing_source(name: str, path: str, since=None, *, metadata_only=False):
    """Return (stamp, text, sha) for a shareable source, skipping the read if its stamp matches."""
    rel = _rel(path)
    try:
        root = instance_root(name)
        if led := _led(name, rel):                # no file's stamp: it is the version that is the same or another
            digest, data = led
            stamp = (0, 0, int(digest[:15], 16), 0, len(data))
            return (stamp, None, None) if metadata_only or stamp == since else (stamp, data.decode(errors="replace"), digest)
        fd = open_beneath(root, Path(DIR, rel).parts, os.O_RDONLY | os.O_NONBLOCK)
    except (SystemExit, UnsafePath, FileNotFoundError):
        return None, None, None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None, None, None
        stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        if metadata_only or stamp == since:
            return stamp, None, None
        if st.st_size > MAX_BYTES:
            return stamp, None, "too-big"
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = _read_upto(stream, MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return stamp, None, "too-big"
        after = os.fstat(fd)
        if after.st_ctime_ns != st.st_ctime_ns or after.st_mtime_ns != st.st_mtime_ns or after.st_size != st.st_size:
            raise Refused("The document changed while it was being read. Try again.")
        return stamp, data.decode(errors="replace"), sha(data)
    finally:
        os.close(fd)


def raw(name: str, path: str) -> bytes | None:
    """A document's bytes, whatever its size up to SHAFT_FILE_READ_MAX_MB (the apps' download, the way to one too big
    to show: /app/v1/docs/<n>/raw); None when there is no such document. TooBig past that."""
    rel = _rel(path)
    led = _led(name, rel)
    return led[1] if led else raw_copy(name, rel)


def raw_copy(name: str, rel: str) -> bytes | None:
    """What the instance's file holds, also when the archive's version is the one that counts. `rel`: _rel's answer, which
    must not go through it again."""
    p = _path(name, rel)
    if p.is_symlink() or not p.is_file():
        return None
    try:                                          # opened with no link followed: nothing swapped in after the check
        return read_beneath(instance_root(name), Path(DIR, rel).parts)
    except (UnsafePath, FileNotFoundError):
        return None


def _shown_title(names: dict[str, str], name: str, rel: str) -> str:
    return names.get(f"{name}/{order.DOC}{rel}", Path(rel).name)


def shown_title(name: str, rel: str) -> str:
    """The operator's name for a document (rel is inside notes/docs/ already), or its file name."""
    return _shown_title(display_names.names(), name, rel)


def rename(name: str, path: str, value: str) -> dict:
    """Name a document as the operator wants it shown; "" gives it back its file name."""
    from . import apns, artifacts, deck_history, doc_history
    rel = _rel(f"{DIR}/{path.strip()}")
    title = artifacts.clean_title(value)
    with doc_history.lock(name, rel):
        if not _path(name, rel).is_file():
            raise Missing(f"{DIR}/{rel} is not there (any more).")
        old = shown_title(name, rel)
        original = Path(rel).name
        if value == original or title == original:
            title = ""
        display_names.set_title(order._doc_pin_id(name, rel), title)
        now = title or original
        if now != old:
            try:
                deck_history.document_renamed(name, rel, old, now)
            except (Exception, SystemExit) as e:
                deck_history.log_error(f"{name}: could not leave a rename notice for {DIR}/{rel}: {e}")
    if now != old:
        apns.refresh_widgets()
    return {"path": rel, "title": now, "old": old}


def forget_title(name: str, rel: str) -> None:
    """The operator deleted this document: forget its name and any pending rename."""
    from . import deck_history, doc_history
    with doc_history.lock(name, rel):
        display_names.set_title(order._doc_pin_id(name, rel), "")
        deck_history.forget_document(name, rel)


_digests: dict[str, tuple[tuple, str]] = {}      # file -> ((inode, mtime_ns, ctime_ns, size), sha): read again only when it changes


def _digest(name: str, rel: str, p: Path, st) -> str:
    stamp, hit = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size), _digests.get(str(p))
    if hit and hit[0] == stamp:
        digest = hit[1]
    else:
        digest = (sha(read_beneath(instance_root(name), Path(DIR, rel).parts)) if st.st_size <= MAX_BYTES
                  else "too-big")
        _digests[str(p)] = (stamp, digest)
    return digest


def digest(name: str, rel: str) -> str | None:
    """The version of one listed document, using the listing's digest cache."""
    rel = nfc(rel)
    if _rel(f"{DIR}/{rel}") != rel:
        raise Refused("invalid document path")
    p = _path(name, rel)
    if led := _led(name, rel):
        return led[0]
    try:
        if not p.is_file():
            return None
        return _digest(name, rel, p, p.stat())
    except (OSError, UnsafePath):
        return None


def listing(name: str) -> list[dict]:
    """Every document, the last changed first: path (inside notes/docs/), title, bytes, mtime, sha. A document's sha
    is read again only when its inode, mtime, ctime or size changed: the documents panel asks for this every 1.5 s, and
    it hashed every document each time (W12, review 2026-10-24). The cache holds only what this listing found
    below this instance's folder: a deleted document's entry goes with it."""
    return _listing(name)


def misnamed(name: str) -> list[str]:
    """The Markdown files under notes/docs/ that are no document for their name or depth (_rel): nothing lists or opens them.
    Not hidden ones, which are nobody's to read."""
    try:
        base = _path(name, "x.md").parent
    except Refused:
        return []
    found = []
    for p in base.rglob("*.md") if base.is_dir() else []:
        rel = p.relative_to(base)
        try:
            _rel(rel.as_posix())
        except Refused:
            if p.is_file() and not any(x.startswith(".") for x in rel.parts) and not any((base / x).is_symlink() for x in (rel, *rel.parents)):
                found.append(nfc(rel.as_posix()))
    return sorted(found)


def _listing(name: str, unreadable=None) -> list[dict]:
    """Share the cached scan with search, which also counts files it cannot read."""
    try:
        base = _path(name, "x.md").parent
    except Refused as e:
        if unreadable is not None:
            unreadable(DIR, e)
        return []
    if unreadable is not None:      # rglob passes over a folder it cannot open without a word
        for _ in os.walk(base, onerror=lambda e: None if isinstance(e, FileNotFoundError) else unreadable(DIR, e)):
            pass
    out, found = [], set()
    names = display_names.names()
    for p in base.rglob("*.md") if base.is_dir() else []:
        try:
            rel = _rel(f"{DIR}/{p.relative_to(base).as_posix()}")          # one under another notes/docs/ keeps it
        except Refused:
            continue
        try:
            if p.is_symlink() or not p.is_file() or any((base / x).is_symlink() for x in Path(rel).parents
                                                         if str(x) != "."):
                continue
            st = p.stat()
            digest = _digest(name, rel, p, st)
            found.add(str(p))
        except (OSError, UnsafePath, TooBig) as e:
            if unreadable is not None:
                unreadable(rel, e)
            continue
        out.append({"path": rel, "title": _shown_title(names, name, rel), "bytes": st.st_size,
                    "mtime": st.st_mtime, "sha": digest})
    out = _with_led(name, names, out)
    below = str(base) + os.sep
    for key in [k for k in list(_digests) if k.startswith(below) and k not in found]:
        _digests.pop(key, None)
    return sorted(out, key=lambda d: d["mtime"], reverse=True)


def _with_led(name: str, names: dict[str, str], out: list[dict]) -> list[dict]:
    """The documents the archive leads as it has them, also one whose copy is missing now."""
    from . import doc_history, doc_lead
    try:
        if not (leading := doc_lead.leading(name)):
            return out
    except (Refused, OSError) as e:                              # the list stays: opening one says what is wrong
        log(f"{name}: {e}")
        return out
    found = {d["path"]: d for d in out}
    for rel in leading:
        try:
            row = next((r for r in reversed(doc_history.rows(name, rel)) if r["sha"] != "none"), None)
        except (Refused, OSError, ValueError, KeyError) as e:
            log(f"{name}: {DIR}/{rel}: its versions cannot be read: {type(e).__name__}: {e}")
            continue
        if row is None or rel in found and found[rel]["sha"] == row["sha"]:
            continue
        found[rel] = {"path": rel, "title": _shown_title(names, name, rel), "bytes": row["bytes"],
                      "mtime": datetime.fromisoformat(row["at"]).timestamp(), "sha": row["sha"]}
    return list(found.values())


def snapshot(name: str) -> dict[str, str]:
    """{path: sha}: what a reply changed is the difference of two of these."""
    return {d["path"]: d["sha"] for d in listing(name)}


def changed(before: dict[str, str], after: dict[str, str]) -> list[dict]:
    """Documents created or changed between two snapshots (a removed one is not shown: there is nothing to open)."""
    return [{"path": p, "created": p not in before} for p in sorted(after) if before.get(p) != after[p]]


_going: ContextVar[str] = ContextVar("the instance this thread is deleting", default="")


def _going_lock(name: str) -> Path:
    return core.SUP_DIR / "locks" / "docs.going" / name            # no instance has a dot in its name


@contextmanager
def going(name: str, wait: float = 10):
    """Held while an instance is deleted: from its last copy on, what the operator writes there would only be lost."""
    _going_lock(name).parent.mkdir(parents=True, exist_ok=True)
    with _going_lock(name).open("a") as f:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise Refused(f"something is being written in {name}'s documents: try again in a moment") from None
                time.sleep(0.02)
        mine = _going.set(name)
        try:
            yield
        finally:
            _going.reset(mine)


@contextmanager
def staying(name: str):
    """Around the operator's write to an instance's documents or comments: Refused while it is being deleted."""
    if _going.get() == name:
        yield
        return
    _going_lock(name).parent.mkdir(parents=True, exist_ok=True)
    with _going_lock(name).open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(f"{name} is being deleted") from None
        yield


def write(name: str, path: str, text: str, expect_sha: str, mark: dict | None = None) -> dict:
    """The operator's edit, as _write_held does it, unless the instance is being deleted. `mark`: as doc_lead.write."""
    with staying(name):
        return _write_held(name, path, text, expect_sha, mark)


def _write_held(name: str, path: str, text: str, expect_sha: str, mark: dict | None = None) -> dict:
    """The operator's edit: written only if the document is still what they saw ("none": it must not exist yet)."""
    rel = _rel(path)
    data = text.replace("\r\n", "\n").encode()
    if len(data) > MAX_BYTES:
        raise Refused(f"{DIR}/{rel} would be {_kb(len(data))}: at most {_kb(MAX_BYTES)}")
    from . import doc_history, doc_lead
    if rel in doc_lead.leading(name):
        before = doc_lead.write(name, rel, data, expect_sha, mark)
        doc_history.follow_comments(name, rel)
        log(f"{name}: {DIR}/{rel} edited by the operator")
        return {"path": rel, "old": before.decode(errors="replace"), "sha": sha(data)}
    p = _path(name, rel, create=True)
    with config_lock(p), doc_history.lock(name, rel):
        before, now = read_bytes(name, rel)
        old = None if before is None else before.decode(errors="replace")
        if now != expect_sha:
            raise Refused(f"{DIR}/{rel} changed since you looked" if expect_sha != "none" else f"{DIR}/{rel} exists already")
        if before is not None:                        # what they replace, if it was never seen: first, or a kill loses it
            doc_history.record_best_effort(name, rel, before, now, name)
        try:
            safe_write_bytes(instance_root(name), f"{DIR}/{rel}", data)
        except (UnsafePath, OSError) as e:
            raise Refused(f"{DIR}/{rel}: {e}") from None
        doc_history.record_best_effort(name, rel, data.decode(), sha(data), "operator")
    doc_history.follow_comments(name, rel)
    log(f"{name}: {DIR}/{rel} {'created' if old is None else 'edited'} by the operator")
    return {"path": rel, "old": old, "sha": sha(data)}


def remove(name: str, path: str, expect_sha: str) -> dict:
    """The operator's deletion: only the existing document whose sha they saw may be removed."""
    from . import doc_history, doc_lead
    rel = _rel(path)
    p = _path(name, rel)
    if (led := doc_lead.remove(name, rel, expect_sha)) is not None:
        doc_history.follow_comments(name, rel)
        log(f"{name}: {DIR}/{rel} deleted by the operator")
        return {"path": rel, "old": led.decode(errors="replace"), "sha": "none"}
    with config_lock(p), doc_history.lock(name, rel):
        before, now = read_bytes(name, rel)
        old = None if before is None else before.decode(errors="replace")
        if old is None:
            raise Refused(f"{DIR}/{rel} is not there (any more)")
        if now != expect_sha:
            raise Refused(f"{DIR}/{rel} changed since you looked")
        try:
            # Hold the parent directory open: a swapped link must never redirect the unlink outside notes/docs.
            fd = open_beneath(instance_root(name), Path(DIR, rel).parent.parts, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.unlink(Path(rel).name, dir_fd=fd)
            finally:
                os.close(fd)
        except (UnsafePath, OSError) as e:
            raise Refused(f"{DIR}/{rel}: {e}") from None
        doc_history.record_best_effort(name, rel, before, now, name)
        doc_history.record_best_effort(name, rel, None, "none", "operator")
    doc_history.follow_comments(name, rel)
    log(f"{name}: {DIR}/{rel} deleted by the operator")
    return {"path": rel, "old": old, "sha": "none"}


# -- `shaft docs` -----------------------------------------------------------------------------------------------------
def command(name: str, action: str | None, path: str | None, file: str | None, expect_sha: str | None,
            sync: bool = False) -> int:
    from . import doc_comments
    instance_root(name)
    try:
        if not action:
            docs = listing(name)
            for d in docs:
                print(f"{d['sha'][:12]}  {d['bytes']:>7}  {d['path']}")
            if not docs:
                print(f"(no documents in {DIR}/)")
            return 0
        if action == "comments":
            if sync:
                if not path:
                    raise Refused("comments --sync needs PATH")
                doc_comments.sync_copy(name, path)
                print(f"{name}: {doc_comments.copy_path(doc_comments._rel(path))} rewritten")
            else:
                for thread in doc_comments.threads(name, path):
                    post = thread["posts"][0]
                    first = (post["text"].splitlines() or [f"({len(post.get('suggestions') or [])} suggestion(s))"])[0]
                    print(f"{thread['id']}  {thread['state']}  {thread['doc']}  {first}")
            return 0
        if not path:
            print(f"usage: shaft docs <name> {action} PATH")
            return 2
        if action == "show":
            text, s = read(name, path)
            if text is None:
                print(f"no such document: {DIR}/{_rel(path)}", file=sys.stderr)
                return 1
            print(f"sha256 {s}")
            print(text, end="" if text.endswith("\n") else "\n")
            return 0
        if action == "rm":
            if not expect_sha:
                print("usage: shaft docs <name> rm PATH --expect-sha SHA")
                return 2
            r = remove(name, path, expect_sha)
            print(f"{name}: {DIR}/{r['path']} deleted · its next run commits it with its notes")
            return 0
        if not file or not expect_sha:
            print("usage: shaft docs <name> set PATH --file FILE --expect-sha SHA  (none: a new document)")
            return 2
        r = write(name, path, Path(file).read_text(encoding="utf-8"), expect_sha)
    except (Refused, doc_comments.Refused, OSError) as e:
        print(f"refused: {e}")
        return 1
    print(f"{name}: {DIR}/{r['path']} {'created' if r['old'] is None else 'written'} · sha256 {r['sha']} · its next run "
          "commits it with its notes")
    return 0

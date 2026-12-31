"""Where the comments on the text of an artifact's page are, after the page changed.

A document's comments are followed through the versions kept of its file (doc_comments.follow). A page has none, and its
file would not tell: much of its text is drawn by its own scripts from its data. So the app that shows it sends the text
the page shows (artifacts.PLACES_JS), and the supervisor keeps, per comment, the last text its passage was certain in:

  thread["base"]   {text: the kept text's name, sha: the page's version, a, b, how}: the passage, in tokens of that text
  thread["place"]  where it is in the text last sent, as a document's; `sha` is the version that text is of

Each text is compared with the base, never with the one before it: a page can show less of itself for a moment (a filter,
another tab), and nothing is lost when it shows the passage again. For the same reason a passage that is gone is only
`near` where it was, not `removed`, and nothing is said of a page that is the same version as the base.

A comment with no base gets one from the text it was made on, where the page said the selection was. When that text was
never told, its words with the same text on both sides are only `near`: a page can show one of two such passages. A
comment made before this does not say where the selection was: those words are all there is, and are taken. Otherwise its
place is not known (null), and is never guessed.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

from . import comment_place, core, doc_comments
from .deck_history import _write

MAX_TEXT = 1_000_000                   # UTF-16 units are not counted: the request's own limit comes first
MAX_MARKS = 100_000
UNUSED_S = 3600                        # a text no comment is on goes after this: another request can be about to use it
_KIND = re.compile(r"h[1-6]|li[1-9][0-9]{0,3}|table|tr|p")
_TEXT = re.compile(r"[0-9a-f]{32}")


def _folder(name: str):
    return doc_comments._path(name).parent.parent / "page-text" / name


def _checked(text, marks) -> None:
    if not isinstance(text, str) or len(text) > MAX_TEXT or not isinstance(marks, list) or len(marks) > MAX_MARKS:
        raise doc_comments.Refused("invalid page text")
    last = -1
    for m in marks:
        if not (isinstance(m, list) and len(m) == 2 and type(m[0]) is int and m[0] >= last and isinstance(m[1], str)
                and _KIND.fullmatch(m[1])):
            raise doc_comments.Refused("invalid page marks")
        last = m[0]


def _narrow(text: str, marks: list) -> list[tuple[int, str]]:
    """The marks' offsets in characters: the page counts UTF-16 units."""
    wide = [m.start() for m in comment_place._WIDE.finditer(text)]
    if not wide:
        return [(at, kind) for at, kind in marks]
    out, k = [], 0                                    # both in order: k wide characters are before this mark
    for at, kind in marks:
        while k < len(wide) and wide[k] + k < at:
            k += 1
        out.append((at - k, kind))
    return out


def _load(name: str, digest: str) -> comment_place.Page | None:
    if not isinstance(digest, str) or not _TEXT.fullmatch(digest):
        return None
    try:
        kept = json.loads((_folder(name) / f"{digest}.json").read_text())
        return comment_place.shown_page(kept["text"], [tuple(m) for m in kept["marks"]])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _made_here(page: comment_place.Page, anchor: dict) -> comment_place.Span | None:
    """The passage exactly where the page said the selection was, in the version the comment was made on."""
    wide = [m.start() for m in comment_place._WIDE.finditer(page.text)]
    at = next((i for i in range(max(0, anchor["start"] - len(wide)), anchor["start"] + 1)
               if comment_place._utf16(wide, i) == anchor["start"]), None)
    if at is None or not page.text[:at].endswith(anchor["prefix"]):
        return None
    # Any white space is equal, and so is the case: a style can show the words in capitals
    wanted = r"\s+".join(re.escape(w) for w in anchor["exact"].split())
    m = re.compile(wanted, re.I).match(page.text, at) if wanted else None
    if not m or not page.text.startswith(anchor["suffix"], m.end()):
        return None
    return comment_place._cover(page, "same", at, m.end())


def _followed(thread: dict, version: str, digest: str, page, load, diff) -> tuple[dict, dict | None]:
    """The thread's place in this text, and its base after it."""
    anchor, base = thread["anchor"], thread.get("base")
    then = load(base.get("text")) if isinstance(base, dict) else None
    at = None
    if then and base.get("how") in ("same", "rewritten") and type(base.get("a")) is int and type(base.get("b")) is int \
            and 0 <= base["a"] < base["b"] <= len(then.tokens):
        at = comment_place.Span(base["how"], base["a"], base["b"])
        at = comment_place.follow(at, [then, page], anchor, diff)
        if at and at.how in ("removed", "near"):      # another tab or a filter, when it is the same version
            at = None if version == base["sha"] else at._replace(how="near")
    else:
        base = None
        if version == thread["sha"]:
            at = _made_here(page, anchor)
        if at is None and (at := comment_place.find(page, anchor, own=False)):
            if at.how != "same":
                at = None                             # one of several, and nothing says which
            elif anchor["start"]:                     # not where it was selected: this can be its twin, and it not on show
                at = at._replace(how="near")
    if at and at.how != "near" and (base is None or version != base["sha"]):
        base = {"text": digest, "sha": version, "how": at.how, "a": at.a, "b": at.b}
    place = {"sha": version, "id": 0, "page": doc_comments._digest(page), "how": at.how if at else None,
             **({"a": at.a, "b": at.b, **comment_place.shown(page, at, anchor)} if at else {})}
    return place, base


def follow(name: str, doc: str, version: str, text: str, marks: list) -> dict[str, dict | None]:
    """{thread: its place, as the clients take it} in the text the page shows now; None where it is not known."""
    doc = doc_comments._rel(doc)
    _checked(text, marks)
    if not doc_comments.is_artifact(doc):
        raise doc_comments.Refused("not an artifact")
    with doc_comments._store(name) as store:
        items = {tid: t for tid, t in store["threads"].items() if t["doc"] == doc and on_text(t)}
    if not items:
        return {}
    marks = _narrow(text, marks)
    page = comment_place.shown_page(text, marks)
    kept = json.dumps({"text": text, "marks": marks}, ensure_ascii=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(kept).hexdigest()[:32]
    pages, diffs = {digest: page}, {}

    def load(key):
        if key not in pages:
            pages[key] = _load(name, key)
        return pages[key]

    def diff(old, new):
        if id(old) not in diffs:
            diffs[id(old)] = comment_place.compare(old, new)
        return diffs[id(old)]
    found = {}
    for tid, thread in items.items():
        try:
            found[tid] = _followed(thread, version, digest, page, load, diff)
        except Exception as e:                        # noqa: BLE001: one thread stored wrong never costs the others
            core.log(f"{name}: could not follow {tid} on {doc}: {type(e).__name__}: {e}")
    if any(base and base["text"] == digest for _, base in found.values()):
        _write(_folder(name) / f"{digest}.json", kept)        # before a comment names it
    said = False
    with doc_comments._store(name, True) as store:
        for tid, (place, base) in found.items():
            thread = store["threads"].get(tid)
            if thread is None or thread.get("base") != items[tid].get("base"):
                continue                              # deleted, or another device's text came first: the next one tells
            before = doc_comments._place_said(thread)
            thread["place"] = place
            if base:
                thread["base"] = base
            else:
                thread.pop("base", None)
            said = said or doc_comments._place_said(thread) != before
        used = {t["base"]["text"] for t in store["threads"].values() if isinstance(t.get("base"), dict)}
        _forget(name, used)
    if said:
        doc_comments.sync_copy(name, doc)
    return {tid: doc_comments.client_place(place) for tid, (place, _) in found.items()}


def on_text(thread: dict) -> bool:
    """Whether a thread is on text of a page, not on an object of a deck."""
    return bool(thread.get("anchor")) and not thread["anchor"].keys() & {"slide", "el", "kind"}


def _forget(name: str, used: set[str]) -> None:
    for path in _folder(name).glob("*.json"):
        try:
            if path.stem not in used and time.time() - path.stat().st_mtime > UNUSED_S:
                path.unlink(missing_ok=True)
        except OSError:
            pass

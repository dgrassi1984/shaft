"""Where the comments on the text of an artifact's page are, after the page changed.

A document's comments are followed through the versions kept of its file (doc_comments.follow). A page's file would not
tell: much of its text is drawn by its own scripts from its data. So the app that shows it sends the text the page shows
(artifacts.PLACES_JS), and the supervisor keeps, per comment:

  thread["base"]   {text: the kept text's name, sha: the page's version, a, b}: the passage, in tokens of the text it was
                   selected in. Set once, never replaced: whatever is read later, a wrong or half drawn text included, the
                   right one finds the passage again
  thread["place"]  where it is in the version `sha`, as a document's: the surest reading of that version, so that a device
                   that shows another part of the page does not take it away

An edit and another view look the same from here: "80" in January and "95" in February, or two rows and a filter. So other
words where the passage was are never said to be what became of it. A place is `same` (its own words, and the text around
them proves it), `near` (about where it was), or not known (None): in the version it was made on, or where it was already
found, the passage is then only not on show.

The text it was selected in is recognised by how often the passage and what is around it were there (`times` in the
anchor), and by the offset among several: with one of two equal passages hidden, the other is not taken for it. A comment
made before this has no `times`, and its words with the same text on both sides are all there is to go by.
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
_SURE = (None, "near", "same")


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


def _passages(page: comment_place.Page, anchor: dict) -> list[tuple[int, int]]:
    """Every place with the anchor's words and what is around them. Any white space is equal, and so is the case: a style
    can show the words in capitals. The page counts them in the same way (artifacts.PLACES_JS, `times`)."""
    def loose(text):
        return "".join(r"\s+" if part.isspace() else re.escape(part) for part in re.split(r"(\s+)", text))
    wanted = re.compile(f"(?={loose(anchor['prefix'])}({loose(anchor['exact'].strip())}){loose(anchor['suffix'])})", re.I)
    return sorted({m.span(1) for m in wanted.finditer(page.text)})


def _selected(page: comment_place.Page, anchor: dict) -> comment_place.Span | None:
    """The passage in a text that can only be the one it was selected in."""
    found, times = _passages(page, anchor), anchor.get("times")
    if not times and not anchor["start"]:             # made before this
        at = comment_place.find(page, anchor, own=False)
        return at if at and at.how == "same" else None
    if times and len(found) != times:
        return None
    if times != 1:
        wide = [m.start() for m in comment_place._WIDE.finditer(page.text)]
        found = [s for s in found if comment_place._utf16(wide, s[0]) == anchor["start"]]
    return comment_place._cover(page, "same", *found[0]) if len(found) == 1 else None


def _by_words(page: comment_place.Page, anchor: dict) -> comment_place.Span | None:
    """The passage in a text that is not compared with its own: certain when it was the only one then, and is now."""
    at = comment_place.find(page, anchor, own=False)
    if at is None:
        return None
    alone = anchor.get("times") == 1 and len(_passages(page, anchor)) == 1
    before = not anchor.get("times") and not anchor["start"]
    if at.how == "same" and (alone or before):
        return at
    return at._replace(how="near") if at.how == "same" else None


def _followed(thread: dict, version: str, digest: str, page, load, diff) -> tuple[dict, dict | None]:
    """The thread's place in this text, and its base after it."""
    anchor, base, own = thread["anchor"], thread.get("base"), version == thread["sha"]
    then = load(base.get("text")) if isinstance(base, dict) else None
    if then and type(base.get("a")) is int and type(base.get("b")) is int and 0 <= base["a"] < base["b"] <= len(then.tokens):
        at = comment_place.follow(comment_place.Span("same", base["a"], base["b"]), [then, page], anchor, diff)
        if at is None or at.how != "same":
            again, before = _by_words(page, anchor), thread.get("place")
            shown = own or isinstance(before, dict) and before.get("sha") == version and before.get("how") == "same"
            at = again if again and again.how == "same" else None if shown or at is None else at._replace(how="near")
    else:
        # A kept text that cannot be read now may be the next time: its base goes only for one as good
        if own and (at := _selected(page, anchor)):
            base = {"text": digest, "sha": version, "a": at.a, "b": at.b}
        else:
            at = _by_words(page, anchor)
    place = {"sha": version, "id": 0, "page": doc_comments._digest(page), "how": at.how if at else None,
             **({"a": at.a, "b": at.b, **comment_place.shown(page, at, anchor)} if at else {})}
    return place, base


def follow(name: str, doc: str, version: str, text: str, marks: list, current=lambda: True) -> dict[str, dict | None]:
    """{thread: its place, as the clients take it} in the text the page shows now; None where it is not known. Nothing is
    kept when the page is no longer `current` by then."""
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
    if not page.tokens:                               # not drawn yet: it says nothing of any comment
        return {}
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
        for tid, (place, base) in found.items() if current() else ():
            thread = store["threads"].get(tid)
            if thread is None:                        # deleted meanwhile
                continue
            before, had = doc_comments._place_said(thread), doc_comments._stored(thread)
            if not had or had["sha"] != version or _SURE.index(place["how"]) >= _SURE.index(had["how"]):
                thread["place"] = place
            if thread.get("base") == items[tid].get("base"):       # else another device's text came first, as good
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

"""Document comments live in the supervisor's store, away from files the instance rewrites.

Each instance has a thread lock and a file lock. Changes replace its JSON file atomically; no chat lock or chat
module is involved. The Markdown in notes/comments/ is an explicit, rebuildable copy: every post of an open thread, sent
or not, so the operator can leave several comments and then ask for a review; of a resolved one, only what was sent.
Deleting an artifact resolves its open threads and rebuilds their copy without queueing comment notices.

A post on a document can carry suggestions: exact text from the file and what to put in its place, shown in a
```suggestion fence. The operator can decide any suggestion. The instance can decide the operator's suggestions.

A thread on a passage of a document also keeps its `place`: where that passage is in the version `place.sha`, followed
from version to version (comment_place) as doc_history records them, so it is known after the words were changed.

A post's delivery: `sent` (a chat turn carried it as a message), `turn` (the instance's own answer), `seen` (left unsent
but answered by the instance from the copy). Any of them freezes it: it can no longer be edited, deleted or sent.
"""
from __future__ import annotations

import contextlib
import array
import functools
import itertools
import json
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from . import comment_place, core, docs, prompt_text

MAX_TEXT = 20000
PID = re.compile(r"p-[0-9a-f]{16}")
THREAD = re.compile(r"c[1-9][0-9]*")
_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()
FOLLOW_WAIT_S = 2.0                # how long a page waits for the places of its comments
FOLLOW_SAVE_S = 0.2                # and a save, or whoever records a version
_following: dict[tuple[str, str], threading.Thread] = {}
_following_lock = threading.Lock()


class Refused(Exception):
    pass


class Stale(Refused):
    pass


def _id(value: str, pattern: re.Pattern, kind: str) -> None:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(f"invalid {kind}")


ARTIFACT = re.compile(r"notes/artifacts/([a-z0-9][a-z0-9_-]{0,63})/?")


def is_artifact(doc: str) -> bool:
    """Artifact threads use their folder as `doc`, so their anchors refer to displayed content."""
    return bool(ARTIFACT.fullmatch(doc or ""))


def _rel(doc: str) -> str:
    if isinstance(doc, str) and (m := ARTIFACT.fullmatch(doc.strip())):
        return f"notes/artifacts/{m[1]}/"
    try:
        return docs._rel(doc)
    except docs.Refused as e:
        raise Refused(str(e)) from None


def where(doc: str) -> str:
    """What the thread is on, as the instance finds it in its folder."""
    return doc if is_artifact(doc) else f"notes/docs/{doc}"


def copy_path(doc: str) -> str:
    """The instance's copy of a document's or an artifact's comments."""
    if is_artifact(doc):
        return f"notes/artifact-comments/{ARTIFACT.fullmatch(doc)[1]}.md"
    return f"notes/comments/{doc}"


def _text(text: str) -> None:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise Refused(f"a comment needs text, at most {MAX_TEXT} characters")


def _start_in(text: str, exact: str, prefix: str) -> int:
    """Where `exact` starts in the text the page shows, in UTF-16 units as the clients count: after `prefix` when that
    reads there, else its first occurrence, else 0."""
    from . import web_md
    shown, _ = web_md.anchor_text(text)
    at = shown.find(prefix + exact) if prefix else -1
    at = at + len(prefix) if at >= 0 else max(shown.find(exact), 0)
    return len(shown[:at].encode("utf-16-le", "surrogatepass")) // 2


def _anchor(anchor: dict | None, doc: str = "") -> dict | None:
    if anchor is None:
        return
    if not isinstance(anchor, dict):
        raise Refused("invalid anchor")
    extra = anchor.keys() & {"slide", "el", "kind"}
    if extra and not is_artifact(doc):
        raise Refused("slide, el and kind are only for artifact anchors")
    out = {}
    for key, limit in (("exact", 2000), ("prefix", 32), ("suffix", 32)):
        value = anchor.get(key, "" if extra and key != "exact" else None)
        if not isinstance(value, str) or len(value) > limit or (key == "exact" and not value):
            raise Refused(f"anchor {key} must be {'non-empty and ' if key == 'exact' else ''}at most {limit} characters")
        try:                                      # half of a surrogate pair (a cut inside an emoji) is not text: it
            value.encode("utf-8")                 # could not be stored, and the comment failed with a 500 (W10)
        except UnicodeEncodeError:
            raise Refused(f"anchor {key} cuts a character in half") from None
        out[key] = value
    start = anchor.get("start", 0 if extra else None)
    if type(start) is not int or start < 0:
        raise Refused("anchor start must be a non-negative integer")
    out["start"] = start
    if anchor.get("times") is not None and is_artifact(doc) and not extra:      # how often it was there (page_places)
        if type(anchor["times"]) is not int or anchor["times"] < 1:
            raise Refused("anchor times must be a positive integer")
        out["times"] = anchor["times"]
    if extra:
        from . import deck
        for key in ("slide", "el", "kind"):
            if key not in extra:
                continue
            value = anchor[key]
            if not isinstance(value, str) or not (
                    deck.SLIDE.fullmatch(value) if key == "slide" else
                    value in deck.KINDS if key == "kind" else
                    len(value) <= 200 and re.fullmatch(r"[^/\s\x00-\x1f\x7f\ud800-\udfff]+|[0-9]+(?:/[0-9]+)+", value)):
                raise Refused(f"invalid artifact anchor {key}")
            out[key] = value
    return out


def _path(name: str) -> Path:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise Refused("invalid instance name")
    return core.SUP_DIR / "web" / "comments" / f"{name}.json"


@contextlib.contextmanager
def _store(name: str, write: bool = False):
    path = _path(name)
    if write:
        try:
            with docs.staying(name), _store_held(path, name, True) as store:
                yield store
        except docs.Refused as e:
            raise Refused(str(e)) from None
        return
    with _store_held(path, name, False) as store:
        yield store


@contextlib.contextmanager
def _store_held(path: Path, name: str, write: bool):
    with _locks_lock:
        lock = _locks.setdefault(str(path), threading.Lock())
    with lock, core.config_lock(path):
        try:
            store = json.loads(path.read_text())
        except FileNotFoundError:
            store = {"next": 1, "threads": {}, "notices": []}
        except (OSError, ValueError) as e:
            raise Refused(f"cannot read comments: {e}") from None
        before = json.dumps(store, ensure_ascii=False)
        yield store
        if write and json.dumps(store, ensure_ascii=False) != before:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=path.parent)
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(store, f, ensure_ascii=False, indent=1)
                os.replace(tmp, path)                 # mkstemp creates mode 0600, retained by rename
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)


def _find(store: dict, pid: str) -> tuple[str, dict, dict]:
    _id(pid, PID, "post id")
    for tid, thread in store["threads"].items():
        for post in thread["posts"]:
            if post["pid"] == pid:
                return tid, thread, post
    raise Refused("no such post")


def _thread(store: dict, tid: str) -> dict:
    _id(tid, THREAD, "thread id")
    if tid not in store["threads"]:
        raise Refused("no such thread")
    return store["threads"][tid]


SUGGEST = ("To propose a change to the text for the operator to accept or reject, instead of making it, put in the same "
           "section one fenced block per change, with the exact Markdown from the file, found there only once:\n"
           "```suggestion\n<<<<<<<\nthe text now\n=======\nthe new text\n>>>>>>>\n```\n"
           "Use a longer fence if the text itself has one. Make the change in the file yourself when they asked for it "
           "to be done; suggest when the wording or the decision is theirs.")
MAX_SUGGESTIONS = 30               # in one post
MAX_OPERATOR_SUGGESTIONS = 50     # one thread per suggestion
OPERATOR_SUGGESTIONS = ("Use doc_suggestion to accept or reject an open suggestion by the operator. "
                        "Pass the document path, the thread id and n=0 for its first suggestion.")
_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*suggestion\s*$")


def take_suggestions(text: str) -> tuple[str, list[dict], list[str]]:
    """(the post without the fences of its suggestions, the suggestions, why one was not understood). One that was not
    understood stays in the post as written."""
    kept, found, wrong = [], [], []
    fence, block, other = None, [], None

    def close() -> None:
        one = _suggestion(block[1:-1])
        if not isinstance(one, str) and len(found) == MAX_SUGGESTIONS:
            one = f"at most {MAX_SUGGESTIONS} in one answer"
        if isinstance(one, str):
            wrong.append(one)
            kept.extend(block)
        else:
            found.append(one)
    for line in text.splitlines():
        if fence:
            block.append(line)
            if re.fullmatch(rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*", line):
                close()
                fence = None
            continue
        run = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if other:                                    # a suggestion shown inside another fence is an example
            if run and run[1][0] == other[0] and len(run[1]) >= len(other) and not run[2].strip():
                other = None
        elif m := _OPEN.match(line):
            fence, block = m[1], [line]
            continue
        elif run and (run[1][0] == "~" or "`" not in run[2]):
            other = run[1]
        kept.append(line)
    if fence:
        wrong.append("its fence is not closed")
        kept.extend(block)
    return "\n".join(kept).strip(), found, wrong


def _suggestion(block: list[str]) -> dict | str:
    # words after <<<<<<< and >>>>>>> are let through: models write SEARCH and REPLACE there
    marks = [[i for i, l in enumerate(block) if re.fullmatch(mark, l.rstrip())]
             for mark in (r"<{7}(?: .*)?", r"={7}", r">{7}(?: .*)?")]
    if [len(m) for m in marks] != [1, 1, 1] or not marks[0][0] < marks[1][0] < marks[2][0]:
        return "it needs one line <<<<<<<, one ======= and one >>>>>>>, in this order"
    a, b, c = (m[0] for m in marks)
    if any(l.strip() for l in block[:a] + block[c + 1:]):
        return "the fence holds words outside its marks: write them above it"
    old, new = "\n".join(block[a + 1:b]), "\n".join(block[b + 1:c])
    return _suggestion_text(old, new)


def _suggestion_text(old: str, new: str) -> dict | str:
    if not old.strip():
        return "the text now is empty: to add text, quote the line beside it and repeat it in the new text"
    if old == new:
        return "the new text is the same as the text now"
    if len(old) > MAX_TEXT or len(new) > MAX_TEXT:
        return f"at most {MAX_TEXT} characters"
    return {"old": old, "new": new, "state": "open"}


def _suggestion_fence(one: dict) -> str:
    return prompt_text.fenced(f"<<<<<<<\n{one['old']}\n=======\n{one['new']}\n>>>>>>>").replace(
        "\n", "suggestion\n", 1)


def _place(text: str, one: dict) -> tuple[int, int, str] | None:
    """(start, end, what goes there) in the document; None when the suggestion's text is not there exactly once. One
    already in place (a save whose decision was lost) changes nothing. Removing whole lines takes their line break too."""
    old, new = one["old"], one["new"]
    at = text.find(old)
    if at < 0 or text.find(old, at + 1) >= 0:
        return None
    if (inside := new.find(old)) >= 0 and at >= inside and text.startswith(new, at - inside):
        return at, at, ""
    end = at + len(old)
    if not new and (at == 0 or text[at - 1] == "\n") and text[end:end + 1] == "\n":
        end += 1
    return at, end, new


_WORDS = 1_000_000                 # words of one side times the other's: past it a diff is by line
_COMPOUND = re.compile(r"[\w\u0300-\u036f]+(?:-[\w\u0300-\u036f]+)*")
_BETWEEN = re.compile(r"[\s'’-]*")            # within a word, or between two
_TOKEN = re.compile(r"\s+|[\w\u0300-\u036f]+|[^\w\s]")
_SENTENCE_END = re.compile(r"""([^\s.!?…]{0,12})(?<![.!?…])([.!?…]+)(?:[)\]"'»”’*_~`]|\[\^[^\]\s]{1,60}\])*\s+""")
_OPENERS = "«“‘\"'([*_~`"
_SHORTENED = frozenset("art avv cap cfr dott dr es fig ing mr mrs ms nr pag pagg prof sig sigg st tab vol vs".split())


def _sentence_starts(text: str) -> set[int]:
    """Where a line or a sentence starts. A full stop after an initial or a shortened word ends none, nor does any sign
    that a small letter follows."""
    starts = {0} | {m.end() for m in re.finditer(r"\n\s*", text)}
    for m in _SENTENCE_END.finditer(text):
        word, last = ("".join(c for c in w if c.isalpha()).lower() for w in (m[1], re.split("['’]", m[1])[-1]))
        if m[2] == "." and (last in _SHORTENED or re.fullmatch("[a-z]", word)):             # "l'art. 12"
            continue
        at = m.end()
        while at < len(text) and text[at] in _OPENERS:
            at += 1
        if not text[at:at + 1].islower():
            starts.add(m.end())
    return starts


def _counted(pieces: list[tuple[str, str]]) -> tuple[int, int, int, int]:
    """How many words stay, went and came, and in how many places, with words kept between them. Words joined by hyphens
    are one, and one that changed in part has changed."""
    counts = [len(_COMPOUND.findall(text)) for _, text in pieces]
    kept, words, changed = 0, {"-": 0, "+": 0}, set()
    for side in "+-":                                    # the text after, then the text before
        found: list[list[int]] = []
        hyphen, before = False, None                     # before: the word just before
        for i, (op, text) in enumerate(pieces):
            if op not in ("=", side):
                continue
            if counts[i]:
                if not hyphen:
                    found.append([])
                found[-1].append(i)
                hyphen = False
            else:
                hyphen = text == "-" and not hyphen and bool(found) and before is not None
            before = i if counts[i] else None
        for word in found:
            n = sum(counts[i] - 1 for i in word) + 1
            if any(pieces[i][0] == side for i in word):
                words[side] += n
                changed.update(word)
            elif side == "-" and not changed.intersection(word):
                kept += n
    places, inside = 0, False
    for i, (op, _) in enumerate(pieces):
        if counts[i]:
            change = op != "=" or i in changed
            places += change and not inside
            inside = change
    return kept, words["-"], words["+"], places


def _replaced(pieces: list[tuple[str, str]]) -> bool:
    kept, gone, came, _ = _counted(pieces)
    return bool(gone and came) and kept * 4 < kept + min(gone, came)


def _changed_little(pieces: list[tuple[str, str]]) -> bool:
    _, gone, came, places = _counted(pieces)
    return gone <= 2 and came <= 2 or not (gone and came) and places == 1


def _side(op: str, some: list[tuple[str, str]]) -> str:
    return "".join(t for o, t in some if o in ("=", op))


def _joined(pieces: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Changes with only a space, an apostrophe or a hyphen kept between them as one: what went, then what came, never
    in turns."""
    out: list[tuple[str, str]] = []
    run: list[tuple[str, str]] = []

    def close() -> None:
        end = len(run)
        while end and run[end - 1][0] == "=":
            end -= 1
        changes = run[:end]
        out.extend([("-", _side("-", changes)), ("+", _side("+", changes))]
                   if {"-", "+"} <= {op for op, _ in changes} else changes)
        out.extend(run[end:])
        run.clear()
    for op, text in pieces:
        if op != "=" or run and _BETWEEN.fullmatch(text):
            run.append((op, text))
        else:
            close()
            out.append((op, text))
    close()
    return out


def _by_sentence(pieces: list[tuple[str, str]], words: bool = True) -> list[tuple[str, str]]:
    """Words are marked one by one only in a sentence that changed little: at most two went and two came, or some only
    came, or only went, in one place. Any other changed sentence is shown whole, as it was and then as it is; and so is
    the whole text, when fewer than a quarter of its words stay. The editor (Editor/src/word-diff.js) and the apps
    (WordDiff.swift) have the same rule, held together by Editor/cases/word-diff.json. `words`: the
    pieces are words, not lines of a text too long for that."""
    groups: list[list[tuple[str, str]]] = [[]]
    sides: list[tuple[list[list[str]], list[list[str]]]] = [([], [])]      # each group's sentences, before and after
    whole = _replaced(pieces)
    if whole:
        groups = [pieces]
    else:
        # A sentence of one version stands against one of the other where both start at once; one that was split or
        # joined stands with its parts.
        before, after = _sentence_starts(_side("-", pieces)), _sentence_starts(_side("+", pieces))
        i = j = 0
        for op, text in pieces:
            if i in before and j in after and groups[-1]:
                groups.append([])
                sides.append(([], []))
            groups[-1].append((op, text))
            for sign, at, starts, some in (("-", i, before, sides[-1][0]), ("+", j, after, sides[-1][1])):
                if op in ("=", sign):
                    if not some or at in starts:
                        some.append([])
                    some[-1].append(text)
            i += len(text) * (op != "+")
            j += len(text) * (op != "-")
    out: list[tuple[str, str]] = []
    for group, (was, now) in zip(groups, sides):
        # As many sentences on both sides, though the words kept do not meet where they start: each against its own.
        if words and len(was) == len(now) > 1:
            out += [part for a, b in zip(was, now) for part in word_diff("".join(a), "".join(b))]
            continue
        if not whole and _changed_little(group):
            out += _joined(group)
            continue
        gone, came = _side("-", group), _side("+", group)
        space = gone[len(gone.rstrip()):]
        if not space or space != came[len(came.rstrip()):]:
            space = ""
        out += [("-", gone.removesuffix(space)), ("+", came.removesuffix(space)), ("=", space)]
    return out


def _steps(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    """The longest text both have, and what goes before what comes between: the editor's own alignment."""
    if not a or not b:
        return [("-", t) for t in a] + [("+", t) for t in b]
    longest = [array.array("I", [0]) * (len(b) + 1)]
    for token in reversed(a):
        below, row = longest[-1], array.array("I", [0]) * (len(b) + 1)
        best = 0
        for j in range(len(b) - 1, -1, -1):
            if token == b[j]:
                best = below[j + 1] + 1
            elif below[j] > best:
                best = below[j]
            row[j] = best
        longest.append(row)
    longest.reverse()
    out, i, j = [], 0, 0
    while i < len(a) or j < len(b):
        if i < len(a) and j < len(b) and a[i] == b[j]:
            out.append(("=", a[i]))
            i, j = i + 1, j + 1
        elif j == len(b) or i < len(a) and longest[i + 1][j] >= longest[i][j + 1]:
            out.append(("-", a[i]))
            i += 1
        else:
            out.append(("+", b[j]))
            j += 1
    return out


@functools.lru_cache(maxsize=512)
def word_diff(old: str, new: str) -> tuple[tuple[str, str], ...]:
    """((op, text), …): op "=" kept, "-" only in old, "+" only in new; by word where a sentence changed
    little, else by sentence, so every client shows the same."""
    a, b = (_TOKEN.findall(t) for t in (old, new))
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    start, stop = a[:head], a[len(a) - tail:]
    a, b = a[head:len(a) - tail], b[head:len(b) - tail]
    words = len(a) * len(b) <= _WORDS
    if not words:
        a, b = "".join(a).splitlines(keepends=True), "".join(b).splitlines(keepends=True)
        if len(a) * len(b) > _WORDS:
            a, b = ["".join(a)], ["".join(b)]
    pieces = [("=", t) for t in start] + _steps(a, b) + [("=", t) for t in stop]
    return tuple((op, "".join(t for _, t in some))
                 for op, some in itertools.groupby((p for p in _by_sentence(pieces, words) if p[1]), key=lambda p: p[0]))


def shown_suggestions(post: dict, text: str | None) -> list[dict]:
    """A post's suggestions as a client shows them: `n` names one, `applies`: it can be accepted on `text` as it is."""
    return [{"n": n, "state": s["state"], "old": s["old"], "new": s["new"], "diff": word_diff(s["old"], s["new"]),
             "applies": s["state"] == "open" and text is not None and _place(text, s) is not None}
            for n, s in enumerate(post.get("suggestions") or [])]


def _chosen(store: dict, doc: str, items: list) -> list[tuple[str, dict, dict]]:
    """[(thread id, post, suggestion)] for [{pid, n}], all of them on `doc`."""
    if not isinstance(items, list) or not items or len(items) > 200:
        raise Refused("name the suggestions: [{pid, n}]")
    out = []
    for item in items:
        if not isinstance(item, dict) or type(item.get("n")) is not int:
            raise Refused("name the suggestions: [{pid, n}]")
        tid, thread, post = _find(store, item.get("pid"))
        made = post.get("suggestions") or []
        if thread["doc"] != doc or not 0 <= item["n"] < len(made):
            raise Refused("no such suggestion")
        if all(made[item["n"]] is not s for _, _, s in out):
            out.append((tid, post, made[item["n"]]))
    return out


def accepted_text(name: str, doc: str, items: list, text: str) -> str:
    """`text` with the open ones among these suggestions applied; Refused when one cannot be."""
    doc = _rel(doc)
    places = []
    with _store(name) as store:
        for tid, _, one in _chosen(store, doc, items):
            if one["state"] == "accepted":           # a retry of what went through
                continue
            if one["state"] != "open":
                raise Refused(f"the suggestion in {tid} was rejected")
            if (place := _place(text, one)) is None:
                raise Refused(f"the text the suggestion in {tid} is on has changed")
            places.append((*place, tid))
    places.sort()
    for (_, end, _, _), (start, _, _, tid) in zip(places, places[1:]):
        if start < end:
            raise Refused(f"the suggestion in {tid} overlaps another: accept one at a time")
    for start, end, new, _ in reversed(places):     # every place is in the text as it was: from the end, none moves
        text = text[:start] + new + text[end:]
    return text


def decision_lock(name: str, doc: str):
    """Serialize decisions from the operator and the broker on the same document."""
    _path(name)
    return core.config_lock(core.SUP_DIR / "web" / "suggestions" / name / docs._rel(doc))


def _resolve_decided(thread: dict) -> None:
    if not any(s["state"] == "open" for p in thread["posts"] for s in p.get("suggestions") or []):
        thread["state"] = "resolved"


def decide(name: str, doc: str, items: list, state: str) -> list[str]:
    """Mark these suggestions accepted or rejected, resolve a thread left with none open, and tell the instance with the
    operator's next message. The threads they are in."""
    if state not in ("accepted", "rejected"):
        raise Refused("a suggestion is accepted or rejected")
    doc = _rel(doc)
    with _store(name, True) as store:
        chosen = _chosen(store, doc, items)
        if any(one["state"] not in ("open", state) for _, _, one in chosen):
            raise Refused("this suggestion was already decided")
        done: dict[tuple[str, str], list[str]] = {}
        for tid, post, one in chosen:
            if one["state"] == "open":
                one["state"] = state
                whose = "their own" if post["by"] == "operator" else "your"
                done.setdefault((tid, whose), []).append(prompt_text.one_line(one["new"][:200] or one["old"][:200]))
        for (tid, whose), texts in done.items():
            _resolve_decided(store["threads"][tid])
            said = "it is in the file now" if state == "accepted" else "the file is unchanged"
            store["notices"].append(f"[The operator {state} {whose} suggestion in {tid} on {where(doc)} ({said}): "
                                    + "; ".join(texts) + "]")
        return list(dict.fromkeys(tid for tid, _, _ in chosen))


def _post(pid: str, text: str, by: str, turn: str | None = None) -> dict:
    post = {"pid": pid, "by": by, "text": text, "ts": datetime.now().isoformat(timespec="seconds"), "sent": None}
    if turn is not None:
        post["turn"] = turn
    return post


def _new(store: dict, pid: str, doc: str, anchor: dict | None, sha: str, text: str, by: str,
         turn: str | None = None) -> str:
    tid = f"c{store['next']}"
    store["next"] += 1
    post = _post(pid, text, by, turn)
    store["threads"][tid] = {"doc": doc, "by": by, "state": "open", "sha": sha, "anchor": anchor,
                             "created": post["ts"], "posts": [post], "unsectioned": []}
    return tid


def add_thread(name: str, pid: str, doc: str, anchor: dict | None, sha: str, text: str,
               by: str = "operator") -> str:
    """Create a thread, or return the thread already holding this post id."""
    _id(pid, PID, "post id")
    with _store(name, True) as store:
        for tid, thread in store["threads"].items():
            if any(p["pid"] == pid for p in thread["posts"]):
                return tid
        doc = _rel(doc)
        if (not is_artifact(doc) and isinstance(anchor, dict) and "start" not in anchor
                and isinstance(anchor.get("exact"), str)):
            try:
                document, _ = docs.read(name, doc)
            except (docs.Refused, OSError) as e:
                raise Refused(str(e)) from None
            prefix = anchor.get("prefix")
            anchor = {**anchor, "start": _start_in(document or "", anchor["exact"],
                                                   prefix if isinstance(prefix, str) else "")}
        anchor = _anchor(anchor, doc)
        _text(text)
        if is_artifact(doc):
            from . import artifacts
            if artifacts.summary(name, ARTIFACT.fullmatch(doc)[1]) is None:      # a page still open elsewhere
                raise Refused(f"{doc} is not there (any more)")
        return _new(store, pid, doc, anchor, sha, text, by)


def add_suggestions(name: str, doc: str, sha: str, items: list, by: str = "operator") -> list[str]:
    """Create one unsent thread per suggestion after validating the whole batch."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_OPERATOR_SUGGESTIONS:
        raise Refused(f"send 1 to {MAX_OPERATOR_SUGGESTIONS} suggestions")
    try:
        doc = docs._rel(doc)
        path = docs._path(name, doc)
        with core.config_lock(path), _store(name, True) as store:
            text, current_sha = docs.read(name, doc)
            if sha != current_sha:
                raise Stale("the document changed: reload")
            if text is None:
                raise Refused(f"{where(doc)} is not there (any more)")
            tids = []
            for item in items:
                if not isinstance(item, dict):
                    raise Refused("invalid suggestion")
                old, new = item.get("old"), item.get("new")
                if not isinstance(old, str) or not isinstance(new, str):
                    raise Refused("suggestion old and new must be strings")
                one = _suggestion_text(old, new)
                if isinstance(one, str):
                    raise Refused(one)
                if _place(text, one) is None:
                    raise Refused("the old text must occur exactly once in the document")
                new.encode("utf-8")
                raw = item.get("anchor")
                if isinstance(raw, dict) and "start" not in raw and isinstance(raw.get("exact"), str):
                    # An editor knows the passage's words, not where they start in the rendered text: found here.
                    raw = {**raw, "start": _start_in(text, raw["exact"], raw.get("prefix") or "")}
                anchor = _anchor(raw, doc)
                tid = _new(store, "p-" + secrets.token_hex(8), doc, anchor, sha, "Suggested edit", by)
                store["threads"][tid]["posts"][0]["suggestions"] = [one]
                tids.append(tid)
            return tids
    except UnicodeEncodeError:
        raise Refused("the suggestion cuts a character in half") from None
    except (docs.Refused, OSError) as e:
        raise Refused(str(e)) from None


def decide_operator_suggestion(name: str, doc: str, tid: str, n: int, decision: str, note: str = "") -> str:
    """Apply an instance's decision to an open suggestion by the operator."""
    if decision not in ("accept", "reject"):
        raise Refused("decision must be accept or reject")
    if not isinstance(note, str):
        raise Refused("note must be text")
    said = decision.capitalize() + "ed" + (f": {note}" if note else ".")
    _text(said)
    said.encode("utf-8")
    from . import doc_history, doc_lead
    doc = docs._rel(doc)
    path = docs._path(name, doc)
    with decision_lock(name, doc), doc_lead.deciding(name, doc) as take, core.config_lock(path), _store(name, True) as store:
        text, _ = docs.read(name, doc)
        if text is None:
            raise Refused(f"{where(doc)} is not there (any more)")
        thread = _thread(store, tid)
        if thread["doc"] != doc:
            raise Refused("no such suggestion on this document")
        # Operator suggestions are each on the first post of their own thread.
        post = thread["posts"][0]
        made = post.get("suggestions") or []
        if post["by"] != "operator" or type(n) is not int or not 0 <= n < len(made):
            raise Refused("no such operator suggestion")
        one = made[n]
        if one["state"] != "open":
            raise Refused("this suggestion was already decided")
        key = f"{post['pid']}/{n}"                       # killed once it was in the document: the answer is known
        if any(key in r.get("took", ()) for r in doc_history.rows(name, doc)):
            if decision != "accept":
                raise Refused("this suggestion was already accepted")
        elif decision == "accept":
            if (place := _place(text, one)) is None:
                raise Refused(f"the text the suggestion in {tid} is on has changed")
            start, end, new = place
            changed = text[:start] + new + text[end:]
            if changed != text:
                data = changed.encode()
                if len(data) > docs.MAX_BYTES:
                    raise Refused(f"{where(doc)} would exceed {docs.MAX_BYTES} bytes")
                if take:                              # the archive's version counts: it is in it at once
                    def change(t: str) -> str | None:
                        at = _place(t, one)
                        return at and t[:at[0]] + at[2] + t[at[1]:]
                    take(change, key)
                else:
                    core.safe_write_bytes(core.instance_root(name), where(doc), data)
        one["state"] = decision + "ed"
        ref = f"suggestion:{tid}"
        if not delivered(post):
            post["seen"] = ref
        thread["posts"].append(_post("p-" + secrets.token_hex(8), said, name, ref))
        _resolve_decided(thread)
    if take:
        doc_history.follow_comments(name, doc)
    return said


def reply(name: str, pid: str, thread: str, text: str, by: str) -> str:
    """Append an unsent post; retries do not append again."""
    _id(pid, PID, "post id")
    _id(thread, THREAD, "thread id")
    with _store(name, True) as store:
        for tid, item in store["threads"].items():
            if any(p["pid"] == pid for p in item["posts"]):
                return tid
        item = _thread(store, thread)
        _text(text)
        item["posts"].append(_post(pid, text, by))
        return thread


def delivered(post: dict) -> bool:
    """The instance has it in its transcript: sent as a message, written by it, or answered by it from the copy."""
    return bool(post.get("sent") or post.get("turn") or post.get("seen"))


def _unsent(post: dict) -> None:
    if post.get("seen"):
        raise Refused("this comment was already answered; reply with a correction")
    if delivered(post):
        raise Refused("a sent post cannot be edited or deleted; reply with a correction")


def edit(name: str, pid: str, text: str) -> None:
    _text(text)
    with _store(name, True) as store:
        _, _, post = _find(store, pid)
        _unsent(post)
        post["text"] = text


def delete(name: str, pid: str) -> None:
    with _store(name, True) as store:
        tid, thread, post = _find(store, pid)
        _unsent(post)
        thread["posts"].remove(post)
        store.setdefault("gone", []).append(pid)             # for the archive: absence alone proves nothing
        if not thread["posts"]:
            del store["threads"][tid]


def mark_sent(name: str, pid: str, ref: str) -> None:
    if not isinstance(ref, str) or not ref.strip():
        raise Refused("a sent post needs a chat turn reference")
    with _store(name, True) as store:
        _, _, post = _find(store, pid)
        if not delivered(post):
            post["sent"] = ref


def set_state(name: str, thread: str, state: str) -> None:
    if state not in ("open", "resolved"):
        raise Refused("state must be open or resolved")
    with _store(name, True) as store:
        item = _thread(store, thread)
        if item["state"] != state:
            item["state"] = state
            verb = "resolved" if state == "resolved" else "reopened"
            store["notices"].append(f"[The operator {verb} {thread} on {where(item['doc'])}]")


def close_threads(name: str, doc: str) -> int:
    """Resolve the document's open threads without queueing notices."""
    doc = _rel(doc)
    changed = 0
    with _store(name, True) as store:
        for item in store["threads"].values():
            if item["doc"] == doc and item["state"] == "open":
                item["state"] = "resolved"
                changed += 1
    if changed:
        sync_copy(name, doc)
    return changed


# -- where a passage is now --------------------------------------------------------------------------------------------
def _followed(thread: dict, rows: list[dict], page, diff) -> dict:
    """The thread's place in the last of these versions."""
    anchor, old = thread["anchor"], _stored(thread) or {}
    made = next((i for i in reversed(range(len(rows))) if rows[i]["sha"] == thread["sha"]), None)
    at, first = None, next((i for i, row in enumerate(rows) if _at(old, row)), None)
    if first is not None and (old["how"] == "unread" or made is not None and made > first
                              or old.get("page") != _digest(page(rows[first]["sha"]))):
        first = None      # its own version came back since, or it was drawn otherwise by a former release
    known = first is not None
    if known and old["how"]:
        at, then = comment_place.Span(old["how"], old["a"], old["b"]), page(rows[first]["sha"])
        if not 0 <= at.a <= at.b <= len(then.tokens) or \
                comment_place.shown(then, at, anchor)["exact"] != old["exact"]:
            at, first, known = None, None, False      # damaged: worked out again
    if not known:
        if made is not None:
            first, at = made, comment_place.find(page(rows[made]["sha"]), anchor)
        if at is None:                                # not kept any more: the first version that still held the words
            for i in range(made or 0, len(rows)):
                if at := comment_place.find(page(rows[i]["sha"]), anchor, own=False):
                    first = i
                    break
        first = len(rows) - 1 if first is None else first
    shas = [rows[i]["sha"] for i in range(first, len(rows))]
    known = known or at is not None
    at = comment_place.follow(at, [page(sha) for sha in shas], anchor, diff)
    now = page(shas[-1])
    if not known and (at := comment_place.find(now, anchor)):
        at, known = at._replace(how="near"), True     # as a part of a word: the client would show it as certain
    place = {"sha": shas[-1], "id": rows[-1]["id"], "page": _digest(now)}
    if not known:                                     # never read in a version kept: the client's own search decides
        return {**place, "how": "unread"}
    return {**place, "how": at.how if at else None,
            **({"a": at.a, "b": at.b, **comment_place.shown(now, at, anchor)} if at else {})}


def _stored(thread: dict) -> dict | None:
    """The stored place, None when there is none or it is damaged: it is then worked out again."""
    place = thread.get("place")
    if not isinstance(place, dict) or not isinstance(place.get("sha"), str) or not isinstance(place.get("id"), int) \
            or not isinstance(place.get("page"), str) or "how" not in place:
        return None
    if place["how"] in (None, "unread"):
        return place
    if place["how"] not in comment_place.HOWS or not all(isinstance(place.get(k), int) for k in ("a", "b", "start")) \
            or not all(isinstance(place.get(k), str) for k in ("exact", "prefix", "suffix")
                       + (("before", "after") if place["how"] == "removed" else ())):
        return None
    return place


def _at(place: dict | None, row: dict) -> bool:
    """Whether a place is the one in this version. Its text alone does not tell: it can come back later."""
    return bool(place) and place.get("id") == row["id"] and place["sha"] == row["sha"]


def _digest(page) -> str:
    import hashlib
    return hashlib.sha256(page.text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def placed(name: str, doc: str) -> bool:
    """Whether a document has comments on a passage."""
    return bool(_anchored(name, doc))


def _anchored(name: str, doc: str) -> list[dict]:
    """The threads on a passage of a document. Without the lock, since a save asks: the file is replaced whole."""
    try:
        store = json.loads(_path(name).read_text())
    except FileNotFoundError:
        return []
    return [t for t in store["threads"].values() if t["doc"] == doc and t.get("anchor")]


def follow(name: str, doc: str) -> None:
    """Bring the places on a document to its last recorded version, and its copy of the comments with them. Then the
    versions doc_history kept for this can go."""
    from . import doc_history
    for _ in range(3):                                # again when a save and a reader followed at the same moment
        if _follow(name, doc):
            break
    rows = doc_history.rows(name, _rel(doc))
    # Not while one is behind: its versions could not be read this time, or it was made in the meantime
    if rows and rows[-1]["sha"] != "none" and all(_at(_stored(t), rows[-1]) for t in _anchored(name, _rel(doc))):
        doc_history.trim(name, _rel(doc), rows[-1]["id"])


def _follow(name: str, doc: str) -> bool:
    """False when another follower wrote some of the places meanwhile, perhaps for an older version."""
    from . import doc_history
    doc = _rel(doc)
    if is_artifact(doc):
        return True
    with _store(name) as store:
        items = {tid: t for tid, t in store["threads"].items() if t["doc"] == doc and t.get("anchor")}
    if not items:
        return True
    rows = doc_history.rows(name, doc)                # after the places, or a newer one could be taken back to these
    if rows and rows[-1]["sha"] == "none":            # deleted: the copy tells no place in it
        sync_copy(name, doc)
        return True
    rows = [r for r in rows if r["sha"] != "none"]
    if not rows:
        return True
    pages, diffs = {}, {}

    def page(sha: str):
        if sha not in pages:
            pages[sha] = comment_place.page(doc_history.text(name, doc, sha))
        return pages[sha]

    def diff(old, new):
        key = (id(old), id(new))                      # both are kept in `pages`
        if key not in diffs:
            diffs[key] = comment_place.compare(old, new)
        return diffs[key]
    found = {}
    for tid, thread in items.items():
        if _at(_stored(thread), rows[-1]):
            continue
        try:
            found[tid] = _followed(thread, rows, page, diff)
        except Exception as e:                        # noqa: BLE001: one thread stored wrong never costs the others
            core.log(f"{name}: could not follow {tid} on {doc}: {type(e).__name__}: {e}")
    # `copy`: the instance's copy does not tell this place yet, also when writing it failed the last time
    late = {tid for tid, t in items.items() if (_stored(t) or {}).get("copy") is False}
    alone = True
    if found:
        with _store(name, True) as store:
            for tid, place in found.items():
                thread = store["threads"].get(tid)
                if thread is None:
                    continue
                if thread.get("place") != items[tid].get("place"):
                    alone = False
                    continue
                before = _place_said(thread)
                thread["place"] = place
                if tid in late or _place_said(thread) != before:
                    place["copy"] = False
                    late.add(tid)
    if late:
        sync_copy(name, doc)
        with _store(name, True) as store:
            for tid in late:
                place = _stored(store["threads"].get(tid) or {}) or {}
                if place == (found.get(tid) or items[tid].get("place")):
                    place.pop("copy", None)
    return alone


def _follow_for(name: str, doc: str, seconds: float) -> None:
    """Follow, but keep the caller no longer than this: the first time, old comments go through every version kept. It
    goes on after that, and until it is done the comments are shown as if they had no place."""
    def run() -> None:
        try:
            follow(name, doc)
        except (Exception, SystemExit) as e:          # noqa: BLE001
            core.log(f"{name}: could not follow the comments on {doc}: {type(e).__name__}: {e}")
        finally:
            with _following_lock:
                _following.pop((name, doc), None)
    until = time.monotonic() + seconds
    while True:
        with _following_lock:
            thread, mine = _following.get((name, doc)), False
            if thread is None:
                thread = _following[name, doc] = threading.Thread(target=run, daemon=True)
                mine = True
                try:
                    thread.start()
                except BaseException:                 # or the document would wait for it for ever
                    del _following[name, doc]
                    raise
        thread.join(max(0.0, until - time.monotonic()))
        if mine or thread.is_alive():                 # another's can have begun before the version this caller recorded
            return


def follow_soon(name: str, doc: str) -> None:
    """After a version was recorded. In the background past a moment; what is not done when this process ends is done
    by the next that shows or tells the comments."""
    doc = _rel(doc)
    if not is_artifact(doc) and placed(name, doc):
        _follow_for(name, doc, FOLLOW_SAVE_S)


def settle(name: str, doc: str) -> str:
    """Before places are shown or told: record the document as it is and follow it there. Its version, "" when it could
    not be read. Never fails its caller: a thread whose place is not at that version is shown without one."""
    from . import doc_history
    sha = ""
    try:
        doc = _rel(doc)
        if is_artifact(doc):                          # its places come from the app that shows it (page_places)
            from . import artifacts
            return (artifacts.summary(name, ARTIFACT.fullmatch(doc)[1]) or {}).get("version", "")
        _, sha = docs.read(name, doc)
        if sha != "none":
            doc_history.observe(name, {doc: sha})
            _follow_for(name, doc, FOLLOW_WAIT_S)
    except (Exception, SystemExit) as e:              # noqa: BLE001
        core.log(f"{name}: could not follow the comments on {doc}: {type(e).__name__}: {e}")
    return sha


def shown_place(thread: dict, sha: str) -> dict:
    """{"place": …} for a client that shows the version `sha`, null when the versions do not tell where the passage is;
    {} when it is the version the comment was made on, which the client's own search knows best, when the thread was not
    followed to it, or when its words were in none that is kept."""
    place = _stored(thread)
    if is_artifact(thread["doc"]):
        # A page's text also depends on what it shows of itself, so its own version is no exception
        from . import page_places
        return {"place": client_place(place)} if page_places.on_text(thread) and place and place["sha"] == sha else {}
    if not thread.get("anchor") or not place or place["sha"] != sha or sha == thread["sha"] or place["how"] == "unread":
        return {}
    return {"place": client_place(place)}


def client_place(place: dict) -> dict | None:
    return {k: place[k] for k in ("how", "exact", "prefix", "suffix", "start")} if place["how"] else None


def shown_threads(name: str, doc: str, sha: str) -> list[dict]:
    """A document's threads for a page that shows its version `sha`, each with its place there (shown_place)."""
    settle(name, doc)
    return [{**{k: v for k, v in t.items() if k not in ("place", "base")}, **shown_place(t, sha)} for t in threads(name, doc)]


def _place_said(thread: dict) -> str:
    """What the instance is told of a passage whose words changed; empty when they are still there."""
    place, line = _stored(thread), prompt_text.one_line
    if not thread.get("anchor") or not place or place["how"] in ("same", "unread") or place["sha"] == thread["sha"]:
        return ""
    if is_artifact(thread["doc"]):                    # an edit and another view of the page look the same (page_places)
        if place["how"] is None:
            return ("That text could not be recognised for certain on the page as it was last shown, and its place is not "
                    "known.")
        return ("The page as it was last shown did not have that text in its place: it was edited, or the page showed "
                f"something else then. The place is only approximate, near {line(place['exact'])}: check it before you "
                "rely on it.")
    if place["how"] is None:
        return "That text could not be found again, and the versions kept do not tell where it was."
    if place["how"] == "rewritten":
        return f"That text changed since. In its place there is now {line(place['exact'])}."
    if place["how"] == "removed":
        sides = [f"{word} {line(place[k])}" for word, k in (("after", "before"), ("before", "after")) if place[k]]
        return f"That text was removed since. It was {' and '.join(sides)}."
    return ("That text or the text around it changed since. Its place is only approximate, near "
            f"{line(place['exact'])}: check it before you rely on it.")


def take_notices(name: str) -> list[str]:
    with _store(name, True) as store:
        notices = store["notices"]
        store["notices"] = []
        return notices


def put_back_notices(name: str, notices: list[str]) -> None:
    with _store(name, True) as store:
        store["notices"] = list(notices) + store["notices"]


def stored(name: str) -> tuple[int, dict[str, dict[str, dict]], set[str]] | None:
    """For the archive: (the number the next thread gets, every thread just as it is kept as {document: {thread id:
    thread}}, the ids of the deleted posts). Without the lock: the file is replaced whole. None
    when there is no file."""
    try:
        store = json.loads(_path(name).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise Refused(f"cannot read comments: {e}") from None
    out: dict[str, dict[str, dict]] = {}
    for tid, t in store["threads"].items():
        out.setdefault(t["doc"], {})[tid] = t
    return store["next"], out, set(store.get("gone", []))


def threads(name: str, doc: str | None = None) -> list[dict]:
    """Open threads first, then resolved; creation order within each group."""
    doc = _rel(doc) if doc is not None else None
    with _store(name) as store:
        items = [{"id": tid, **{k: v for k, v in t.items() if k != "source"}}
                 for tid, t in store["threads"].items() if doc is None or t["doc"] == doc]
    rendered = {}
    for item in items:
        target, anchor = item["doc"], item.get("anchor")
        if not anchor or "[^" not in anchor["exact"] or is_artifact(target):
            continue
        from . import web_md
        if target not in rendered:
            try:
                source = docs.read(name, target)[0] or ""
            except (docs.Refused, OSError, SystemExit):
                source = ""
            noted = web_md._noted(source)
            refs = web_md._scan_footnotes(web_md._footnote_lines(source))[1] if noted else []
            rendered[target] = ("\n".join(web_md.plain_lines(source)) if noted else "", noted, refs)
        text, noted, refs = rendered[target]
        if not noted or anchor["exact"] in text:
            continue
        repaired = {**anchor}
        for key in ("exact", "prefix", "suffix"):
            value = anchor[key]
            repaired[key] = web_md._replace_spans(
                value, ((start, end, "") for start, end, label in web_md._inline_footnotes(value)
                        if label.casefold() in noted))
        if repaired["exact"] and repaired["exact"] in text:
            # `start` picks among equal matches: near enough without the references before it.
            before = sum(end - start for start, end, label in refs
                         if end <= anchor["start"] and label.casefold() in noted)
            item["anchor"] = {**repaired, "start": anchor["start"] - before}
    return sorted(items, key=lambda t: (t["state"] != "open", int(t["id"][1:])))


def waiting(name: str, exclude: str = "") -> str:
    """One line for the operator's next message: the open threads holding a comment of theirs not sent as a message
    (`exclude`: the post this very message carries), so "review my comments" finds them. Empty when there is none."""
    with _store(name) as store:
        found: dict[str, list[str]] = {}
        for tid, t in store["threads"].items():
            if t["state"] == "open" and any(p["by"] == "operator" and not delivered(p) and p["pid"] != exclude
                                            for p in t["posts"]):
                found.setdefault(t["doc"], []).append(tid)
    if not found:
        return ""
    listed = "; ".join(f"{where(doc)} ({', '.join(sorted(ids, key=lambda i: int(i[1:])))}) in {copy_path(doc)}"
                       for doc, ids in sorted(found.items()))
    return (f"[Open comments the operator left on documents or artifacts without sending them: {listed}. Answer one "
            'in your final reply under a line "### c<n>" when you take it up.]')


def revisions(name: str) -> dict[str, str]:
    """{doc: a digest of its threads}: it moves whenever a post is added, edited, sent or answered or a thread's state
    changes, so an app showing an artifact reads its threads again only then (the artifact's own version does not move
    when the instance answers a comment on it)."""
    import hashlib
    by_doc: dict[str, list] = {}
    for t in threads(name):
        if is_artifact(t["doc"]):                     # each device that shows a page tells its places: not a change
            t = {k: v for k, v in t.items() if k not in ("place", "base")}
        by_doc.setdefault(t["doc"], []).append(t)
    return {doc: hashlib.sha256(json.dumps(items, sort_keys=True, default=str).encode()).hexdigest()[:16]
            for doc, items in by_doc.items()}


def open_counts(name: str) -> dict[str, int]:
    counts = {}
    for t in threads(name):
        if t["state"] == "open":
            counts[t["doc"]] = counts.get(t["doc"], 0) + 1
    return counts


def get_post(name: str, pid: str) -> dict:
    """A post with its owning thread id and document path, for sending it later."""
    with _store(name) as store:
        tid, thread, post = _find(store, pid)
        return {**post, "thread": tid, "doc": thread["doc"]}


def _quote(text: str) -> str:
    if "\n" not in text and "\r" not in text:
        return prompt_text.one_line(text)
    return "\n" + prompt_text.fenced(text) + "\n"


def _slide_target(anchor: dict | None) -> str:
    """Give the instance an editable path and object locator even when the displayed words differ from the file."""
    if not anchor or not anchor.keys() & {"slide", "el", "kind"}:
        return ""
    parts = []
    if sid := anchor.get("slide"):
        parts.append(f'slide "{sid}", file slides/{sid}.html')
    if kind := anchor.get("kind"):
        parts.append(f'kind "{kind}"')
    if el := anchor.get("el"):
        parts.append(f"element {_quote(el)}")
    return (", ".join(parts) + f", words {prompt_text.one_line(anchor['exact'])}. "
            "These are words the page showed and may differ from the source file.")


def _where_in_doc(name: str, doc: str, anchor: dict) -> str:
    """For an anchored comment on a document: whether its text is in the raw file, and which one when it is there
    more than once."""
    exact = anchor["exact"]
    try:
        raw, _ = docs.read(name, doc)
    except docs.Refused as e:
        raise Refused(str(e)) from None
    raw = raw or ""
    first = raw.find(exact)
    if first < 0:
        return "\n[This is the text as shown on screen, not a literal quote from the raw file.]"
    if raw.find(exact, first + 1) >= 0:
        # One line each, as JSON strings: a fenced block per neighbour read as two more quotes (seen 2026-10-20)
        return (f"\n[It occurs more than once; this one is between {prompt_text.one_line(anchor['prefix'])}"
                f" and {prompt_text.one_line(anchor['suffix'])}.]")
    return ""


def _around_now(anchor: dict, place: dict) -> dict:
    """The anchor with the text now around it."""
    return {**anchor, **{k: place[k] for k in ("exact", "prefix", "suffix")}}


def word_target(name: str, doc: str) -> str:
    """The real file behind a Word artifact's displayed text, if it still exists."""
    from . import artifacts
    if match := ARTIFACT.fullmatch(doc):
        try:
            file = artifacts.word_name(name, match[1])
        except (artifacts.Refused, OSError, SystemExit):
            return ""
        return f"the Word file {artifacts.DIR}/{match[1]}/{file}"
    return ""


def block(name: str, thread_id: str, pid: str, cycle: bool = False) -> str:
    """One comment's message, including the answer convention on every send. `cycle`: sent for the instance's next
    cycle (web_chat.send_comment_background), where it answers with send_message, not a chat reply."""
    sha = settle(name, get_post(name, pid)["doc"])
    with _store(name) as store:
        thread = _thread(store, thread_id)
        tid, _, post = _find(store, pid)
        if tid != thread_id:
            raise Refused("post belongs to another thread")
        prior = thread["posts"][:thread["posts"].index(post)]
    # Not what was true of a version before this one, or of a document since deleted
    moved = _place_said(thread) if sha and (_stored(thread) or {}).get("sha") == sha else ""
    who = "The operator" if post["by"] == "operator" else post["by"]
    word = word_target(name, thread["doc"])
    on = f"{word or where(thread['doc'])} ({tid})"
    slide = _slide_target(thread["anchor"])
    if prior:
        intro = f"[{who} replied on {on}:]"
        last = next((p for p in reversed(prior) if p.get("turn")), None)
        if last:
            intro += f"\n[Last answer:]\n{_quote(last['text'])}"
        if moved:
            intro += f"\n[The thread is on the text {prompt_text.one_line(thread['anchor']['exact'])}. {moved}]"
    elif thread["anchor"] is None:
        whole = ("the whole Word file" if word else
                 "the whole artifact (its page, index.html or index.md, and what it shows)"
                 if is_artifact(thread["doc"]) else "the whole document")
        intro = f"[{who} commented on {on}, on {whole}:]"
    elif slide:
        intro = f"[{who} commented on {on}:]"
    else:
        anchor = thread["anchor"]
        exact = anchor["exact"]
        intro = f"[{who} commented on {on}, on the text {prompt_text.one_line(exact)}:]"
        if word:
            intro += (f"\n[This is the text as shown from the Word file, between "
                      f"{prompt_text.one_line(anchor['prefix'])} and {prompt_text.one_line(anchor['suffix'])}.]")
        elif is_artifact(thread["doc"]):          # text as the page showed it (its data may have put it there)
            intro += (f"\n[This is text the page showed, between {prompt_text.one_line(anchor['prefix'])} "
                      f"and {prompt_text.one_line(anchor['suffix'])}: it may come from its data, not "
                      "from its page file as written.]")
            if moved:
                intro += f"\n[{moved}]"
        else:
            place = _stored(thread) or {}
            if place.get("sha") == sha and place["how"] == "same":
                anchor = _around_now(anchor, place)
            intro += f"\n[{moved}]" if moved else _where_in_doc(name, thread["doc"], anchor)
    if word and not prior:
        intro += "\n[The operator can download the Word file with the comments in it.]"
    if slide:
        intro += f"\n[{slide}]"
    body = "> " + post["text"] if "\n" not in post["text"] else _quote(post["text"])
    if post["by"] == "operator" and (suggestions := post.get("suggestions")):
        body += "\n\n" + "\n\n".join(_suggestion_fence(one) for one in suggestions)
        return f"{intro}\n{body}\n[{OPERATOR_SUGGESTIONS}]"
    if cycle:
        contract = (f'[Answer it with send_message to the operator, under a line "### {tid}" in your message. Open a '
                    'thread of your own with a line \'### comment on notes/docs/<doc>.md: "exact text from it"\' '
                    'followed by your comment.]')
    else:
        contract = (f'[Answer it in your final reply under a line "### {tid}". Open a thread of your own with a line '
                    '\'### comment on notes/docs/<doc>.md: "exact text from it"\' followed by your comment.]')
    if not is_artifact(thread["doc"]):
        contract += f"\n[{SUGGEST}]"
    return f"{intro}\n{body}\n{contract}"


def _sections(answer: str) -> list[tuple[str, str]]:
    """Level 1–3 headings delimit sections, except inside backtick or tilde fences."""
    sections = []
    heading = None
    body = []
    fence = None
    for line in answer.splitlines():
        run = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if run and run[1][0] == fence[0] and len(run[1]) >= len(fence) and not run[2].strip():
                fence = None
        elif run and (run[1][0] == "~" or "`" not in run[2]):
            fence = run[1]
        elif re.match(r"^ {0,3}#{1,3}(?:\s|$)", line):
            if heading is not None:
                sections.append((heading, "\n".join(body).strip()))
            heading, body = line.rstrip(), []
            continue
        if heading is not None:
            body.append(line)
    if heading is not None:
        sections.append((heading, "\n".join(body).strip()))
    return sections


def _attach(store: dict, name: str, tid: str, post: dict) -> None:
    """Take the suggestions out of the instance's new post on a document. One that could not be read, or cannot be
    accepted as the file is, is told to the instance: the operator would otherwise wait for it in vain."""
    doc = store["threads"][tid]["doc"]
    if is_artifact(doc):
        return
    text, found, wrong = take_suggestions(post["text"])
    if not found and not wrong:
        return
    if found:
        post["text"], post["suggestions"] = text, found
        try:
            raw = docs.read(name, doc)[0] or ""
        except docs.Refused:
            raw = ""
        for one in found:
            if _place(raw, one) is None:
                times = raw.count(one["old"])
                wrong.append(f"{prompt_text.one_line(one['old'][:200])} is in the file {times} times, not once"
                             if times else f"{prompt_text.one_line(one['old'][:200])} is not in the file word for word")
    if wrong:
        store["notices"].append(f"[The operator cannot accept a suggestion of yours in {tid} on {where(doc)}: "
                                + "; ".join(wrong) + "]")


def _before_opened(answer: str) -> str:
    """The answer without the sections that open threads of its own; all of it when there is nothing else."""
    out = answer
    for heading, body in _sections(answer):
        if heading.startswith("### comment on notes/docs/"):
            at = out.find(heading)
            after = out.find(body, at) + len(body) if body else at + len(heading)
            out = out[:at] + out[after:]
    return out.strip() or answer.strip()


def parse_answer(name: str, answer: str, sent_ids: list, started_by: str | None = None,
                 chat_turn_ref: str = "web-x#5") -> dict:
    """Attach sections to any open thread, once per turn: every open thread is in the instance's copy, sent or not.
    An operator post answered that way without having been sent is marked `seen`, which freezes it.

    sent_ids are only the threads this reply heard: only they receive unsectioned references or qualify for
    the started_by whole-answer fallback. The caller admits only normally completed replies.
    """
    from . import web_md
    result = {"answered": [], "opened": [], "unsectioned": []}
    sent = {i["id"] if isinstance(i, dict) else i for i in sent_ids}
    with _store(name, True) as store:
        eligible = {tid: t for tid, t in store["threads"].items() if t["state"] == "open"}
        found = {}
        for index, (heading, body) in enumerate(_sections(answer)):
            match = re.fullmatch(r"### (c[1-9][0-9]*)", heading)
            if match and match[1] in eligible:
                found.setdefault(match[1], body)
            opened = re.fullmatch(r'### comment on notes/docs/(.+\.md): "(.+)"', heading)
            if not opened:
                continue
            # The section ordinal identifies an instance-opened thread even if its state later changes.
            source = f"{chat_turn_ref}:{index}"
            if any(t.get("source") == source for t in store["threads"].values()):
                continue
            # The quote is the instance's Markdown; the page matches the anchor against the rendered text, so a quote
            # with **bold** or `code` in it never matched and showed as detached (W10, review 2026-10-24).
            try:
                doc = _rel(opened[1])
                text, sha = docs.read(name, doc)
                exact = web_md.plain(opened[2], page=True, source=text).strip()
                anchor = {"exact": exact, "prefix": "", "suffix": "", "start": 0}
                _anchor(anchor)
                _text(body)
            except (Refused, docs.Refused):
                continue
            tid = _new(store, "p-" + secrets.token_hex(8), doc, anchor, sha, body, name, chat_turn_ref)
            store["threads"][tid]["source"] = source
            _attach(store, name, tid, store["threads"][tid]["posts"][0])
            result["opened"].append({"id": tid, "doc": doc})
        if started_by in eligible and sent == {started_by} and started_by not in found:
            # a thread it opened in the same answer keeps its own section: its suggestion is not this thread's too
            found[started_by] = _before_opened(answer) if result["opened"] else answer.strip()
        for tid, thread in eligible.items():
            if (any(p.get("turn") == chat_turn_ref for p in thread["posts"])
                    or chat_turn_ref in thread["unsectioned"]):
                continue
            item = {"id": tid, "doc": thread["doc"]}
            if tid in found:
                for post in thread["posts"]:
                    if not delivered(post):
                        post["seen"] = chat_turn_ref
                thread["posts"].append(_post("p-" + secrets.token_hex(8), found[tid], name, chat_turn_ref))
                _attach(store, name, tid, thread["posts"][-1])
                result["answered"].append(item)
            elif tid in sent:
                thread["unsectioned"].append(chat_turn_ref)
                result["unsectioned"].append(item)
    return result


def _copy(items: list[dict], doc: str, there: bool = True) -> str:
    """`there`: the document still is, so that its comments have a place in it."""
    out = [f"# Comments on {where(doc)}"]
    if any(t["state"] == "open" for t in items):
        out.append('Every comment of an open thread is here, sent as a message or not. Answer one in your final chat '
                   'reply under a line "### c<n>".')
        if not is_artifact(doc):
            out.append(SUGGEST)
            if any(p["by"] == "operator" and any(s["state"] == "open" for s in p.get("suggestions") or [])
                   for t in items for p in t["posts"]):
                out.append(OPERATOR_SUGGESTIONS)
    for thread in items:
        # Resolved: only what reached the instance; a note left unsent on it is the operator's.
        posts = [p for p in thread["posts"] if thread["state"] == "open" or delivered(p)]
        if not posts:
            continue
        out.append(f"## {thread['id']} ({thread['state']})")
        if slide := _slide_target(thread["anchor"]):
            out.append(slide)
        else:
            out.append("On " + prompt_text.one_line(thread["anchor"]["exact"]) if thread["anchor"]
                       else "On the whole artifact." if is_artifact(doc) else "On the whole document.")
            if there and (moved := _place_said(thread)):
                out.append(moved)
        for post in posts:
            how = post.get("turn") or post.get("sent") or "not sent as a message"
            out.append(f"### {post['by']} · {post['ts']} · {how}\n\n{post['text']}".rstrip())
            for one in post.get("suggestions") or []:
                out.append(f"Suggestion, {one['state']}:\n\n" + _suggestion_fence(one))
        for ref in thread["unsectioned"]:
            out.append(f"Answered in the chat, without a section for {thread['id']}: {ref}")
    return "\n\n".join(out) + "\n"


def copy_text(name: str, doc: str) -> str:
    doc = _rel(doc)
    return _copy(threads(name, doc), doc, _there(name, doc))


def _there(name: str, doc: str) -> bool:
    try:
        return is_artifact(doc) or docs.read(name, doc)[0] is not None
    except (docs.Refused, OSError):
        return False


def sync_copy(name: str, doc: str) -> None:
    """Rebuild the copy under the store lock so concurrent syncs cannot restore an older snapshot."""
    doc = _rel(doc)
    with _store(name) as store:
        items = [{"id": tid, **t} for tid, t in store["threads"].items() if t["doc"] == doc]
        items.sort(key=lambda t: (t["state"] != "open", int(t["id"][1:])))
        try:
            root = core.instance_root(name)
            rel = copy_path(doc)
            path = core.contained(root, *Path(rel).parts)
            with core.config_lock(path):
                core.safe_write_bytes(root, rel, _copy(items, doc, _there(name, doc)).encode())
        except (core.UnsafePath, OSError) as e:
            raise Refused(f"{copy_path(doc)}: {e}") from None

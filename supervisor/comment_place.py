"""Where a comment's passage is now, after the document it is on was edited.

A comment stores the words it was made on. Once they are rewritten or removed they are not in the document any more, so
the place is followed through the versions doc_history keeps: from the one the comment was made on to the current one,
each compared with the next in the text the page shows. Nothing here reads or writes a file.

A place says how sure it is:
  same       the words are there, in the comment's own spot or moved whole
  rewritten  other words are there: the text right before and right after them survived
  removed    nothing is left there: the text before and after it now meet
  near       only the neighbourhood is known
and there is none (None) when the versions do not tell. A weaker answer is never given as a stronger one.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter
from difflib import SequenceMatcher
from functools import cache
from typing import NamedTuple

LONG = 5                           # words a passage needs to be known by its words alone, wherever it moved
ALIKE = 0.5                        # the share of words two paragraphs have in common to be one, edited
PAIRS = 4000                       # paragraphs of one side times the other's: past it a changed stretch is not paired
MATCHES = 400_000                  # equal words of both sides of a change: past it they are not compared (a save waits)
HITS = 5000                        # equal passages told apart, the nearest to where the comment was
BESIDE = 200                       # words beside a passage that say which of several equal ones it is
MAX_EXACT = 2000                   # as a comment's anchor
AROUND = 32
RANK = {"same": 4, "rewritten": 3, "removed": 2, "near": 1}
_TOKEN = re.compile(r"\w+|[^\w\s]")
_WIDE = re.compile("[\U00010000-\U0010ffff]")    # two UTF-16 units


class Page(NamedTuple):
    """A version as the page shows it: its lines with text, and the words and marks in them."""
    text: str
    tokens: list                   # (start, end) in text
    words: list                    # the tokens' text
    lines: list                    # (first token, past the last) of each line


class Span(NamedTuple):
    how: str
    a: int                         # tokens; a == b: the point a removed passage left
    b: int


class Block(NamedTuple):
    a: int
    b: int
    c: int
    d: int
    kept: bool                     # tokens [a, b) of the old page are [c, d) of the new one; else they were replaced


def page(markdown: str) -> Page:
    from . import web_md
    lines = [line.rstrip() for line in web_md.plain_lines(markdown)]
    lines = [line for line in lines if _TOKEN.search(line)]
    tokens, words, bounds, at = [], [], [], 0
    for line in lines:
        first = len(tokens)
        for m in _TOKEN.finditer(line):
            tokens.append((at + m.start(), at + m.end()))
            words.append(m[0])
        bounds.append((first, len(tokens)))
        at += len(line) + 1
    return Page("\n".join(lines), tokens, words, bounds)


def _hits(words: list, wanted: list) -> list[int]:
    if not wanted:
        return []
    n, first = len(wanted), wanted[0]
    return [i for i in range(len(words) - n + 1) if words[i] == first and words[i:i + n] == wanted]


def _wordy(words: list) -> int:
    return sum(1 for w in words if w[0].isalnum())


def _single(words: list, wanted: list) -> bool:
    """Whether a run of words is there exactly once."""
    n, head, found = len(wanted), wanted[:8], 0
    for i in range(len(words) - n + 1):
        if words[i] == head[0] and words[i:i + len(head)] == head and words[i:i + n] == wanted:
            found += 1
            if found > 1:
                return False
    return found == 1


def find(p: Page, anchor: dict) -> Span | None:
    """The anchor's passage in a page that holds its words. Equal passages are told apart by the text around them, then
    by the offset; when neither does, the first one is only `near`."""
    exact, prefix, suffix = anchor["exact"], anchor.get("prefix", ""), anchor.get("suffix", "")
    if not exact.strip():
        return None
    # Inside words too: a selection can begin or end there, and only its context says that it did
    pattern = r"\s+".join(map(re.escape, exact.split()))
    spans = [m.span(1) for m in re.finditer(f"(?=({pattern}))", p.text)]
    if not spans:                                     # drawn with other spaces, or its references were still text
        for wanted in (exact, re.sub(r"\[\^[^\]\s]+\]", "", exact)):
            wanted = _TOKEN.findall(wanted)
            if spans := [(p.tokens[i][0], p.tokens[i + len(wanted) - 1][1]) for i in _hits(p.words, wanted)]:
                break
    if not spans:
        return None
    if len(spans) == 1:
        return _cover(p, "same", *spans[0])
    wide, start = [m.start() for m in _WIDE.finditer(p.text)], anchor.get("start", 0)

    def off(s: tuple[int, int]) -> int:
        return abs(_utf16(wide, s[0]) - start)

    def fits(s: tuple[int, int]) -> bool:
        before = "".join(p.text[max(0, s[0] - 4 * AROUND):s[0]].split())
        after = "".join(p.text[s[1]:s[1] + 4 * AROUND].split())
        return before.endswith("".join(prefix.split())) and after.startswith("".join(suffix.split()))

    def whole(before: str, inner: str, after: str) -> bool:
        return not (re.search(r"\w\Z", before) and re.match(r"\w", inner)
                    or re.search(r"\w\Z", inner) and re.match(r"\w", after))
    if len(spans) > HITS:
        spans = sorted(sorted(spans, key=off)[:HITS])
    around = [s for s in spans if fits(s)] if prefix or suffix else []
    if len(around) == 1:
        return _cover(p, "same", *around[0])
    near = around
    if not around:                                    # at least a word is not taken for a part of one, nor a part for it
        kind = whole(prefix, exact, suffix)
        near = [s for s in spans if whole(p.text[max(0, s[0] - 1):s[0]], p.text[slice(*s)], p.text[s[1]:s[1] + 1]) == kind]
    if not near or not (around or start):
        return _cover(p, "near", *min(near or spans, key=off))
    near = sorted(near, key=off)
    sure = len(near) == 1 or off(near[0]) * 2 < off(near[1])
    return _cover(p, "same" if sure else "near", *near[0])


def _cover(p: Page, how: str, start: int, end: int) -> Span | None:
    """The words a stretch of text is in."""
    a = bisect_right(p.tokens, start, key=lambda t: t[1])
    b = bisect_left(p.tokens, end, key=lambda t: t[0])
    return Span(how, a, b) if a < b else None


def _utf16(wide: list[int], at: int) -> int:
    return at + bisect_left(wide, at)


def _alike(a: list, b: list) -> float:
    """The share of words two lines have in common, in any order: cheap, and enough to pair an edited paragraph."""
    a, b = [w.lower() for w in a if w[0].isalnum()], [w.lower() for w in b if w[0].isalnum()]
    return 2 * sum((Counter(a) & Counter(b)).values()) / (len(a) + len(b)) if a and b else 0.0


def _equal(a: list, b: list) -> list[tuple[int, int, int]]:
    """The runs both have, in order: (where in a, where in b, how many). When what differs repeats itself so much that
    comparing it would hold a save up, only what is equal at both ends."""
    head = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    most = min(len(a), len(b)) - head
    tail = next((i for i in range(most) if a[-1 - i] != b[-1 - i]), most)
    was, now = a[head:len(a) - tail], b[head:len(b) - tail]
    count, runs = Counter(was), [(0, 0, head)]
    if sum(n * count[x] for x, n in Counter(now).items()) <= MATCHES:
        runs += [(head + i, head + j, n)
                 for i, j, n in SequenceMatcher(None, was, now, autojunk=False).get_matching_blocks()]
    runs.append((len(a) - tail, len(b) - tail, tail))
    out: list[tuple[int, int, int]] = []
    for i, j, n in runs:
        if out and out[-1][0] + out[-1][2] == i and out[-1][1] + out[-1][2] == j:
            i, j, n = out[-1][0], out[-1][1], out[-1][2] + n
            out.pop()
        if n:
            out.append((i, j, n))
    return out


def blocks(old: Page, new: Page) -> list[Block]:
    """How the old page became the new one, in order, over every token of both."""
    out: list[Block] = []

    def add(a: int, b: int, c: int, d: int, kept: bool) -> None:
        if a == b and c == d:
            return
        if out and out[-1].kept == kept and out[-1].b == a and out[-1].d == c:
            a, c = out[-1].a, out[-1].c
            out.pop()
        out.append(Block(a, b, c, d, kept))

    def by_word(a: int, b: int, c: int, d: int, least: int) -> None:
        """A run of fewer than `least` equal words is chance ("of the"), not text that stayed."""
        was, now = (a, c)
        for i, j, n in _equal(old.words[a:b], new.words[c:d]):
            edge = (i == 0 and j == 0) or (a + i + n == b and c + j + n == d)
            if _wordy(old.words[a + i:a + i + n]) < (1 if edge else least):
                continue
            add(was, a + i, now, c + j, False)
            add(a + i, a + i + n, c + j, c + j + n, True)
            was, now = a + i + n, c + j + n
        add(was, b, now, d, False)

    @cache
    def alike(i: int, j: int) -> float:
        return _alike(old.words[slice(*old.lines[i])], new.words[slice(*new.lines[j])])

    def tokens(lines: list, first: int, last: int, total: int) -> tuple[int, int]:
        if first < last:
            return lines[first][0], lines[last - 1][1]
        at = lines[first][0] if first < len(lines) else total
        return at, at

    def changed(i1: int, i2: int, j1: int, j2: int) -> None:
        """Pair the most alike paragraphs of a changed stretch, then what is before and after them."""
        a, b = tokens(old.lines, i1, i2, len(old.words))
        c, d = tokens(new.lines, j1, j2, len(new.words))
        best = (0.0, 0, 0)
        if (i2 - i1) * (j2 - j1) <= PAIRS:
            best = max(((alike(i, j), -i, -j)
                        for i in range(i1, i2) for j in range(j1, j2)), default=best)
        if best[0] < ALIKE:
            # A paragraph split or joined shares long runs with what it became
            by_word(a, b, c, d, 4)
            return
        i, j = -best[1], -best[2]
        changed(i1, i, j1, j) if i > i1 or j > j1 else None
        by_word(*old.lines[i], *new.lines[j], 2)
        changed(i + 1, i2, j + 1, j2) if i + 1 < i2 or j + 1 < j2 else None

    was, now = ([tuple(p.words[a:b]) for a, b in p.lines] for p in (old, new))
    i = j = 0
    for i1, j1, n in _equal(was, now) + [(len(was), len(now), 0)]:
        if i < i1 or j < j1:
            changed(i, i1, j, j1)
        if n:
            add(*tokens(old.lines, i1, i1 + n, 0), *tokens(new.lines, j1, j1 + n, 0), True)
        i, j = i1 + n, j1 + n
    return out


def _marks_only(words: list) -> bool:
    return not _wordy(words)


def step(old: Page, new: Page, how: list[Block], at: Span) -> Span | None:
    """Where a place in the old page is in the new one."""
    if at.a == at.b:
        return _point(old, new, how, at)
    first = next((x for x in how if x.b > at.a), None)
    last = next((x for x in reversed(how) if x.a < at.b), None)
    if first is None or last is None:
        return None
    a = first.c + at.a - first.a if first.kept else first.c
    b = last.c + at.b - last.a if last.kept else last.d
    # Tight: the text beside the passage survived, so what is between belongs to its place and to nothing else
    tight = ((first.kept or _marks_only(old.words[first.a:at.a]))
             and (last.kept or _marks_only(old.words[at.b:last.b])))
    words = old.words[at.a:at.b]
    sure = _sure(old, new, how, at)
    if words == new.words[a:b]:
        return Span(at.how if sure else "near", a, b)
    if line := _line_moved(old, new, at):
        return line
    if b <= a or (_marks_only(new.words[a:b]) and not _marks_only(words)):
        if not any(x.kept for x in how):
            return None
        if found := _elsewhere(old, new, how, at):
            return found
        # As many of them as before: it may have moved, and few words do not say which one it is
        gone = sure and at.how != "near" and len(_hits(new.words, words)) < len(_hits(old.words, words))
        return Span("removed" if gone else "near", a, a)
    if not any(x.kept for x in how):
        return None
    if not tight and (found := _elsewhere(old, new, how, at)):
        return found
    if not tight and (b - a) * 2 > len(new.words):     # most of the page is not a neighbourhood
        return None
    return Span("rewritten" if tight and sure and at.how in ("same", "rewritten") else "near", a, b)


def _sure(old: Page, new: Page, how: list[Block], at: Span) -> bool:
    """Whether what stayed says which place this is: the text kept with the passage, or right before or after it, is
    there once in both pages. Among equal lines the comparison pairs any one with any other."""
    first = next((i for i, x in enumerate(how) if x.b > at.a), len(how) - 1)
    last = next((i for i in range(len(how) - 1, -1, -1) if how[i].a < at.b), 0)
    if first > last:                                  # a point between two blocks
        first, last = last, first
    # A block kept beside one kept is a part of it: past it is text that changed, which says nothing
    near = how[first - (first > 0 and not how[first].kept):last + 1 + (not how[last].kept)]
    near = [x for x in near if x.kept]
    for x in near:
        words = old.words[max(x.a, min(at.a, x.b) - BESIDE):min(x.b, max(at.b, x.a) + BESIDE)]
        if _single(old.words, words) and _single(new.words, words):
            return True
    return False


def _point(old: Page, new: Page, how: list[Block], at: Span) -> Span | None:
    """The point a removed passage left. Text written exactly there may be its new version or not: `near`."""
    if put := next((x for x in how if x.a <= at.a <= x.b and not x.kept and x.d > x.c), None):
        if not any(x.kept for x in how):
            return None
        return Span("near", put.c, put.d)
    x = next((x for x in how if x.a <= at.a <= x.b and x.kept), None) or \
        next((x for x in how if x.a <= at.a <= x.b), None)
    if x is None:
        return None
    to = x.c + at.a - x.a if x.kept else x.c
    return Span(at.how if _sure(old, new, how, at) else "near", to, to)


def _line_moved(old: Page, new: Page, at: Span) -> Span | None:
    """The passage in its own line, when that line moved whole and there is one like it before and after: a list item or
    a table row put elsewhere, too short to be known by the passage's words."""
    line = next(((a, b) for a, b in old.lines if a <= at.a and at.b <= b), None)
    if line is None or _wordy(words := old.words[line[0]:line[1]]) < 2:
        return None
    was, now = ([a for a, b in p.lines if p.words[a:b] == words] for p in (old, new))
    if len(was) != 1 or len(now) != 1:
        return None
    return Span(at.how, now[0] + at.a - line[0], now[0] + at.b - line[0])


def _elsewhere(old: Page, new: Page, how: list[Block], at: Span) -> Span | None:
    """The paragraph of a passage that left its place, found edited in what was added: a guess, so only `near`."""
    if _wordy(old.words[at.a:at.b]) < LONG:
        return None
    line = next(((a, b) for a, b in old.lines if a <= at.a < b), None)
    fresh = [x for x in how if not x.kept and x.d > x.c]
    added = [(a, b) for a, b in new.lines
             if (i := bisect_right(fresh, a, key=lambda x: x.c)) and b <= fresh[i - 1].d]
    if line is None or not added or len(added) > PAIRS:
        return None
    words = old.words[at.a:min(at.b, line[1])]
    share, best = max(((_alike(words, new.words[a:b]), (a, b)) for a, b in added), key=lambda s: s[0])
    return Span("near", *best) if share >= ALIKE else None


def moved(old: Page, new: Page, anchor: dict, at: Span | None) -> Span | None:
    """The comment's own words, long enough to be no coincidence and there only once: it is them, wherever they are.
    Unless the old page had them somewhere else too: then what is left can be the other copy."""
    wanted = _TOKEN.findall(anchor["exact"])
    if _wordy(wanted) < LONG or len(hits := _hits(new.words, wanted)) != 1:
        return None
    own = at.a if at and at.how == "same" else None
    if any(i != own for i in _hits(old.words, wanted)):
        return None
    return Span("same", hits[0], hits[0] + len(wanted))


def follow(at: Span | None, pages: list[Page], anchor: dict, diff=blocks,
           base: tuple[Page, Span] | None = None) -> Span | None:
    """`at` in the first page, through every page to the last. The walk can lose what the first and the last page still
    show together (a passage deleted, then written again), so a doubtful end is compared with that too: with `base`, the
    page the comment was made on and the passage there, so that a walk of one save at a time ends as one of them all."""
    wanted = _TOKEN.findall(anchor["exact"])
    base = base or (at and (pages[0], at))
    for old, new in zip(pages, pages[1:]):
        if old is new or old.words == new.words:
            continue
        here = step(old, new, diff(old, new), at) if at and new.words else None
        if here and here.how == "rewritten" and new.words[here.a:here.b] == wanted:
            here = here._replace(how="same")          # written back as it was
        # The old words somewhere else are no reason to leave a place already known to be rewritten
        settled = here and (here.how == "same" or here.how == at.how == "rewritten")
        at = here if settled else moved(old, new, anchor, at) or here
    last = pages[-1]
    if not last.words:
        return None
    if base and base[0] is not last and (at is None or at.how in ("near", "removed")):
        first, start = base
        straight = start if first.words == last.words else step(first, last, diff(first, last), start)
        if straight and (at is None or RANK[straight.how] > RANK[at.how]):
            at = straight
    if base and at is None and (again := find(last, anchor)):
        return again._replace(how="near")             # its words, but nothing says they are the same passage
    return at


def shown(p: Page, at: Span) -> dict:
    """The place as the clients take it: `exact` is the text to go to, with what is around it and its offset. For a
    removed passage it is the paragraph it was in, or the one after it, or before it at the end."""
    a, b = at.a, at.b
    line = next((x for x in p.lines if x[0] <= a < x[1]), p.lines[-1])
    if a == b:
        a, b = line
    elif at.how == "near":                            # a neighbourhood, never drawn as the passage itself
        b = min(b, line[1])
    start, end = p.tokens[a][0], p.tokens[b - 1][1]
    end = min(end, start + MAX_EXACT)
    out = {"how": at.how, "exact": p.text[start:end], "prefix": p.text[max(0, start - AROUND):start],
           "suffix": p.text[end:end + AROUND], "start": start + sum(1 for _ in _WIDE.finditer(p.text, 0, start))}
    if at.a == at.b:
        gap = p.tokens[at.a - 1][1] if at.a else 0
        out["before"] = p.text[max(0, gap - 80):gap].rpartition("\n")[2].strip()
        out["after"] = p.text[gap:gap + 80].strip().partition("\n")[0]
    return out

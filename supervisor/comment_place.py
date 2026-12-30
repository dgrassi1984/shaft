"""Where a comment's passage is now, after the document it is on was edited.

A comment stores the words it was made on. Once they are rewritten or removed they are not in the document any more, so
the place is followed through the versions doc_history keeps: from the one the comment was made on to the current one,
each compared with the next in the text the page shows. Nothing here reads or writes a file.

A place says how sure it is:
  same       the words are there, in the comment's own spot or moved whole
  rewritten  other words are there: the text right before and right after them survived
  removed    nothing is left there: the text before and after it now meet
  near       only the neighbourhood is known
and there is none (None) when the versions do not tell. A weaker answer is never given as a stronger one: the first
three only between two landmarks, words or lines there once in both versions, with nothing between them that could be
taken for the passage. Each version is compared with the one before it and nothing else, so that following one save at a
time and all of them together end the same.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter
from difflib import SequenceMatcher
from typing import NamedTuple

LONG = 5                           # words a passage needs to be known by its words alone, wherever it moved
ALIKE = 0.5                        # the share of words two paragraphs have in common to be one, edited
PAIRS = 4000                       # paragraphs of one side times the other's: past it a changed stretch is not paired
CELLS = 1_000_000                  # words of one side times the other's, compared freely; past it from landmarks only
MATCHES = 400_000                  # equal words of both sides of a change: past it they are not compared (a save waits)
HITS = 5000                        # equal passages told apart, the nearest to where the comment was
OVERLAP = 2_000_000                # characters of passages found one over another, before only those apart are taken
MAX_EXACT = 2000                   # as a comment's anchor
AROUND = 32
HOWS = ("same", "rewritten", "removed", "near")
_TOKEN = re.compile(r"\w+|[^\w\s]")
_WIDE = re.compile("[\U00010000-\U0010ffff]")    # two UTF-16 units


class Page(NamedTuple):
    """A version as the page shows it: its lines with text, and the words and marks in them."""
    text: str
    tokens: list                   # (start, end) in text
    words: list                    # the tokens' text
    lines: list                    # (first token, past the last) of each line
    count: Counter                 # how often each word is there
    rows: Counter                  # how often each line is, as its words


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
    return Page("\n".join(lines), tokens, words, bounds, Counter(words), Counter(tuple(words[a:b]) for a, b in bounds))


def _hits(words: list, wanted: list) -> list[int]:
    """Where a run of words begins, each time it is there. In one pass, however much both repeat themselves."""
    if not wanted:
        return []
    back, k = [0] * len(wanted), 0
    for i in range(1, len(wanted)):
        while k and wanted[i] != wanted[k]:
            k = back[k - 1]
        k += wanted[i] == wanted[k]
        back[i] = k
    out, k = [], 0
    for i, word in enumerate(words):
        while k and (k == len(wanted) or word != wanted[k]):
            k = back[k - 1]
        k += word == wanted[k]
        if k == len(wanted):
            out.append(i - k + 1)
    return out


def _wordy(words: list) -> int:
    return sum(1 for w in words if w[0].isalnum())


def _spans(text: str, exact: str) -> tuple[list[tuple[int, int]], bool]:
    """Every stretch of `text` that is `exact`, any white space being equal, and whether some were passed over."""
    parts = [m.span() for m in re.finditer(r"\S+", text)]
    flat, wanted = " ".join([text[a:b] for a, b in parts]), " ".join(exact.split())
    firsts, at = [], 0                                # where each part begins in `flat`
    for a, b in parts:
        firsts.append(at)
        at += b - a + 1

    def back(i: int) -> int:
        k = bisect_right(firsts, i) - 1
        return parts[k][0] + i - firsts[k]
    out, spent, at = [], 0, flat.find(wanted)
    while at >= 0:
        out.append((back(at), back(at + len(wanted) - 1) + 1))
        spent += len(wanted)
        at = flat.find(wanted, at + (1 if spent <= OVERLAP else len(wanted)))
    return out, spent > OVERLAP and len(wanted) > 1


def find(p: Page, anchor: dict, own: bool = True) -> Span | None:
    """The anchor's passage in a page that holds its words. Equal passages are told apart by the text around them, then
    by the offset; when neither does, the first one is only `near`. `own`: this is the page the comment was made on, so
    the only one is it; elsewhere it must have the same text around it, or be long."""
    exact, prefix, suffix = anchor["exact"], anchor.get("prefix", ""), anchor.get("suffix", "")
    if not exact.strip():
        return None
    # Inside words too: a selection can begin or end there, and only its context says that it did
    spans, crowded = _spans(p.text, exact)
    if not spans:                                     # drawn with other spaces, or its references were still text
        for wanted in (exact, re.sub(r"\[\^[^\]\s]+\]", "", exact)):
            wanted = _TOKEN.findall(wanted)
            if spans := [(p.tokens[i][0], p.tokens[i + len(wanted) - 1][1]) for i in _hits(p.words, wanted)]:
                break
    if not spans:
        return None

    def whole(before: str, inner: str, after: str) -> bool:
        return not (re.search(r"\w\Z", before) and re.match(r"\w", inner)
                    or re.search(r"\w\Z", inner) and re.match(r"\w", after))

    def cut(s: tuple[int, int]) -> bool:
        return not whole(p.text[max(0, s[0] - 1):s[0]], p.text[slice(*s)], p.text[s[1]:s[1] + 1])
    if whole(prefix, exact, suffix):                  # words are not a part of one, whatever is around it
        spans = [s for s in spans if not cut(s)] or (spans if own else [])
    if not spans:
        return None
    if len(spans) == 1 and own:
        return _cover(p, "same", *spans[0])
    wide, start = [m.start() for m in _WIDE.finditer(p.text)], anchor.get("start", 0)

    def off(s: tuple[int, int]) -> int:
        return abs(_utf16(wide, s[0]) - start)

    def fits(s: tuple[int, int]) -> bool:
        before = "".join(p.text[max(0, s[0] - 4 * AROUND):s[0]].split())
        after = "".join(p.text[s[1]:s[1] + 4 * AROUND].split())
        return before.endswith("".join(prefix.split())) and after.startswith("".join(suffix.split()))

    if len(spans) > HITS:
        spans = sorted(sorted(spans, key=off)[:HITS])
    around = [s for s in spans if fits(s)] if prefix or suffix else []
    if len(around) == 1 and not crowded:
        return _cover(p, "same", *around[0])
    near = around
    if not around:                                    # nor a part of one taken for words
        near = [s for s in spans if cut(s) != whole(prefix, exact, suffix)]
    if not own:
        long = len(near) == 1 and _wordy(_TOKEN.findall(exact)) >= LONG
        return _cover(p, "same" if long and not crowded else "near", *min(near, key=off)) if near else None
    if crowded or not near or not (around or start):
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


def _bag(words: list) -> Counter:
    return Counter(w.lower() for w in words if w[0].isalnum())


def _alike(a: Counter, b: Counter) -> float:
    """The share of words two lines have in common, in any order: cheap, and enough to pair an edited paragraph."""
    if len(a) > len(b):
        a, b = b, a
    return 2 * sum(min(n, b[w]) for w, n in a.items()) / (a.total() + b.total()) if a and b else 0.0


def _equal(a: list, b: list) -> list[tuple[int, int, int]]:
    """The runs both have, in order: (where in a, where in b, how many). A large change is first split where something
    is there once on both sides. What still repeats itself so much that comparing it would hold a save up is left out."""
    head = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    most = min(len(a), len(b)) - head
    tail = next((i for i in range(most) if a[-1 - i] != b[-1 - i]), most)
    ends, runs, left = (len(a) - tail, len(b) - tail), [(0, 0, head)], MATCHES
    marks = _landmarks(a[head:ends[0]], b[head:ends[1]]) if (ends[0] - head) * (ends[1] - head) > CELLS else []
    i = j = head
    for i1, j1 in [(head + x, head + y) for x, y in marks] + [ends]:
        was, now = a[i:i1], b[j:j1]
        if was and now and len(was) * len(now) <= CELLS:
            count = Counter(was)
            left -= (pairs := sum(n * count[x] for x, n in Counter(now).items()))
            if pairs and left >= 0:
                runs += [(i + x, j + y, n)
                         for x, y, n in SequenceMatcher(None, was, now, autojunk=False).get_matching_blocks()]
        if (i1, j1) != ends:
            runs.append((i1, j1, 1))
        i, j = i1 + 1, j1 + 1
    runs.append((*ends, tail))
    out: list[tuple[int, int, int]] = []
    for i, j, n in runs:
        if out and out[-1][0] + out[-1][2] == i and out[-1][1] + out[-1][2] == j:
            i, j, n = out[-1][0], out[-1][1], out[-1][2] + n
            out.pop()
        if n:
            out.append((i, j, n))
    return out


def _landmarks(a: list, b: list) -> list[tuple[int, int]]:
    """What is there once on both sides, as many as are in the same order."""
    once_a, once_b = Counter(a), Counter(b)
    where = {x: j for j, x in enumerate(b) if once_b[x] == 1}
    pairs = [(i, where[x]) for i, x in enumerate(a) if once_a[x] == 1 and x in where]
    ends, last, before = [], [], [-1] * len(pairs)    # the longest rising sequence
    for k, (_, j) in enumerate(pairs):
        at = bisect_left(ends, j)
        before[k] = last[at - 1] if at else -1
        ends[at:at + 1], last[at:at + 1] = [j], [k]
    out, k = [], last[-1] if last else -1
    while k >= 0:
        out.append(pairs[k])
        k = before[k]
    return out[::-1]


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

    bags: dict[tuple[bool, int], Counter] = {}

    def bag(now: bool, i: int) -> Counter:
        if (now, i) not in bags:
            p = new if now else old
            bags[now, i] = _bag(p.words[slice(*p.lines[i])])
        return bags[now, i]

    def alike(i: int, j: int) -> float:
        return _alike(bag(False, i), bag(True, j))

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
    i1, i2, j1, j2 = _between(old, new, how, at.a, at.b)
    was, now = _hits(old.words[i1:i2], words), _hits(new.words[j1:j2], words)
    if words == new.words[a:b]:
        # One of several equal ones between the same landmarks: the same one only when as many are left
        sure = len(was) == len(now) and was.index(at.a - i1) == now.index(a - j1)
        return Span(at.how if sure else "near", a, b)
    if line := _line_moved(old, new, at):
        return line
    # It went from here for certain: no other could be meant, and it is not somewhere it was not before
    gone = (at.how != "near" and len(was) == 1 and not now
            and len(_hits(new.words, words)) < len(_hits(old.words, words)))
    if b <= a or (_marks_only(new.words[a:b]) and not _marks_only(words)):
        if not any(x.kept for x in how):
            return None
        if found := _elsewhere(old, new, how, at):
            return found
        return Span("removed" if gone else "near", a, a)
    if not any(x.kept for x in how):
        return None
    if not tight and (found := _elsewhere(old, new, how, at)):
        return found
    if not tight and (b - a) * 2 > len(new.words):     # most of the page is not a neighbourhood
        return None
    sure = tight and gone and at.how in ("same", "rewritten") and _framed(old, new, (i1, i2, j1, j2), at, a, b)
    return Span("rewritten" if sure else "near", a, b)


def _between(old: Page, new: Page, how: list[Block], a: int, b: int) -> tuple[int, int, int, int]:
    """The stretch of both pages from the landmark before tokens [a, b) of the old one to the one after: a word, or a
    whole line, that stayed and is there once in both. Without one, from the start or to the end."""
    starts, ends = {x: y for x, y in old.lines}, {y: x for x, y in old.lines}

    def line(i: int, k: int, x: Block) -> bool:
        words = tuple(old.words[i:k])
        return x.a <= i and k <= x.b and old.rows[words] == new.rows[words] == 1
    i1 = j1 = 0
    i2, j2 = len(old.words), len(new.words)
    for x in reversed(how):
        if not x.kept or x.a >= a:
            continue
        if hit := next((i for i in range(min(a, x.b) - 1, x.a - 1, -1)
                        if old.count[old.words[i]] == new.count[old.words[i]] == 1
                        or i + 1 in ends and line(ends[i + 1], i + 1, x)), -1) + 1:
            i1, j1 = hit, x.c + hit - x.a
            break
    for x in how:
        if not x.kept or x.b <= b:
            continue
        hit = next((i for i in range(max(b, x.a), x.b)
                    if old.count[old.words[i]] == new.count[old.words[i]] == 1
                    or i in starts and line(i, starts[i], x)), None)
        if hit is not None:
            i2, j2 = hit, x.c + hit - x.a
            break
    return i1, i2, j1, j2


def _framed(old: Page, new: Page, span: tuple[int, int, int, int], at: Span, a: int, b: int) -> bool:
    """Whether [a, b) of the new page is what the passage became and nothing more: as many lines, begun and ended as it
    was, between words that are not one of several there."""
    i1, i2, j1, j2 = span
    if any(w[0].isalnum() and old.words[i1:i2].count(w) != new.words[j1:j2].count(w)
           for w in old.words[max(i1, at.a - 1):at.a] + old.words[at.b:min(i2, at.b + 1)]):
        return False

    def frame(p: Page, a: int, b: int) -> tuple:
        lines = [x for x in p.lines if x[0] < b and x[1] > a]
        return len(lines), a == lines[0][0], b == lines[-1][1]
    was, now = frame(old, at.a, at.b), frame(new, a, b)
    return was == now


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
    i1, i2, j1, j2 = _between(old, new, how, at.a, at.a)
    sure = at.a - i1 == to - j1 and old.words[i1:i2] == new.words[j1:j2]
    return Span(at.how if sure else "near", to, to)


def _line_moved(old: Page, new: Page, at: Span) -> Span | None:
    """The passage in its own line, when that line moved whole and there is one like it before and after: a list item or
    a table row put elsewhere, too short to be known by the passage's words. A line of one word can be another."""
    line = next(((a, b) for a, b in old.lines if a <= at.a and at.b <= b), None)
    if line is None:
        return None
    words = old.words[line[0]:line[1]]
    if not _wordy(words) or not old.rows[tuple(words)] == new.rows[tuple(words)] == 1:
        return None
    to = next(a for a, b in new.lines if new.words[a:b] == words)
    return Span(at.how if _wordy(words) > 1 else "near", to + at.a - line[0], to + at.b - line[0])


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
    words = _bag(old.words[at.a:min(at.b, line[1])])
    share, best = max(((_alike(words, _bag(new.words[a:b])), (a, b)) for a, b in added), key=lambda s: s[0])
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


def follow(at: Span | None, pages: list[Page], anchor: dict, diff=blocks) -> Span | None:
    """`at` in the first page, through every page to the last."""
    wanted = _TOKEN.findall(anchor["exact"])
    for old, new in zip(pages, pages[1:]):
        if old is new or old.words == new.words:
            continue
        if not new.words:
            at = None
            continue
        here = step(old, new, diff(old, new), at) if at else None
        if here and here.how == "rewritten" and new.words[here.a:here.b] == wanted:
            here = here._replace(how="same")          # written back as it was
        # The old words somewhere else are no reason to leave a place already known to be rewritten
        settled = here and (here.how == "same" or here.how == at.how == "rewritten")
        at = here if settled else moved(old, new, anchor, at) or here
        if at is None and (again := find(new, anchor, own=False)):
            at = again._replace(how="near")           # its words, but nothing says they are the same passage
    return at if pages[-1].words else None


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

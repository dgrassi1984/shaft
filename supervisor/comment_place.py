"""Where a comment's passage is now, after the document it is on was edited.

A comment stores the words it was made on. Once they are rewritten or removed they are not in the document any more, so
the place is followed through the versions doc_history keeps: from the one the comment was made on to the current one,
each compared with the next in the text the page shows. Nothing here reads or writes a file.

A place says how sure it is:
  same       the words are there, in the comment's own spot or moved whole
  rewritten  other words are there: the text right before and right after them survived
  removed    nothing is left there: the text before and after it now meet
  near       only the neighbourhood is known
and there is none (None) when the versions do not tell. A weaker answer is never given as a stronger one. Only the text
itself makes a place certain (_certain): landmarks, words there once in both versions, still on both sides of the passage,
and the same headings over it. At an edge of its line the edge stands for the landmark of that side, for a rewritten
passage too ("Budget 10" to "Budget 12"). How the two versions line up is a guess, and gives `near`. Each version is
compared with the one before it and nothing else, so that following one save at a time and all of them together end the
same.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from typing import NamedTuple

LONG = 5                           # words a passage needs to be looked for by its words alone, wherever it moved
ALIKE = 0.5                        # the share of words two paragraphs have in common to be one, edited
PAIRS = 4000                       # paragraphs of one side times the other's: past it a changed stretch is not paired
CELLS = 1_000_000                  # words of one side times the other's, compared freely; past it from landmarks only
WORK = 8_000_000                   # what comparing equal words may cost: past it they are not compared (a save waits)
HITS = 5000                        # equal passages told apart, the nearest to where the comment was
OVERLAP = 2_000_000                # characters of passages found one over another, before only those apart are taken
MAX_EXACT = 2000                   # as a comment's anchor
AROUND = 32
HOWS = ("same", "rewritten", "removed", "near")
_TOKEN = re.compile(r"\w+|[^\w\s]")
_WIDE = re.compile("[\U00010000-\U0010ffff]")    # two UTF-16 units


class Page(NamedTuple):
    """A version as the page shows it: its text, and the words and marks in it."""
    text: str                      # to the character what comments.js reads, so that offsets mean the same there
    tokens: list                   # (start, end) in text
    words: list                    # the tokens' text
    lines: list                    # (first token, past the last) of each line with any
    over: list                     # what each line is and stands under: (kind, its headings, the items its list is in, what is before
    count: Counter                 # how often each word is there
    rows: Counter                  # how often each line is, as its words
    where: dict                    # the token of each word there once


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


class Change(NamedTuple):
    """What became of one version in the next, worked out once for all the comments on them."""
    blocks: list
    marks: list                    # the landmarks: tokens of the old page whose word is there once in both
    same: bool                     # the same words in the same lines, under the same ones


def page(markdown: str) -> Page:
    from . import web_md
    text, marks = web_md.anchor_text(markdown)
    tokens, words, bounds, over = [], [], [], []
    heads: list[tuple[int, tuple]] = []               # the headings a line is under
    items: list[tuple[int, tuple]] = []               # and the list items
    lead: tuple = ()                                  # the last line that is in no list or table
    titles: tuple = ()                                # the first row of a table
    at, k, kind = 0, 0, "p"
    for line in text.split("\n"):
        while k < len(marks) and marks[k][0] < at:    # a break before this line says what it is
            if not (marks[k][1] == "p" and kind.startswith("li") and k and marks[k - 1][0] >= at - 2):
                kind = marks[k][1]
            k += 1
        first = len(tokens)
        for m in _TOKEN.finditer(line):
            tokens.append((at + m.start(), at + m.end()))
            words.append(m[0])
        if len(tokens) > first:
            own = tuple(words[first:])
            if kind[0] == "h":
                level = int(kind[1])
                heads = [h for h in heads if h[0] < level]
                over.append((kind, tuple(h[1] for h in heads)))
                heads.append((level, own))
                items, lead = [], ()
            elif kind[:2] == "li":
                depth = int(kind[2:])
                items = [x for x in items if x[0] < depth]
                over.append((kind, tuple(h[1] for h in heads), lead, *(x[1] for x in items)))
                items.append((depth, own))
            elif kind in ("table", "tr"):
                titles = () if kind == "table" else titles
                over.append((kind, tuple(h[1] for h in heads), lead, titles))
                titles = titles or own
            else:                                     # a line before it that ends no sentence can be its title
                over.append((kind, tuple(h[1] for h in heads), () if lead[-1:] in ((".",), ("!",), ("?",)) else lead))
                items, lead = [], own
            if kind not in ("table", "tr"):
                titles = ()
            bounds.append((first, len(tokens)))
        at += len(line) + 1
    count = Counter(words)
    return Page(text, tokens, words, bounds, over, count, Counter(tuple(words[a:b]) for a, b in bounds),
                {w: i for i, w in enumerate(words) if count[w] == 1})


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


def _times(p: Page, words: list) -> int:
    return p.count[words[0]] if len(words) == 1 else len(_hits(p.words, words))


def _wordy(words: list) -> int:
    return sum(1 for w in words if w[0].isalnum())


@lru_cache(maxsize=2)
def _flat(text: str) -> tuple[str, list, list]:
    """`text` with one space for any white space, where its parts are, and where each begins in the result. Kept for the
    next comment on the same page."""
    parts = [m.span() for m in re.finditer(r"\S+", text)]
    firsts, at = [], 0
    for a, b in parts:
        firsts.append(at)
        at += b - a + 1
    return " ".join([text[a:b] for a, b in parts]), parts, firsts


def _spans(text: str, exact: str) -> tuple[list[tuple[int, int]], bool]:
    """Every stretch of `text` that is `exact`, any white space being equal, and whether some were passed over."""
    flat, parts, firsts = _flat(text)
    wanted = " ".join(exact.split())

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
    the only one is it; elsewhere it must have the same text on both sides."""
    exact, prefix, suffix = anchor["exact"], anchor.get("prefix", ""), anchor.get("suffix", "")
    if not exact.strip():
        return None
    if prefix and suffix:                             # the usual case, without a look at every equal passage
        whole_text = prefix + exact + suffix
        i = p.text.find(whole_text)
        if i >= 0 and p.text.find(whole_text, i + 1) < 0:
            return _cover(p, "same", i + len(prefix), i + len(prefix) + len(exact))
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
        # Without the sign of a picture, which the apps' text does not have
        before, after, was, then = ("".join(x.replace("🖼", "").split()) for x in (
            p.text[max(0, s[0] - 4 * AROUND):s[0]], p.text[s[1]:s[1] + 4 * AROUND], prefix, suffix))
        return before.endswith(was) and after.startswith(then) and (own or bool(was or not before) and bool(then or not after))

    if len(spans) > HITS:
        spans = sorted(sorted(spans, key=off)[:HITS])
    around = [s for s in spans if fits(s)] if prefix or suffix else []
    if len(around) == 1 and not crowded:
        return _cover(p, "same", *around[0])
    near = around
    if not around:                                    # nor a part of one taken for words
        near = [s for s in spans if cut(s) != whole(prefix, exact, suffix)]
    if not own:
        return _cover(p, "near", *min(near, key=off)) if near else None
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
    ends, runs, left = (len(a) - tail, len(b) - tail), [(0, 0, head)], WORK
    marks = _landmarks(a[head:ends[0]], b[head:ends[1]]) if (ends[0] - head) * (ends[1] - head) > CELLS else []
    i = j = head
    for i1, j1 in [(head + x, head + y) for x, y in marks] + [ends]:
        was, now = a[i:i1], b[j:j1]
        if was and now and len(was) * len(now) <= CELLS:
            count = Counter(was)
            pairs = sum(n * count[x] for x, n in Counter(now).items())
            left -= pairs * min(len(was), len(now))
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

    shares: dict[tuple[int, int], float] = {}

    def alike(i: int, j: int) -> float:
        if (i, j) not in shares:
            shares[i, j] = _alike(bag(False, i), bag(True, j))
        return shares[i, j]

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


def compare(old: Page, new: Page) -> Change:
    return Change(blocks(old, new), sorted(i for w, i in old.where.items() if w[0].isalnum() and w in new.where),
                  old.words == new.words and old.lines == new.lines and old.over == new.over)


def _marks_only(words: list) -> bool:
    return not _wordy(words)


def step(old: Page, new: Page, change: Change, at: Span) -> Span | None:
    """Where a place in the old page is in the new one."""
    if sure := _certain(old, new, change.marks, at):
        return sure
    how = change.blocks
    if not any(x.kept for x in how):
        return None
    if at.a == at.b:
        return _point(how, at)
    first = next((x for x in how if x.b > at.a), None)
    last = next((x for x in reversed(how) if x.a < at.b), None)
    if first is None or last is None:
        return None
    a = first.c + at.a - first.a if first.kept else first.c
    b = last.c + at.b - last.a if last.kept else last.d
    words = old.words[at.a:at.b]
    if words == new.words[a:b]:
        return Span("near", a, b)
    if (line := _line(old, at.a)) and at.b <= line[1] and _once(old, new, line):
        to = _where(new, old.words[slice(*line)])
        return Span("near", to + at.a - line[0], to + at.b - line[0])     # a line of one word: it can be another
    tight = ((first.kept or _marks_only(old.words[first.a:at.a]))
             and (last.kept or _marks_only(old.words[at.b:last.b])))
    if not (tight and b > a) and (found := _elsewhere(old, new, how, at)):
        return found
    if b <= a:
        return Span("near", a, a)
    if not tight and (b - a) * 2 > len(new.words):     # most of the page is not a neighbourhood
        return None
    return Span("near", a, b)


def _line(p: Page, i: int) -> tuple[int, int] | None:
    """The line a token is in."""
    k = bisect_right(p.lines, i, key=lambda x: x[0]) - 1
    return p.lines[k] if k >= 0 and i < p.lines[k][1] else None


def _where(p: Page, line: list) -> int:
    """Where a line there once begins."""
    return next(a for a, b in p.lines if b - a == len(line) and p.words[a:b] == line)


def _once(old: Page, new: Page, line: tuple[int, int]) -> bool:
    words = tuple(old.words[slice(*line)])
    return _wordy(words) > 0 and old.rows[words] == new.rows[words] == 1


def _certain(old: Page, new: Page, marks: list[int], at: Span) -> Span | None:
    """The place the text itself tells, however the pages line up. It goes by the landmarks: the nearest on each side, or
    past the last one of the passage's line, the end of the line. The text from both to the passage is unchanged, every
    landmark of its line is still in its line and on its side, and the line is under the same headings, titles and list
    items. What is between them is then the passage, what became of it, or nothing. So a passage at an edge of its line has
    a landmark on one side only."""
    if at.how == "near":
        return None
    words, size = old.words[at.a:at.b], at.b - at.a
    line = _line(old, at.a)
    first = line[0] if line and line[0] < at.a else at.a
    last = _line(old, at.b - 1 if size else at.b)
    last = last[1] if last else at.b
    lo, hi = bisect_left(marks, at.a), bisect_left(marks, at.b)
    left, right = marks[lo - 1] if lo else None, marks[hi] if hi < len(marks) else None
    inside = [i for i in (left, right) if i is not None and first <= i < last]
    if left is None and right is None:
        return None
    now = _line(new, new.where[old.words[inside[0]]]) if inside else None

    # Where the passage begins by what is before it, and ends by what is after: None when that changed
    def begins() -> int | None:
        if now and (left is None or left < first):
            i, j = first, now[0]
        else:
            i, j = (0, 0) if left is None else (left, new.where[old.words[left]])
        return j + at.a - i if old.words[i:at.a] == new.words[j:j + at.a - i] else None

    def ends() -> int | None:
        if now and (right is None or right >= last):
            i, j = last, now[1]
        else:
            i, j = (len(old.words), len(new.words)) if right is None else (right, new.where[old.words[right]])
        to = j - (i - at.b)
        return to if to >= 0 and old.words[at.b:i] == new.words[to:j] else None
    a, b = begins(), ends()
    # Untouched up to an edge of its line: what was added past it is not in it. Unless an equal one came or went
    if size and new.words[a or 0:b or 0] != words and _times(old, words) == _times(new, words) \
            and line and old.rows[tuple(old.words[slice(*line)])] == 1:
        if a is not None and at.b == last and new.words[a:a + size] == words and (x := _line(new, a)) and x[1] == a + size:
            b = a + size
        elif b is not None and line and at.a == line[0] and b >= size and new.words[b - size:b] == words \
                and (x := _line(new, b - 1)) and x[0] == b - size:
            a = b - size
    if a is None or b is None or a > b:
        return None
    one, two = _line(new, a if first < at.a and a < b else max(0, a - 1)), _line(new, b - 1 if a < b else b)
    if not (all(one and one[0] <= new.where[old.words[i]] < a for i in marks[bisect_left(marks, first):lo])
            and all(two and b <= new.where[old.words[i]] < two[1] for i in marks[hi:bisect_left(marks, last)])):
        return None
    if (a < b or now) and _under(old, at.a if size else inside[0] if inside else at.a) != \
            _under(new, a if a < b else now[0]):
        return None
    if size and a < b and _cell(old, at.a) != _cell(new, a):
        return None
    if size and new.words[a:b] == words:
        return Span(at.how, a, b)
    if size and (len(_hits(old.words[left or 0:len(old.words) if right is None else right], words)) > 1
                 or _times(new, words) >= _times(old, words)
                 or any(not a <= new.where[old.words[i]] < b for i in marks[lo:hi])
                 or _reappear(old, new, words, new.words[a:b])):
        return None                                   # another could be meant, or a part of it is somewhere else now
    if a == b:                                        # not when the text only goes on in another line
        after = (at.b, b) if right is not None and right < last else (last, now and now[1])
        before = (at.a, a) if left is not None and left >= first else (first, now and now[0])
        met = (after[1] is None or old.words[after[0]:after[0] + 1] == new.words[after[1]:after[1] + 1]) and \
            (before[1] is None or old.words[max(0, before[0] - 1):before[0]] == new.words[max(0, before[1] - 1):before[1]])
        return Span("removed", a, a) if met else None
    if not size or (_marks_only(new.words[a:b]) and not _marks_only(words)) \
            or _frame(old, at.a, at.b) != _frame(new, a, b) or _stops(new.words[a:b]) > _stops(words):
        return None
    return Span("rewritten", a, b)


def _heads(p: Page, i: int) -> tuple:
    """The headings of the section a token is in; a heading is in its own."""
    if i < 0:
        return ()
    k = bisect_right(p.lines, i, key=lambda x: x[0]) - 1
    return p.over[k][1] + ((tuple(p.words[slice(*p.lines[k])]),) if p.over[k][0][0] == "h" else ())


def _under(p: Page, i: int) -> tuple | None:
    k = bisect_right(p.lines, i, key=lambda x: x[0]) - 1
    return p.over[k] if k >= 0 else None


def _cell(p: Page, i: int) -> int:
    """The column of a table row a token is in."""
    at = p.tokens[i][0]
    return p.text.count("\t", p.text.rfind("\n", 0, at) + 1, at)


def _reappear(old: Page, new: Page, words: list, now: list) -> bool:
    """Whether a third of the words of a passage, or more, are new somewhere else: it can have been moved and edited."""
    was, put = Counter(w for w in words if w[0].isalnum()), Counter(now)
    more = sum(min(n, max(0, new.count[w] - put[w] - old.count[w] + n)) for w, n in was.items())
    return more > 0 and 3 * more >= was.total()


def _frame(p: Page, a: int, b: int) -> tuple:
    """How many lines and table cells a stretch is in, and whether it begins and ends a line: a paragraph or a column
    added beside a passage is no part of what it became."""
    i, j = (bisect_right(p.lines, x, key=lambda x: x[0]) - 1 for x in (a, b - 1))
    return j - i, p.text.count("\t", p.tokens[a][0], p.tokens[b - 1][1]), a == p.lines[i][0], b == p.lines[j][1]


def _stops(words: list) -> int:
    """Its punctuation: with more of it than before, a sentence or an item can have been added beside the passage."""
    return sum(1 for w in words if unicodedata.category(w[0])[0] == "P" and w[0] != "_")


def _point(how: list[Block], at: Span) -> Span | None:
    """About where a removed passage was. Text written exactly there may be its new version or not."""
    if put := next((x for x in how if x.a <= at.a <= x.b and not x.kept and x.d > x.c), None):
        return Span("near", put.c, put.d)
    x = next((x for x in how if x.a <= at.a <= x.b and x.kept), None) or \
        next((x for x in how if x.a <= at.a <= x.b), None)
    if x is None:
        return None
    to = x.c + at.a - x.a if x.kept else x.c
    return Span("near", to, to)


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
    """The comment's own words back after its place was lost, long enough to be no coincidence and there only once.
    Unless the old page had them too: then what is left can be another copy. Only in the section they were removed from
    are they certain."""
    wanted = _TOKEN.findall(anchor["exact"])
    if _wordy(wanted) < LONG or len(_hits(new.words, wanted)) != 1 or _hits(old.words, wanted):
        return None
    back = find(new, anchor, own=False)
    if back and not (at and at.how == "removed" and _heads(old, at.a - 1) == _heads(new, back.a)):
        return back._replace(how="near")
    return back


def follow(at: Span | None, pages: list[Page], anchor: dict, diff=compare) -> Span | None:
    """`at` in the first page, through every page to the last."""
    wanted = _TOKEN.findall(anchor["exact"])
    for old, new in zip(pages, pages[1:]):
        if old is new:
            continue
        change = diff(old, new)
        if change.same:
            continue
        if not new.words:
            at = None
            continue
        here = step(old, new, change, at) if at else None
        if here and here.how == "rewritten" and new.words[here.a:here.b] == wanted:
            here = here._replace(how="same")          # written back as it was
        # The old words somewhere else are no reason to leave a place already known to be rewritten
        settled = here and (here.how == "same" or here.how == at.how == "rewritten")
        lost = at is None or at.how in ("near", "removed")
        at = here if settled or not lost else moved(old, new, anchor, at) or here
        if at is None and (again := find(new, anchor, own=False)):
            at = again._replace(how="near")           # its words, but nothing says they are the same passage
    return at if pages[-1].words else None


def shown(p: Page, at: Span, anchor: dict | None = None) -> dict:
    """The place as the clients take it: `exact` is the text to go to, with what is around it and its offset. For a
    removed passage it is the paragraph it was in, or the one after it, or before it at the end. With the `anchor`, a
    passage that is a part of a word is that part."""
    a, b = at.a, at.b
    line = next((x for x in p.lines if x[0] <= a < x[1]), p.lines[-1])
    if a == b:
        a, b = line
    elif at.how == "near":                            # a neighbourhood, never drawn as the passage itself
        b = min(b, line[1])
    start, end = p.tokens[a][0], p.tokens[b - 1][1]
    if anchor and at.how == "same":
        whole, exact = p.text[start:end], anchor["exact"]
        i = whole.find(exact)
        while i >= 0:
            if anchor.get("prefix", "").endswith(whole[:i]) and anchor.get("suffix", "").startswith(whole[i + len(exact):]):
                start, end = start + i, start + i + len(exact)
                break
            i = whole.find(exact, i + 1)
    end = min(end, start + MAX_EXACT)
    out = {"how": at.how, "exact": p.text[start:end], "prefix": p.text[max(0, start - AROUND):start],
           "suffix": p.text[end:end + AROUND], "start": start + sum(1 for _ in _WIDE.finditer(p.text, 0, start))}
    if at.a == at.b:
        gap = p.tokens[at.a - 1][1] if at.a else 0
        out["before"] = p.text[max(0, gap - 80):gap].strip().rpartition("\n")[2]
        out["after"] = p.text[gap:gap + 80].strip().partition("\n")[0]
    return out

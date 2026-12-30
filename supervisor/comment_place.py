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
from collections import Counter
from difflib import SequenceMatcher
from typing import NamedTuple

LONG = 5                           # words a passage needs to be known by its words alone, wherever it moved
ALIKE = 0.5                        # the share of words two paragraphs have in common to be one, edited
PAIRS = 4000                       # paragraphs of one side times the other's: past it a changed stretch is not paired
MAX_EXACT = 2000                   # as a comment's anchor
AROUND = 32
RANK = {"same": 4, "rewritten": 3, "removed": 2, "near": 1}
_TOKEN = re.compile(r"\w+|[^\w\s]")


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


def find(p: Page, anchor: dict) -> Span | None:
    """The anchor's passage in a page that holds its words. Equal passages are told apart by the text around them, then
    by the offset; when neither does, the first one is only `near`."""
    wanted = _TOKEN.findall(anchor["exact"])
    hits = _hits(p.words, wanted)
    if not hits and "[^" in anchor["exact"]:          # taken when references were still text on the page
        wanted = _TOKEN.findall(re.sub(r"\[\^[^\]\s]+\]", "", anchor["exact"]))
        hits = _hits(p.words, wanted)
    if not hits:                                      # the selection began or ended inside a word
        at = [m.start() for m in re.finditer(r"\s+".join(map(re.escape, anchor["exact"].split())) or r"(?!)", p.text)]
        spans = [_cover(p, i, i + len(anchor["exact"])) for i in at]
    else:
        spans = [(i, i + len(wanted)) for i in hits]
    if not spans:
        return None
    if len(spans) > 1:
        def fits(s: tuple[int, int]) -> bool:
            before = "".join(p.text[:p.tokens[s[0]][0]][-4 * AROUND:].split())
            after = "".join(p.text[p.tokens[s[1] - 1][1]:][:4 * AROUND].split())
            return (before.endswith("".join(anchor.get("prefix", "").split()))
                    and after.startswith("".join(anchor.get("suffix", "").split())))
        around = [s for s in spans if fits(s)] if anchor.get("prefix") or anchor.get("suffix") else []
        if len(around) != 1:
            if not around and not anchor.get("start"):
                return Span("near", *spans[0])
            spans = around or spans
            start = anchor.get("start", 0)
            off = sorted(abs(_utf16(p.text, p.tokens[a][0]) - start) for a, _ in spans)
            best = min(spans, key=lambda s: abs(_utf16(p.text, p.tokens[s[0]][0]) - start))
            return Span("same" if off[0] * 2 < off[1] else "near", *best)
        spans = around
    return Span("same", *spans[0])


def _cover(p: Page, start: int, end: int) -> tuple[int, int]:
    inside = [i for i, (a, b) in enumerate(p.tokens) if b > start and a < end]
    return inside[0], inside[-1] + 1


def _utf16(text: str, at: int) -> int:
    return len(text[:at].encode("utf-16-le", "surrogatepass")) // 2


def _alike(a: list, b: list) -> float:
    """The share of words two lines have in common, in any order: cheap, and enough to pair an edited paragraph."""
    a, b = [w.lower() for w in a if w[0].isalnum()], [w.lower() for w in b if w[0].isalnum()]
    return 2 * sum((Counter(a) & Counter(b)).values()) / (len(a) + len(b)) if a and b else 0.0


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
        for i, j, n in SequenceMatcher(None, old.words[a:b], new.words[c:d], autojunk=False).get_matching_blocks():
            edge = n and ((i == 0 and j == 0) or (a + i + n == b and c + j + n == d))
            if n and _wordy(old.words[a + i:a + i + n]) < (1 if edge else least):
                continue
            add(was, a + i, now, c + j, False)
            add(a + i, a + i + n, c + j, c + j + n, True)
            was, now = a + i + n, c + j + n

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
            best = max(((_alike(old.words[slice(*old.lines[i])], new.words[slice(*new.lines[j])]), -i, -j)
                        for i in range(i1, i2) for j in range(j1, j2)), default=best)
        if best[0] < ALIKE:
            # A paragraph split or joined shares long runs with what it became
            by_word(a, b, c, d, 4) if (b - a) * (d - c) <= 4_000_000 else add(a, b, c, d, False)
            return
        i, j = -best[1], -best[2]
        changed(i1, i, j1, j) if i > i1 or j > j1 else None
        by_word(*old.lines[i], *new.lines[j], 2)
        changed(i + 1, i2, j + 1, j2) if i + 1 < i2 or j + 1 < j2 else None

    was, now = ([tuple(p.words[a:b]) for a, b in p.lines] for p in (old, new))
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, was, now, autojunk=False).get_opcodes():
        if tag == "equal":
            add(*tokens(old.lines, i1, i2, 0), *tokens(new.lines, j1, j2, 0), True)
        else:
            changed(i1, i2, j1, j2)
    return out


def _marks_only(words: list) -> bool:
    return not _wordy(words)


def step(old: Page, new: Page, how: list[Block], at: Span) -> Span | None:
    """Where a place in the old page is in the new one."""
    if at.a == at.b:
        return _point(new, how, at)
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
    if words == new.words[a:b]:
        return Span(at.how, a, b)
    if line := _line_moved(old, new, at):
        return line
    if b <= a or (_marks_only(new.words[a:b]) and not _marks_only(words)):
        if not any(x.kept for x in how):
            return None
        if found := _elsewhere(old, new, how, at):
            return found
        # As many of them as before: it may have moved, and few words do not say which one it is
        gone = at.how != "near" and len(_hits(new.words, words)) < len(_hits(old.words, words))
        return Span("removed" if gone else "near", a, a)
    if not any(x.kept for x in how):
        return None
    if not tight and (found := _elsewhere(old, new, how, at)):
        return found
    if not tight and (b - a) * 2 > len(new.words):     # most of the page is not a neighbourhood
        return None
    return Span("rewritten" if tight and at.how in ("same", "rewritten") else "near", a, b)


def _point(new: Page, how: list[Block], at: Span) -> Span | None:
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
    return Span(at.how, to, to)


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
    added = [(a, b) for a, b in new.lines if any(not x.kept and x.c <= a and b <= x.d for x in how)]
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


def follow(at: Span | None, pages: list[Page], anchor: dict, diff=blocks) -> Span | None:
    """`at` in the first page, through every page to the last. The walk can lose what the first and the last page still
    show together (a passage deleted, then written again), so a doubtful end is compared with that too."""
    start = at
    for old, new in zip(pages, pages[1:]):
        if old is new or old.words == new.words:
            continue
        here = step(old, new, diff(old, new), at) if at else None
        if here is None or here.how != "same":
            here = moved(old, new, anchor, at) or here
        at = here
    if start and len(pages) > 2 and (at is None or at.how in ("near", "removed")):
        straight = step(pages[0], pages[-1], diff(pages[0], pages[-1]), start)
        if straight and (at is None or RANK[straight.how] > RANK[at.how]):
            at = straight
    if start and at is None and (again := find(pages[-1], anchor)):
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
           "suffix": p.text[end:end + AROUND], "start": _utf16(p.text, start)}
    if at.a == at.b:
        gap = p.tokens[at.a - 1][1] if at.a else 0
        out["before"] = p.text[max(0, gap - 80):gap].rpartition("\n")[2].strip()
        out["after"] = p.text[gap:gap + 80].strip().partition("\n")[0]
    return out

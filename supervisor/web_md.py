"""Markdown for the web UI: what instances write — answers, documents,
journals — rendered so that it reads as they meant it, and never runs as markup. Stdlib only.

Safety, the one rule: nothing the text holds reaches the page unescaped. The pieces that must not be escaped twice
(code spans, backslash escapes, links) are cut out first and kept as finished, escaped HTML behind placeholders;
everything else is escaped whole before any emphasis is applied; external links go only to http(s) and mailto; images become
links (the page's CSP loads no image from elsewhere); alignment is a class (the CSP allows no inline style).

Blocks: ATX headings (# is the page's h2: the page has its own h1), paragraphs with hard breaks (two trailing spaces
or a backslash), bullet (-, *, + or •), numbered and task lists — nested, tight or loose —, block quotes (nested),
fenced code (``` or ~~~, with its language), tables (with alignment), horizontal rules. Numbered lines starting at 1
or following the last numbered item outside code interrupt paragraphs. A paragraph or list item
written as one line of points, "Lead: a · b · c", is its lead over a bullet list of the points. Inline: `code`, **bold** /
__bold__, *em* / _em_, ~~strike~~, [links](https://…), <https://…> and bare https:// addresses, \\escapes.
Referenced GFM footnotes use generated fragment IDs and render after the body. Their numbers and back links
are omitted from comment anchor text.
"""
from __future__ import annotations

import hashlib
import html
import re
from bisect import bisect_right
from collections import ChainMap
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import reduce
from heapq import merge
from html.parser import HTMLParser
from operator import add

from .web_pages import Html, clean

OPEN, CLOSE = "\ue000", "\ue001"          # placeholder brackets: private-use characters, removed from the input first
SCHEMES = ("http://", "https://", "mailto:")

_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})\s*([^`\s]*)[^`]*$")
_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_HEAD = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_QUOTE = re.compile(r"^ {0,3}> ?")
_ITEM = re.compile(r"^( *)([-*+•]|\d{1,9}[.)])([ \t]+|$)(.*)$")
_TASK = re.compile(r"^\[([ xX])\][ \t]+")
_TABLE_SEP = re.compile(r"^ *\|? *:?-+:? *(\| *:?-+:? *)*\|? *$")
_TABLE_WIDTHS = re.compile(r"^<!--[ \t]*columns:((?:[ \t]*\d{1,3}(?:\.\d+)?%)+)[ \t]*-->$", re.ASCII)
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(?![ \t]*\n)(?:[^\n]*\n)*?---[ \t]*(?:\n|\Z)")


def esc(s: str) -> str:
    return html.escape(s, quote=True)


def render(text: str) -> Html:
    """The whole text, as the page shows it."""
    source = _source(str(text))
    src = _FRONT_MATTER.sub("", source, count=1)
    literals: dict[str, str] = {}
    body, notes = _footnotes(src, literals)
    references: dict[str, str] = {}
    content = _blocks(_numbered_sections(body.split("\n"), references), references)
    if notes:
        key = hashlib.sha256(source.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        seen = set()

        def ref(match: re.Match) -> str:
            n = match[1]
            first = f' id="fnref-{key}-{n}"' if n not in seen else ""
            seen.add(n)
            return f'<sup class="fnref"><a{first} href="#fn-{key}-{n}">{n}</a></sup>'

        rendered = [content, '<section class="footnotes"><hr><ol>']
        for n, note in enumerate(notes, 1):
            local: dict[str, str] = {}
            lines = _numbered_sections(note.split("\n"), local if "]:" in note else None)
            blocks = _blocks(lines, ChainMap(local, references) if local else references)
            back = f'<a class="fnback" href="#fnref-{key}-{n}" aria-label="Back to the text">↩</a>'
            blocks = blocks[:-4] + back + "</p>" if blocks.endswith("</p>") else blocks + back
            rendered.append(f'<li id="fn-{key}-{n}">{blocks}</li>')
        rendered.append("</ol></section>")
        content = _FN_RENDERED.sub(ref, "".join(rendered))
        # A marker that bypassed inline rendering belongs to literal text.
        content = _FN_MARK.sub(lambda m: esc(literals[m[1]]), content)
        content = content.replace(OPEN, "").replace(CLOSE, "")
    return Html(f'<div class="md">{content}</div>')


def _source(text: str) -> str:
    return clean(text).replace(OPEN, "").replace(CLOSE, "").replace("\r\n", "\n").replace("\r", "\n")


# -- inline ----------------------------------------------------------------------------------------------------------
_CODE = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)", re.S)
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^\s<>" + OPEN + CLOSE + r"]+)>")
# The destination never holds a placeholder (a code span or an autolink cut out before): it would expand inside
# href="…" and break out of the attribute (W16, review 2026-10-24). _BARE excludes them the same way.
_URL = r"[^\s()<>" + OPEN + CLOSE + r"]"
_DESTINATION = _URL + r"*(?:\(" + _URL + r"*\)" + _URL + r"*)*"
_LINK_TEXT = r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]"
_LINK = re.compile(_LINK_TEXT + r"\(\s*<?(" + _DESTINATION + r")>?"
                   r"(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_REFERENCE = re.compile(_LINK_TEXT + r"(?:\[([^\[\]]*)\])?")
_DEFINITION = re.compile(r"^ {0,3}\[(?!\^)((?:\\.|[^\\\[\]]){1,999})\]:[ \t]*(?:<([^<>\s]*)>|(" + _DESTINATION + r"))"
                         r"""(?:[ \t]+(?:"(?:\\.|[^\\"])*"|'(?:\\.|[^\\'])*'|\((?:\\.|[^\\()])*\)))?[ \t]*$""")
_BARE = re.compile(r"(?<![\w/@=\"'])(https?://[^\s<>" + OPEN + CLOSE + r"]+)")
_STRONG = (re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"), re.compile(r"(?<![\w_])__(?=\S)(.+?)(?<=\S)__(?![\w_])"))
_EM = (re.compile(r"(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])"),
       re.compile(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])"))
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_PLACE = re.compile(OPEN + r"(\d+)" + CLOSE)
_FN_REF = re.compile(r"\[\^([^\s\[\]\\]+)\]")
_FN_DEF = re.compile(r"^ {0,3}" + _FN_REF.pattern + ":")
_FN_MARK = re.compile(OPEN + r"f(\d+)" + CLOSE)
_FN_RENDERED = re.compile(OPEN + r"r(\d+)" + CLOSE)
_FN_MARK_SPLIT = re.compile("(" + OPEN + r"r\d+" + CLOSE + ")")
_INLINE_TAG = re.compile(r"<(/?)(b|i|s|code)>")


def _anchor(url: str, inner: str) -> str:
    return f'<a href="{esc(url)}" rel="noopener noreferrer" target="_blank">{inner}</a>'



def _footnote_link(url: str, label: str) -> str:
    """Keep note links outside the outer link, reopening any inline formatting."""
    out, tags = [], []
    for part in _FN_MARK_SPLIT.split(label):
        if _FN_RENDERED.fullmatch(part):
            out.append("".join(f"<{tag}>" for tag in tags) + part
                       + "".join(f"</{tag}>" for tag in reversed(tags)))
        elif part:
            opening = "".join(f"<{tag}>" for tag in tags)
            for match in _INLINE_TAG.finditer(part):
                if not match[1]:
                    tags.append(match[2])
                elif tags and tags[-1] == match[2]:
                    tags.pop()
            out.append(_anchor(url, opening + part + "".join(f"</{tag}>" for tag in reversed(tags))))
    return "".join(out)

def _trim_bare_url(url: str) -> tuple[str, str]:
    tail = ""
    while url and (url[-1] in ".,;:!?'\"’”»…" or (url[-1] == ")" and url.count("(") < url.count(")"))):
        url, tail = url[:-1], url[-1] + tail
    return url, tail


def linkify(text: str) -> Html:
    """Escape plain text and link bare HTTP(S) addresses."""
    text = clean(text)
    parts = []
    start = 0
    for match in _BARE.finditer(text):
        url, tail = _trim_bare_url(match[1])
        parts.extend((esc(text[start:match.start()]), _anchor(url, esc(url)), esc(tail)))
        start = match.end()
    parts.append(esc(text[start:]))
    return Html("".join(parts))


def inline(text: str, links: bool = True, kept: list[str] | None = None) -> str:
    """`kept`: the pieces already cut out, when this is a link's label inside inline(): a code span in the label is
    a placeholder of the outer call's (a list of its own raised IndexError: the whole page failed)."""
    return _inline(text, links, kept)


def _reference_key(label: str) -> str:
    return " ".join(label.split()).casefold()


def _reference_url(match: re.Match, references: dict[str, str], raw: dict[str, str] | None = None) -> str | None:
    image, label, reference = match.groups()
    if image or label.startswith("^") or reference and reference.startswith("^"):
        return None
    key = reference or label
    if raw:
        key = _PLACE.sub(lambda mark: raw.get(mark[0], mark[0]), key)
    return references.get(_reference_key(key))


def _inline(text: str, links: bool = True, kept: list[str] | None = None,
            references: dict[str, str] | None = None) -> str:
    kept = [] if kept is None else kept
    raw: dict[str, str] = {}

    def keep(fragment: str, source: str | None = None) -> str:
        kept.append(fragment)
        mark = f"{OPEN}{len(kept) - 1}{CLOSE}"
        if references and source is not None:
            raw[mark] = source
        return mark

    s = _CODE.sub(lambda m: keep(f"<code>{esc(_code_text(m[2]))}</code>", m[0]), text)
    s = _ESCAPE.sub(lambda m: keep(esc(m[1]), m[0]), s)
    if links:
        s = _AUTOLINK.sub(lambda m: keep(_anchor(m[1], esc(m[1]))), s)

        def link(image: str, label: str, url: str) -> str:
            shown = inline(label, links=False, kept=kept) if label.strip() else esc(url)
            if image:
                shown = "🖼 " + (inline(label, links=False, kept=kept) if label.strip() else "image")
            if not url.lower().startswith(SCHEMES):        # javascript:, data:, a path: the text only, never a link
                return keep(shown)
            if OPEN + "r" in shown:
                return keep(_footnote_link(url, shown))
            return keep(_anchor(url, shown))
        s = _LINK.sub(lambda m: link(*m.groups()), s)
        if references:
            def reference(m: re.Match) -> str:
                url = _reference_url(m, references, raw)
                return m[0] if url is None else link(m[1], m[2], url)
            s = _REFERENCE.sub(reference, s)

        def bare(m: re.Match) -> str:
            url, tail = _trim_bare_url(m[1])
            return keep(_anchor(url, esc(url))) + tail
        s = _BARE.sub(bare, s)
    if "[^" in s:
        s = _FN_REF.sub(lambda m: keep(esc(m[0])), s)
    s = esc(s)
    for rx in _STRONG:
        s = rx.sub(r"<b>\1</b>", s)
    s = _STRIKE.sub(r"<s>\1</s>", s)
    for rx in _EM:
        s = rx.sub(r"<i>\1</i>", s)
    while _PLACE.search(s):                               # a kept piece may hold another (a link's label)
        s = _PLACE.sub(lambda m: kept[int(m[1])], s)
    return s.replace(OPEN + "f", OPEN + "r") if OPEN + "f" in s else s


_DOT = re.compile(r"[ \t]+·[ \t]+")
_PAREN = re.compile(r"[()]")
MIN_POINTS = 3                     # "a · b" is a pair of facts on one line, not a list


def points(text: str) -> tuple[str, list[str]] | None:
    """A line of points, "Lead: a · b · c", as (lead with its colon, the points), else None: what the page shows as
    the lead over a bullet list (the instances write their lists this way in chat and in documents alike). A · in a
    code span, a link or (an aside) is its text; the lead is the first point's text up to its last ": "."""
    return _points(text, {})


def _points(text: str, references: dict[str, str]) -> tuple[str, list[str]] | None:
    if not (first := _DOT.search(text)) or not _DOT.search(text, first.end()):
        return None
    shielded = list(text)
    for rx in (_CODE, _LINK, _AUTOLINK):
        for m in rx.finditer(text):
            shielded[m.start():m.end()] = "x" * (m.end() - m.start())
    if references:
        for m in _REFERENCE.finditer(text):
            if _reference_url(m, references) is not None:
                shielded[m.start():m.end()] = "x" * (m.end() - m.start())
    opens, asides = [], []
    for m in _PAREN.finditer("".join(shielded)):
        if m[0] == "(":
            opens.append(m.start())
        elif opens:
            start = opens.pop()
            while asides and asides[-1][0] > start:
                asides.pop()
            asides.append((start, m.end()))
    for start, end in asides:
        shielded[start:end] = "x" * (end - start)
    s = "".join(shielded)
    cuts = [m.span() for m in _DOT.finditer(s)]
    if len(cuts) < MIN_POINTS - 1:
        return None
    if (colon := s[:cuts[0][0]].rfind(": ")) < 0:
        return None
    ends = [colon + 1] + [s for s, _ in cuts] + [len(text)]
    starts = [0, colon + 2] + [e for _, e in cuts]
    lead, *items = [text[a:b].strip() for a, b in zip(starts, ends)]
    return (lead, items) if lead[:-1].strip() and all(items) else None


def plain(text: str, page: bool = False, source: str = "") -> str:
    """One line of Markdown as the page shows its text: what an anchor quoting the rendered document must match. The
    line's block syntax goes as the page drops it (a quote's >, a heading's #, a list marker; a task box is its ☐ or
    ☑; a table row's cells are tab-separated, as comments.js walks a table), then its inline Markdown. `page`: a line
    of points (points()) as the page lays it out too, its lead and each point on a line of its own, as comments.js
    walks a list; without it the line stays one line of text (a rail entry, the terminal panel). `source`: the text
    the line is from. Only a footnote with a note there is dropped; any other [^x] is text."""
    line = clean(str(text)).replace(OPEN, "").replace(CLOSE, "")
    indented = line.startswith(("    ", "\t"))
    line = line.strip()
    while _QUOTE.match(line):
        line = _QUOTE.sub("", line, count=1).strip()
    if (m := _HEAD.match(line)) and m[2] is not None:
        line = m[2]
    elif (m := _ITEM.match(line)) and m[4].strip():
        line = m[4]
        if t := _TASK.match(line):
            line = ("☑ " if t[1] != " " else "☐ ") + line[t.end():]
    elif line.startswith("|") or line.endswith("|"):
        return "\t".join(plain(cell, source=source) for cell in _cells(line))
    if "[^" in line and not indented and (noted := _noted(source)):
        marker = _FN_DEF.match(line)
        if marker and marker[1].casefold() in noted:
            line = line[marker.end():].lstrip(" \t")
        line = _replace_spans(line, ((start, end, "") for start, end, label in _inline_footnotes(line)
                                     if label.casefold() in noted))
    if page and (dotted := points(line)):
        return "\n".join(plain(part) for part in [dotted[0], *dotted[1]])
    return _plain_inline(line)


def _plain_inline(text: str, references: dict[str, str] | None = None) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", _inline(text, references=references)))


def first_line(text: str, quotes: bool = True) -> str:
    """The first line of a text as the page shows it (plain): a line of a list, a rail entry, a push. A fence's
    marker, a rule and a table's separator row are not text; `quotes=False` skips quoted lines too (the operator's
    quote of what they answer is not their message). A footnote's number is not text either; where there is nothing
    else, its note is."""
    text = str(text)
    if "[^" in text:
        body, notes = footnotes(_source(text))
        for part in (body, *notes) if notes else ():
            if shown := _first_line(_FN_MARK.sub("", part), quotes):
                return shown
    return _first_line(text, quotes)


def _first_line(text: str, quotes: bool) -> str:
    for line in _text_lines(text.splitlines()):
        if not line.strip() or _FENCE.match(line) or _HR.match(line) or _TABLE_SEP.match(line) and "-" in line:
            continue
        if not quotes and _QUOTE.match(line):
            continue
        if shown := plain(line).strip():
            return shown
    return ""


def widget_summary(text: str) -> dict:
    """Task items in order, or the first paragraph as plain text."""
    lines = _FRONT_MATTER.sub("", _source(text).removeprefix("\ufeff"), count=1).split("\n")
    quotes = []
    for i, line in enumerate(lines):
        depth = 0
        while quote := _QUOTE.match(line):
            line = line[quote.end():]
            depth += 1
        quotes.append(depth)
        indent = len(line) - len(line.lstrip(" \t"))
        lines[i] = line[:indent].expandtabs(4) + line[indent:]
    tasks, paragraph, first = [], [], []
    references = {}
    pads = []
    close, fence_base, depth = None, 0, 0
    table = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if quotes[i] != depth:
            if close is not None and quotes[i] > depth:     # a > inside the fence is code
                i += 1
                continue
            depth = quotes[i]
            first = first or paragraph
            paragraph, pads, close, table = [], [], None, False
        i += 1
        indent = len(line) - len(line.lstrip(" "))
        if close is not None:
            if not line.strip() or indent >= fence_base:
                if close.match(line[fence_base:]):
                    close = None
                continue
            close = None
        if table and "|" in line:
            continue
        table = False
        if paragraph and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", line):
            paragraph = []
            continue
        while pads and line.strip() and indent < pads[-1]:
            pads.pop()
        base = pads[-1] if pads else 0
        body = line[base:]
        item = _ITEM.match(line) if indent < base + 4 else None
        task = _TASK.match(item[4]) if item else None
        fence = _FENCE.match(item[4][task.end():] if task else item[4]) if item else _FENCE.match(body)
        definition = _DEFINITION.match(body)
        sized = _table_widths(lines, i - 1)
        if sized or _is_table(lines, i - 1):
            table = True
            i = (sized[0] if sized else i - 1) + 2
        elif definition:
            references.setdefault(_reference_key(definition[1]), definition[2] if definition[2] is not None
                                  else definition[3])
        elif not (item or fence or base or indent >= 4 or _HEAD.match(line) or _HR.match(line)
                  or _FN_DEF.match(line)) and line.strip():
            paragraph.append(line.strip())
            continue
        if paragraph:
            first = first or paragraph
            paragraph = []
        if item:
            pads.append(item.start(4))
            if task:
                tasks.append((item[4][task.end():], task[1] != " "))
        if fence:
            close = _fence_close(fence[2])
            fence_base = pads[-1] if pads else 0
    def shown(markdown: str) -> str:
        return " ".join(_plain_inline(markdown, references).split())

    items = [{"text": label, "done": done} for text, done in tasks if (label := shown(text))]
    if items:
        return {"items": items}
    text = shown(" ".join(first or paragraph))
    if len(text) > 300:
        cut = text[:300]
        text = cut if text[300] == " " else cut.rpartition(" ")[0] or cut
    return {"text": text}


def plain_lines(text: str) -> list[str]:
    """Source lines as read by the document anchor walker."""
    source = _source(str(text))
    if "[^" in source:
        walker = _AnchorText()
        walker.feed(str(render(source)))
        walker.close()
        return "".join(walker.text).split("\n")
    return [plain(line, page=True) for line in _text_lines(source.split("\n"))]


def _text_lines(lines: list[str]) -> Iterator[str]:
    # Keep code literal. Use the same block walk to find which comments were actually consumed.
    hidden: set[int] = set()
    if any("columns:" in line for line in lines):
        references: dict[str, str] = {}
        origins: list[int] = []
        source = _source("\n".join(lines))
        front = _FRONT_MATTER.match(source)
        start = source.count("\n", 0, front.end()) if front else 0
        parsed = _numbered_sections(source.split("\n")[start:], references, origins)
        _blocks(parsed, references, hide=lambda index: hidden.add(origins[index] + start))
    return (line for i, line in enumerate(lines) if i not in hidden)



def anchor_text(text: str) -> tuple[str, list[tuple[int, str]]]:
    """The text comments.js reads from the page, and where each heading, list item and table row begins in it."""
    walker = _AnchorText()
    walker.feed(str(render(text)))
    walker.close()
    return "".join(walker.text), walker.marks


class _AnchorText(HTMLParser):
    """Read the rendered text with the same separators as comments.js."""
    def __init__(self):
        super().__init__()
        self.text: list[str] = []
        self.skip = ""
        self.cell = False
        self.size = 0
        self.depth = 0                 # of lists
        self.marks: list[tuple[int, str]] = []       # "h2", "li1", "table" (its first row), "tr" or "p", from its line break on
        self.table = False

    def _add(self, data: str) -> None:
        self.text.append(data)
        self.size += len(data)

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ("sup", "a"):
            cls = dict(attrs).get("class")
            if (tag, cls) in (("sup", "fnref"), ("a", "fnback")):
                self.skip = tag
        if tag in {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "pre", "tr", "blockquote", "br"}:
            self.marks.append((self.size, "table" if tag == "tr" and self.table else tag if tag[0] == "h" or tag == "tr"
                               else f"li{self.depth}" if tag == "li" else "p"))
            self._add("\n")
        if tag in ("ul", "ol"):
            self.depth += 1
        if tag in ("table", "tr"):
            self.table, self.cell = tag == "table", False
        if tag in ("th", "td"):
            if self.cell:
                self._add("\t")
            self.cell = True

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = ""
        elif not self.skip and tag in ("ul", "ol"):
            self.depth -= 1

    def handle_data(self, data):
        if not self.skip:
            self._add(data)

def _code_text(s: str) -> str:
    s = s.replace("\n", " ")
    return s[1:-1] if len(s) > 2 and s[0] == " " and s[-1] == " " and s.strip() else s


def _para(lines: list[str], references: dict[str, str]) -> str:
    """Lines of one paragraph: joined by a space, or by a line break where a line ends in two spaces or a backslash."""
    out = []
    for k, line in enumerate(lines):
        last = k == len(lines) - 1
        hard = not last and (line.endswith("  ") or (line.endswith("\\") and not line.endswith("\\\\")))
        text = line.strip()
        if hard and text.endswith("\\"):
            text = text[:-1].rstrip()
        out.append(_inline(text, references=references) + ("<br>" if hard else "" if last else " "))
    return "".join(out)


# -- blocks ----------------------------------------------------------------------------------------------------------
def _starts_block(line: str) -> bool:
    """A line that ends a paragraph above it without a blank line."""
    if _FENCE.match(line) or _HR.match(line) or _QUOTE.match(line):
        return True
    if (m := _HEAD.match(line)) and m[2] is not None:
        return True
    m = _ITEM.match(line)
    return bool(m and m[4].strip() and (not m[2][0].isdigit() or m[2][:-1] == "1"))


def _fence_close(fence: str) -> re.Pattern:
    return re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$")



# Offsets refer to the original source, including when a note's lines are dedented.
@dataclass
class _Footnote:
    label: str
    start: int
    end: int
    label_start: int
    lines: list[tuple[int, str, int]]

    @property
    def text(self) -> str:
        return "\n".join(line for _, line, _ in self.lines)


def _footnote_lines(text: str) -> list[tuple[int, str, int]]:
    return [(m.start(), m[1], m.end()) for m in re.finditer(r"([^\r\n]*)(?:\r\n|[\r\n]|$)", text) if m[0]]


def _replace_spans(text: str, spans: Iterator[tuple[int, int, str]]) -> str:
    pieces = []
    pos = 0
    for start, end, value in spans:
        pieces.extend((text[pos:start], value))
        pos = end
    return "".join(pieces) + text[pos:] if pieces else text


_FN_INLINE = re.compile(r"\\[^\n]|" + "`+|" + _FN_REF.pattern)
_BACKTICKS = re.compile("`+")


def _inline_footnotes(text: str) -> Iterator[tuple[int, int, str]]:
    """Find references in an inline block. An unmatched backtick run is text."""
    runs: dict[int, list[int]] = {}
    if "`" in text:
        for tick in _BACKTICKS.finditer(text):
            runs.setdefault(len(tick[0]), []).append(tick.start())
    pos = 0
    while match := _FN_INLINE.search(text, pos):
        pos = match.end()
        if match[1] is not None:
            yield match.start(), pos, match[1]
        elif match[0][0] == "`":
            size = len(match[0])
            candidates = runs.get(size, ())
            following = bisect_right(candidates, match.start())
            if following < len(candidates):
                pos = candidates[following] + size


def _note(lines: list[tuple[int, str, int]], i: int, marker: re.Match) -> tuple[int, _Footnote]:
    start, line, end = lines[i]
    content = line[marker.end():].lstrip(" \t")
    body = [(start + len(line) - len(content), content, end)]
    i += 1
    pending = []
    close = None

    def paragraph(text: str) -> bool:
        nonlocal close
        if close is not None:
            if close.match(text):
                close = None
            return False
        if fence := _FENCE.match(text):
            close = _fence_close(fence[2])
            return False
        return bool(text.strip() and not _starts_block(text) and not _ITEM.match(text)
                    and not _HEAD.match(text) and not _DEFINITION.match(text) and not _FN_DEF.match(text)
                    and not text.startswith(("    ", "\t")))

    lazy = paragraph(content)
    while i < len(lines):
        at, line, stop = lines[i]
        if not line.strip():
            pending.append((at, "", stop))
            i += 1
            continue
        indent = re.match(r"^(?: {4}| {0,3}\t)", line)
        if indent:
            pad = indent.end()
        elif not pending and lazy and paragraph(line) and not _is_note_table(lines, i):
            pad = 0
        else:
            break
        content = line[pad:]
        body.extend(pending)
        pending.clear()
        body.append((at + pad, content, stop))
        end = stop
        lazy = paragraph(content) if indent else True
        i += 1
    return i - len(pending), _Footnote(marker[1], start, end, start + marker.start(1), body)


def _is_note_table(lines: list[tuple[int, str, int]], i: int) -> bool:
    return i + 1 < len(lines) and "|" in lines[i][1] and "-" in lines[i + 1][1] and bool(
        _TABLE_SEP.match(lines[i + 1][1]))


def _scan_footnotes(lines: list[tuple[int, str, int]], definitions: bool = True
                    ) -> tuple[list[_Footnote], list[tuple[int, int, str]]]:
    notes, refs, inline = [], [], []
    containers: list[int] = []             # 0 is a quote, positive values are list content columns
    close = None

    def flush() -> None:
        if not inline:
            return
        if any("[^" in line for _, line in inline):
            text = "\n".join(line for _, line in inline)
            row = offset = 0
            for start, end, label in _inline_footnotes(text):
                while start >= offset + len(inline[row][1]) + 1:
                    offset += len(inline[row][1]) + 1
                    row += 1
                at = inline[row][0] - offset
                refs.append((at + start, at + end, label))
        inline.clear()

    i = 0
    while i < len(lines):
        at, line, _ = lines[i]
        rest = line
        depth = 0
        for pad in containers:
            if pad == 0:
                quote = _QUOTE.match(rest)
                if not quote:
                    break
                rest = rest[quote.end():]
            elif rest.strip():
                if not rest.startswith(" " * pad):
                    break
                rest = rest[pad:]
            depth += 1
        if depth != len(containers):
            del containers[depth:]
            close = None
            flush()
        if close is not None:
            if close.match(rest):
                close = None
            i += 1
            continue
        while len(containers) < MAX_DEPTH:
            if quote := _QUOTE.match(rest):
                containers.append(0)
                rest = rest[quote.end():]
            elif (item := _ITEM.match(rest)) and len(item[1]) <= 3 and item[4].strip() and (
                    not inline or not item[2][0].isdigit() or item[2][:-1] == "1"
                    or depth != len(containers) or len(rest) == len(line)):
                flush()
                containers.append(item.start(4))
                rest = _TASK.sub("", item[4], count=1)
            else:
                break
        marker = _FN_DEF.match(rest)
        if marker and definitions and not containers:
            flush()
            i, note = _note(lines, i, marker)
            notes.append(note)
            continue
        at += len(line) - len(rest)
        if fence := _FENCE.match(rest):
            close = _fence_close(fence[2])
            flush()
        elif not rest.strip() or rest.startswith(("    ", "\t")) or _HR.match(rest):
            flush()
        elif (head := _HEAD.match(rest)) and head[2] is not None:
            flush()
            inline.append((at + head.start(2), head[2]))
            flush()
        elif marker or _DEFINITION.match(rest):
            flush()
            if marker:
                inline.append((at + marker.end(), rest[marker.end():]))
                flush()
        else:
            inline.append((at, rest))
        i += 1
    flush()
    return notes, refs


def _noted(text: str) -> set[str]:
    """The labels that have a note in this text."""
    if "[^" not in text:
        return set()
    return {note.label.casefold() for note in _scan_footnotes(_footnote_lines(_source(text)))[0]}


def footnotes(text: str) -> tuple[str, list[str]]:
    """Return Markdown body and ordered notes, with numbered internal reference markers."""
    return _footnotes(text)


def _footnotes(text: str, literals: dict[str, str] | None = None) -> tuple[str, list[str]]:
    if "[^" not in text:
        return text, []
    definitions, refs = _scan_footnotes(_footnote_lines(text))
    first: dict[str, _Footnote] = {}
    for note in definitions:
        first.setdefault(note.label.casefold(), note)
    numbers: dict[str, int] = {}
    order: list[_Footnote] = []

    def marks(refs: list[tuple[int, int, str]]) -> Iterator[tuple[int, int, str]]:
        for start, end, label in refs:
            key = label.casefold()
            if key not in first:
                continue
            if key not in numbers:
                numbers[key] = len(order) + 1
                order.append(first[key])
                if literals is not None:
                    literals[str(numbers[key])] = f"[^{label}]"
            yield start, end, f"{OPEN}f{numbers[key]}{CLOSE}"

    body_marks = list(marks(refs))
    notes = []
    for note in order:
        source = note.text
        _, refs = _scan_footnotes(_footnote_lines(source), definitions=False)
        notes.append(_replace_spans(source, marks(refs)))
    removed = [(note.start, note.end, "") for note in definitions
               if note.label.casefold() in numbers and first[note.label.casefold()] is note]
    return _replace_spans(text, merge(body_marks, removed)), notes


def _merge_footnotes(base: str, theirs: str, mine: str) -> tuple[str, str, str, list[str], dict[str, str]]:
    """Lift new notes out of the line merge and keep mine's labels on collisions. Returns the three texts with their
    references as docs.REF tokens, the notes lifted, and theirs of those by label."""
    from .docs import REF, REF_END
    if any(mark in text for text in (base, theirs, mine) for mark in (REF, REF_END)):
        return base, theirs, mine, [], {}
    sources = [_scan_footnotes(_footnote_lines(text)) if "[^" in text else ([], [])
               for text in (base, theirs, mine)]
    existing = {note.label.casefold() for note in sources[0][0]}

    def additions(notes: list[_Footnote]) -> list[_Footnote]:
        return [note for note in notes if note.label.casefold() not in existing]

    def first(notes: list[_Footnote]) -> dict[str, _Footnote]:
        result = {}
        for note in notes:
            result.setdefault(note.label.casefold(), note)
        return result

    their_notes, my_notes = additions(sources[1][0]), additions(sources[2][0])
    other, ours = first(their_notes), first(my_notes)
    noted = {note.label.casefold() for notes, _ in sources for note in notes}
    if not other:
        return base, theirs, mine, [], {}
    collisions = [label for label, note in other.items() if label in ours and note.text != ours[label].text]
    if collisions:
        their_refs = list(sources[1][1])
        used = noted.copy()
        for side, (notes, refs) in enumerate(sources):
            used.update(label.casefold() for _, _, label in refs)
            for note in notes:
                _, note_refs = _scan_footnotes(note.lines, definitions=False)
                used.update(label.casefold() for _, _, label in note_refs)
                if side == 1:
                    their_refs.extend(note_refs)

        renames = {}
        number = 1
        for label in collisions:
            while str(number) in used:
                number += 1
            renames[label] = str(number)
            number += 1

        edits = [(start + 2, end - 1, renames[label.casefold()]) for start, end, label in their_refs
                 if label.casefold() in renames]
        edits.extend((note.label_start, note.label_start + len(note.label), renames[note.label.casefold()])
                     for note in their_notes if note.label.casefold() in renames)
        theirs = _replace_spans(theirs, sorted(edits))
        their_notes = additions(_scan_footnotes(_footnote_lines(theirs))[0])
        other = first(their_notes)
        noted.update(renames.values())

    def lift(text: str, notes: list[_Footnote]) -> str:
        if not notes:
            return text
        lifted = _replace_spans(text, ((note.start, note.end, "") for note in notes))
        if lifted.strip() and not text[notes[-1].end:].strip():
            # The separator before the notes can introduce a newline on a document that had none.
            newline = ("\r\n" if lifted.endswith("\r\n") else "\n") if base.endswith(("\r", "\n")) else ""
            return lifted.rstrip("\r\n") + newline
        return lifted

    added = [theirs[note.start:note.end] for note in their_notes]
    added.extend(mine[note.start:note.end] for note in my_notes
                 if (key := note.label.casefold()) not in other or note is not ours[key])

    def tokens(text: str) -> str:
        return _replace_spans(text, ((start, end, f"{REF}{label}{REF_END}")
                                     for start, end, label in _scan_footnotes(_footnote_lines(text))[1]
                                     if label.casefold() in noted))

    return (tokens(base), tokens(lift(theirs, their_notes)), tokens(lift(mine, my_notes)), added,
            {label: theirs[note.start:note.end] for label, note in other.items()})


def _append_footnotes(text: str, notes: list[str]) -> str:
    definitions, _ = _scan_footnotes(_footnote_lines(text))
    end = definitions[-1].end if definitions else len(text)
    suffix = text[end:]
    prefix = text[:end].rstrip("\r\n")
    newline = "\r\n" if "\r\n" in text or "\r\n" in notes[0] else "\n"
    block = (newline * 2).join(note.rstrip("\r\n") for note in notes)
    return (prefix + newline * 2 if prefix else "") + block + (
        newline * 2 + suffix.lstrip("\r\n") if suffix.strip() else newline)


def _numbered_sections(lines: list[str], references: dict[str, str] | None = None,
                       origins: list[int] | None = None) -> list[str]:
    """Separate sequential numbered sections and optionally collect reference definitions outside code."""
    out = []
    close = None
    fence_depth = fence_base = 0
    last = None
    previous_plain = False
    previous_quote = ""
    list_indent = None
    separated = True
    in_table = False

    def keep(line: str, index: int) -> None:
        out.append(line)
        if origins is not None:
            origins.append(index)

    for index, line in enumerate(lines):
        if close is not None:
            content, depth = line, 0
            while depth < fence_depth and (m := _QUOTE.match(content)):
                content = content[m.end():]
                depth += 1
            exits_item = (fence_base and content.strip() and not content.startswith(" " * fence_base)
                          and (not lines[index - 1].strip() or _ITEM.match(content) or _starts_block(content)))
            if depth == fence_depth and not exits_item:
                relative = content[fence_base:] if content.startswith(" " * fence_base) else content
                if close.match(relative):
                    close = None
                keep(line, index)
                previous_plain = False
                continue
            close = None
        body, quote = line, ""
        while m := _QUOTE.match(body):
            quote += m[0]
            body = body[m.end():]
        if quote != previous_quote:
            previous_plain, list_indent = False, None
        previous_quote = quote
        base = list_indent or 0
        prefix = base if body.startswith(" " * base) else 0
        relative = body[prefix:]
        if m := _FENCE.match(relative):
            close = _fence_close(m[2])
            fence_depth, fence_base = quote.count(">"), prefix
            keep(line, index)
            previous_plain = False
            continue
        if not body.strip():
            keep(line, index)
            previous_plain, separated, in_table = False, True, False
            continue
        next_body = lines[index + 1] if index + 1 < len(lines) else ""
        while m := _QUOTE.match(next_body):
            next_body = next_body[m.end():]
        in_table = "|" in body and (in_table or bool(_TABLE_SEP.match(next_body)) and "-" in next_body)
        indent = len(body) - len(body.lstrip(" "))
        if indent >= base + 4 or in_table:
            keep(line, index)
            previous_plain = False
            continue
        if references is not None and (definition := _DEFINITION.match(line)):
            label = _reference_key(definition[1])
            url = definition[2] if definition[2] is not None else definition[3]
            if label and not label.startswith("^") and (url or definition[2] is not None):
                references.setdefault(label, url)
                continue
        item = _ITEM.match(body)
        number = int(item[2][:-1]) if item and item[2][0].isdigit() and item[4].strip() else None
        interrupts = number == 1 or last is not None and number == last + 1
        is_item = item and item[4].strip() and (number is None or not previous_plain or interrupts)
        if number is not None and is_item:
            if previous_plain and interrupts and number != 1:
                keep(quote, -index - 1)                    # synthetic blank, with no source line to hide
            last = number
        if is_item:
            list_indent = item.start(4)
            if m := _FENCE.match(_TASK.sub("", item[4], count=1)):
                close = _fence_close(m[2])
                fence_depth, fence_base = quote.count(">"), list_indent
        elif list_indent is not None and indent < list_indent and separated:
            list_indent = None
        previous_plain = not is_item and not _starts_block(body) and list_indent is None
        separated = False
        keep(line, index)
    return out


def fenced(lines: list[str], i: int) -> tuple[int, str] | None:
    """The fenced code block opening at lines[i] (``` or ~~~, with its language), to its closing fence or the end of
    the text: (the line after it, its html). None when lines[i] opens none. The operator's own turns show their code
    this way too (web_views._my_text)."""
    if not (m := _FENCE.match(lines[i])):
        return None
    indent, fence, lang = len(m[1]), m[2], m[3]
    close = _fence_close(fence)
    body = []
    i += 1
    while i < len(lines) and not close.match(lines[i]):
        body.append(lines[i][indent:] if lines[i][:indent].strip() == "" else lines[i])
        i += 1
    label = f' data-lang="{esc(lang)}"' if lang else ""
    return i + 1, f'<pre class="code"{label}><code>{esc(chr(10).join(body))}</code></pre>'   # past the closing fence


MAX_DEPTH = 16                     # quotes and lists nested deeper show as text: they never break the page


def _blocks(lines: list[str], references: dict[str, str], tight: bool = False, depth: int = 0,
            hide: Callable[[int], None] | None = None) -> str:
    if depth >= MAX_DEPTH:
        return f"<p>{esc(' '.join(l.strip() for l in lines if l.strip()))}</p>"
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if code := fenced(lines, i):
            i, rendered = code
            out.append(rendered)
            continue
        if _HR.match(line):
            out.append("<hr>")
            i += 1
            continue
        if (m := _HEAD.match(line)) and m[2] is not None:
            n = min(6, len(m[1]) + 1)                       # the page has its own h1
            out.append(f"<h{n}>{_inline(m[2], references=references)}</h{n}>")
            i += 1
            continue
        if _QUOTE.match(line):
            start = i
            body = []
            while i < len(lines) and _QUOTE.match(lines[i]):
                body.append(_QUOTE.sub("", lines[i], count=1))
                i += 1
            quote_hide = None if hide is None else lambda index: hide(start + index)
            out.append(f"<blockquote>{_blocks(body, references, depth=depth + 1, hide=quote_hide)}</blockquote>")
            continue
        widths = None
        if sized := _table_widths(lines, i):
            if hide is not None:
                for index in range(i, sized[0]):
                    hide(index)
            i, widths = sized
            line = lines[i]
        if _is_table(lines, i):
            rows = [line]
            seps = lines[i + 1]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(lines[i])
                i += 1
            out.append(_table(rows, seps, references, widths))
            continue
        if (m := _ITEM.match(line)) and m[4].strip():
            i, rendered = _list(lines, i, depth, references, hide)
            out.append(rendered)
            continue
        para = [line]
        i += 1
        while i < len(lines) and lines[i].strip() and not _starts_block(lines[i]) and not (
                "|" in lines[i] and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1])) and not _table_widths(lines, i):
            para.append(lines[i])
            i += 1
        if dotted := _points(" ".join(l.strip() for l in para), references):
            lead, items = dotted
            lead = _inline(lead, references=references)
            out.append((lead if tight else f"<p>{lead}</p>") + "<ul>" +
                       "".join(f"<li>{_inline(item, references=references)}</li>" for item in items) + "</ul>")
            continue
        rendered = _para(para, references)
        out.append(rendered if tight else f"<p>{rendered}</p>")
    return "".join(out)


def _cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


def _is_table(lines: list[str], i: int) -> bool:
    return i + 1 < len(lines) and "|" in lines[i] and bool(_TABLE_SEP.match(lines[i + 1])) and "-" in lines[i + 1]


def _table_widths(lines: list[str], i: int) -> tuple[int, list[float]] | None:
    if not (match := _TABLE_WIDTHS.fullmatch(lines[i].strip())):
        return None
    j = i + 1
    if j < len(lines) and not lines[j].strip():
        j += 1
    if not _is_table(lines, j):
        return None
    try:
        widths = [float(part[:-1]) for part in match[1].split()]
    except ValueError:                                      # adjacent percentages lack the editor's required space
        return None
    if len(widths) == len(_cells(lines[j])) and all(w > 0 for w in widths) and _width_total(widths) <= 100 + 1e-9:
        return j, widths
    return None


def _width_total(widths: list[float]) -> float:
    return reduce(add, widths, 0.0)                         # match the editor's left-to-right addition


def _table(rows: list[str], seps: str, references: dict[str, str], widths: list[float] | None = None) -> str:
    align = []
    for c in _cells(seps):
        align.append("c" if c.startswith(":") and c.endswith(":") else "r" if c.endswith(":") else
                     "l" if c.startswith(":") else "")
    head = [_inline(cell, references=references) for cell in _cells(rows[0])]
    cls = lambda k: f' class="al-{align[k]}"' if k < len(align) and align[k] else ""
    ths = "".join(f"<th{cls(k)}>{x}</th>" for k, x in enumerate(head))
    labels = [html.unescape(re.sub(r"<[^>]*>", "", _FN_RENDERED.sub("", x) if OPEN + "r" in x else x)) for x in head]
    trs = []
    for r in rows[1:]:
        cells = _cells(r)
        cells += [""] * (len(head) - len(cells))
        trs.append("<tr>" + "".join(
            f'<td data-label="{esc(labels[k]) if k < len(head) else ""}"{cls(k)}>{_inline(v, references=references)}</td>'
            for k, v in enumerate(cells[:max(len(head), 1)])) + "</tr>")
    cols = ""
    if widths:
        # The shares as written: web.js sizes the columns from them (the CSP refuses style attributes) and the Word
        # export reads them exactly.
        cols = f'<colgroup data-widths="{" ".join(f"{w:g}" for w in widths)}">' + "<col>" * len(widths) + "</colgroup>"
    return (f'<div class="tablewrap"><table class="md">{cols}<thead><tr>{ths}</tr></thead><tbody>{"".join(trs)}</tbody>'
            "</table></div>")


def _list(lines: list[str], i: int, depth: int, references: dict[str, str],
          hide: Callable[[int], None] | None = None) -> tuple[int, str]:
    """One list from lines[i]: its items (each rendered as blocks of its own lines), until a line that is neither an
    item of the same kind at this indentation nor indented under one. (next line, html)"""
    first = _ITEM.match(lines[i])
    base = len(first[1])
    ordered = first[2][0].isdigit()
    start = int(first[2][:-1]) if ordered else 1
    items: list[list[str]] = []
    positions: list[list[int]] = []
    loose = False
    blank_before = False
    while i < len(lines):
        line = lines[i]
        m = _ITEM.match(line)
        if m and len(m[1]) <= base + 1 and m[2][0].isdigit() == ordered and len(m[1]) >= base - 1:
            if blank_before and items:
                loose = True
            pad = len(m[1]) + len(m[2]) + (len(m[3]) if m[4] else 1)
            items.append([" " * pad + m[4]] if m[4] else [])
            positions.append([i] if m[4] else [])
            items[-1].insert(0, f"\0{pad}")                 # where this item's content starts
            blank_before = False
            i += 1
            continue
        if not line.strip():
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            nxt = lines[j] if j < len(lines) else ""
            n = _ITEM.match(nxt)
            pad = int(items[-1][0][1:]) if items else base + 2
            inside = nxt.strip() and len(nxt) - len(nxt.lstrip()) >= min(pad, base + 2)
            same = n and len(n[1]) <= base + 1 and n[2][0].isdigit() == ordered and len(n[1]) >= base - 1
            if not (inside or same):
                break
            if inside and items:
                items[-1].append("")
                positions[-1].append(i)
            blank_before = True
            i += 1
            continue
        indent = len(line) - len(line.lstrip())
        if items and (indent > base or (not blank_before and not _starts_block(line) and not m)):
            items[-1].append(line)                           # indented under the item, or a lazy continuation
            positions[-1].append(i)
            if blank_before and indent > base:
                loose = True
            blank_before = False
            i += 1
            continue
        break
    tag = "ol" if ordered else "ul"
    attr = f' start="{start}"' if ordered and start != 1 else ""
    lis = []
    for item, indices in zip(items, positions):
        pad = int(item[0][1:])
        body = [l[pad:] if l[:pad].strip() == "" else l.lstrip() for l in item[1:]]
        box = ""
        if body and (t := _TASK.match(body[0])):
            done = t[1] != " "
            box = f'<span class="task{" done" if done else ""}" aria-label="{"done" if done else "to do"}">' \
                  f'{"☑" if done else "☐"}</span> '
            body[0] = body[0][t.end():]
        elif references and body and body[0].rstrip() in ("[ ]", "[x]", "[X]"):
            body[0] = "\\" + body[0]
        item_hide = None if hide is None else lambda index: hide(indices[index])
        content = _blocks(body, references, tight=not loose, depth=depth + 1, hide=item_hide)
        lis.append(f'<li{" class=" + chr(34) + "task-item" + chr(34) if box else ""}>{box}{content}</li>')
    return i, f"<{tag}{attr}>{''.join(lis)}</{tag}>"

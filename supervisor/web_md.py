"""Markdown for the web UI: what instances write — answers, documents,
journals — rendered so that it reads as they meant it, and never runs as markup. Stdlib only.

Safety, the one rule: nothing the text holds reaches the page unescaped. The pieces that must not be escaped twice
(code spans, backslash escapes, links) are cut out first and kept as finished, escaped HTML behind placeholders;
everything else is escaped whole before any emphasis is applied; links go only to http(s) and mailto; images become
links (the page's CSP loads no image from elsewhere); alignment is a class (the CSP allows no inline style).

Blocks: ATX headings (# is the page's h2: the page has its own h1), paragraphs with hard breaks (two trailing spaces
or a backslash), bullet (-, *, + or •), numbered and task lists — nested, tight or loose —, block quotes (nested),
fenced code (``` or ~~~, with its language), tables (with alignment), horizontal rules. Numbered lines starting at 1
or following the last numbered item outside code interrupt paragraphs. A paragraph or list item
written as one line of points, "Lead: a · b · c", is its lead over a bullet list of the points. Inline: `code`, **bold** /
__bold__, *em* / _em_, ~~strike~~, [links](https://…), <https://…> and bare https:// addresses, \\escapes.
"""
from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator
from functools import reduce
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
    src = _FRONT_MATTER.sub("", _source(str(text)), count=1)
    references: dict[str, str] = {}
    lines = _numbered_sections(src.split("\n"), references)
    return Html(f'<div class="md">{_blocks(lines, references)}</div>')


def _source(text: str) -> str:
    return clean(text).replace(OPEN, "").replace(CLOSE, "").replace("\r\n", "\n").replace("\r", "\n")


# -- inline ----------------------------------------------------------------------------------------------------------
_CODE = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)", re.S)
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^\s<>]+)>")
# The destination never holds a placeholder (a code span or an autolink cut out before): it would expand inside
# href="…" and break out of the attribute (W16, review 2026-10-24). _BARE excludes them the same way.
_URL = r"[^\s()<>" + OPEN + CLOSE + r"]"
_DESTINATION = _URL + r"*(?:\(" + _URL + r"*\)" + _URL + r"*)*"
_LINK_TEXT = r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]"
_LINK = re.compile(_LINK_TEXT + r"\(\s*<?(" + _DESTINATION + r")>?"
                   r"(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_REFERENCE = re.compile(_LINK_TEXT + r"(?:\[([^\[\]]*)\])?")
_DEFINITION = re.compile(r"^ {0,3}\[((?:\\.|[^\\\[\]]){1,999})\]:[ \t]*(?:<([^<>\s]*)>|(" + _DESTINATION + r"))"
                         r"""(?:[ \t]+(?:"(?:\\.|[^\\"])*"|'(?:\\.|[^\\'])*'|\((?:\\.|[^\\()])*\)))?[ \t]*$""")
_BARE = re.compile(r"(?<![\w/@=\"'])(https?://[^\s<>" + OPEN + CLOSE + r"]+)")
_STRONG = (re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"), re.compile(r"(?<![\w_])__(?=\S)(.+?)(?<=\S)__(?![\w_])"))
_EM = (re.compile(r"(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])"),
       re.compile(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])"))
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_PLACE = re.compile(OPEN + r"(\d+)" + CLOSE)


def _anchor(url: str, inner: str) -> str:
    return f'<a href="{esc(url)}" rel="noopener noreferrer" target="_blank">{inner}</a>'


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
    if image or label.startswith("^"):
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
    s = esc(s)
    for rx in _STRONG:
        s = rx.sub(r"<b>\1</b>", s)
    s = _STRIKE.sub(r"<s>\1</s>", s)
    for rx in _EM:
        s = rx.sub(r"<i>\1</i>", s)
    while _PLACE.search(s):                               # a kept piece may hold another (a link's label)
        s = _PLACE.sub(lambda m: kept[int(m[1])], s)
    return s


_DOT = re.compile(r"[ \t]+·[ \t]+")
_PAREN = re.compile(r"\([^()]*\)")
MIN_POINTS = 3                     # "a · b" is a pair of facts on one line, not a list


def points(text: str) -> tuple[str, list[str]] | None:
    """A line of points, "Lead: a · b · c", as (lead with its colon, the points), else None: what the page shows as
    the lead over a bullet list (the instances write their lists this way in chat and in documents alike). A · in a
    code span, a link or (an aside) is its text; the lead is the first point's text up to its last ": "."""
    return _points(text, {})


def _points(text: str, references: dict[str, str]) -> tuple[str, list[str]] | None:
    shielded = list(text)
    for rx in (_CODE, _LINK, _AUTOLINK):
        for m in rx.finditer(text):
            shielded[m.start():m.end()] = "x" * (m.end() - m.start())
    if references:
        for m in _REFERENCE.finditer(text):
            if _reference_url(m, references) is not None:
                shielded[m.start():m.end()] = "x" * (m.end() - m.start())
    s = "".join(shielded)
    while m := _PAREN.search(s):                          # innermost first, so nested asides are shielded whole
        s = s[:m.start()] + "x" * (m.end() - m.start()) + s[m.end():]
    cuts = [m.span() for m in _DOT.finditer(s)]
    if len(cuts) < MIN_POINTS - 1:
        return None
    if (colon := s[:cuts[0][0]].rfind(": ")) < 0:
        return None
    ends = [colon + 1] + [s for s, _ in cuts] + [len(text)]
    starts = [0, colon + 2] + [e for _, e in cuts]
    lead, *items = [text[a:b].strip() for a, b in zip(starts, ends)]
    return (lead, items) if lead[:-1].strip() and all(items) else None


def plain(text: str, page: bool = False) -> str:
    """One line of Markdown as the page shows its text: what an anchor quoting the rendered document must match. The
    line's block syntax goes as the page drops it (a quote's >, a heading's #, a list marker; a task box is its ☐ or
    ☑; a table row's cells are tab-separated, as comments.js walks a table), then its inline Markdown. `page`: a line
    of points (points()) as the page lays it out too, its lead and each point on a line of its own, as comments.js
    walks a list; without it the line stays one line of text (a rail entry, the terminal panel)."""
    line = clean(str(text)).replace(OPEN, "").replace(CLOSE, "").strip()
    while _QUOTE.match(line):
        line = _QUOTE.sub("", line, count=1).strip()
    if (m := _HEAD.match(line)) and m[2] is not None:
        line = m[2]
    elif (m := _ITEM.match(line)) and m[4].strip():
        line = m[4]
        if t := _TASK.match(line):
            line = ("☑ " if t[1] != " " else "☐ ") + line[t.end():]
    elif line.startswith("|") or line.endswith("|"):
        return "\t".join(plain(cell) for cell in _cells(line))
    if page and (dotted := points(line)):
        return "\n".join(plain(part) for part in [dotted[0], *dotted[1]])
    return html.unescape(re.sub(r"<[^>]*>", "", inline(line)))


def first_line(text: str, quotes: bool = True) -> str:
    """The first line of a text as the page shows it (plain): a line of a list, a rail entry, a push. A fence's
    marker, a rule and a table's separator row are not text; `quotes=False` skips quoted lines too (the operator's
    quote of what they answer is not their message)."""
    for line in _text_lines(str(text).splitlines()):
        if not line.strip() or _FENCE.match(line) or _HR.match(line) or _TABLE_SEP.match(line) and "-" in line:
            continue
        if not quotes and _QUOTE.match(line):
            continue
        if shown := plain(line).strip():
            return shown
    return ""


def plain_lines(text: str) -> list[str]:
    """Source lines as read by the document anchor walker."""
    return [plain(line, page=True) for line in _text_lines(_source(str(text)).split("\n"))]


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
            if m := _FENCE.match(item[4]):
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
    labels = [html.unescape(re.sub(r"<[^>]*>", "", x)) for x in head]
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

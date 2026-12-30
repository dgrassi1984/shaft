"""Write a Word document from the HTML produced by the Markdown renderer."""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from xml.sax.saxutils import escape

from .web_md import SCHEMES, _LINK, _width_total
from .web_views import markdown

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006"
_R = f"{_OFFICE}/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml"
_HEADINGS = {f"h{n}": max(1, n - 1) for n in range(1, 7)}
_BLOCK_TAGS = _HEADINGS.keys() | {"p", "div", "blockquote", "ul", "ol", "pre", "hr", "table"}
_RUN_TAGS = {"b": "b", "strong": "b", "i": "i", "em": "i", "s": "strike", "del": "strike", "u": "u"}
_ALIGN = {"al-l": "left", "al-c": "center", "al-r": "right"}
_BORDER = 'w:val="single" w:sz="4" w:color="B0B0B0"'
_MONOSPACE = '<w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/>'
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


# Body text is 11 pt Arial (Google Docs' own default); sizes in half-points, widths in twentieths of a point.
_FONT = "Arial"
_INK = "1F1F1F"
_BODY_SIZE = 22
_TEXT_WIDTH = 9360  # US Letter minus 1-inch margins, the page the document section sets
_CELL_PAD_V = 60
_CELL_PADS = (100, 60)  # left/right cell padding: roomy, then tight for tables that need the space
_TABLE_SIZES = (_BODY_SIZE, 20, 18, 16)  # a table too wide at body size steps down to 8 pt before it wraps words
_TABLE_BORDER = 'w:val="single" w:sz="4" w:space="0" w:color="BFC5CC"'
_HEADER_FILL = "EEF1F4"
_NO_VALUE = {"-", "–", "—", "n/a", "n.a.", "n.d.", "nd"}
_UNIT = r"(?:%|€|\$|£|[kKmM]|[kKmM]€|mln|mld|mrd|bn|x|×|pp|bp|pt|EUR|USD|GBP)"
_NUMBER = re.compile(r"[-+−–(]?\s*(?:[€$£]|EUR|USD|GBP)?\s*[-+−]?\d[\d.,'’ \u00a0\u202f\u2009]*"
                     r"(?:\s*" + _UNIT + r"(?:\s*[€$£])?)?\)?")
_DATE = re.compile(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}")
_BREAK = re.compile(r"[ \t\n]+")  # where a line may wrap: not at the no-break spaces inside an amount
# Arial advance widths in em, by character class: what a table column needs before its words wrap.
_NARROW = set(" \u00a0\u202f\u2009.,:;'’!|iIjlft()[]-/·")
_WIDE = set("mwMW@%")


def _text_width(text: str, size: int, bold: bool) -> float:
    """Width of `text` in twips at `size` half-points, estimated from Arial's character widths."""
    em = sum(0.28 if ch in _NARROW else 0.89 if ch in _WIDE else 0.67 if ch.isupper() else 0.56 for ch in text)
    return em * size * 10 * (1.07 if bold else 1.0)


def _layout(texts, headers, columns):
    """Font size, side padding and column widths for one table, summing to the text width.

    Each column needs at least its longest word and would like its longest cell on one line. The table takes the
    largest font that fits every column's longest word; the room left goes to the columns in proportion to how
    much more they would like, as a browser's automatic table layout does."""
    smallest, tight = _TABLE_SIZES[-1], _TEXT_WIDTH / columns
    for size in _TABLE_SIZES:
        for pad in _CELL_PADS:
            fair = max(0.0, _TEXT_WIDTH / columns - 2 * pad - 30)
            least, most = [0.0] * columns, [0.0] * columns
            for cells, header in zip(texts, headers):
                for column, text in enumerate(cells[:columns]):
                    words = [w for w in _BREAK.split(text) if w] or [""]
                    # A word wider than an even share even at the smallest size (a long link) wraps inside itself,
                    # rather than shrink the table or squeeze the other columns.
                    longest = max(_text_width(w, size, header) if _text_width(w, smallest, header) <= tight
                                  else min(_text_width(w, size, header), fair) for w in words)
                    least[column] = max(least[column], longest)
                    most[column] = max(most[column], _text_width(text, size, header))
            least = [w + 2 * pad + 30 for w in least]
            most = [max(w + 2 * pad + 30, lo) for w, lo in zip(most, least)]
            if sum(least) <= _TEXT_WIDTH:
                return size, pad, _share(least, most)
    # Not even 8 pt fits every longest word: an even split, words wrapping inside themselves.
    return size, pad, _share([_TEXT_WIDTH / columns] * columns, [_TEXT_WIDTH / columns] * columns)


def _share(least, most):
    """Widths from `least` up, the rest of the text width shared by what each column still wants (or evenly)."""
    room = _TEXT_WIDTH - sum(least)
    if sum(most) <= _TEXT_WIDTH:
        least, room = most, _TEXT_WIDTH - sum(most)
        want = most
    else:
        want = [m - lo for m, lo in zip(most, least)]
    total = sum(want) or len(want)
    widths = [int(lo + room * (w if sum(want) else 1) / total) for lo, w in zip(least, want)]
    widths[-1] += _TEXT_WIDTH - sum(widths)
    return widths


class ConversionError(RuntimeError):
    """The Word package could not be written."""


def _xml(text: str) -> str:
    return escape(_INVALID_XML.sub("\ufffd", text), {'"': "&quot;", "\t": "&#9;", "\n": "&#10;", "\r": "&#13;"})


@dataclass
class _Element:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_Element | str] = field(default_factory=list)

    def text(self) -> str:
        return "".join(child if isinstance(child, str) else child.text() for child in self.children)


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = [_Element("")]
        self.root = self.stack[0]

    def handle_starttag(self, tag, attrs):
        node = _Element(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
                       "source", "track", "wbr"}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _paragraph(runs="", style="Normal", num="", border="", indent="", align=""):
    return (f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{num}{border}{indent}{align}</w:pPr>'
            f'{runs}</w:p>')


def _run(text, formats=frozenset(), code=False, link=False, size=""):
    style = '<w:rStyle w:val="Code"/>' if code else '<w:rStyle w:val="Hyperlink"/>' if link else ""
    props = style + "".join(f"<w:{tag}/>" for tag in ("b", "i", "strike") if tag in formats) + size
    if "u" in formats:
        props += '<w:u w:val="single"/>'
    content = "".join(
        "<w:tab/>" if part == "\t" else "<w:br/>" if part == "\n"
        else f'<w:t xml:space="preserve">{_xml(part)}</w:t>'
        for part in re.split(r"([\t\n])", text) if part
    )
    return "<w:r>" + (f"<w:rPr>{props}</w:rPr>" if props else "") + content + "</w:r>"


@dataclass
class _ListItem:
    level: int
    num_id: int
    prefix: str = ""

    def paragraph(self):
        if self.num_id:
            return (f'<w:numPr><w:ilvl w:val="{self.level}"/><w:numId w:val="{self.num_id}"/></w:numPr>', "")
        return "", f'<w:ind w:left="{_list_indent(self.level)}"/>'


def _list_indent(level):
    return 360 * (level + 1)


class _Word:
    def __init__(self, source):
        # The renderer caps headings at h6 and uses the same label prefix for linked and unlinked images.
        # Mark the information that HTML would lose, then strip the markers from the exported text.
        marker = "\ue002"
        while marker in source:
            marker += "\ue002"
        self.sixth, self.image_start, self.image_end = (marker + suffix for suffix in ("\ue003", "\ue004", "\ue005"))
        self.markers = re.compile(f"{self.sixth}|{self.image_start}|{self.image_end}")
        self.image_parts = re.compile(f"(🖼 {self.image_start}|{self.image_end})")
        self.empty_image = re.compile(f"🖼 {self.image_start}\\s*{self.image_end}")
        source = re.sub(r"(?<!#)(#{6}[ \t]+)(?=\S)", lambda match: match[1] + self.sixth, source)
        if "![" in source:
            source = _LINK.sub(self._mark_image, source)
        parser = _HTML()
        parser.feed(markdown(source))
        parser.close()
        self.root = parser.root
        self.notes = []
        if main := next((node for node in self.root.children if isinstance(node, _Element) and node.tag == "div"), None):
            if main.children and isinstance(section := main.children[-1], _Element) and section.tag == "section":
                self.notes = section.children[-1].children
                main.children.pop()
        self.note_refs = set()
        self.note_owner = None
        self.embedded_notes = {}
        self.links = {}
        self.lists = []

    def _mark_image(self, match):
        if not match[1]:
            return match[0]
        start, end = match.start(2) - match.start(), match.end(2) - match.start()
        return match[0][:start] + self.image_start + match[2] + self.image_end + match[0][end:]

    def inline(self, nodes, bold=False, size=""):
        image = False

        def run(*args):
            return _run(*args, size=size)

        def runs(children, formats, code=False, link=False):
            nonlocal image
            for node in children:
                if isinstance(node, str):
                    if not code and not link:
                        for part in self.image_parts.split(self.empty_image.sub("[image]", node)):
                            if part == "🖼 " + self.image_start:
                                image = True
                                yield run("[", formats)
                            elif part == self.image_end and image:
                                image = False
                                yield run("]", formats)
                            elif text := self.markers.sub("", part):
                                yield run(text, formats)
                    elif text := self.markers.sub("", node):
                        yield run(text, formats, code, link)
                    continue
                tag = node.tag
                if tag == "br":
                    yield "<w:r><w:br/></w:r>"
                elif tag == "sup" and node.attrs.get("class") == "fnref":
                    n = int(node.text())
                    if self.note_owner is None and n not in self.note_refs:
                        self.note_refs.add(n)
                        yield _note_run(f'<w:footnoteReference w:id="{n}"/>')
                    else:
                        if self.note_owner is not None and n not in self.note_refs:
                            self.embedded_notes.setdefault(n, self.note_owner)
                        yield _note_run(f"<w:t>{n}</w:t>")
                elif tag == "a" and node.attrs.get("class") == "fnback":
                    continue
                elif tag == "img":
                    yield run(f'[{node.attrs.get("alt", "")}]', formats)
                elif tag == "a" and node.text().startswith("🖼 " + self.image_start):
                    yield from runs(node.children, formats, code, link)
                elif tag == "a" and (url := self.markers.sub("", node.attrs.get("href", ""))).lower().startswith(SCHEMES):
                    rel_id = self.links.setdefault(url, f"rId{len(self.links) + 3}")
                    yield f'<w:hyperlink r:id="{rel_id}">' + "".join(
                        runs(node.children, formats, code, link=True)) + "</w:hyperlink>"
                else:
                    flags = formats | {_RUN_TAGS[tag]} if tag in _RUN_TAGS else formats
                    yield from runs(node.children, flags, code or tag == "code", link)

        return "".join(runs(nodes, {"b"} if bold else frozenset()))

    def blocks(self, nodes, depth=0, quote=0, item=None):
        out, inline = [], []
        continuation_indent = ""

        def paragraph(runs="", style=None, border=""):
            nonlocal item, continuation_indent
            num = ""
            if item is not None:
                num, indent = item.paragraph()
                runs = (_run(item.prefix) if item.prefix else "") + runs
                continuation_indent = f'<w:ind w:left="{_list_indent(item.level)}"/>'
                item = None
            else:
                indent = continuation_indent
            if quote and not indent:
                indent = f'<w:ind w:left="{360 * quote}"/>'
            listed = bool(num or indent) and not quote
            default = "FootnoteText" if self.note_owner is not None else "ListParagraph" if listed else "Normal"
            out.append(_paragraph(runs, style or ("Quote" if quote else default), num, border, indent))

        for node in nodes:
            if isinstance(node, str) or node.tag not in _BLOCK_TAGS:
                inline.append(node)
                continue
            tag = node.tag
            if inline:
                paragraph(self.inline(inline))
                inline.clear()
            if tag in _HEADINGS:
                level = 6 if tag == "h6" and node.text().startswith(self.sixth) else _HEADINGS[tag]
                paragraph(self.inline(node.children), f"Heading{level}")
            elif tag == "p":
                paragraph(self.inline(node.children))
            elif tag == "pre":
                paragraph(_run(self.markers.sub("", node.text())), "CodeBlock")
            elif tag == "hr":
                paragraph(border=f"<w:pBdr><w:bottom {_BORDER}/></w:pBdr>")
            elif tag in ("div", "blockquote"):
                nested = self.blocks(node.children, depth, quote + (tag == "blockquote"), item)
                if nested:
                    out.append(nested)
                    if item is not None:
                        continuation_indent = f'<w:ind w:left="{_list_indent(item.level)}"/>'
                        item = None
            else:
                if item is not None:
                    paragraph()
                out.append(self.table(node) if tag == "table" else self.list_block(node, depth, quote))
        if inline or item is not None:
            paragraph(self.inline(inline))
        return "".join(out)

    def list_block(self, node, depth, quote):
        level = min(depth, 8)
        ordered = node.tag == "ol"
        self.lists.append((int(ordered), level, int(node.attrs.get("start", "1"))))
        num_id = len(self.lists)
        out = []
        for child in node.children:
            if isinstance(child, str) or child.tag != "li":
                out.append(self.blocks([child], depth + 1, quote))
                continue
            contents = child.children
            prefix = ""
            if "task-item" in child.attrs.get("class", "").split():
                # The renderer emits a span and a space before either inline content or a loose item's paragraph.
                box, *contents = contents
                prefix = box.text() + " "
                if contents and isinstance(contents[0], str):
                    contents[0] = contents[0].removeprefix(" ")
                    if not contents[0]:
                        contents.pop(0)
            item = _ListItem(level, num_id if ordered or not prefix else 0, prefix)
            out.append(self.blocks(contents, depth + 1, quote, item))
        return "".join(out)

    def table(self, node):
        rows = [row for part in node.children if isinstance(part, _Element)
                for row in ([part] if part.tag == "tr" else part.children)
                if isinstance(row, _Element) and row.tag == "tr"]
        grid = [[cell for cell in row.children if isinstance(cell, _Element)] for row in rows]
        columns = max((len(cells) for cells in grid), default=1) or 1
        headers = [any(cell.tag == "th" for cell in cells) for cells in grid]
        texts = [[self.markers.sub("", cell.text()).strip() for cell in cells] for cells in grid]
        # A column of amounts (blanks and dash placeholders allowed) reads right-aligned, as in a spreadsheet.
        values = [[text for cells, header in zip(texts, headers) if not header
                   for text in cells[c:c + 1] if text and text.lower() not in _NO_VALUE] for c in range(columns)]
        numeric = [bool(column) and all(_NUMBER.fullmatch(text) and not _DATE.fullmatch(text) for text in column)
                   for column in values]
        size, margin, widths = _layout(texts, headers, columns)
        percent = 5000
        if shares := next((part.attrs.get("data-widths") for part in node.children
                           if isinstance(part, _Element) and part.tag == "colgroup"), None):
            shares = [float(share) for share in shares.split()]
            total = _width_total(shares)
            percent = round(total * 50)
            widths = [round(share / 100 * _TEXT_WIDTH) for share in shares]
            widths[-1] += round(total / 100 * _TEXT_WIDTH) - sum(widths)
        borders = "".join(f"<w:{side} {_TABLE_BORDER}/>" for side in
                          ("top", "left", "bottom", "right", "insideH", "insideV"))
        cell_margins = "".join(f'<w:{side} w:w="{w}" w:type="dxa"/>' for side, w in
                               (("top", _CELL_PAD_V), ("left", margin), ("bottom", _CELL_PAD_V), ("right", margin)))
        out = [f'<w:tbl><w:tblPr><w:tblW w:w="{percent}" w:type="pct"/>'
               f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/>'
               f'<w:tblCellMar>{cell_margins}</w:tblCellMar></w:tblPr>'
               '<w:tblGrid>' + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + '</w:tblGrid>']
        run_size = f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>' if size != _BODY_SIZE else ""
        for index, (cells, header) in enumerate(zip(grid, headers)):
            # Only heading rows at the top repeat on each page: Google Docs pins leading header rows only.
            repeat = all(headers[:index + 1])
            out.append("<w:tr><w:trPr><w:tblHeader/></w:trPr>" if repeat else "<w:tr>")
            for column, cell in enumerate(cells):
                align = _ALIGN.get(cell.attrs.get("class")) or ("right" if column < columns and numeric[column] else "")
                runs = self.inline(cell.children, bold=header, size=run_size)
                body = _paragraph(runs, "TableText", align=f'<w:jc w:val="{align}"/>' if align else "")
                width = widths[column] if column < columns else widths[-1]
                shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{_HEADER_FILL}"/>' if header else ""
                out.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>{body}</w:tc>')
            out.append("</w:tr>")
        # Word needs a paragraph between two adjacent tables, and Google Docs keeps the same gap after each table.
        return "".join(out) + "</w:tbl>" + _paragraph(style="TableGap")

    def footnotes(self):
        parts = {n: [] for n in sorted(self.note_refs)}
        for n, note in enumerate(self.notes, 1):
            owner = n if n in parts else self.embedded_notes.get(n)
            if owner is None:
                continue
            self.note_owner = owner
            children = note.children
            if children and isinstance(last := children[-1], _Element) and last.attrs.get("class") == "fnback":
                children = children[:-1]
            body = self.blocks(children)
            mark = "<w:footnoteRef/>" if n == owner else f"<w:t>{n}</w:t>"
            prefix = _note_run(mark) + _run(" ")
            if body.startswith("<w:p>"):
                body = body.replace("</w:pPr>", "</w:pPr>" + prefix, 1)
            else:
                body = _paragraph(prefix, "FootnoteText") + body
            parts[owner].append(body)
        self.note_owner = None
        return (f'<w:footnotes xmlns:w="{_W}" xmlns:r="{_R}">'
                '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
                '<w:footnote w:type="continuationSeparator" w:id="0">'
                '<w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
                + "".join(f'<w:footnote w:id="{n}">{"".join(parts[n])}</w:footnote>' for n in parts)
                + "</w:footnotes>")

    def numbering(self):
        out = [f'<w:numbering xmlns:w="{_W}">']
        for abstract_id, fmt in enumerate(("bullet", "decimal")):
            out.append(f'<w:abstractNum w:abstractNumId="{abstract_id}"><w:multiLevelType w:val="multilevel"/>')
            for level in range(9):
                label = f"%{level + 1}." if fmt == "decimal" else ("•", "◦", "▪")[level % 3]
                indent = _list_indent(level)
                out.append(
                    f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
                    f'<w:lvlText w:val="{label}"/><w:lvlJc w:val="left"/><w:pPr>'
                    f'<w:tabs><w:tab w:val="num" w:pos="{indent}"/></w:tabs>'
                    f'<w:ind w:left="{indent}" w:hanging="360"/></w:pPr></w:lvl>')
            out.append("</w:abstractNum>")
        for num_id, (abstract_id, level, start) in enumerate(self.lists, 1):
            out.append(f'<w:num w:numId="{num_id}"><w:abstractNumId w:val="{abstract_id}"/>')
            if start != 1:
                out.append(f'<w:lvlOverride w:ilvl="{level}"><w:startOverride w:val="{start}"/></w:lvlOverride>')
            out.append("</w:num>")
        return "".join(out) + "</w:numbering>"


def _note_run(content):
    return '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>' + content + "</w:r>"


def _styles(footnotes=False):
    fonts = f'<w:rFonts w:ascii="{_FONT}" w:hAnsi="{_FONT}" w:eastAsia="{_FONT}" w:cs="{_FONT}"/>'
    out = [f'<w:styles xmlns:w="{_W}">'
           f'<w:docDefaults><w:rPrDefault><w:rPr>{fonts}<w:color w:val="{_INK}"/>'
           f'<w:sz w:val="{_BODY_SIZE}"/><w:szCs w:val="{_BODY_SIZE}"/></w:rPr></w:rPrDefault>'
           '<w:pPrDefault><w:pPr><w:spacing w:before="0" w:after="160" w:line="276" w:lineRule="auto"/></w:pPr>'
           '</w:pPrDefault></w:docDefaults>'
           '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>']
    for level, (size, before) in enumerate(((40, 400), (32, 360), (28, 320), (24, 280), (22, 240), (22, 240)), 1):
        out.append(
            f'<w:style w:type="paragraph" w:styleId="Heading{level}"><w:name w:val="heading {level}"/>'
            '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
            f'<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="{before}" w:after="120"/>'
            f'<w:outlineLvl w:val="{level - 1}"/></w:pPr>'
            f'<w:rPr><w:b/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr></w:style>')
    out.append(
        '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
        '<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="60"/></w:pPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/>'
        '<w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="TableGap"><w:name w:val="Table Gap"/><w:basedOn w:val="Normal"/>'
        '<w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>'
        '<w:rPr><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/>'
        f'<w:pPr><w:pBdr><w:left {_BORDER} w:space="8"/></w:pBdr><w:ind w:left="360"/></w:pPr>'
        '<w:rPr><w:color w:val="555555"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="CodeBlock"><w:name w:val="Code Block"/>'
        '<w:basedOn w:val="Normal"/><w:pPr><w:shd w:val="clear" w:fill="F2F2F2"/>'
        '<w:spacing w:line="240" w:lineRule="auto"/></w:pPr>'
        f'<w:rPr>{_MONOSPACE}<w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Code"><w:name w:val="Code"/>'
        f'<w:rPr>{_MONOSPACE}<w:shd w:val="clear" w:fill="F2F2F2"/></w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
        '<w:rPr><w:color w:val="1155CC"/><w:u w:val="single"/></w:rPr></w:style>')
    if footnotes:
        out.append(
            '<w:style w:type="paragraph" w:styleId="FootnoteText"><w:name w:val="footnote text"/>'
            '<w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="FootnoteReference"><w:name w:val="footnote reference"/>'
            '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>')
    return "".join(out) + "</w:styles>"


def _relationships(entries):
    return (f'<Relationships xmlns="{_PACKAGE}/relationships">' + "".join(
        f'<Relationship Id="{rel_id}" Type="{rel_type}" Target="{_xml(target)}"{mode}/>'
        for rel_id, rel_type, target, mode in entries) + "</Relationships>")


def _content_types(footnotes=False):
    types = {
        "word/document.xml": f"{_WORD_TYPE}.document.main+xml",
        "word/styles.xml": f"{_WORD_TYPE}.styles+xml",
        "word/numbering.xml": f"{_WORD_TYPE}.numbering+xml",
        "docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
        "docProps/app.xml": "application/vnd.openxmlformats-officedocument.extended-properties+xml",
    }
    if footnotes:
        types["word/footnotes.xml"] = f"{_WORD_TYPE}.footnotes+xml"
    return (f'<Types xmlns="{_PACKAGE}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>' + "".join(
                f'<Override PartName="/{part}" ContentType="{mime}"/>' for part, mime in types.items()) + "</Types>")


def docx(markdown_text: str, title: str) -> bytes:
    word = _Word(markdown_text)
    body = word.blocks(word.root.children) or _paragraph()
    document_links = word.links
    word.links = {}
    notes = word.footnotes() if word.note_refs else ""
    parts = {
        "[Content_Types].xml": _content_types(bool(notes)),
        "_rels/.rels": _relationships([
            ("rId1", f"{_R}/officeDocument", "word/document.xml", ""),
            ("rId2", f"{_PACKAGE}/metadata/core-properties", "docProps/core.xml", ""),
            ("rId3", f"{_R}/extended-properties", "docProps/app.xml", ""),
        ]),
        "word/document.xml": (
            f'<w:document xmlns:w="{_W}" xmlns:r="{_R}"><w:body>{body}'
            '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
            '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
            'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>'),
        "word/styles.xml": _styles(bool(notes)),
        "word/numbering.xml": word.numbering(),
        "word/_rels/document.xml.rels": _relationships([
            ("rId1", f"{_R}/styles", "styles.xml", ""),
            ("rId2", f"{_R}/numbering", "numbering.xml", ""),
            *((rel_id, f"{_R}/hyperlink", url, ' TargetMode="External"') for url, rel_id in document_links.items()),
            *([("rIdFootnotes", f"{_R}/footnotes", "footnotes.xml", "")] if notes else []),
        ]),
        "docProps/core.xml": (
            f'<cp:coreProperties xmlns:cp="{_PACKAGE}/metadata/core-properties" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{_xml(title)}</dc:title></cp:coreProperties>'),
        "docProps/app.xml": (
            f'<Properties xmlns="{_OFFICE}/extended-properties"><Application>SHAFT</Application></Properties>'),
    }
    if notes:
        parts["word/footnotes.xml"] = notes
        if word.links:
            parts["word/_rels/footnotes.xml.rels"] = _relationships(
                (rel_id, f"{_R}/hyperlink", url, ' TargetMode="External"') for url, rel_id in word.links.items())
    output = io.BytesIO()
    try:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, allowZip64=False) as archive:
            for path, content in parts.items():
                archive.writestr(path, '<?xml version="1.0" encoding="UTF-8"?>' + content)
    except (OSError, zipfile.LargeZipFile) as exc:
        raise ConversionError(f"Could not write DOCX: {exc}") from exc
    return output.getvalue()

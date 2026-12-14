"""Write a Word document from the HTML produced by the Markdown renderer."""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from xml.sax.saxutils import escape

from .web_md import SCHEMES, _LINK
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


def _run(text, formats=frozenset(), code=False, link=False):
    style = '<w:rStyle w:val="Code"/>' if code else '<w:rStyle w:val="Hyperlink"/>' if link else ""
    props = style + "".join(f"<w:{tag}/>" for tag in ("b", "i", "strike") if tag in formats)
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
        self.links = {}
        self.lists = []

    def _mark_image(self, match):
        if not match[1]:
            return match[0]
        start, end = match.start(2) - match.start(), match.end(2) - match.start()
        return match[0][:start] + self.image_start + match[2] + self.image_end + match[0][end:]

    def inline(self, nodes, bold=False):
        image = False

        def runs(children, formats, code=False, link=False):
            nonlocal image
            for node in children:
                if isinstance(node, str):
                    if not code and not link:
                        for part in self.image_parts.split(self.empty_image.sub("[image]", node)):
                            if part == "🖼 " + self.image_start:
                                image = True
                                yield _run("[", formats)
                            elif part == self.image_end and image:
                                image = False
                                yield _run("]", formats)
                            elif text := self.markers.sub("", part):
                                yield _run(text, formats)
                    elif text := self.markers.sub("", node):
                        yield _run(text, formats, code, link)
                    continue
                tag = node.tag
                if tag == "br":
                    yield "<w:r><w:br/></w:r>"
                elif tag == "img":
                    yield _run(f'[{node.attrs.get("alt", "")}]', formats)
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
            out.append(_paragraph(runs, style or ("Quote" if quote else "Normal"), num, border, indent))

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
        columns = max((len(row.children) for row in rows), default=1)
        width = 9360 // max(1, columns)
        borders = "".join(f"<w:{side} {_BORDER}/>" for side in
                          ("top", "left", "bottom", "right", "insideH", "insideV"))
        grid = f'<w:gridCol w:w="{width}"/>' * columns
        out = [f'<w:tbl><w:tblPr><w:tblBorders>{borders}</w:tblBorders></w:tblPr><w:tblGrid>{grid}</w:tblGrid>']
        for row in rows:
            cells = [cell for cell in row.children if isinstance(cell, _Element)]
            header = any(cell.tag == "th" for cell in cells)
            out.append("<w:tr><w:trPr><w:tblHeader/></w:trPr>" if header else "<w:tr>")
            for cell in cells:
                align = _ALIGN.get(cell.attrs.get("class"))
                body = _paragraph(self.inline(cell.children, bold=header),
                                  align=f'<w:jc w:val="{align}"/>' if align else "")
                out.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/></w:tcPr>{body}</w:tc>')
            out.append("</w:tr>")
        return "".join(out) + "</w:tbl>"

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


def _styles():
    out = [f'<w:styles xmlns:w="{_W}">'
           '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>']
    for level, size in enumerate((36, 30, 26, 24, 22, 22), 1):
        out.append(
            f'<w:style w:type="paragraph" w:styleId="Heading{level}"><w:name w:val="heading {level}"/>'
            '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
            f'<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="{level - 1}"/></w:pPr>'
            f'<w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr></w:style>')
    out.append(
        '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/>'
        f'<w:pPr><w:pBdr><w:left {_BORDER} w:space="8"/></w:pBdr><w:ind w:left="360"/></w:pPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="CodeBlock"><w:name w:val="Code Block"/>'
        '<w:basedOn w:val="Normal"/><w:pPr><w:shd w:val="clear" w:fill="F2F2F2"/></w:pPr>'
        f'<w:rPr>{_MONOSPACE}</w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Code"><w:name w:val="Code"/>'
        f'<w:rPr>{_MONOSPACE}<w:shd w:val="clear" w:fill="F2F2F2"/></w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
        '<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style></w:styles>')
    return "".join(out)


def _relationships(entries):
    return (f'<Relationships xmlns="{_PACKAGE}/relationships">' + "".join(
        f'<Relationship Id="{rel_id}" Type="{rel_type}" Target="{_xml(target)}"{mode}/>'
        for rel_id, rel_type, target, mode in entries) + "</Relationships>")


def _content_types():
    types = {
        "word/document.xml": f"{_WORD_TYPE}.document.main+xml",
        "word/styles.xml": f"{_WORD_TYPE}.styles+xml",
        "word/numbering.xml": f"{_WORD_TYPE}.numbering+xml",
        "docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
        "docProps/app.xml": "application/vnd.openxmlformats-officedocument.extended-properties+xml",
    }
    return (f'<Types xmlns="{_PACKAGE}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>' + "".join(
                f'<Override PartName="/{part}" ContentType="{mime}"/>' for part, mime in types.items()) + "</Types>")


def docx(markdown_text: str, title: str) -> bytes:
    word = _Word(markdown_text)
    body = word.blocks(word.root.children) or _paragraph()
    parts = {
        "[Content_Types].xml": _content_types(),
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
        "word/styles.xml": _styles(),
        "word/numbering.xml": word.numbering(),
        "word/_rels/document.xml.rels": _relationships([
            ("rId1", f"{_R}/styles", "styles.xml", ""),
            ("rId2", f"{_R}/numbering", "numbering.xml", ""),
            *((rel_id, f"{_R}/hyperlink", url, ' TargetMode="External"') for url, rel_id in word.links.items()),
        ]),
        "docProps/core.xml": (
            f'<cp:coreProperties xmlns:cp="{_PACKAGE}/metadata/core-properties" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{_xml(title)}</dc:title></cp:coreProperties>'),
        "docProps/app.xml": (
            f'<Properties xmlns="{_OFFICE}/extended-properties"><Application>SHAFT</Application></Properties>'),
    }
    output = io.BytesIO()
    try:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, allowZip64=False) as archive:
            for path, content in parts.items():
                archive.writestr(path, '<?xml version="1.0" encoding="UTF-8"?>' + content)
    except (OSError, zipfile.LargeZipFile) as exc:
        raise ConversionError(f"Could not write DOCX: {exc}") from exc
    return output.getvalue()

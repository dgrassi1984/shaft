"""Read Word packages without fetching relationships or rewriting document namespaces."""
from __future__ import annotations

import base64
import bisect
import io
import posixpath
import re
import zipfile
import unicodedata
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from html import escape
from urllib.parse import unquote
from xml.parsers import expat
from xml.sax.saxutils import escape as xml_escape, quoteattr

MAX_FILE = 20 * 1024 * 1024
_MAX_UNPACKED = 100 * 1024 * 1024
_MAX_HTML = 32 * 1024 * 1024
_MAX_ENTRIES = 4096
_MAX_DEPTH = 100
_MAX_NODES = 250000
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_STRICT_W = "http://purl.oclc.org/ooxml/wordprocessingml/main"
_STRICT_R = "http://purl.oclc.org/ooxml/officeDocument/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_TAG_END = re.compile(rb"""(?:[^>'"]|"[^"]*"|'[^']*')*>""")
_HEX = re.compile(r"[0-9a-fA-F]{6}")
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class Refused(Exception):
    """The document cannot be read or annotated."""


CSS = """
:root{color-scheme:light dark}
body{margin:0;padding:0;max-width:none;background:#fff;color:#1d1d1b;font:1rem/1.55 -apple-system,system-ui,sans-serif}
.word{max-width:54rem;margin:auto;padding:clamp(.65rem,3vw,2rem);line-height:1.55;overflow-wrap:anywhere}
.word p,.word .word-para,.word h1,.word h2,.word h3,.word h4,.word h5,.word h6{white-space:pre-wrap;margin:.55em 0}
.word h1,.word h2,.word h3,.word h4,.word h5,.word h6{line-height:1.25}
.word a{color:#1768ba}.word img{max-width:100%;height:auto;object-fit:contain}
.word .word-table{overflow-x:auto;max-width:100%;margin:1em 0}.word table{border-collapse:collapse;min-width:100%;width:max-content}
.word td,.word th{border:1px solid #8886;padding:.35em .6em;vertical-align:top;min-width:2em;max-width:35rem}
.word td p,.word th p{margin:.2em 0}.word th{font-weight:bold}
.word .word-label,.word aside,.word .word-note-label{user-select:none;-webkit-user-select:none}
.word .word-label{display:inline-block;min-width:1.7em;margin-right:.35em}
.word mark{background:none;color:inherit;border-bottom:2px solid #b78c36}.word aside{border-inline-start:2px solid #b78c36;padding:.3em .7em;margin:.4em 0;font-size:.88em;background:#b78c3614;white-space:pre-wrap}
.word .word-furniture{font-size:.88em;border-block-end:1px solid #8884}
.word .word-page-break{display:block;border-top:1px dashed #8885;margin:1em 0}
.word ins{color:#247a42}.word del{color:#a24545}.word .word-image-missing{font-style:italic;color:inherit}
.word [style*="--word-fill:"]{background:var(--word-fill);color:var(--word-fill-ink)}
.word [style*="--word-ink:"]{color:var(--word-ink)}
.word [style*="--word-fill:"] :is(a,ins,del){color:inherit}
@media screen and (prefers-color-scheme:dark){body{background:#1c1c1b;color:#ececea}.word a{color:#8abaff}.word ins{color:#8cd6a0}.word del{color:#f2a0a0}
.word [style*="--word-ink:"]{color:inherit}
.word [style*="--word-fill:"]{background:var(--word-dark-fill);color:var(--word-dark-fill-ink)}
.word [style*="--word-dark-ink:"]{color:var(--word-dark-ink)}}
@media print{body{color:#111;background:white}.word{max-width:none;padding:0;color:#111;background:white}.word .word-table{overflow:visible}
.word [style*="--word-fill:"]{background:var(--word-fill);color:var(--word-fill-ink)}.word [style*="--word-ink:"]{color:var(--word-ink)}
.word tr,.word img,.word aside{break-inside:avoid}.word thead{display:table-header-group}}
"""


def _name(name):
    uri, _, local = name.rpartition("}")
    return (_W if uri == _STRICT_W else _R if uri == _STRICT_R else uri, local)


@dataclass(eq=False)
class _Node:
    name: tuple
    attrs: dict
    start: int
    opened: int
    parent: _Node | None = None
    children: list[_Node] = field(default_factory=list)
    content: list = field(default_factory=list)
    text: str = ""
    close: int = 0
    end: int = 0
    ns: str = ""

    @property
    def tag(self):
        return self.name[1]

    def attr(self, key, default="", uri=_W):
        return self.attrs.get((uri, key), default)

    def child(self, tag):
        return next((n for n in self.children if n.tag == tag), None)

    def all(self, tag):
        return [n for n in self.children if n.tag == tag]

    def walk(self):
        yield self
        for child in _children(self):
            yield from child.walk()


def _children(node):
    if node.name == (_MC, "AlternateContent"):
        choice = node.child("Choice") or node.child("Fallback")
        return [choice] if choice else []
    return node.children


def _boxes(node):
    """Descend into drawing wrappers, stopping at each outer text box."""
    for child in _children(node):
        if child.tag == "txbxContent":
            yield child
        else:
            yield from _boxes(child)


_SKIP = {"pPr", "rPr", "tblPr", "tblGrid", "trPr", "tcPr", "sdtPr", "smartTagPr",
         "sectPr", "instrText", "delInstrText", "fldChar"}
_NOTE_REFS = ("footnoteReference", "endnoteReference")
_SYMBOL = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
                   "ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖαβχδεφγηιϕκλμνοπθρστυϖωξψζ"))
_SYMBOL.update({chr(k): v for k, v in {0xB7: "•", 0xAC: "←", 0xAD: "↑", 0xAE: "→", 0xAF: "↓",
                                      0xD6: "√", 0xA5: "∞", 0xB4: "×", 0xB8: "÷"}.items()})
_WINGDINGS = {0x6C: "●", 0x6D: "❍", 0x6E: "■", 0x6F: "□", 0x70: "□", 0xA8: "□",
              0xB7: "•", 0xD8: "➢", 0xE0: "→", 0xE1: "←", 0xE2: "↑", 0xE3: "↓",
              0xF3: "↔", 0xF4: "↕", 0xFB: "✗", 0xFC: "✓", 0xFD: "☒", 0xFE: "☑"}


def _token_text(node):
    """The visible characters of Word text and atomic run tokens."""
    if node.name[0] != _W:
        return None
    if node.tag in ("t", "delText"):
        return node.text
    if node.tag == "noBreakHyphen":
        return "‑"
    if node.tag == "softHyphen":
        return "­"
    if node.tag != "sym":
        return None
    value = node.attr("char")
    if not re.fullmatch(r"[0-9A-Fa-f]{1,6}", value):
        return "□"
    code = int(value, 16)
    font = node.attr("font").casefold()
    private = 0xE000 <= code <= 0xF8FF
    if 0xF000 <= code <= 0xF0FF:
        code -= 0xF000
    elif code > 0xFF and not private:
        if code <= 0x10FFFF and unicodedata.category(chr(code)) not in ("Cc", "Cs", "Co", "Cn"):
            return chr(code)
        return "□"
    if font == "symbol":
        return _SYMBOL.get(chr(code), "□")
    if font == "wingdings":
        return _WINGDINGS.get(code, "□")
    if font == "wingdings 2":
        return {0x50: "✓", 0x51: "✗", 0x52: "☑", 0x53: "☒"}.get(code, "□")
    return chr(code) if not private and 0x20 <= code <= 0xFF and not font.startswith("wingdings") and unicodedata.category(chr(code)) != "Cc" else "□"


def _table_children(parent, tag):
    for child in _children(parent):
        if child.name == (_W, tag):
            yield child
        elif child.tag not in ("tbl", "tr", "tc", "p", "tblPr", "trPr", "tcPr"):
            yield from _table_children(child, tag)


@dataclass
class _Cell:
    span: int
    rowspan: int
    fill: str
    fragments: list[_Node]


def _table_rows(node):
    """Table geometry in the order of its displayed cells, including merged fragments."""
    rows, active = [], {}
    for row in _table_children(node, "tr"):
        cells, next_active, col = [], {}, 0
        header = _on(row.child("trPr").child("tblHeader")) if row.child("trPr") else False
        for cell in _table_children(row, "tc"):
            props = cell.child("tcPr")
            span = _int(_val(props, "gridSpan"), 1, 1, 1000)
            merge = props.child("vMerge") if props else None
            prior = active.get(col) if merge is not None and merge.attr("val", "continue") == "continue" else None
            if prior:
                prior.rowspan += 1
                prior.fragments.append(cell)
                next_active[col] = prior
            else:
                shade = props.child("shd") if props else None
                fill = shade.attr("fill") if shade else ""
                if not _HEX.fullmatch(fill):
                    fill = "E8E8E8" if header else ""
                item = _Cell(span, 1, fill, [cell])
                cells.append(item)
                if merge is not None:
                    next_active[col] = item
            col += span
        active = next_active
        rows.append((header, cells))
    return rows


def _utf8(raw):
    # Decode UTF-16 before obtaining byte offsets; the edited XML is emitted as UTF-8.
    converted = True
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raw = raw.decode("utf-16").encode()
    elif raw.startswith(b"<\x00"):
        raw = raw.decode("utf-16-le").encode()
    elif raw.startswith(b"\x00<"):
        raw = raw.decode("utf-16-be").encode()
    else:
        declaration = re.match(rb'(?:\xef\xbb\xbf)?<\?xml[^?]*?encoding\s*=\s*(["\'])([^"\']+)\1', raw)
        if declaration and declaration[2].lower() not in (b"utf-8", b"utf8"):
            raw = raw.removeprefix(b"\xef\xbb\xbf").decode(declaration[2].decode("ascii")).encode()
        else:
            converted = False
    return re.sub(rb'(<\?xml[^?]*?encoding\s*=\s*)(["\'])[^"\']+\2',
                  rb'\1"UTF-8"', raw, count=1) if converted else raw


def _forbidden(*args):
    raise Refused("The Word document contains a prohibited XML declaration.")


def _guard(parser):
    parser.StartDoctypeDeclHandler = _forbidden
    parser.EntityDeclHandler = _forbidden
    parser.ExternalEntityRefHandler = _forbidden


def _validate_xml(raw, remaining):
    """Check XML bounds even in parts not used by the renderer."""
    parser = expat.ParserCreate()
    depth, count = 0, 0

    def start(name, attrs):
        nonlocal depth, count
        depth += 1
        count += 1
        if depth > _MAX_DEPTH:
            raise Refused("The Word document has XML nested too deeply.")
        if count > remaining:
            raise Refused("The Word document contains too many XML elements.")

    def end(name):
        nonlocal depth
        depth -= 1

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    _guard(parser)
    try:
        parser.Parse(raw, True)
    except (expat.ExpatError, UnicodeError, LookupError, ValueError) as exc:
        raise Refused("The Word document contains unreadable XML.") from exc
    return count


def _parse(raw):
    try:
        raw = _utf8(raw)
        parser = expat.ParserCreate(namespace_separator="}")
        stack = []
        root = None
        chunks = []
        count = 0

        def start(name, attrs):
            nonlocal root, count
            count += 1
            if count > _MAX_NODES:
                raise Refused("The Word document contains too many XML elements.")
            if len(stack) >= _MAX_DEPTH:
                raise Refused("The Word document has XML nested too deeply.")
            index = parser.CurrentByteIndex
            opened = _TAG_END.match(raw, index).end()
            node = _Node(_name(name), {_name(k): v for k, v in attrs.items()}, index, opened,
                         stack[-1] if stack else None)
            node.ns = name.rpartition("}")[0]
            if stack:
                stack[-1].children.append(node)
                stack[-1].content.append(node)
            else:
                root = node
            stack.append(node)
            chunks.append([])

        def end(name):
            node = stack.pop()
            node.text = "".join(chunks.pop())
            if raw[node.opened - 2:node.opened] == b"/>":
                node.close = node.end = node.opened
            else:
                node.close = parser.CurrentByteIndex
                node.end = _TAG_END.match(raw, node.close).end()

        def text(value):
            if stack:
                chunks[-1].append(value)
                stack[-1].content.append(value)

        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = text
        _guard(parser)
        parser.Parse(raw, True)
        return raw, root
    except (UnicodeError, expat.ExpatError, AttributeError, LookupError, ValueError) as exc:
        raise Refused("The Word document contains unreadable XML.") from exc


def _part(base, target):
    # Package names are only dictionary keys. Never open a path on disk.
    path = unquote(target)
    return posixpath.normpath(path.lstrip("/") if path.startswith("/") else
                             posixpath.join(posixpath.dirname(base), path))


def _rels_path(part):
    return posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")


class _Package:
    def __init__(self, data):
        if len(data) > MAX_FILE:
            raise Refused("The Word file exceeds 20 MB.")
        if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            raise Refused("This is an encrypted Word file or a legacy .doc, which cannot be read.")
        self.parts = {}
        self.xml = {}
        self._relationships = {}
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                self.infos = archive.infolist()
                self.comment = archive.comment
                if len(self.infos) > _MAX_ENTRIES:
                    raise Refused("The Word file contains too many package entries.")
                total = 0
                for info in self.infos:
                    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise Refused("The Word package uses unsupported ZIP compression.")
                    if info.filename in self.parts:
                        raise Refused("The Word file contains duplicate package entries.")
                    chunks = []
                    with archive.open(info) as entry:
                        while chunk := entry.read(65536):
                            total += len(chunk)
                            if total > _MAX_UNPACKED:
                                raise Refused("The expanded Word file exceeds 100 MB.")
                            chunks.append(chunk)
                    self.parts[info.filename] = b"".join(chunks)
        except (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, NotImplementedError, zlib.error) as exc:
            raise Refused("This is not a readable Word package (it may be encrypted or damaged).") from exc
        remaining = _MAX_NODES
        for path, content in self.parts.items():
            if path.lower().endswith((".xml", ".rels")):
                remaining -= _validate_xml(content, remaining)
        self.main = next((target for kind, target, external in self.relationships("").values()
                          if kind == "officeDocument" and not external), "")
        types = self.root("[Content_Types].xml")
        if types:
            mime = next((n.attr("ContentType", uri="") for n in types.all("Override")
                         if _part("", n.attr("PartName", uri="")) == self.main), "")
            if not mime:
                extension = self.main.rsplit(".", 1)[-1].lower()
                mime = next((n.attr("ContentType", uri="") for n in types.all("Default")
                             if n.attr("Extension", uri="").lower() == extension), "")
            if "macroenabled" in mime.lower():
                raise Refused("Macro-enabled Word documents cannot be opened.")
        self.document = self.root(self.main)
        if not self.document or self.document.name != (_W, "document") or not self.document.child("body"):
            raise Refused("The Word file has no main document.")

    def root(self, part):
        if part not in self.parts:
            return None
        if part not in self.xml:
            self.xml[part] = _parse(self.parts[part])
        return self.xml[part][1]

    def relationships(self, part):
        if part in self._relationships:
            return self._relationships[part]
        root = self.root(_rels_path(part) if part else "_rels/.rels")
        result = {}
        for rel in root.children if root else []:
            kind = rel.attr("Type", uri="").rsplit("/", 1)[-1]
            target = rel.attr("Target", uri="")
            external = rel.attr("TargetMode", uri="").lower() == "external"
            result[rel.attr("Id", uri="")] = kind, target if external else _part(part, target), external
        self._relationships[part] = result
        return result

    def related(self, part, kind):
        target = next((target for k, target, external in self.relationships(part).values()
                       if k == kind and not external), "")
        # Recover common optional parts in simple packages with omitted relationships.
        if not target and kind in ("styles", "numbering", "comments", "commentsExtended", "footnotes", "endnotes"):
            conventional = posixpath.join(posixpath.dirname(part), kind + ".xml")
            if conventional in self.parts:
                target = conventional
        return target


def _val(node, tag, default=""):
    child = node.child(tag) if node else None
    return child.attr("val", default) if child else default


def _int(value, default=0, low=-100000, high=100000):
    try:
        return max(low, min(high, int(value)))
    except (ValueError, TypeError):
        return default


def _on(node):
    return node is not None and node.attr("val", "1") not in ("0", "false", "off", "none")


def _props(*nodes):
    return {child.tag: child for node in nodes if node for child in node.children}


def _rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(rgb):
    channels = [c / 255 for c in rgb]
    return sum(weight * (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4)
               for weight, c in zip((.2126, .7152, .0722), channels))


def _contrast(a, b):
    lo, hi = sorted((_luminance(a), _luminance(b)))
    return (hi + .05) / (lo + .05)


def _fill_ink(background):
    return max(((0, 0, 0), (255, 255, 255)), key=lambda ink: _contrast(ink, background))


def _legible(ink, background, lighten=False):
    if _contrast(ink, background) >= 4.5:
        return ink
    target = (255, 255, 255) if lighten else _fill_ink(background)
    for step in range(1, 101):
        candidate = tuple(round(c + (t - c) * step / 100) for c, t in zip(ink, target))
        if _contrast(candidate, background) >= 4.5:
            return candidate
    return target


def _dark_fill(rgb):
    return tuple(round(c * .28) for c in rgb)


def _hex(rgb):
    return "#" + bytes(rgb).hex().upper()


@lru_cache(maxsize=512)
def _color(value, fill=False, background=""):
    if not _HEX.fullmatch(value):
        return ""
    rgb = _rgb(value)
    if fill:
        dark = _dark_fill(rgb)
        return (f"--word-fill:#{value};--word-dark-fill:{_hex(dark)};"
                f"--word-fill-ink:{_hex(_fill_ink(rgb))};--word-dark-fill-ink:{_hex(_fill_ink(dark))};")
    light_bg = _rgb(background) if _HEX.fullmatch(background) else (255, 255, 255)
    dark_bg = _dark_fill(light_bg) if background and _HEX.fullmatch(background) else (28, 28, 27)
    css = f"--word-ink:{_hex(_legible(rgb, light_bg))};"
    luminance = sum(c * weight for c, weight in zip(rgb, (.2126, .7152, .0722)))
    saturation = (max(rgb) - min(rgb)) / max(rgb) if max(rgb) else 0
    if saturation > .2 or luminance >= 110:
        css += f"--word-dark-ink:{_hex(_legible(rgb, dark_bg, lighten=True))};"
    return css


def _style(css):
    return f' style="{escape(css, quote=True)}"' if css else ""


def _letters(n):
    out = ""
    while n > 0:
        n, digit = divmod(n - 1, 26)
        out = chr(65 + digit) + out
    return out


def _roman(n):
    if not 0 < n < 4000:
        return str(n)
    out = ""
    for value, digits in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
                          (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        count, n = divmod(n, value)
        out += digits * count
    return out


def _formatted(n, fmt):
    if fmt in ("lowerLetter", "upperLetter"):
        value = _letters(n) or str(n)
    elif fmt in ("lowerRoman", "upperRoman"):
        value = _roman(n)
    else:
        return str(n)
    return value.lower() if fmt.startswith("lower") else value


def _furniture(package, kind):
    body = package.document.child("body")
    section = next((n for n in body.walk() if n.name == (_W, "sectPr")), None)
    if section:
        refs = section.all(kind + "Reference")
        preferred = "first" if _on(section.child("titlePg")) else "default"
        ref = next((n for n in refs if n.attr("type") == preferred), refs[0] if refs else None)
        if ref:
            _, path, external = package.relationships(package.main).get(ref.attr("id", uri=_R), ("", "", True))
            root = package.root(path) if not external else None
            if root:
                return path, root
    return "", None


def _note_parts(package, kind, ids):
    path = package.related(package.main, kind + "s")
    root = package.root(path)
    if root and ids:
        by_id = {_canonical_id(n.attr("id")): n for n in root.all(kind)}
        for i, ident in enumerate(list(ids), 1):
            if ident in by_id:
                yield i, ident, path, by_id[ident]


class _Renderer:
    def __init__(self, package):
        self.package = package
        self.part = package.main
        self.rels = package.relationships(self.part)
        styles = package.root(package.related(self.part, "styles"))
        self.styles = {s.attr("styleId"): s for s in styles.all("style")} if styles else {}
        self.default = next((s.attr("styleId") for s in self.styles.values()
                             if s.attr("type") == "paragraph" and s.attr("default") == "1"), "")
        defaults = styles.child("docDefaults") if styles else None
        self.default_run = defaults.child("rPrDefault").child("rPr") if defaults and defaults.child("rPrDefault") else None
        self.default_par = defaults.child("pPrDefault").child("pPr") if defaults and defaults.child("pPrDefault") else None
        self.base_size = _int(_val(self.default_run, "sz"), 22, 2, 400)
        numbering = package.root(package.related(self.part, "numbering"))
        self.abstract = {n.attr("abstractNumId"): n for n in numbering.all("abstractNum")} if numbering else {}
        self.nums = {n.attr("numId"): n for n in numbering.all("num")} if numbering else {}
        self.counters = defaultdict(dict)
        self.levels = {}
        self.style_numbers = {}
        comments = package.root(package.related(self.part, "comments"))
        self.comments = {_canonical_id(n.attr("id")): n for n in comments.all("comment")} if comments else {}
        self.replies = defaultdict(list)
        self.resolved = set()
        extended = package.root(package.related(self.part, "commentsExtended"))
        if extended:
            ids = {}
            for cid, comment in self.comments.items():
                paragraphs = [n for n in comment.walk() if n.name == (_W, "p")]
                if paragraphs:
                    para_id = next((v for (_, key), v in paragraphs[-1].attrs.items() if key == "paraId"), "")
                    if para_id:
                        ids[para_id] = cid
            for item in extended.children:
                attrs = {key: value for (_, key), value in item.attrs.items()}
                child = ids.get(attrs.get("paraId"))
                parent = ids.get(attrs.get("paraIdParent"))
                if child is not None:
                    if parent is not None:
                        self.replies[parent].append(child)
                    if attrs.get("done") in ("1", "true", "on"):
                        self.resolved.add(child)
        self.active = set()
        self.shown = set()
        self.par_comments = []
        self.html_size = 0
        self.cell_fill = ""
        self.style_chains = {}
        self.paragraph_styles = {}
        self.run_styles = {}
        self.notes = {"footnote": {}, "endnote": {}}

    def chain(self, style_id):
        if style_id in self.style_chains:
            return self.style_chains[style_id]
        original = style_id
        seen, result = set(), []
        while style_id and style_id not in seen:
            seen.add(style_id)
            style = self.styles.get(style_id)
            if not style:
                break
            result.append(style)
            style_id = _val(style, "basedOn")
        self.style_chains[original] = result[::-1]
        return self.style_chains[original]

    def level(self, num, level):
        key = num, level
        if key in self.levels:
            return self.levels[key]
        instance = self.nums.get(num)
        abstract = self.abstract.get(_val(instance, "abstractNumId"))
        if not abstract:
            return {}, 1
        entry = next((n for n in abstract.all("lvl") if n.attr("ilvl") == str(level)), None)
        override = next((n for n in instance.all("lvlOverride") if n.attr("ilvl") == str(level)), None)
        props = _props(entry, override.child("lvl") if override else None)
        start = _val(override, "startOverride") or (props["start"].attr("val") if "start" in props else "1")
        result = props, _int(start, 1)
        self.levels[key] = result
        return result

    def label(self, numprops, style_ids):
        num = numprops["numId"].attr("val") if "numId" in numprops else ""
        explicit_level = numprops.get("ilvl")
        level = _int(explicit_level.attr("val"), 0, 0, 8) if explicit_level else 0
        if num != "0" and (not num or not explicit_level):
            for style_id in style_ids:
                key = num, style_id
                if key not in self.style_numbers:
                    chosen = None
                    for candidate in [num] if num else self.nums:
                        for i in range(9):
                            props, _ = self.level(candidate, i)
                            if "pStyle" in props and props["pStyle"].attr("val") == style_id:
                                chosen = candidate, i
                                break
                        if chosen:
                            break
                    self.style_numbers[key] = chosen
                if chosen := self.style_numbers[key]:
                    num = chosen[0]
                    if not explicit_level:
                        level = chosen[1]
                    break
        if not num or num == "0":
            return "", 0
        props, start = self.level(num, level)
        if not props:
            return "", 0
        counts = self.counters[num]
        counts[level] = counts.get(level, start - 1) + 1
        for deeper in list(counts):
            if deeper > level:
                sub, _ = self.level(num, deeper)
                restart = _int(sub["lvlRestart"].attr("val"), deeper) if "lvlRestart" in sub else deeper
                if restart and level < restart:
                    del counts[deeper]

        def number(match):
            index = int(match[1]) - 1
            sub, initial = self.level(num, index)
            fmt = sub["numFmt"].attr("val") if "numFmt" in sub else "decimal"
            return _formatted(counts.get(index, initial), fmt)

        label = props["lvlText"].attr("val") if "lvlText" in props else f"%{level + 1}."
        if "numFmt" in props and props["numFmt"].attr("val") == "bullet":
            label = "".join("•" if "\ue000" <= char <= "\uf8ff" else char for char in label)
        return re.sub(r"%([1-9])", number, label), level

    def paragraph_style(self, style_id):
        if style_id in self.paragraph_styles:
            return self.paragraph_styles[style_id]
        chain = self.chain(style_id)
        paragraph_props = [self.default_par, *(s.child("pPr") for s in chain)]
        props = _props(*paragraph_props)
        numprops = _props(*(p.child("numPr") for p in paragraph_props if p))
        rprops = _props(self.default_run, *(s.child("rPr") for s in chain))
        style_ids = [style_id] + [s.attr("styleId") for s in reversed(chain)]
        identifiers = [style_id]
        for style in reversed(chain):
            identifiers.extend((style.attr("styleId"), _val(style, "name"), _val(style, "basedOn")))
        tag = "p"
        for ident in identifiers:
            match = re.fullmatch(
                r"(?:heading|überschrift|berschrift|titre|titolo|título|titulo|encabezado|"
                r"nagłówek|kop|rubrik|overskrift|otsikko|nadpis|заголовок|标题|標題|見出し|제목)[ _-]*([1-9])",
                ident, re.I)
            if match or ident.casefold() in ("title", "titel", "titre", "titolo", "título", "titulo"):
                tag = f"h{min(int(match[1]), 6) if match else 1}"
                break
        result = props, numprops, rprops, tag, style_ids
        self.paragraph_styles[style_id] = result
        return result

    def paragraph(self, node):
        direct = node.child("pPr")
        style_id = _val(direct, "pStyle", self.default)
        base_props, base_num, rprops, tag, style_ids = self.paragraph_style(style_id)
        props = {**base_props, **_props(direct)}
        numprops = {**base_num, **_props(direct.child("numPr") if direct else None)}
        if "outlineLvl" in props:
            level = _int(props["outlineLvl"].attr("val"), 9, 0, 9)
            tag = f"h{min(level + 1, 6)}" if level < 9 else "p"
        css = ""
        if val := props.get("jc"):
            align = {"both": "justify", "start": "left", "end": "right"}.get(val.attr("val"), val.attr("val"))
            if align in ("left", "right", "center", "justify"):
                css += f"text-align:{align};"
        if ind := props.get("ind"):
            for side, alt in (("left", "start"), ("right", "end")):
                if n := _int(ind.attr(side, ind.attr(alt)), 0, 0, 14400):
                    css += f"margin-{side}:min({n / 20:g}pt,20%);"
            if n := _int(ind.attr("firstLine"), 0, -1440, 1440):
                css += f"text-indent:{n / 20:g}pt;"
            elif n := _int(ind.attr("hanging"), 0, 0, 1440):
                css += f"text-indent:-{n / 20:g}pt;"
        label, level = self.label(numprops, style_ids)
        prefix = ""
        if label:
            css += f"padding-inline-start:min({level * 1.4:g}em,25%);"
            prefix = f'<span class="word-label" style="user-select:none">{self.escaped(label)}</span>'
        previous, self.par_comments = self.par_comments, []
        body = "".join(self.node(child, rprops) for child in _children(node))
        asides = "".join(self.comment(cid) for cid in dict.fromkeys(self.par_comments))
        self.par_comments = previous
        page = '<span class="word-page-break"></span>' if _on(props.get("pageBreakBefore")) else ""
        attrs = _style(css)
        if tag == "p" and any(n.tag == "txbxContent" for n in node.walk()):
            tag, attrs = "div", ' class="word-para"' + attrs
        return f'{page}<{tag}{attrs}>{prefix}{body}</{tag}>{asides}'

    def comment(self, cid):
        before = self.html_size
        return self.account(before, self._comment(cid))

    def _comment(self, cid):
        if cid in self.shown or cid not in self.comments:
            return ""
        self.shown.add(cid)
        comment = self.comments[cid]
        body = "\n".join("".join(_token_text(n) or
                                 ("\t" if n.tag == "tab" else "\n" if n.tag in ("br", "cr") else "")
                                 for n in p.walk()) for p in comment.walk() if p.tag == "p")
        replies = "".join(self.comment(reply) for reply in self.replies[cid])
        status = " · Resolved" if cid in self.resolved else ""
        return (f'<aside style="user-select:none"><b>{self.escaped(comment.attr("author"))}</b> '
                f'{self.escaped(_date(comment.attr("date")))}{status}<br>{self.escaped(body)}{replies}</aside>')

    def run(self, node, inherited):
        direct = node.child("rPr")
        style_id = _val(direct, "rStyle")
        if style_id not in self.run_styles:
            self.run_styles[style_id] = _props(*(s.child("rPr") for s in self.chain(style_id)))
        props = {**inherited, **self.run_styles[style_id], **_props(direct)}
        body = "".join(self.node(c, {}) for c in node.children)
        tags = [tag for prop, tag in (("b", "strong"), ("i", "em"), ("u", "u"), ("strike", "s")) if _on(props.get(prop))]
        vert = props.get("vertAlign")
        if vert and vert.attr("val") in ("superscript", "subscript"):
            tags.append("sup" if vert.attr("val") == "superscript" else "sub")
        for tag in reversed(tags):
            body = f"<{tag}>{body}</{tag}>"
        css = ""
        highlight = ""
        if val := props.get("highlight"):
            colors = {"yellow": "FFFF00", "green": "00FF00", "cyan": "00FFFF", "magenta": "FF00FF",
                      "blue": "0000FF", "red": "FF0000", "darkBlue": "000080", "darkGreen": "008000",
                      "darkRed": "800000", "lightGray": "C0C0C0", "darkGray": "808080", "black": "000000"}
            if highlight := colors.get(val.attr("val"), ""):
                css += _color(highlight, True)
        if val := props.get("color"):
            css += _color(val.attr("val"), background=highlight or self.cell_fill)
        if val := props.get("sz"):
            size = _int(val.attr("val"), self.base_size, 2, 400)
            if abs(size - self.base_size) >= 3:
                css += f"font-size:{size / 2:g}pt;"
        return f"<span{_style(css)}>{body}</span>" if css else body

    def table(self, node):
        rows = _table_rows(node)
        out = [self.markup('<div class="word-table"><table>')]
        header_count = next((i for i, (header, _) in enumerate(rows) if not header), len(rows))
        crosses_header = any(i + cell.rowspan > header_count for i, (_, cells) in enumerate(rows[:header_count])
                             for cell in cells)
        in_head = bool(header_count and not crosses_header)
        if in_head:
            out.append(self.markup("<thead>"))
        for header, cells in rows:
            if in_head and not header:
                out.append(self.markup("</thead>"))
                in_head = False
            out.append(self.markup("<tr>"))
            tag = "th" if header else "td"
            for cell in cells:
                previous = self.cell_fill
                self.cell_fill = cell.fill or previous
                body = "".join(self.node(c, {}) for fragment in cell.fragments for c in fragment.children)
                self.cell_fill = previous
                css = _color(cell.fill, True)
                opening = self.markup(f'<{tag} colspan="{cell.span}" rowspan="{cell.rowspan}"{_style(css)}>')
                out.append(opening + body + self.markup(f"</{tag}>"))
            out.append(self.markup("</tr>"))
        if in_head:
            out.append(self.markup("</thead>"))
        return "".join(out) + self.markup("</table></div>")

    def image(self, node):
        kinds = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "gif": "gif", "webp": "webp"}
        extent = next((n for n in node.walk() if n.tag == "extent"), None)
        description = next((n.attr("descr", uri="") or n.attr("name", uri="") for n in node.walk()
                            if n.tag == "docPr"), "") or "Image"
        for n in node.walk():
            rid = n.attr("embed", uri=_R) or n.attr("id", uri=_R)
            if not rid:
                continue
            kind, target, external = self.rels.get(rid, ("", "", True))
            ext = target.rsplit(".", 1)[-1].lower()
            if kind == "image" and not external:
                if ext in kinds and target in self.package.parts:
                    size = ""
                    if extent:
                        width = _int(extent.attr("cx", uri=""), 0, 0, 100000000)
                        height = _int(extent.attr("cy", uri=""), 0, 0, 100000000)
                        if width and height:
                            size = f' width="{max(1, round(width / 9525))}" height="{max(1, round(height / 9525))}"'
                    image = self.package.parts[target]
                    self.check_size(4 * ((len(image) + 2) // 3))
                    encoded = base64.b64encode(image).decode("ascii")
                    return f'<img alt="{self.escaped(description)}" src="data:image/{kinds[ext]};base64,{encoded}"{size}>'
                description += f" ({ext.upper()} image)"
        return f'<span class="word-image-missing">[{self.escaped(description)}]</span>'

    def check_size(self, extra):
        if self.html_size + extra > _MAX_HTML:
            raise Refused("The Word preview exceeds 32 MB of HTML.")

    def account(self, before, html):
        self.html_size = before
        size = len(html.encode("utf-8"))
        self.check_size(size)
        self.html_size += size
        return html

    def markup(self, html):
        size = len(html.encode("utf-8"))
        self.check_size(size)
        self.html_size += size
        return html

    def escaped(self, value):
        size = len(value.encode("utf-8")) + sum(value.count(c) * extra for c, extra in
                                               (("&", 4), ("<", 3), (">", 3), ('"', 5), ("'", 5)))
        self.check_size(size)
        self.html_size += size
        return escape(value)

    def node(self, node, inherited):
        before = self.html_size
        return self.account(before, self._node(node, inherited))

    def _node(self, node, inherited):
        if node.name[0] != _W:
            if node.name == (_MC, "AlternateContent"):
                return "".join(self.node(c, inherited) for c in _children(node))
            if node.text.strip() or not node.children:
                return "".join(self.escaped(c) if isinstance(c, str) else self.node(c, inherited) for c in node.content)
            return "".join(self.node(c, inherited) for c in node.children)
        tag = node.tag
        if tag in _SKIP:
            return ""
        if tag == "p":
            return self.paragraph(node)
        if tag == "r" and node.name[0] == _W:
            return self.run(node, inherited)
        if (token := _token_text(node)) is not None:
            text = self.escaped(token)
            return f"<mark>{text}</mark>" if self.active else text
        if tag in ("tab", "ptab"):
            return "\t"
        if tag in ("br", "cr", "lastRenderedPageBreak"):
            return '<span class="word-page-break"></span>' if tag == "lastRenderedPageBreak" or node.attr("type") == "page" else "<br>"
        if tag == "tbl":
            return self.table(node)
        if tag in ("drawing", "pict", "object"):
            boxes = list(_boxes(node))
            return "".join(self.node(n, inherited) for n in boxes) if boxes else self.image(node)
        if tag == "commentRangeStart":
            self.active.add(_canonical_id(node.attr("id")))
            return ""
        if tag == "commentRangeEnd":
            cid = _canonical_id(node.attr("id"))
            self.active.discard(cid)
            self.par_comments.append(cid)
            return ""
        if tag == "commentReference":
            self.par_comments.append(_canonical_id(node.attr("id")))
            return ""
        if tag in _NOTE_REFS:
            kind = tag.removesuffix("Reference")
            ident = _canonical_id(node.attr("id"))
            refs = self.notes[kind]
            number = refs.setdefault(ident, len(refs) + 1)
            return f'<sup class="word-note-label">{number}</sup>'
        if node.text.strip() and node.children:
            body = "".join(self.escaped(c) if isinstance(c, str) else self.node(c, inherited) for c in node.content)
        else:
            body = "".join(self.node(c, inherited) for c in _children(node))
        if tag == "hyperlink":
            kind, url, external = self.rels.get(node.attr("id", uri=_R), ("", "", False))
            if kind == "hyperlink" and external and re.match(r"^(https?://|mailto:)", url, re.I):
                return f'<a href="{self.escaped(url)}" target="_blank" rel="noopener noreferrer">{body}</a>'
        if tag in ("ins", "del"):
            return f'<{tag} title="{self.escaped(node.attr("author"))}">{body}</{tag}>'
        return body if node.children else self.escaped(node.text)

    def part_body(self, path, node):
        saved = self.rels
        self.rels = self.package.relationships(path)
        result = self.node(node, {})
        self.rels = saved
        return result

    def render(self):
        body = self.package.document.child("body")

        def furniture(kind):
            path, root = _furniture(self.package, kind)
            return f'<div class="word-furniture">{self.part_body(path, root)}</div>' if root else ""

        header = furniture("header")
        content = self.node(body, {})
        notes = []
        for kind, ids in self.notes.items():
            parts = list(_note_parts(self.package, kind, ids))
            if parts:
                notes.append(self.markup(f'<section><h2>{kind.title()}s</h2>'))
                for i, _, path, note in parts:
                    notes.append(self.markup(f'<div><span class="word-note-label">{i}.</span>')
                                 + self.part_body(path, note) + self.markup("</div>"))
                notes.append(self.markup("</section>"))
        footer = furniture("footer")
        trailing = "".join(self.comment(cid) for cid in self.comments)
        return self.account(0, '<article class="word">' + header + content + "".join(notes) + footer + trailing + "</article>")


def render(data: bytes) -> str:
    """Return escaped body HTML for the text artifact wrapper."""
    try:
        return _Renderer(_Package(data)).render()
    except RecursionError as exc:
        raise Refused("The Word document is nested too deeply.") from exc


def _compact(text):
    return re.sub(r"\s+", "", text)


@dataclass(eq=False)
class _Segment:
    kind: str
    reference: _Node | None = None


@dataclass
class _Span:
    node: _Node | None
    run: _Node | None
    text: str
    offset: int
    end: int
    deleted: bool
    segment: _Segment

    def index(self, normalized_offset):
        for i, match in enumerate(re.finditer(r"\S", self.text)):
            if i == normalized_offset:
                return match.start()
        return len(self.text)


def _visible(node):
    """Text and boundaries in preview order; generated labels are excluded."""
    if node.name[0] == _W:
        tag = node.tag
        if tag in _SKIP or tag in ("commentRangeStart", "commentRangeEnd", "commentReference"):
            return
        if _token_text(node) is not None or tag in _NOTE_REFS:
            yield node
            return
        if tag in ("tab", "ptab", "br", "cr", "lastRenderedPageBreak"):
            yield " "
            return
        if tag == "tbl":
            yield " "
            for _, cells in _table_rows(node):
                for cell in cells:
                    for fragment in cell.fragments:
                        yield from _visible(fragment)
                    yield " "
                yield " "
            return
        if tag in ("drawing", "pict", "object"):
            for box in _boxes(node):
                yield from _visible(box)
            return
    boundary = node.name[0] == _W and node.tag in ("p", "tc", "tr")
    if boundary:
        yield " "
    if node.name == (_MC, "AlternateContent"):
        children = _children(node)
    elif node.text.strip() or not node.children:
        children = node.content
    else:
        children = node.children
    for child in children:
        if isinstance(child, str):
            yield child
        else:
            yield from _visible(child)
    if boundary:
        yield " "


def _spans(package):
    spans, pieces, gaps, labels = [], [], [], []
    offset = 0
    references = {"footnote": {}, "endnote": {}}
    body_refs = {}

    def add(root, segment, label=""):
        nonlocal offset
        if not root:
            return
        if label:
            labels.append((offset, label))
        for item in _visible(root):
            node = item if isinstance(item, _Node) else None
            if node and node.tag in _NOTE_REFS:
                kind, ident = node.tag.removesuffix("Reference"), _canonical_id(node.attr("id"))
                references[kind].setdefault(ident, None)
                if segment.kind == "body" and node.parent and node.parent.name == (_W, "r"):
                    body_refs.setdefault((kind, ident), node.parent)
                continue
            value = _token_text(node) if node else item
            run = node.parent if node and node.parent and node.parent.name == (_W, "r") else None
            deleted = bool(node and node.tag == "delText")
            parent = run
            while parent:
                deleted |= parent.tag == "del"
                parent = parent.parent
            start = offset
            for match in re.finditer(r"\s+|\S+", value):
                piece = match[0]
                if piece.isspace():
                    if not gaps or gaps[-1] != offset:
                        gaps.append(offset)
                else:
                    pieces.append(piece)
                    offset += len(piece)
            if offset > start:
                spans.append(_Span(node, run, value, start, offset, deleted, segment))
        if not gaps or gaps[-1] != offset:
            gaps.append(offset)

    _, header = _furniture(package, "header")
    add(header, _Segment("header"))
    add(package.document.child("body"), _Segment("body"))
    for kind, ids in references.items():
        for index, (number, ident, _, note) in enumerate(_note_parts(package, kind, ids)):
            label = (kind.title() + "s" if index == 0 else "") + str(number) + "."
            add(note, _Segment(kind, body_refs.get((kind, ident))), label)
    _, footer = _furniture(package, "footer")
    add(footer, _Segment("footer"))
    return "".join(pieces), spans, gaps, labels


def _context_score(before, after, prefix, suffix):
    # Range.toString includes Word labels and comment asides. Common adjacent
    # characters still distinguish a repeat when the rest of the context differs.
    def overlap(document, context):
        for size in range(min(len(document), len(context)), 0, -1):
            if document[-size:] in context:
                return size
        return 0

    return overlap(before, prefix) + overlap(after[::-1], suffix[::-1])


def _locate(text, spans, ends, gaps, labels, anchor):
    selection = " ".join(anchor.get("exact", "").split())
    needle = _compact(selection)
    if not needle:
        return None
    wanted_gaps = tuple(m.start() - i for i, m in enumerate(re.finditer(" ", selection)))
    prefix, suffix = _compact(anchor.get("prefix", "")), _compact(anchor.get("suffix", ""))
    # Note headings and note numbers are present in browser Range context but
    # are not themselves searchable document text.
    label_offsets = [offset for offset, _ in labels]

    def context_slice(start, end):
        lo, hi = bisect.bisect_left(label_offsets, start), bisect.bisect_right(label_offsets, end)
        out, cursor = [], start
        for offset, label in labels[lo:hi]:
            out.extend((text[cursor:offset], label))
            cursor = offset
        out.append(text[cursor:end])
        return "".join(out)

    best, result = None, None
    at = text.find(needle)
    while at >= 0:
        end = at + len(needle)
        first = bisect.bisect_right(ends, at)
        last = bisect.bisect_left(ends, end)
        a, b = spans[first], spans[last]
        if a.segment is b.segment:
            lo, hi = bisect.bisect_right(gaps, at), bisect.bisect_left(gaps, end)
            real_gaps = tuple(g - at for g in gaps[lo:hi])
            before = context_slice(max(0, at - len(prefix)), at)
            after = context_slice(end, end + len(suffix))
            context = _context_score(before, after, prefix, suffix)
            position = at + lo - int(bool(gaps and gaps[0] == 0))
            start = anchor.get("start", 0)
            score = (real_gaps == wanted_gaps, context,
                     start != 0 or not any(s.deleted for s in spans[first:last + 1]),
                     -abs(position - start))
            if best is None or score > best:
                best, result = score, (a, at - a.offset, b, end - b.offset - 1)
        at = text.find(needle, at + 1)
    if result:
        a, ai, b, bi = result
        return a, a.index(ai), b, b.index(bi) + 1
    return None


def _canonical_id(value):
    value = value.strip()
    if not re.fullmatch(r"[+-]?[0-9]+", value):
        return value
    digits = value.lstrip("+-").lstrip("0") or "0"
    return "-" + digits if value.startswith("-") and digits != "0" else digits


def _date(value, local=False):
    try:
        date = datetime.fromisoformat(value)
        if local:
            return date.astimezone().replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
        return date.replace(tzinfo=None).isoformat(timespec="minutes", sep=" ")
    except (ValueError, TypeError, OverflowError, OSError):
        return "" if local else value


def _xml_text(text):
    return xml_escape(_INVALID_XML.sub("\ufffd", text)).replace("\r", "&#13;")


def _attr(text):
    return quoteattr(_INVALID_XML.sub("\ufffd", str(text)))


def _opening(raw, node):
    return raw[node.start:node.opened]


def _closing(raw, node):
    return raw[node.close:node.end]


def _append_xml(raw, root, addition):
    if raw[root.opened - 2:root.opened] == b"/>":
        name = re.match(rb"<([^\s/>]+)", raw[root.start:root.opened])[1]
        return raw[:root.opened - 2] + b">" + addition + b"</" + name + b">" + raw[root.end:]
    return raw[:root.close] + addition + raw[root.close:]


def _marker(kind, ident, namespace):
    return f'<w:{kind} xmlns:w="{namespace}" w:id="{ident}"/>'.encode()


def _reference(ident, namespace):
    return (f'<w:r xmlns:w="{namespace}"><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr>'
            f'<w:commentReference w:id="{ident}"/></w:r>').encode()


def _comment(ident, post, quote, namespace):
    body = (f'Quoted passage: "{quote}"\n' if quote else "") + post.get("text", "")
    paragraphs = "".join(f'<w:p><w:r><w:t xml:space="preserve">{_xml_text(line)}</w:t></w:r></w:p>'
                         for line in body.split("\n"))
    author = post.get("by", "")
    initials = "".join(part[0].upper() for part in author.split())
    date = _date(post.get("ts", ""), local=True)
    date_attr = f" w:date={_attr(date)}" if date else ""
    return (f'<w:comment xmlns:w="{namespace}" w:id="{ident}" w:author={_attr(author)}'
            f' w:initials={_attr(initials)}{date_attr}>{paragraphs}</w:comment>').encode()


def _boundary(span, index, marker, insertions, splits):
    node, run = span.node, span.run
    before = [n for n in run.children if n.start < node.start and n.tag != "rPr"]
    after = [n for n in run.children if n.start > node.start]
    if index == 0 and not before:
        insertions[run.start].append(marker)
    elif index == len(span.text) and not after:
        insertions[run.end].append(marker)
    else:
        splits[node][index].append(marker)


def _edit_document(raw, insertions, splits, replacements):
    edits = list(replacements) + [(at, at, b"".join(markers)) for at, markers in insertions.items()]
    for node, offsets in splits.items():
        run = node.parent
        props = run.child("rPr")
        opening = _opening(raw, run) + (raw[props.start:props.end] if props else b"")
        if node.tag not in ("t", "delText"):
            # Atomic tokens have no text to rewrite. Split the surrounding run
            # before and/or after the original element bytes.
            pieces = []
            if 0 in offsets:
                pieces.extend((_closing(raw, run), b"".join(offsets[0]), opening))
            pieces.append(raw[node.start:node.end])
            if 1 in offsets:
                pieces.extend((_closing(raw, run), b"".join(offsets[1]), opening))
            edits.append((node.start, node.end, b"".join(pieces)))
            continue
        text_open = _opening(raw, node)
        # Each split text node needs its leading/trailing whitespace preserved.
        if re.search(rb"\bxml:space\s*=", text_open):
            text_open = re.sub(rb'\bxml:space\s*=\s*(["\'])[^"\']*\1', b'xml:space="preserve"', text_open)
        else:
            text_open = text_open[:-1] + b' xml:space="preserve">'
        text_close, run_close = _closing(raw, node), _closing(raw, run)
        start = 0
        pieces = [text_open]
        for offset, markers in sorted(offsets.items()):
            # Preserve text and formatting by closing the current run, inserting
            # the range markers, and reopening an identical run at the boundary.
            pieces.extend((_xml_text(node.text[start:offset]).encode(), text_close, run_close,
                           b"".join(markers), opening, text_open))
            start = offset
        pieces.extend((_xml_text(node.text[start:]).encode(), text_close))
        edits.append((node.start, node.end, b"".join(pieces)))
    out, position = [], 0
    for start, end, value in sorted(edits):
        out.extend((raw[position:start], value))
        position = end
    out.append(raw[position:])
    return b"".join(out)


def _ensure_comments(package, changes, namespace):
    main = package.main
    rel_path = _rels_path(main)
    rel_root = package.root(rel_path)
    ids = package.relationships(main)
    comments_path = package.related(main, "comments")
    if not any(k == "comments" and not external for k, target, external in ids.values()):
        directory = posixpath.dirname(main)
        if not comments_path:
            comments_path = posixpath.join(directory, "comments.xml")
        if comments_path in package.parts and package.root(comments_path).name != (_W, "comments"):
            index = 1
            while comments_path in package.parts:
                comments_path = posixpath.join(directory, f"comments{index}.xml")
                index += 1
        rid = 1
        while f"rId{rid}" in ids:
            rid += 1
        rel_type = (_STRICT_R if namespace == _STRICT_W else _R) + "/comments"
        relationship = (f'<Relationship xmlns="{_PACKAGE}/relationships" Id="rId{rid}" Type="{rel_type}"'
                        f' Target={_attr(posixpath.basename(comments_path))}/>').encode()
        if rel_root:
            changes[rel_path] = _append_xml(package.xml[rel_path][0], rel_root, relationship)
        else:
            changes[rel_path] = (f'<Relationships xmlns="{_PACKAGE}/relationships">'.encode()
                                 + relationship + b"</Relationships>")
    types_path = "[Content_Types].xml"
    types = package.root(types_path)
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
    if not types or not any(n.attr("PartName", uri="") == "/" + comments_path for n in types.children):
        item = (f'<Override xmlns="{_PACKAGE}/content-types" PartName={_attr("/" + comments_path)} '
                f'ContentType="{mime}"/>').encode()
        if types:
            changes[types_path] = _append_xml(package.xml[types_path][0], types, item)
        else:
            changes[types_path] = f'<Types xmlns="{_PACKAGE}/content-types">'.encode() + item + b"</Types>"
    return comments_path


def _signature_path(path):
    return path.lower().rstrip("/") == "_xmlsignatures" or path.lower().startswith("_xmlsignatures/")


def _remove_signatures(package, changes):
    """Remove invalidated OPC signatures, keeping every unrelated byte."""
    dropped = {path for path in package.parts if _signature_path(path)}
    if not dropped:
        return dropped

    def remove(path, predicate):
        original = changes.get(path, package.parts[path])
        raw, root = _parse(original)
        nodes = [node for node in root.children if predicate(node)]
        if not nodes:
            return
        chunks, position = [], 0
        for node in nodes:
            chunks.append(raw[position:node.start])
            position = node.end
        chunks.append(raw[position:])
        changes[path] = b"".join(chunks)

    for path in package.parts:
        if path in dropped:
            continue
        if path == "[Content_Types].xml":
            remove(path, lambda n: _signature_path(_part("", n.attr("PartName", uri="")))
                   or "digital-signature" in n.attr("ContentType", uri="").lower())
        elif path.lower().endswith(".rels"):
            owner = "" if path == "_rels/.rels" else posixpath.join(
                posixpath.dirname(posixpath.dirname(path)), posixpath.basename(path)[:-5])
            remove(path, lambda n: "digital-signature" in n.attr("Type", uri="").lower()
                   or (n.attr("TargetMode", uri="").lower() != "external"
                       and _signature_path(_part(owner, n.attr("Target", uri="")))))
    return dropped


def annotate(data: bytes, threads: list[dict]) -> tuple[bytes, int]:
    """Export open threads as Word comments while preserving the original package parts."""
    package = _Package(data)
    threads = [t for t in threads if t.get("state", "open") == "open" and t.get("posts")]
    if not threads:
        return data, 0
    body = package.document.child("body")
    raw = package.xml[package.main][0]
    namespace = package.document.ns
    first = next((n for n in body.walk() if n.name == (_W, "p")), None)
    changes = {}
    comments_path = _ensure_comments(package, changes, namespace)
    comments = package.root(comments_path)
    id_nodes = comments.all("comment") if comments else []
    id_nodes.extend(n for n in body.walk() if n.tag in ("commentRangeStart", "commentRangeEnd", "commentReference"))
    canonical = {_canonical_id(n.attr("id")) for n in id_nodes}
    existing_ids = {int(value) for value in canonical if re.fullmatch(r"[0-9]{1,10}", value) and int(value) < 2**31}
    ident = max(existing_ids | {-1}) + 1
    if ident >= 2 ** 31:
        ident = 0
    text, spans, gaps, labels = _spans(package)
    ends = [span.end for span in spans]
    unplaced = 0
    insertions = defaultdict(list)
    splits = defaultdict(lambda: defaultdict(list))
    additions = []
    empty_markers = []
    for thread in threads:
        anchor = thread.get("anchor")
        found = _locate(text, spans, ends, gaps, labels, anchor) if anchor else None
        segment = found[0].segment if found else None
        body_match = bool(found and segment.kind == "body" and found[0].run and found[2].run
                          and found[0].node.start <= found[2].node.start)
        note_run = segment.reference if segment and segment.kind in ("footnote", "endnote") else None
        quote = anchor.get("exact", "") if anchor and not body_match else ""
        if anchor and not body_match and not note_run:
            unplaced += len(thread["posts"])
        for post in thread["posts"]:
            while ident in existing_ids or ident >= 2**31:
                ident = (ident + 1) % (2**31) if ident < 2**31 else 0
            existing_ids.add(ident)
            additions.append(_comment(ident, post, quote, namespace))
            start = _marker("commentRangeStart", ident, namespace)
            end = _marker("commentRangeEnd", ident, namespace) + _reference(ident, namespace)
            if body_match:
                a, ai, b, bi = found
                _boundary(a, ai, start, insertions, splits)
                _boundary(b, bi, end, insertions, splits)
            elif note_run:
                insertions[note_run.start].append(start)
                insertions[note_run.end].append(end)
            elif first is None or raw[first.opened - 2:first.opened] == b"/>":
                empty_markers.extend((start, end))
            else:
                props = first.child("pPr")
                insertions[props.end if props else first.opened].append(start)
                insertions[first.close].append(end)
            ident += 1
    replacements = []
    if empty_markers and first is None:
        addition = f'<w:p xmlns:w="{namespace}">'.encode() + b"".join(empty_markers) + b"</w:p>"
        if raw[body.opened - 2:body.opened] == b"/>":
            name = re.match(rb"<([^\s/>]+)", raw[body.start:body.opened])[1]
            replacements.append((body.opened - 2, body.opened, b">" + addition + b"</" + name + b">"))
        else:
            sect = body.child("sectPr")
            insertions[sect.start if sect else body.close].append(addition)
    elif empty_markers:
        name = re.match(rb"<([^\s/>]+)", raw[first.start:first.opened])[1]
        # Replace the empty element using the same qualified name.
        replacements.append((first.opened - 2, first.opened,
                             b">" + b"".join(empty_markers) + b"</" + name + b">"))
    changes[package.main] = _edit_document(raw, insertions, splits, replacements)
    additions = b"".join(additions)
    if comments:
        changes[comments_path] = _append_xml(package.xml[comments_path][0], comments, additions)
    else:
        changes[comments_path] = (f'<w:comments xmlns:w="{namespace}">'.encode() + additions + b"</w:comments>")
    dropped = _remove_signatures(package, changes)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.comment = package.comment
        for info in package.infos:
            if info.filename not in dropped:
                archive.writestr(info, changes.pop(info.filename, package.parts[info.filename]))
        for path, content in changes.items():
            if path not in dropped:
                archive.writestr(path, content)
    return out.getvalue(), unplaced

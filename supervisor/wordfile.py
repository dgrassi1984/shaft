"""Read Word packages without fetching relationships or rewriting document namespaces."""
from __future__ import annotations

import base64
import bisect
import io
import posixpath
import re
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from html import escape
from urllib.parse import unquote
from xml.parsers import expat
from xml.sax.saxutils import escape as xml_escape, quoteattr

MAX_FILE = 20 * 1024 * 1024
_MAX_UNPACKED = 100 * 1024 * 1024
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
.word{max-width:65rem;margin:auto;padding:clamp(.65rem,3vw,2rem);line-height:1.55;overflow-wrap:anywhere}
.word p,.word .word-para,.word h1,.word h2,.word h3,.word h4,.word h5,.word h6{white-space:pre-wrap;margin:.55em 0}
.word h1,.word h2,.word h3,.word h4,.word h5,.word h6{line-height:1.25}
.word a{color:#1768ba}.word img{max-width:100%;height:auto;object-fit:contain}
.word .word-table{overflow-x:auto;margin:1em 0}.word table{border-collapse:collapse;min-width:100%;width:max-content;max-width:100%}
.word td,.word th{border:1px solid #8886;padding:.35em .6em;vertical-align:top;min-width:2em;max-width:35rem}
.word td p,.word th p{margin:.2em 0}.word th{font-weight:bold;background:#8882}
.word .word-label,.word aside,.word .word-note-label{user-select:none;-webkit-user-select:none}
.word .word-label{display:inline-block;min-width:1.7em;margin-right:.35em}
.word mark{background:#ffde7855;color:inherit}.word aside{border-inline-start:2px solid #b78c36;padding:.3em .7em;margin:.4em 0;font-size:.88em;background:#b78c3614;white-space:pre-wrap}
.word .word-furniture{opacity:.72;font-size:.88em;border-block-end:1px solid #8884}
.word .word-page-break{display:block;border-top:1px dashed #8885;margin:1em 0}
.word ins{color:#247a42}.word del{color:#a24545}.word .word-image-missing{font-style:italic;color:inherit}
.word [style*="--word-ink"]{color:var(--word-ink)}
.word [style*="--word-fill"]{background:var(--word-fill);color:var(--word-fill-ink)}
.word [style*="--word-fill"][style*="--word-ink"]{color:var(--word-ink)}
@media screen and (prefers-color-scheme:dark){body{background:#1c1c1b;color:#ececea}.word a{color:#8abaff}.word ins{color:#8cd6a0}.word del{color:#f2a0a0}
.word [style*="--word-ink"]{color:var(--word-dark-ink)}
.word [style*="--word-fill"]{background:var(--word-dark-fill);color:#eee}
.word [style*="--word-fill"][style*="--word-ink"]{color:var(--word-dark-ink)}}
@media print{body{color:#111;background:white}.word{max-width:none;padding:0;color:#111;background:white}.word .word-table{overflow:visible}
.word [style*="--word-ink"]{color:var(--word-ink)}.word [style*="--word-fill"]{background:var(--word-fill);color:#111}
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
        root = self.root(_rels_path(part) if part else "_rels/.rels")
        result = {}
        for rel in root.children if root else []:
            kind = rel.attr("Type", uri="").rsplit("/", 1)[-1]
            target = rel.attr("Target", uri="")
            external = rel.attr("TargetMode", uri="").lower() == "external"
            result[rel.attr("Id", uri="")] = kind, target if external else _part(part, target), external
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


def _color(value, fill=False):
    if not _HEX.fullmatch(value):
        return ""
    rgb = [int(value[i:i + 2], 16) for i in (0, 2, 4)]
    luminance = sum(c * weight for c, weight in zip(rgb, (.2126, .7152, .0722)))
    if fill:
        dark = [round(c * .28) for c in rgb]
        ink = "#111" if luminance > 140 else "#fff"
        return f"--word-fill:#{value};--word-dark-fill:#{bytes(dark).hex()};--word-fill-ink:{ink};"
    light = [round(c * .55) for c in rgb] if luminance > 155 else rgb
    dark = [round(c * .55 + 115) for c in rgb]
    return f"--word-ink:#{bytes(light).hex().upper()};--word-dark-ink:#{bytes(dark).hex()};"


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
        self.comments = {n.attr("id"): n for n in comments.all("comment")} if comments else {}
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
        self.notes = {"footnote": [], "endnote": []}
        self.image_bytes = 0

    def chain(self, style_id):
        seen, result = set(), []
        while style_id and style_id not in seen:
            seen.add(style_id)
            style = self.styles.get(style_id)
            if not style:
                break
            result.append(style)
            style_id = _val(style, "basedOn")
        return result[::-1]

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

    def paragraph(self, node):
        direct = node.child("pPr")
        style_id = _val(direct, "pStyle", self.default)
        chain = self.chain(style_id)
        paragraph_props = [self.default_par, *(s.child("pPr") for s in chain), direct]
        props = _props(*paragraph_props)
        numprops = _props(*(p.child("numPr") for p in paragraph_props if p))
        rprops = _props(self.default_run, *(s.child("rPr") for s in chain))
        tag = "p"
        if "outlineLvl" in props:
            level = _int(props["outlineLvl"].attr("val"), 9, 0, 9)
            if level < 9:
                tag = f"h{min(level + 1, 6)}"
        else:
            identifiers = [style_id]
            for style in reversed(chain):
                identifiers.extend((style.attr("styleId"), _val(style, "name"), _val(style, "basedOn")))
            for ident in identifiers:
                match = re.fullmatch(
                    r"(?:heading|überschrift|berschrift|titre|titolo|título|titulo|encabezado|"
                    r"nagłówek|kop|rubrik|overskrift|otsikko|nadpis|заголовок|标题|標題|見出し|제목)[ _-]*([1-9])",
                    ident, re.I)
                if match or ident.casefold() in ("title", "titel", "titre", "titolo", "título", "titulo"):
                    tag = f"h{min(int(match[1]), 6) if match else 1}"
                    break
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
        label, level = self.label(numprops, [style_id] + [s.attr("styleId") for s in reversed(chain)])
        prefix = ""
        if label:
            css += f"padding-inline-start:min({level * 1.4:g}em,25%);"
            prefix = f'<span class="word-label" style="user-select:none">{escape(label)}</span>'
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
        if cid in self.shown or cid not in self.comments:
            return ""
        self.shown.add(cid)
        comment = self.comments[cid]
        body = "\n".join("".join(n.text if n.tag in ("t", "delText") else
                                 "\t" if n.tag == "tab" else "\n" if n.tag in ("br", "cr") else ""
                                 for n in p.walk()) for p in comment.walk() if p.tag == "p")
        replies = "".join(self.comment(reply) for reply in self.replies[cid])
        status = " · Resolved" if cid in self.resolved else ""
        return (f'<aside style="user-select:none"><b>{escape(comment.attr("author"))}</b> '
                f'{escape(comment.attr("date"))}{status}<br>{escape(body)}{replies}</aside>')

    def run(self, node, inherited):
        direct = node.child("rPr")
        chain = self.chain(_val(direct, "rStyle"))
        props = {**inherited, **_props(*(s.child("rPr") for s in chain), direct)}
        body = "".join(self.node(c, {}) for c in node.children)
        tags = [tag for prop, tag in (("b", "strong"), ("i", "em"), ("u", "u"), ("strike", "s")) if _on(props.get(prop))]
        vert = props.get("vertAlign")
        if vert and vert.attr("val") in ("superscript", "subscript"):
            tags.append("sup" if vert.attr("val") == "superscript" else "sub")
        for tag in reversed(tags):
            body = f"<{tag}>{body}</{tag}>"
        css = ""
        if val := props.get("color"):
            css += _color(val.attr("val"))
        if val := props.get("highlight"):
            colors = {"yellow": "FFFF00", "green": "00FF00", "cyan": "00FFFF", "magenta": "FF00FF",
                      "blue": "0000FF", "red": "FF0000", "darkBlue": "000080", "darkGreen": "008000",
                      "darkRed": "800000", "lightGray": "C0C0C0", "darkGray": "808080", "black": "000000"}
            if color := colors.get(val.attr("val")):
                css += _color(color, True)
        if val := props.get("sz"):
            size = _int(val.attr("val"), self.base_size, 2, 400)
            if abs(size - self.base_size) >= 3:
                css += f"font-size:{size / 2:g}pt;"
        return f"<span{_style(css)}>{body}</span>" if css else body

    def table(self, node):
        def children(parent, tag):
            for child in _children(parent):
                if child.name == (_W, tag):
                    yield child
                elif child.tag not in ("tbl", "tr", "tc", "p", "tblPr", "trPr", "tcPr"):
                    yield from children(child, tag)

        rows = []
        active = {}
        for row in children(node, "tr"):
            cells, next_active, col = [], {}, 0
            header = _on(row.child("trPr").child("tblHeader")) if row.child("trPr") else False
            for cell in children(row, "tc"):
                props = cell.child("tcPr")
                span = _int(_val(props, "gridSpan"), 1, 1, 1000)
                merge = props.child("vMerge") if props else None
                content = "".join(self.node(c, {}) for c in cell.children)
                if merge is not None and merge.attr("val", "continue") == "continue" and col in active:
                    prior = active[col]
                    prior[2] += 1
                    prior[4] += content
                    next_active[col] = prior
                else:
                    shade = props.child("shd") if props else None
                    item = ["th" if header else "td", span, 1, _color(shade.attr("fill"), True) if shade else "", content]
                    cells.append(item)
                    if merge is not None:
                        next_active[col] = item
                col += span
            active = next_active
            rows.append((header, cells))
        out = ['<div class="word-table"><table>']
        header_count = next((i for i, (header, _) in enumerate(rows) if not header), len(rows))
        crosses_header = any(i + cell[2] > header_count for i, (_, cells) in enumerate(rows[:header_count])
                             for cell in cells)
        in_head = bool(header_count and not crosses_header)
        if in_head:
            out.append("<thead>")
        for header, cells in rows:
            if in_head and not header:
                out.append("</thead>")
                in_head = False
            out.append("<tr>")
            for tag, span, rowspan, css, body in cells:
                out.append(f'<{tag} colspan="{span}" rowspan="{rowspan}"{_style(css)}>{body}</{tag}>')
            out.append("</tr>")
        if in_head:
            out.append("</thead>")
        return "".join(out) + "</table></div>"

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
                    self.image_bytes += len(image)
                    if self.image_bytes > _MAX_UNPACKED:
                        raise Refused("The images in the Word preview exceed 100 MB.")
                    encoded = base64.b64encode(image).decode("ascii")
                    return f'<img alt="{escape(description)}" src="data:image/{kinds[ext]};base64,{encoded}"{size}>'
                description += f" ({ext.upper()} image)"
        return f'<span class="word-image-missing">[{escape(description)}]</span>'

    def node(self, node, inherited):
        if node.name[0] != _W:
            if node.name == (_MC, "AlternateContent"):
                return "".join(self.node(c, inherited) for c in _children(node))
            if node.text.strip() or not node.children:
                return "".join(escape(c) if isinstance(c, str) else self.node(c, inherited) for c in node.content)
            return "".join(self.node(c, inherited) for c in node.children)
        tag = node.tag
        if tag in ("pPr", "rPr", "tblPr", "tblGrid", "trPr", "tcPr", "sdtPr", "smartTagPr", "sectPr", "instrText", "delInstrText", "fldChar"):
            return ""
        if tag == "p":
            return self.paragraph(node)
        if tag == "r" and node.name[0] == _W:
            return self.run(node, inherited)
        if tag in ("t", "delText"):
            text = escape(node.text)
            return f"<mark>{text}</mark>" if self.active else text
        if tag in ("tab", "ptab"):
            return "\t"
        if tag in ("br", "cr", "lastRenderedPageBreak"):
            return '<span class="word-page-break"></span>' if tag == "lastRenderedPageBreak" or node.attr("type") == "page" else "<br>"
        if tag == "tbl":
            return self.table(node)
        if tag in ("drawing", "pict", "object"):
            boxes = [n for n in node.walk() if n.tag == "txbxContent"]
            return "".join(self.node(n, inherited) for n in boxes) if boxes else self.image(node)
        if tag == "commentRangeStart":
            self.active.add(node.attr("id"))
            return ""
        if tag == "commentRangeEnd":
            cid = node.attr("id")
            self.active.discard(cid)
            self.par_comments.append(cid)
            return ""
        if tag == "commentReference":
            self.par_comments.append(node.attr("id"))
            return ""
        if tag in ("footnoteReference", "endnoteReference"):
            kind = tag.removesuffix("Reference")
            ident = node.attr("id")
            refs = self.notes[kind]
            if ident not in refs:
                refs.append(ident)
            return f'<sup class="word-note-label">{refs.index(ident) + 1}</sup>'
        if node.text.strip() and node.children:
            body = "".join(escape(c) if isinstance(c, str) else self.node(c, inherited) for c in node.content)
        else:
            body = "".join(self.node(c, inherited) for c in _children(node))
        if tag == "hyperlink":
            kind, url, external = self.rels.get(node.attr("id", uri=_R), ("", "", False))
            if kind == "hyperlink" and external and re.match(r"^(https?://|mailto:)", url, re.I):
                return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{body}</a>'
        if tag in ("ins", "del"):
            return f'<{tag} title="{escape(node.attr("author"))}">{body}</{tag}>'
        return body if node.children else escape(node.text)

    def part_body(self, path, node):
        saved = self.rels
        self.rels = self.package.relationships(path)
        result = self.node(node, {})
        self.rels = saved
        return result

    def render(self):
        body = self.package.document.child("body")
        section = next((n for n in body.walk() if n.tag == "sectPr"), None)
        def furniture(kind):
            if not section:
                return ""
            refs = section.all(kind + "Reference")
            preferred = "first" if _on(section.child("titlePg")) else "default"
            ref = next((n for n in refs if n.attr("type") == preferred), refs[0] if refs else None)
            if ref:
                _, path, external = self.rels.get(ref.attr("id", uri=_R), ("", "", True))
                root = self.package.root(path) if not external else None
                if root:
                    return f'<div class="word-furniture">{self.part_body(path, root)}</div>'
            return ""

        header = furniture("header")
        content = self.node(body, {})
        notes = []
        for kind, ids in self.notes.items():
            path = self.package.related(self.part, kind + "s")
            root = self.package.root(path)
            if root and ids:
                by_id = {n.attr("id"): n for n in root.all(kind)}
                notes.append(f'<section><h2>{kind.title()}s</h2>')
                for i, ident in enumerate(ids, 1):
                    if ident in by_id:
                        notes.append(f'<div><span class="word-note-label">{i}.</span>{self.part_body(path, by_id[ident])}</div>')
                notes.append("</section>")
        footer = furniture("footer")
        trailing = "".join(self.comment(cid) for cid in self.comments)
        return '<article class="word">' + header + content + "".join(notes) + footer + trailing + "</article>"


def render(data: bytes) -> str:
    """Return escaped body HTML for the text artifact wrapper."""
    try:
        return _Renderer(_Package(data)).render()
    except RecursionError as exc:
        raise Refused("The Word document is nested too deeply.") from exc


def _compact(text):
    return re.sub(r"\s+", "", text)


@dataclass
class _Span:
    node: _Node
    run: _Node
    offset: int
    end: int
    deleted: bool

    def index(self, normalized_offset):
        """Map an offset into whitespace-free text back to a character boundary."""
        for i, match in enumerate(re.finditer(r"\S", self.node.text)):
            if i == normalized_offset:
                return match.start()
        return len(self.node.text)


def _spans(body):
    spans, pieces = [], []
    offset = 0
    for node in body.walk():
        if node.name not in ((_W, "t"), (_W, "delText")) or not node.parent or node.parent.name != (_W, "r"):
            continue
        run = node.parent
        deleted = node.tag == "delText"
        parent = run.parent
        while parent:
            deleted |= parent.tag == "del"
            parent = parent.parent
        if piece := _compact(node.text):
            spans.append(_Span(node, run, offset, offset + len(piece), deleted))
            pieces.append(piece)
            offset += len(piece)
    return "".join(pieces), spans


def _context_score(before, after, prefix, suffix):
    # Range.toString includes Word labels and comment asides. Common adjacent
    # characters still distinguish a repeat when the rest of the context differs.
    def overlap(document, context):
        for size in range(min(len(document), len(context)), 0, -1):
            if document[-size:] in context:
                return size
        return 0

    return overlap(before, prefix) + overlap(after[::-1], suffix[::-1])


def _locate(text, spans, ends, anchor):
    needle = _compact(anchor.get("exact", ""))
    if not needle:
        return None
    prefix, suffix = _compact(anchor.get("prefix", "")), _compact(anchor.get("suffix", ""))
    best, result = None, None
    at = text.find(needle)
    while at >= 0:
        end = at + len(needle)
        first = bisect.bisect_right(ends, at)
        last = bisect.bisect_left(ends, end)
        a, b = spans[first], spans[last]
        score = (_context_score(text[max(0, at - len(prefix)):at], text[end:end + len(suffix)], prefix, suffix),
                 not any(s.deleted for s in spans[first:last + 1]),
                 -abs(at - anchor.get("start", 0)))
        if best is None or score > best:
            best, result = score, (a, at - a.offset, b, end - b.offset - 1)
        at = text.find(needle, at + 1)
    if result:
        a, ai, b, bi = result
        return a, a.index(ai), b, b.index(bi) + 1
    return None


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
    return (f'<w:comment xmlns:w="{namespace}" w:id="{ident}" w:author={_attr(post.get("by", ""))}'
            f' w:date={_attr(post.get("ts", ""))}>{paragraphs}</w:comment>').encode()


def _boundary(span, index, marker, insertions, splits):
    node, run = span.node, span.run
    before = [n for n in run.children if n.start < node.start and n.tag != "rPr"]
    after = [n for n in run.children if n.start > node.start]
    if index == 0 and not before:
        insertions[run.start].append(marker)
    elif index == len(node.text) and not after:
        insertions[run.end].append(marker)
    else:
        splits[node][index].append(marker)


def _edit_document(raw, insertions, splits, replacements):
    edits = list(replacements) + [(at, at, b"".join(markers)) for at, markers in insertions.items()]
    for node, offsets in splits.items():
        run = node.parent
        props = run.child("rPr")
        opening = _opening(raw, run) + (raw[props.start:props.end] if props else b"")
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
    existing_ids = {int(n.attr("id")) for n in id_nodes if re.fullmatch(r"[+-]?[0-9]{1,10}", n.attr("id"))}
    ident = max(existing_ids | {-1}) + 1
    if ident >= 2 ** 31:
        ident = 0
    text, spans = _spans(body)
    ends = [span.end for span in spans]
    unplaced = 0
    insertions = defaultdict(list)
    splits = defaultdict(lambda: defaultdict(list))
    additions = []
    empty_markers = []
    for thread in threads:
        anchor = thread.get("anchor")
        found = _locate(text, spans, ends, anchor) if anchor else None
        quote = anchor.get("exact", "") if anchor and not found else ""
        if anchor and not found:
            unplaced += len(thread["posts"])
        for post in thread["posts"]:
            while ident in existing_ids:
                ident += 1
            additions.append(_comment(ident, post, quote, namespace))
            start = _marker("commentRangeStart", ident, namespace)
            end = _marker("commentRangeEnd", ident, namespace) + _reference(ident, namespace)
            if found:
                a, ai, b, bi = found
                _boundary(a, ai, start, insertions, splits)
                _boundary(b, bi, end, insertions, splits)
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
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.comment = package.comment
        for info in package.infos:
            archive.writestr(info, changes.pop(info.filename, package.parts[info.filename]))
        for path, content in changes.items():
            archive.writestr(path, content)
    return out.getvalue(), unplaced

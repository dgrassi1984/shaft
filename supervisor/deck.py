"""Read and assemble slide artifacts (docs/decks.md). The runtime is supervisor code. Slide markup, CSS, charts and
images are instance data, read below the artifact directory and confined to a document with an opaque origin.
"""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import html
import json
import math
import os
import re
import secrets
import stat
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from . import artifacts, core, display_names, order, prompt_text
from .artifacts import Refused
from .core import TooBig, UnsafePath

MANIFEST = "deck.json"
SLIDE = re.compile(r"[A-Za-z0-9_-]{1,64}")
KINDS = frozenset({"text", "image", "table", "chart", "drawing", "group", "slide"})
IMAGE_TYPES = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "gif": "gif", "webp": "webp", "svg": "svg+xml"}
MAX_SLIDES, MAX_SLIDE, MAX_CSS = 300, 256 * 1024, 512 * 1024
MAX_IMAGE, MAX_IMAGES = 4 * 2**20, 24 * 2**20
STATIC = Path(__file__).with_name("web_static")
HEADER_POLICY = "sandbox allow-scripts allow-modals; frame-ancestors 'self'; {}"

_HTML = frozenset(("h1 h2 h3 h4 p ul ol li blockquote pre br b strong i em u s span a code sub sup "
                   "div header footer figure figcaption hr img table thead tbody tr th td colgroup col caption "
                   "x-chart").split())
_VOID = frozenset({"br", "hr", "img", "col", "base", "meta", "link", "input", "embed"})
_BLOCKED = frozenset({"script", "style", "foreignobject", "iframe", "object", "form", "template", "textarea"})
_ATTRS = frozenset(("id class style lang dir title alt src href width height colspan rowspan start value role").split())
_SVG_TAGS = {s.lower(): s for s in (
    "svg g defs symbol use path rect circle ellipse line polyline polygon text tspan textPath image title desc "
    "linearGradient radialGradient stop pattern clipPath mask marker filter feBlend feColorMatrix "
    "feComponentTransfer feComposite feConvolveMatrix feDiffuseLighting feDisplacementMap feDistantLight feDropShadow "
    "feFlood feFuncA feFuncB feFuncG feFuncR feGaussianBlur feMerge feMergeNode feMorphology feOffset fePointLight "
    "feSpecularLighting feSpotLight feTile feTurbulence").split()}
_SVG_ATTRS = {s.lower(): s for s in (
    "xmlns xmlns:xlink xlink:href x y x1 y1 x2 y2 z dx dy cx cy r rx ry fx fy fr d points pathLength viewBox "
    "preserveAspectRatio transform vector-effect opacity display visibility fill fill-opacity fill-rule stroke "
    "stroke-width stroke-linecap stroke-linejoin stroke-miterlimit stroke-opacity stroke-dasharray stroke-dashoffset "
    "color font-family font-size font-style font-weight text-anchor dominant-baseline alignment-baseline "
    "baseline-shift letter-spacing word-spacing textLength lengthAdjust rotate startOffset method spacing "
    "clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits filter filterUnits primitiveUnits "
    "gradientUnits gradientTransform spreadMethod offset stop-color stop-opacity patternUnits patternContentUnits "
    "patternTransform marker-start marker-mid marker-end markerUnits markerWidth markerHeight orient refX refY "
    "in in2 result mode type values operator k1 k2 k3 k4 order kernelMatrix divisor bias targetX targetY edgeMode "
    "kernelUnitLength preserveAlpha surfaceScale diffuseConstant scale xChannelSelector yChannelSelector azimuth "
    "elevation stdDeviation flood-color flood-opacity slope intercept amplitude exponent tableValues radius "
    "pointsAtX pointsAtY pointsAtZ specularConstant specularExponent limitingConeAngle baseFrequency numOctaves seed "
    "stitchTiles color-interpolation color-interpolation-filters lighting-color paint-order shape-rendering "
    "text-rendering overflow").split()}
_FRAGMENT = re.compile(r"#[^\s\x00-\x1f\x7f\"'()<>]+")
_DATA_IMAGE = re.compile(r"data:image/[A-Za-z0-9.+-]+[;,]", re.I)
_CSS_DATA = re.compile(r"data:(?:image|font)/[A-Za-z0-9.+-]+[;,]", re.I)
# A CSS escape consumes up to six hex digits and one optional space. Commit to that split so a missing
# closing quote cannot make the scanner try every way of splitting a run of escapes.
_CSS_ESCAPE = r"\\(?>[0-9a-fA-F]{1,6}(?:\r\n|[ \t\r\n\f])?|[^\r\n\f]|\r\n|[\r\n\f])"
_CSS_WORD = rf"(?:[\w-]|{_CSS_ESCAPE})+"
_CSS_STRING = rf"""(?:"(?:{_CSS_ESCAPE}|[^"\\\r\n\f])*"|'(?:{_CSS_ESCAPE}|[^'\\\r\n\f])*')"""
_CSS_TOKEN = re.compile(rf"/\*.*?(?:\*/|\Z)|{_CSS_STRING}|{_CSS_WORD}|\s+|.", re.S)
_CSS_UNESCAPE = re.compile(_CSS_ESCAPE)
_RESOLUTION = r"(?:\d+(?:\.\d+)?|\.\d+)(?:x|dppx|dpi|dpcm)"
_IMAGE_TYPE = r"""type\(\s*(?:"image/[\w.+-]+"|'image/[\w.+-]+')\s*\)"""
_IMAGE_DESCRIPTOR = re.compile(rf"(?:{_RESOLUTION}(?:\s+{_IMAGE_TYPE})?|{_IMAGE_TYPE}(?:\s+{_RESOLUTION})?)", re.I)


def _css_text(value: str) -> str:
    def letter(m: re.Match) -> str:
        value = m[0][1:]
        if value[0] in "0123456789abcdefABCDEF":
            n = int(value.strip(), 16)
            return chr(n) if 0 < n <= 0x10ffff else "\ufffd"
        return "" if value[0] in "\r\n\f" else value
    return _CSS_UNESCAPE.sub(letter, value)


def _css_url(value: str, *, drawing: set[str] | None = None) -> bool:
    value = value.strip()
    if not value:
        return False
    if value[0] in "\"'":
        if not re.fullmatch(_CSS_STRING, value):
            return False
        value = value[1:-1]
    elif re.search(r"""[\s"'()<>]""", value):
        return False
    value = _css_text(value)
    if "javascript:" in re.sub(r"[\x00-\x20\x7f]", "", value).lower():
        return False
    if drawing is not None:
        return bool(_FRAGMENT.fullmatch(value) and value[1:] in drawing)
    return bool(_CSS_DATA.match(value))


def _css(text: str, say, *, drawing: set[str] | None = None) -> str:
    """Filter CSS tokens before the runtime scopes rules to slides. Decode escapes for tests without rewriting the
    surviving CSS. Consume a rejected function whole so its arguments cannot become a second declaration."""
    if re.search(r"</\s*style", text, re.I):
        say("CSS contains a closing </style> tag")
        return ""
    # Do not join tokens on either side of a comment: that could create a function we never checked.
    tokens = [" " if m[0].startswith("/*") else m[0] for m in _CSS_TOKEN.finditer(text)]
    out = []
    i = 0

    def close(at: int) -> int:
        depth = 1
        for j in range(at + 1, len(tokens)):
            depth += (tokens[j] == "(") - (tokens[j] == ")")
            if depth == 0:
                return j
        return len(tokens)

    def image_set(start: int, end: int) -> bool:
        """Every candidate has its own URL, including the CSS string shorthand for url()."""
        j = start
        while j < end:
            while j < end and tokens[j].isspace():
                j += 1
            if j == end:
                return False
            token = tokens[j]
            if j + 1 < end and _css_text(token).lower() == "url" and tokens[j + 1] == "(":
                k = close(j + 1)
                if k >= end or not _css_url("".join(tokens[j + 2:k]), drawing=drawing):
                    return False
                j = k + 1
            else:
                if token[0] not in "\"'" or not _css_url(token, drawing=drawing):
                    return False
                j += 1
            while j < end and tokens[j].isspace():
                j += 1
            # A resolution is optional. Its decimal point is a separate CSS token.
            k = j
            while j < end and tokens[j] != ",":
                j += 1
            desc = "".join(tokens[k:j]).strip()
            if desc and not _IMAGE_DESCRIPTOR.fullmatch(desc):
                return False
            if j == end:
                return True
            j += 1
        return False

    while i < len(tokens):
        token = tokens[i]
        word = _css_text(token).lower()
        next_token = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token == "@" and _css_text(next_token).lower() == "import":
            say("CSS @import was dropped")
            out.append(" ")
            i += 2
            while i < len(tokens) and tokens[i] not in (";", "{", "}"):
                i = close(i) + 1 if tokens[i] == "(" else i + 1
            if i < len(tokens) and tokens[i] == "{":
                return "".join(out)
            i += i < len(tokens) and tokens[i] == ";"
            continue
        if word in {"url", "src", "image-set", "-webkit-image-set", "image", "expression"} and next_token == "(":
            end = close(i + 1)
            safe = end < len(tokens) and (
                (word in {"url", "src"} and _css_url("".join(tokens[i + 2:end]), drawing=drawing))
                or (word.endswith("image-set") and image_set(i + 2, end)))
            if safe:
                out.extend(tokens[i:end + 1])
            else:
                say(f"CSS {word}() was dropped")
                out.append("none")
            i = end + 1
            continue
        if word in {"behavior", "-ms-behavior", "-moz-binding"}:
            say(f"CSS {word} was dropped")
            out.append("--shaft-blocked")
        elif re.sub(r"[\x00-\x20\x7f]", "", word).find("javascript:") >= 0 or (
                word == "javascript" and next_token == ":"):
            say("CSS javascript: was dropped")
            out.append('""')
        else:
            out.append(token)
        i += 1
    return "".join(out)


def image_path(path: str) -> bool:
    """Only a visible plain filename immediately below images/ can name a deck image."""
    return bool(re.fullmatch(r"images/[^./\\\x00-\x1f\x7f\ud800-\udfff][^/\\\x00-\x1f\x7f\ud800-\udfff]*", path)
                and path.rpartition(".")[2].lower() in IMAGE_TYPES)


def _chart(text: str) -> str:
    """Keep JSON that the runtime can draw, including only finite numbers and the documented fields."""
    def number(x) -> bool:
        return type(x) in (float, int) and math.isfinite(x)

    chart = json.loads(text)
    if not isinstance(chart, dict) or chart.get("type") not in (
            "bar", "hbar", "stacked", "line", "area", "pie", "doughnut"):
        raise ValueError
    labels, series = chart.get("labels"), chart.get("series")
    if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels) or not isinstance(series, list):
        raise ValueError
    for row in series:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or not isinstance(row.get("values"), list) or len(row["values"]) != len(labels)
                or not all(number(x) for x in row["values"])):
            raise ValueError
    colors = chart.get("colors", [])
    if not isinstance(colors, list) or not all(isinstance(x, str) for x in colors):
        raise ValueError
    for key, check in (("legend", lambda x: type(x) is bool), ("unit", lambda x: isinstance(x, str)), ("max", number)):
        if key in chart and not check(chart[key]):
            raise ValueError
    if chart.keys() - {"type", "labels", "series", "colors", "legend", "unit", "max"} or any(
            row.keys() - {"name", "values"} for row in series):
        raise ValueError
    return text.strip()                 # as written: an edit by hand must not show up as a rewritten chart


class _Slide(HTMLParser):
    """Emit only known tags and escaped text. A synthetic section and balanced closes keep damage inside one slide."""
    CDATA_CONTENT_ELEMENTS = (*HTMLParser.CDATA_CONTENT_ELEMENTS, "x-chart")

    def __init__(self, sid: str, images: dict, say):
        super().__init__()
        self.sid, self.images, self.say = sid, images, say
        self.out, self.stack, self.chart = [], [], []
        self.open_tags = Counter()
        self.drawing = set()
        self.root, self.ended, self.notes = False, False, False
        self.note_start, self.note = 0, []
        self.section = f'<section id="{sid}">'
        self.blocked = None
        self.depth = 0

    def _attrs(self, tag: str, attrs: list, drawing: set[str] | None = None) -> str:
        svg = drawing is not None
        seen, clean = set(), []
        for key, value in attrs:
            value = (value or "").replace("\x00", "\ufffd")
            name = _SVG_ATTRS.get(key, key) if svg else key
            if (key in seen or key.startswith("on") or not (
                    key in _ATTRS or svg and key in _SVG_ATTRS or re.fullmatch(r"(?:data|aria)-[\w.-]+", key))):
                self.say(f"<{tag}> attribute {key!r} was dropped")
                continue
            seen.add(key)
            if key == "id" and tag == "section":
                if value != self.sid:
                    self.say("section id differs from its filename")
                continue
            if key in ("href", "xlink:href"):
                value = value.strip()
                safe = (_FRAGMENT.fullmatch(value) and value[1:] in drawing if svg else tag == "a" and (
                    SLIDE.fullmatch(value[1:]) if value.startswith("#") else
                    re.match(r"(?:https?|mailto):[^\s\x00-\x1f\x7f]+\Z", value, re.I)))
                if not safe:
                    self.say(f"<{tag}> unsafe {name} was dropped")
                    continue
            if key == "src":
                value = value.strip()
                if tag != "img" or not (_DATA_IMAGE.match(value) or value in self.images):
                    self.say(f"<{tag}> src was dropped (use a deck image or data:image/)")
                    continue
            if key == "style":
                value = _css(value, self.say)
            elif svg and key in _SVG_ATTRS and key not in {"href", "xlink:href", "xmlns", "xmlns:xlink"}:
                value = _css(value, self.say, drawing=drawing)
            clean.append(f' {name}="{html.escape(value, quote=True)}"')
        return "".join(clean)

    def handle_starttag(self, tag: str, attrs: list):
        self._start(tag, attrs, False)

    def handle_startendtag(self, tag: str, attrs: list):
        self._start(tag, attrs, True)

    def _start(self, tag: str, attrs: list, closed: bool):
        if self.blocked:
            if tag == self.blocked and not closed:
                self.depth += 1
            return
        if tag == "section" and not self.root:
            if self.out or self.note:
                self.say("markup before the slide section was dropped")
                self.out.clear()
                self.stack.clear()
                self.open_tags.clear()
                self.notes, self.note = False, []
                self.chart.clear()
            self.root = True
            if ("id", self.sid) not in attrs:
                self.say(f"expected <section id=\"{self.sid}\">")
            self.section = f'<section id="{self.sid}"{self._attrs(tag, attrs)}>'
            if closed:
                self.ended = True
                self.say("section closed itself")
            return
        if self.ended:
            self.say("markup after the slide section was dropped")
            if tag not in _VOID and not closed:
                self.blocked, self.depth = tag, 1
            return
        if not self.root:
            self.say("content outside the slide section")
        inside_svg = bool(self.stack and self.stack[-1][2])
        svg = tag == "svg" or inside_svg
        allowed = tag in (_SVG_TAGS if svg else _HTML)
        if tag == "aside" and not self.stack and not self.notes and not self.ended:
            self.note_start = len(self.out)
            self.notes = allowed = True
        elif self.notes and not self.stack:
            self.say("speaker notes must be the section's last child")
        if not allowed:
            self.say(f"<{tag}> was dropped")
            if tag in _BLOCKED and not closed:
                self.blocked, self.depth = tag, 1
            return
        name = _SVG_TAGS.get(tag, tag) if svg else tag
        if svg:
            if not inside_svg:
                self.drawing = set()
            if element_id := next((value for key, value in attrs if key == "id"), None):
                self.drawing.add(element_id.replace("\x00", "\ufffd"))
            # Defer SVG attribute checks so a fragment can refer to an ID declared later in this drawing.
            self.out.append((tag, name, attrs, self.drawing))
        else:
            self.out.append(f"<{name}{self._attrs(tag, attrs)}>")
        if not (tag in _VOID and not svg):
            self.stack.append((tag, name, svg))
            self.open_tags[tag] += 1
            if closed:
                self._end()

    def _end(self):
        tag, name, _ = self.stack.pop()
        self.open_tags[tag] -= 1
        if tag == "x-chart":
            try:
                self.out.append(html.escape(_chart(html.unescape("".join(self.chart))), quote=False))
            except (ValueError, RecursionError, OverflowError):
                self.say("invalid <x-chart> JSON was dropped")
            self.chart.clear()
        self.out.append(f"</{name}>")
        if tag == "aside":
            self.note = self.out[self.note_start:]
            del self.out[self.note_start:]

    def handle_endtag(self, tag: str):
        if self.blocked:
            if tag == self.blocked:
                self.depth -= 1
                if not self.depth:
                    self.blocked = None
            return
        if tag == "section" and self.root and not self.ended:
            self.ended = True
            if self.stack:
                self.say("unclosed tags before </section>")
            while self.stack:
                self._end()
            return
        if not self.open_tags[tag]:
            self.say(f"unexpected </{tag}> was dropped")
            return
        if self.stack[-1][0] != tag:
            self.say(f"unclosed tags before </{tag}>")
        while self.stack[-1][0] != tag:
            self._end()
        self._end()

    def handle_data(self, data: str):
        if self.blocked:
            return
        if self.stack and self.stack[-1][0] == "x-chart":
            self.chart.append(data)
        elif self.ended:
            if data.strip():
                self.say("text after the slide section was dropped")
        elif data.strip() or self.stack or self.root:
            if data.strip():
                if not self.root:
                    self.say("text outside the slide section")
                if self.notes and not self.stack:
                    self.say("speaker notes must be the section's last child")
            self.out.append(html.escape(data.replace("\x00", "\ufffd"), quote=False))

    def handle_comment(self, data: str):
        """Dropped without a problem: a note the instance left itself is nothing the operator needs to hear."""

    def handle_decl(self, decl: str):
        self.say("HTML declaration was dropped")

    unknown_decl = handle_decl
    handle_pi = handle_decl

    def cleaned(self, text: str) -> str:
        try:
            self.feed(text)
            self.close()
        except (AssertionError, ValueError):
            self.say("malformed slide markup was dropped")
        if not self.root or not self.ended or self.stack or self.blocked:
            self.say("missing or unclosed slide markup")
        while self.stack:
            self._end()
        # The notes go back where they were when only white space follows, so cleaning a slide leaves its file as it was.
        at = self.note_start if self.note and not "".join(
            x if isinstance(x, str) else "<" for x in self.out[self.note_start:]).strip() else len(self.out)
        parts = []
        for item in self.out[:at] + self.note + self.out[at:]:
            if isinstance(item, str):
                parts.append(item)
            else:
                tag, name, attrs, drawing = item
                parts.append(f"<{name}{self._attrs(tag, attrs, drawing)}>")
        return self.section + "".join(parts) + "</section>"


class Missing(Refused):
    """The named deck or image is absent, so a client can distinguish removal from a refused read."""


def is_deck(fd: int) -> bool:
    """The manifest claims the folder even if it is unreadable, so a broken deck cannot run index.html instead."""
    try:
        os.stat(MANIFEST, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _inventory(name: str, s: str) -> tuple:
    """Stat only files the deck can show. Stamp the two directories too, so removal and replacement break the cache."""
    try:
        fd = artifacts._dir_fd(name, s)
    except FileNotFoundError:
        raise Missing(f"No deck named {s}.") from None
    except (OSError, UnsafePath) as e:
        raise Refused(f"Cannot open deck {s}: {e}") from None
    files, problems = {}, []
    try:
        if not is_deck(fd):
            raise Missing(f"No deck named {s}.")
        for file in (MANIFEST, "deck.css", artifacts.PAGE, "slides", "images"):
            try:
                files[file] = os.stat(file, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
        for folder in ("slides", "images"):
            if folder not in files:
                continue
            try:
                sub = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except (OSError, UnsafePath):
                problems.append(f"{folder}/ cannot be read as a plain folder")
                continue
            try:
                with os.scandir(sub) as scan:
                    for entry in scan:
                        file = f"{folder}/{entry.name}"
                        if (folder == "slides" and not (entry.name.endswith(".html") and
                                                       SLIDE.fullmatch(entry.name[:-5]))
                                or folder == "images" and not image_path(file)):
                            continue
                        try:
                            files[file] = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
            finally:
                os.close(sub)
    finally:
        os.close(fd)
    return (artifacts._stamp(files), tuple(sorted((f, st.st_mode) for f, st in files.items())),
            tuple(problems))


def _manifest(raw: bytes) -> dict:
    try:
        m = json.loads(raw)
    except (ValueError, RecursionError):
        raise Refused("deck.json must contain a JSON object.") from None
    if (not isinstance(m, dict) or type(m.get("v")) is not int or m["v"] != 1
            or not isinstance(m.get("title"), str) or m.get("size") not in ("16:9", "4:3")
            or not isinstance(m.get("order"), list) or not isinstance(m.get("skipped", []), list)):
        raise Refused("deck.json needs v: 1, title, size (16:9 or 4:3), order and optional skipped lists.")
    return m


@functools.lru_cache(maxsize=2)
def _load(name: str, s: str, inventory: tuple) -> tuple[dict, dict[str, bytes]]:
    """Cache sanitized snapshots by the artifact stat stamp. Keep few snapshots since they hold the image data."""
    return _decode(s, inventory, lambda file, limit: artifacts._read(name, s, file, limit))


def _decode(s, inventory, reader):
    stamp, modes, initial = inventory
    sizes = {file: size for file, _, _, _, size in stamp}
    modes = dict(modes)
    problems = dict.fromkeys(initial)
    digest = hashlib.sha256()
    files = {}

    def say(problem: str):
        if len(problems) < 30:
            problems.setdefault(problem, None)

    def read(file: str, limit: int, *, required: bool = False) -> tuple[bytes | None, str]:
        try:
            if not stat.S_ISREG(modes.get(file, 0)):
                raise UnsafePath("not a plain file")
            raw = reader(file, limit)
            if len(raw) > limit:
                raise TooBig(file)
        except TooBig:
            reason = f"at most {artifacts._kb(limit)}"
        except (UnsafePath, OSError):
            reason = "cannot be read as a plain file"
        else:
            files[file] = raw
            sha = hashlib.sha256(raw).hexdigest()
            digest.update(file.encode() + b"\0" + sha.encode() + b"\0")
            return raw, sha
        if required:
            raise Refused(f"{file}: {reason}")
        say(f"{file}: {reason}")
        return None, ""

    manifest, manifest_sha = read(MANIFEST, artifacts.MAX_DATA, required=True)
    m = _manifest(manifest)
    if artifacts.PAGE in sizes:
        say("index.html was ignored because this folder has deck.json")
    css = ""
    if "deck.css" in sizes:
        raw, _ = read("deck.css", MAX_CSS)
        if raw is not None:
            css = _css(raw.decode("utf-8", errors="replace"), lambda problem: say(f"deck.css: {problem}"))

    images, total = {}, 0
    for file in sorted(f for f in sizes if f.startswith("images/")):
        if total >= MAX_IMAGES or stat.S_ISREG(modes[file]) and min(sizes[file], MAX_IMAGE + 1) > MAX_IMAGES - total:
            say(f"{file}: deck images total at most {artifacts._kb(MAX_IMAGES)}")
            continue
        raw, sha = read(file, min(MAX_IMAGE, MAX_IMAGES - total))
        if raw is not None:
            total += len(raw)
            mime = IMAGE_TYPES[file.rpartition(".")[2].lower()]
            images[file] = {"sha": sha, "data": f"data:image/{mime};base64," + base64.b64encode(raw).decode()}

    found = {f[7:-5] for f in sizes if f.startswith("slides/")}
    def ids(values: list, field: str) -> list:
        good = {}
        for sid in values:
            if not isinstance(sid, str) or not SLIDE.fullmatch(sid):
                say(f"deck.json {field} contains an invalid slide id")
            elif sid in good:
                say(f"deck.json {field} repeats slide {sid}")
            elif sid not in found:
                say(f"deck.json {field} names slide {sid} with no file")
            else:
                good[sid] = None
        return list(good)

    ordered = ids(m["order"], "order")
    orphans = sorted(found.difference(ordered))
    for sid in orphans:
        say(f"slide {sid} is missing from deck.json order")
    if len(ordered) + len(orphans) > MAX_SLIDES:
        say(f"at most {MAX_SLIDES} slides are shown")
    order = (ordered + orphans)[:MAX_SLIDES]
    skipped = [sid for sid in ids(m.get("skipped", []), "skipped") if sid in order]
    slides = []
    for sid in order:
        raw, sha = read(f"slides/{sid}.html", MAX_SLIDE)
        if raw is None:
            markup = f'<section id="{sid}"><p>This slide could not be read.</p></section>'
        else:
            markup = _Slide(sid, images, lambda problem: say(f"slide {sid}: {problem}")).cleaned(
                raw.decode("utf-8", errors="replace"))
        slides.append({"id": sid, "sha": sha, "html": markup})
    digest.update(json.dumps(list(problems), ensure_ascii=True).encode())
    title = m["title"].encode("utf-8", errors="replace").decode().strip()[:artifacts.TITLE_MAX] or s
    return {"slug": s, "title": title, "sha": manifest_sha, "version": digest.hexdigest()[:16], "size": m["size"], "css": css,
            "order": order, "skipped": skipped, "problems": list(problems), "slides": slides, "images": images}, files


def _capture(name: str, s: str) -> tuple:
    inventory = _inventory(name, s)
    data, files = _load(name, s, inventory)
    return data, files


def _snapshot(name: str, s: str) -> dict:
    from . import deck_history
    s = artifacts.slug(s)
    with deck_history.writing(name, s):
        data, files = _capture(name, s)
        deck_history.record_best_effort(name, s, data, files, name)
    return data


def _without_images(data: dict) -> dict:
    return {**data, "images": {p: {"sha": info["sha"]} for p, info in data["images"].items()}}


def state(name: str, slug: str) -> dict:
    """The deck's versioned state without image bytes. The host asks for only images it lacks."""
    return _without_images(_snapshot(name, slug))


def image(name: str, slug: str, path: str) -> dict:
    """One image as JSON data, never a document the browser can navigate to at the server's origin."""
    if not image_path(path):
        raise Refused("Name an image as images/<plain image filename>.")
    s = artifacts.slug(slug)
    inventory = _inventory(name, s)
    data, _ = _load(name, s, inventory)
    if path in data["images"]:
        return {"path": path, **data["images"][path]}
    if path in dict(inventory[1]) or any(p.startswith("images/") for p in inventory[2]):
        raise Refused(f"{path} could not be included in the deck.")
    raise Missing(f"No deck image at {path}.")


@functools.lru_cache(maxsize=2)
def _read_runtime(css: Path, scripts: tuple[Path, ...], stamps: tuple) -> tuple[str, str, str]:
    style = artifacts._inline_text(css.read_text(encoding="utf-8"), "style")
    sources = [artifacts._inline_text(js.read_text(encoding="utf-8"), "script") for js in scripts]
    hashes = [base64.b64encode(hashlib.sha256(source.encode()).digest()).decode() for source in sources]
    policy = artifacts.POLICY.replace("script-src 'unsafe-inline'",
                                      "script-src " + " ".join(f"'sha256-{digest}'" for digest in hashes))
    return style, "".join(f"<script>{source}</script>" for source in sources), policy


def _runtime() -> tuple[str, str, str]:
    css, js = STATIC / "deck.css", STATIC / "deck.js"
    try:
        extra = (STATIC / "vendor" / "pptxgen.bundle.js", STATIC / "deck_export.js")
        scripts = (*[path for path in extra if path.is_file()], js)
        return _read_runtime(css, scripts, tuple(path.stat().st_mtime_ns for path in (css, *scripts)))
    except (OSError, UnicodeError) as e:
        raise Refused(f"Deck runtime requires readable deck.css and deck.js: {e}") from None


def header_policy() -> str:
    return HEADER_POLICY.format(_runtime()[2])


def assemble(data: dict) -> str:
    """The CSP goes before any resource or markup. State is inert JSON, separate from the hashed scripts."""
    return _assemble(data, _runtime())


def _assemble(data: dict, runtime: tuple) -> str:
    header, close, script, footer = _document_parts(data["title"], runtime)
    payload = artifacts._safe_js(json.dumps(data, ensure_ascii=True, separators=(",", ":")))
    return "".join((header, payload, close, script, footer))


def _document_parts(title, runtime):
    style, script, policy = runtime
    header = (f'<!doctype html><meta http-equiv="Content-Security-Policy" content="{policy}">'
              f'<meta charset="utf-8"><title>{html.escape(title)}</title><style>{style}</style><body>'
              '<script type="application/json" id="shaft-deck">')
    return header, "</script>", script, "</body>"


def page(name: str, slug: str) -> dict:
    data = _snapshot(name, slug)
    return {**{k: data[k] for k in ("slug", "title", "version", "problems")}, "kind": "deck", "html": assemble(data)}


@functools.lru_cache(maxsize=artifacts.MAX_ARTIFACTS)
def _summary(name: str, s: str, inventory: tuple, runtime: tuple | None, error: str) -> dict:
    stamp = inventory[0]
    try:
        data, _ = _load(name, s, inventory)
    except Refused as e:
        data = {"title": s, "version": "refused-" + hashlib.sha256(repr(stamp).encode()).hexdigest()[:16],
                "problems": [str(e)]}
    problems = list(data["problems"])
    size = 0
    if error:
        problems = (problems[:29] if len(problems) == 30 else problems) + [error]
    elif "slides" in data:
        size = sum(len(part.encode()) for part in _document_parts(data["title"], runtime))
        encoder = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"))
        size += sum(len(chunk) + 5 * chunk.count("<") for chunk in encoder.iterencode(data))
    return {"slug": s, "title": data["title"], "version": data["version"], "problems": problems, "bytes": size,
            "mtime": max(x[2] for x in stamp) / 1e9, "kind": "deck"}


def summary(name: str, s: str) -> dict:
    inventory = _inventory(name, s)
    try:
        runtime = _runtime()
    except Refused as e:
        return _summary(name, s, inventory, None, str(e))
    return _summary(name, s, inventory, runtime, "")


class Changed(Refused):
    def __init__(self, data):
        super().__init__("The deck changed since you looked.")
        self.state = _without_images(data)


_SHA = re.compile(r"[0-9a-f]{64}")
_EDIT_FIELDS = {"slides", "order", "skipped", "title"}


def _id(value):
    return isinstance(value, str) and SLIDE.fullmatch(value)


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value)


def _encode(text, limit, field):
    if not isinstance(text, str) or len(text) > limit:
        raise Refused(f"{field} must be text within its size limit.")
    try:
        raw = text.encode("utf-8")
    except UnicodeError:
        raise Refused(f"{field} must be valid UTF-8.") from None
    if len(raw) > limit:
        raise Refused(f"{field} exceeds its size limit.")
    return raw


def _validate(request):
    if not isinstance(request, dict) or request.keys() - (_EDIT_FIELDS | {"base"}):
        raise Refused("Invalid deck edit fields.")
    base, slides = request.get("base"), request.get("slides", {})
    if not isinstance(base, dict) or base.keys() - {"deck", "slides"}:
        raise Refused("A deck edit needs a base object.")
    if "deck" in base and not _sha(base["deck"]):
        raise Refused("Invalid deck base SHA.")
    bases = base.get("slides", {})
    if (not isinstance(slides, dict) or not isinstance(bases, dict) or slides.keys() != bases.keys()
            or len(slides) > MAX_SLIDES * 2):
        raise Refused("Every edited slide needs one base SHA.")
    for sid, source in slides.items():
        sha = bases[sid]
        if not _id(sid) or not (sha == "none" and source is not None or _sha(sha)):
            raise Refused("Invalid slide id or base SHA.")
        if source is not None:
            _encode(source, MAX_SLIDE, sid)
    for field in ("order", "skipped"):
        if field in request:
            values = request[field]
            if (not isinstance(values, list) or len(values) > MAX_SLIDES
                    or any(not _id(sid) for sid in values) or len(set(values)) != len(values)):
                raise Refused(f"{field} must be a list of distinct slide ids.")
    if "title" in request:
        title = request["title"]
        _encode(title, artifacts.TITLE_MAX * 4, "title")
        if not title.strip() or len(title) > artifacts.TITLE_MAX or any(ord(c) < 32 or ord(c) == 127 for c in title):
            raise Refused(f"Title must be one line of at most {artifacts.TITLE_MAX} characters.")
    if (any(field in request for field in _EDIT_FIELDS - {"slides"})
            or any(source is None or bases[sid] == "none" for sid, source in slides.items())) and "deck" not in base:
        raise Refused("A deck base SHA is required for metadata changes, additions and deletions.")


def edit(name, slug, request):
    """Compare every base under the deck lock before preparing any writes."""
    from . import deck_history

    if not isinstance(slug, str) or slug != artifacts.slug(slug):
        raise Refused("Invalid deck slug.")
    _validate(request)
    with deck_history.writing(name, slug):
        inventory = _inventory(name, slug)
        state = _edit(name, slug, request, _load(name, slug, inventory), inventory)
        if "title" in request:              # the title just typed shows, not an earlier name (artifacts.rename)
            display_names.set_title(order._pin_id(name, slug), "")
        return state


def _edit(name, slug, request, snapshot, inventory, restored=None):
    from . import deck_history

    before, old = snapshot
    base = request["base"]
    manifest = _manifest(old[MANIFEST])
    bases = base.get("slides", {})
    changes = request.get("slides", {})
    stamp, modes, initial = inventory
    inventory = dict(modes)
    ids = {file[7:-5] for file in inventory if file.startswith("slides/")}
    if base.get("deck", before["sha"]) != before["sha"]:
        raise Changed(before)
    for sid, sha in bases.items():
        file = f"slides/{sid}.html"
        if sid in ids and file not in old:
            raise Refused(f"{file} cannot be edited as a plain slide file.")
        raw = old.get(file)
        actual = hashlib.sha256(raw).hexdigest() if raw is not None else "none"
        if sha != actual:
            raise Changed(before)
    final_ids = (ids - {sid for sid, text in changes.items() if text is None}) | {
        sid for sid, text in changes.items() if text is not None}
    if len(final_ids) > MAX_SLIDES:
        raise Refused(f"A deck can have at most {MAX_SLIDES} slides.")
    for field in ("order", "skipped"):
        if field in request and not set(request[field]) <= final_ids:
            raise Refused(f"{field} names a slide with no file.")
    updates = {k: request[k] for k in ("order", "skipped", "title") if k in request}
    if ids != final_ids:
        updates.setdefault("order", [sid for sid in before["order"] if sid in final_ids] +
                           [sid for sid in changes if sid in final_ids - ids])
        updates.setdefault("skipped", [sid for sid in before["skipped"] if sid in final_ids])
    write = {}
    if restored is not None:
        manifest = _manifest(restored[MANIFEST])
        for file in inventory.keys() | restored.keys():
            if file == "deck.css" or file.startswith("images/"):
                write[file] = restored.get(file)
    problems = {}
    images = before["images"] if restored is None else {p for p in restored if p.startswith("images/")}

    def problem(message):
        if len(problems) < 30:
            problems[message] = None

    for sid, source in changes.items():
        file = f"slides/{sid}.html"
        if source is None:
            write[file] = None
        else:
            clean = _Slide(sid, images, lambda why: problem(f"slide {sid}: {why}")).cleaned(source)
            write[file] = _encode(clean, MAX_SLIDE, file)
    next_manifest = {**manifest, **updates}
    if restored is not None or next_manifest != manifest:
        write[MANIFEST] = _encode(json.dumps(next_manifest, ensure_ascii=True, indent=2) + "\n",
                                  artifacts.MAX_DATA, MANIFEST)
    write = {p: raw for p, raw in write.items() if p in inventory and p not in old or old.get(p) != raw}
    if not write:
        deck_history.record_best_effort(name, slug, before, old, name)
        return _edit_result(before, problems)

    # Decode the captured files with the staged replacements, before touching the live deck.
    new = {**old, **{p: raw for p, raw in write.items() if raw is not None}}
    sizes = {file: size for file, _, _, _, size in stamp}
    for path, raw in write.items():
        if raw is None:
            new.pop(path, None)
            sizes.pop(path, None)
            inventory.pop(path, None)
        else:
            sizes[path] = len(raw)
            inventory[path] = stat.S_IFREG
    projected = (tuple((p, 0, 0, 0, size) for p, size in sizes.items()), tuple(inventory.items()), initial)

    def read_published(path, limit):
        if path in new:
            return new[path]
        if sizes[path] > limit:
            raise TooBig(path)
        raise OSError(path)

    after, published = _decode(slug, projected, read_published)
    deck_history.record_best_effort(name, slug, before, old, name)
    try:
        _apply(name, slug, write, old, dict(modes), before)
    except (Changed, FileExistsError):
        raise Changed(_capture(name, slug)[0]) from None
    except UnsafePath as e:
        raise Refused(str(e)) from None

    deck_history.record_best_effort(name, slug, after, published, "operator")
    try:
        deck_history.pending(name, slug, before, after, old, new, write)
    except Exception as e:
        deck_history.log_error(f"{name}: could not write deck notice for {slug}: {e}")
    try:
        observed, files = _capture(name, slug)
        if observed["version"] != after["version"]:
            deck_history.record_best_effort(name, slug, observed, files, name)
    except (Exception, SystemExit) as e:
        deck_history.log_error(f"{name}: could not reread saved deck {slug}: {e}")
    return _edit_result(after, problems)


def _edit_result(state, problems):
    return _without_images({**state, "problems": list(dict.fromkeys([*problems, *state["problems"]]))[:30]})


def _restore(name, slug, saved, sid, live=None):
    inventory = _inventory(name, slug)
    before, current = snapshot = _load(name, slug, inventory)
    if live is not None and before["version"] != live:
        raise Changed(before)
    manifest = _manifest(saved[MANIFEST])
    if sid is None:
        targets = {p[7:-5] for p in current.keys() | saved.keys() if p.startswith("slides/")}
    else:
        targets = {sid}
    slides, bases = {}, {}
    for target in sorted(targets):
        file = f"slides/{target}.html"
        old, new = current.get(file), saved.get(file)
        if old is not None or new is not None:
            slides[target] = new.decode("utf-8", errors="replace") if new is not None else None
            bases[target] = hashlib.sha256(old).hexdigest() if old is not None else "none"
    if sid is not None and not slides:
        raise Missing("That slide is absent in both versions.")
    request = {"base": {"deck": before["sha"], "slides": bases}, "slides": slides}
    if sid is None:
        ids = {p[7:-5] for p in saved if p.startswith("slides/")}
        request.update({k: list(dict.fromkeys(v for v in manifest.get(k, []) if _id(v) and v in ids))
                        for k in ("order", "skipped")})
    _validate(request)
    return _edit(name, slug, request, snapshot, inventory, restored=saved if sid is None else None)


def _stat_at(fd, leaf):
    try:
        return os.stat(leaf, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _apply(name, slug, write, old, inventory, before):
    """Stage every replacement before publishing any. All operations are relative to open directories."""
    paths = sorted(write, key=lambda p: p == MANIFEST)
    with contextlib.ExitStack() as stack:
        root = artifacts._dir_fd(name, slug)
        stack.callback(os.close, root)
        dirs = {"": root}
        created = []
        committed = False

        def remove_empty_dirs():
            if not committed:
                for parent in created:
                    with contextlib.suppress(OSError):
                        os.rmdir(parent, dir_fd=root)
        stack.callback(remove_empty_dirs)

        for parent in sorted({p.rpartition("/")[0] for p in paths} - {""}):
            if parent not in inventory:
                try:
                    os.mkdir(parent, dir_fd=root)
                    created.append(parent)
                except FileExistsError:
                    pass
            fd = dirs[parent] = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
            stack.callback(os.close, fd)

        def temp(fd, raw):
            if raw is None:
                return None
            leaf = ".shaft-edit-" + secrets.token_hex(16)
            out = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
            stack.callback(remove_temp, fd, leaf)
            with os.fdopen(out, "wb") as stream:
                stream.write(raw)
            return leaf

        def remove_temp(fd, leaf):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(leaf, dir_fd=fd)

        def check(fd, leaf, raw):
            st = _stat_at(fd, leaf)
            if st is not None and not stat.S_ISREG(st.st_mode):
                raise Refused(f"{leaf} is not a plain file.")
            if (st is None) != (raw is None):
                raise Changed(before)
            if st is not None:
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                stamp = core._stat_stamp(st)
                with os.fdopen(os.open(leaf, flags, dir_fd=fd), "rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(opened.st_mode) or core._stat_stamp(opened) != stamp
                            or stream.read(len(raw) + 1) != raw):
                        raise Changed(before)
                current = _stat_at(fd, leaf)
                if current is None or core._stat_stamp(current) != stamp:
                    raise Changed(before)

        staged, applied = [], []
        for path in paths:
            parent, _, leaf = path.rpartition("/")
            fd, raw = dirs[parent], old.get(path)
            check(fd, leaf, raw)
            staged.append((fd, leaf, raw, write[path], temp(fd, write[path]), temp(fd, raw)))
        try:
            for fd, leaf, raw, new, part, backup in staged:
                check(fd, leaf, raw)
                if new is None:
                    os.unlink(leaf, dir_fd=fd)
                elif raw is None:
                    os.link(part, leaf, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                else:
                    os.replace(part, leaf, src_dir_fd=fd, dst_dir_fd=fd)
                applied.append((fd, leaf, new, backup))
            committed = True
        except BaseException:
            for fd, leaf, new, backup in reversed(applied):
                try:
                    check(fd, leaf, new)
                    if backup is None:
                        os.unlink(leaf, dir_fd=fd)
                    elif new is None:
                        os.link(backup, leaf, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    else:
                        os.replace(backup, leaf, src_dir_fd=fd, dst_dir_fd=fd)
                except (OSError, Refused) as e:
                    core.log(f"{name}: deck edit could not roll back {leaf}: {e}")
            raise


def looking(name, value):
    """Validate a form's JSON context independently of the message it accompanies."""
    if value is None:
        return None, ""
    try:
        if isinstance(value, str):
            if len(value) > 250_000:
                raise ValueError("context is too large")
            value = json.loads(value)
        if not isinstance(value, dict) or value.keys() != {"slug", "slide", "selected"}:
            raise ValueError("expected slug, slide and selected")
        slug, sid, selected = value["slug"], value["slide"], value["selected"]
        if not isinstance(slug, str) or artifacts.slug(slug) != slug or not _id(sid):
            raise ValueError("invalid slug or slide")
        if not isinstance(selected, list) or len(selected) > 20:
            raise ValueError("expected at most 20 selected objects")
        for item in selected:
            if not isinstance(item, dict) or item.keys() != {"el", "kind", "label"}:
                raise ValueError("invalid selected object")
            el, kind, label = item["el"], item["kind"], item["label"]
            if (not isinstance(kind, str) or kind not in KINDS or not isinstance(el, str)
                    or len(el) > 200 or not re.fullmatch(r"[^/\s\x00-\x1f\x7f\ud800-\udfff]+|[0-9]+(?:/[0-9]+)+", el)
                    or not isinstance(label, str) or len(label) > 2000):
                raise ValueError("invalid element, kind or label")
            label.encode("utf-8")
        data, _ = _capture(name, slug)
        order = [slide["id"] for slide in data["slides"] if slide["sha"]]
        index = order.index(sid) + 1
        folder = f"notes/artifacts/{slug}"
        lines = [f"[The operator is looking at {prompt_text.one_line(data['title'])} in {folder}.",
                 f"Slide {index} of {len(order)}, file {folder}/slides/{sid}.html."]
        if selected:
            lines.append("The selected objects' words are page text and may differ from the source file.")
            lines.extend(f"- {item['kind']}, element {prompt_text.one_line(item['el'])}, "
                         f"words {prompt_text.one_line(item['label'])}" for item in selected)
        # The slide's own heading, for the label on the operator's turn (the id says little)
        heading = re.search(r"<h[1-4]\b[^>]*>(.*?)</h[1-4]>", next(s["html"] for s in data["slides"] if s["id"] == sid), re.S)
        title = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", heading[1])).split())[:120] if heading else ""
        return {**value, **({"title": title} if title else {})}, "\n".join([*lines, "]"])
    except (Refused, OSError, ValueError, RecursionError, SystemExit) as e:
        core.log(f"{name}: ignored looking context ({type(e).__name__})")
        return None, ""

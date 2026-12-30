"""Re-serialize the small subset of email HTML that a preview can show."""
from __future__ import annotations

import html
import re
from collections import Counter
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

MESSAGE_BYTES = 400 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
DATA_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[a-z0-9+/=]+", re.I | re.ASCII)

_TAGS = set("""
a abbr address b bdi bdo blockquote br caption center cite code col colgroup dd del details div dl dt em font
h1 h2 h3 h4 h5 h6 hr i img ins kbd li mark ol p pre q s samp small span strike strong sub summary sup table
tbody td tfoot th thead tr tt u ul var wbr
""".split())
_VOID = {"br", "col", "hr", "img", "wbr"}
_DROP = set("""
script noscript template iframe object applet svg math title video audio frameset textarea select
""".split())
_ATTRS = set("""
align alt bgcolor border cellpadding cellspacing class color colspan dir face height lang role rowspan size
title valign width
""".split())
_QUOTES = {"gmail_quote", "gmail_quote_container"}
_UNSAFE_CSS = re.compile(
    r"\b(?:url|expression|(?:-webkit-)?image-set|image|src)\s*\(|"
    r"\bposition\s*:\s*(?:fixed|(?:-webkit-)?sticky)\b|"
    r"\d\s*(?:[sld]?v(?:h|b|min|max))\b", re.I)          # sized from the view, whose height comes from the page
_COLOURS = re.compile(r"(?:^|[;{])\s*(?:color|background(?:-[a-z-]+)?)\s*:", re.I)
_SMALL = re.compile(r"\s*(?:[012](?:\.0*)?|[01]?\.\d+)\s*(?:px)?\s*(?:!important\s*)?", re.I)
_NUMERIC_REF = re.compile(r"&#(?:(?P<hex>[xX][0-9a-fA-F]+)|(?P<decimal>[0-9]+));?")


def _numeric_ref(match: re.Match) -> str:
    # html.unescape discards certain controls and can raise on very long decimal references.
    # Keep a replacement character for URL validation instead of silently losing the control.
    digits = match["hex"][1:] if match["hex"] else match["decimal"]
    if len(digits) > 8:
        return "\ufffd"
    number = int(digits, 16 if match["hex"] else 10)
    if number < 32 and number not in (9, 10, 12, 13) or 127 <= number <= 159:
        return "\ufffd"
    return match[0]


def _css(value: str) -> str:
    # Comments can obscure the token boundaries; escapes can spell property and function names (dropped below).
    value = re.sub(r"/\*.*?\*/", " ", value, flags=re.S)
    if "/*" in value or any(ord(c) < 32 and c not in "\t\n\r" for c in value):
        return ""
    value = value.replace("<", " ")
    value = re.sub(r"@import\b[^;{}]*(?:;|$)|@font-face\b\s*\{[^{}]*\}", "", value, flags=re.I)
    if re.search(r"@(?:import|font-face)\b", value, re.I):
        return ""
    return "".join(piece if "\\" not in piece and not _UNSAFE_CSS.search(piece) else " "
                   for piece in re.split(r"([;{}])", value))


def _url(value: str, schemes: set[str]) -> str:
    value = html.unescape(_NUMERIC_REF.sub(_numeric_ref, value))
    scheme, sep, rest = value.partition(":")
    if sep and scheme.lower() in schemes and rest and not any(
            c.isspace() or c == "\ufffd" or ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        return value
    return ""


def _href(value: str) -> str:
    """A link's address, or "" when it could be read as another one: a user name before the host
    (https://bank.example@evil.example), a backslash, or a line break that adds a header to a mailto:."""
    value = _url(value, {"http", "https", "mailto", "tel"})
    if value.lower().startswith(("http:", "https:")):
        try:
            netloc = urlsplit(value).netloc
        except ValueError:
            return ""
        return value if netloc and "@" not in netloc and "\\" not in value else ""
    return "" if re.search(r"%0[ad]", value, re.I) else value


def shows_something(clean: str) -> bool:
    """Whether sanitized HTML has any text or image to look at."""
    body = re.sub(r"<style>.*?</style>|<summary>.*?</summary>", "", clean, flags=re.S)
    return "<img " in body or bool(html.unescape(re.sub(r"<[^>]*>", "", body)).strip())


def _pixel(attrs: dict[str, str]) -> bool:
    sizes = [attrs.get("width", ""), attrs.get("height", "")]
    sizes += re.findall(r"(?:^|;)\s*(?:width|height)\s*:\s*([^;]+)", attrs.get("style", ""), re.I)
    return any(_SMALL.fullmatch(size) for size in sizes)


class _Parser(HTMLParser):
    def __init__(self, resolve_cid: Callable[[str], str | None], limit: int):
        super().__init__(convert_charrefs=True)
        self.resolve_cid = resolve_cid
        self.limit = limit
        self.out: list[str] = []
        self.stack: list[str] = []
        self.open_tags: Counter[str] = Counter()
        self.drop: list[str] = []
        self.size = self.closing = 0
        self.quote_depth = 0
        self.in_style = self.styled = self.remote = self.cut = self.written = self.quoted = False

    def _emit(self, value: str, closing: int = 0) -> bool:
        size = len(value.encode("utf-8"))
        if self.size + size + self.closing + closing > self.limit:
            self.cut = True
            return False
        self.out.append(value)
        self.size += size
        return True

    def _close(self) -> None:
        tag = self.stack.pop()
        self.open_tags[tag] -= 1
        if tag == "quoted-history":
            tag = "details"
        self.closing -= len(tag) + 3
        self._emit(f"</{tag}>")
        if self.quote_depth and len(self.stack) == self.quote_depth:
            self.quote_depth = 0
            self._close()

    def _open(self, tag: str, value: str) -> bool:
        closing = 0 if tag in _VOID else len("details" if tag == "quoted-history" else tag) + 3
        if not self._emit(value, closing):
            return False
        if closing:
            self.stack.append(tag)
            self.open_tags[tag] += 1
            self.closing += closing
        return True

    def handle_starttag(self, tag, raw_attrs):
        if tag in _DROP:
            self.drop.append(tag)
        if self.drop or self.cut:
            return
        if tag == "style":
            self.in_style = True
            return
        if tag not in _TAGS:
            return
        attrs = {key: value for key, value in raw_attrs if value is not None}
        clean = {key: value for key, value in attrs.items() if key in _ATTRS}
        css = _css(attrs.get("style", ""))
        if css.strip():
            clean["style"] = css
        if tag == "a" and (href := _href(attrs.get("href", ""))):
            clean["href"] = href
        remote = False
        if tag == "img":
            src = _url(attrs.get("src", ""), {"http", "https", "cid", "data"})
            remote = src.lower().startswith(("http:", "https:"))
            if remote and _pixel(attrs):
                return
            if src.lower().startswith("cid:"):
                src = self.resolve_cid(unquote(src[4:]).strip("<>")) or ""
            if not (remote or DATA_IMAGE.fullmatch(src)):
                self.handle_data(attrs.get("alt", ""))
                return
            clean["src"] = src
        quote = (tag == "div" and _QUOTES.intersection(attrs.get("class", "").split())
                 or tag == "blockquote" and attrs.get("type", "").lower() == "cite")
        fold = quote and not self.quoted and self.written
        if quote:
            self.quoted = True
        if fold:
            if not self._open("quoted-history", "<details><summary>•••</summary>"):
                return
            self.quote_depth = len(self.stack)
        attributes = "".join(f' {key}="{html.escape(value, quote=True)}"' for key, value in clean.items())
        if self._open(tag, f"<{tag}{attributes}>"):
            self.styled |= bool(_COLOURS.search(css) or {"bgcolor", "color"} & clean.keys())
            self.remote |= remote
            self.written |= tag in {"img", "hr"}
        elif tag == "img":
            self._emit(html.escape(attrs.get("alt", ""), quote=False))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.drop:
            if tag == self.drop[-1]:
                self.drop.pop()
            return
        if tag == "style":
            self.in_style = False
        if tag in _TAGS and self.open_tags[tag]:
            while self.stack[-1] != tag:
                self._close()
            self._close()

    def handle_data(self, data):
        if self.drop or self.cut:
            return
        if self.in_style:
            css = _css(data)
            if css.strip() and self._emit(f"<style>{css}</style>"):
                self.styled |= bool(_COLOURS.search(css))
        else:
            if not self._emit(html.escape(data, quote=False)):
                # Reserve room for closing tags and keep a complete escaped prefix.
                room = self.limit - self.size - self.closing
                for char in data[:room]:
                    if not self._emit(html.escape(char, quote=False)):
                        break
            self.written |= bool(data.strip())


def sanitize(source: str, resolve_cid: Callable[[str], str | None], *, limit: int = MESSAGE_BYTES
             ) -> tuple[str, bool, bool, bool]:
    """Return sanitized HTML, styled, remote_images and cut. The resolver returns an image data URL or None."""
    parser = _Parser(resolve_cid, min(limit, MESSAGE_BYTES))
    source_bytes = source[:MESSAGE_BYTES].encode("utf-8", errors="replace")
    try:
        parser.feed(_NUMERIC_REF.sub(_numeric_ref, source_bytes[:MESSAGE_BYTES].decode("utf-8", errors="ignore")))
        parser.close()
    except AssertionError:
        # HTMLParser rejects some malformed declarations. Keep only the safe output already emitted.
        parser.cut = True
    parser.cut |= bool(parser.drop) or parser.in_style      # a tag left open took the rest with it
    while parser.stack:
        parser._close()
    cut = parser.cut or len(source) > MESSAGE_BYTES or len(source_bytes) > MESSAGE_BYTES
    return "".join(parser.out), parser.styled, parser.remote, cut

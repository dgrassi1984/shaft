"""Co-work delivery tags. The chat shows every section, and the draft stream skips notes after speech."""
from __future__ import annotations

import re
from typing import NamedTuple

_NAMES = {"done": "done", "voice": "voice", "note": "note", "fatto": "done", "voce": "voice", "nota": "note"}
_TAGS = {f"{wrap}[{name}]{wrap}": kind for name, kind in _NAMES.items() for wrap in ("", "*", "**")}
_PREFIXES = {tag[:n] for tag in _TAGS for n in range(1, len(tag) + 1)}
_LINK = ("(", "[", ":")
_SPACE = re.compile(r"[ \t]*")
_AFTER_LEAD = re.compile(r"[ \t]*(?:\r?\n(?![ \t]*\r?\n))?")
_CLOSERS = "\"'”’)]}»*_~"


class Parts(NamedTuple):
    lead: str | None
    shown: str
    aloud: str


class _Scanner:
    """Yield text and tags in order, waiting for one character after a possible tag."""
    def __init__(self):
        self.held = ""
        self.leading = True
        self.after_tag = False
        self.line = "start"
        self.sentence = ""
        self.fence = ""               # the marks that opened the code block being read
        self.closing = False
        self.run = ""
        self.run_at_start = False

    def _end_run(self):
        run, self.run = self.run, ""
        if self.fence:
            self.closing = self.run_at_start and run[0] == self.fence[0] and len(run) >= len(self.fence)
        elif self.run_at_start and len(run) >= 3:
            self.fence = run

    def _plain(self, char):
        if char in "`~":
            if not self.run:
                self.run_at_start = self.line in ("start", "list", "marker")
            self.run += char
        if char == "\n":
            if self.closing:
                self.fence, self.closing = "", False
            self.line, self.sentence = "start", ""
        else:
            if self.closing and not char.isspace():
                self.closing = False
            if char in " \t":
                self.line = {"start": "start", "marker": "list", "list": "list"}.get(self.line, "")
            elif self.line in ("start", "number") and char in "0123456789":
                self.line = "number"
            elif (self.line == "start" and char in "-*+>") or (self.line == "number" and char in ".)"):
                self.line = "marker"
            else:
                self.line = ""
            if char in ".!?…":
                self.sentence = "end"
            elif char.isspace() and self.sentence:
                self.sentence = "space"
            elif not (self.sentence == "end" and char in _CLOSERS):
                self.sentence = ""
        if not char.isspace():
            self.leading = self.after_tag = False

    def scan(self, text, *, final=False):
        for char in text:
            if self.held:
                key = self.held.lower()
                if key + char.lower() in _PREFIXES:
                    self.held += char
                    continue
                yield self._resolve(char)
            if self.run and char != self.run[0]:
                self._end_run()
            if (not self.fence and char in "[*" and
                    (self.leading or self.after_tag or self.line in ("start", "list") or self.sentence == "space")):
                self.held = char
            else:
                self._plain(char)
                yield char, None, False
        if final and self.held:
            yield self._resolve("")

    def _resolve(self, following):
        text, self.held = self.held, ""
        kind = _TAGS.get(text.lower())
        if kind and following not in _LINK and (kind != "done" or self.line != "list"):
            leading = self.leading
            self.leading, self.after_tag, self.sentence = False, True, ""
            self.line = "start" if self.line == "start" else ""       # a fence may open right after the tag
            return text, kind, leading
        for char in text:
            if self.run and char != self.run[0]:
                self._end_run()
            self._plain(char)
        return text, None, False


def _sections(text, *, partial=False):
    """The leading tag and the cleaned sections with their delivery tags."""
    sections = []
    start, at, kind, lead = 0, 0, None, None
    for raw, tag, leading in _Scanner().scan(text, final=not partial):
        end = at + len(raw)
        if tag:
            if leading:
                lead = tag
                start = _AFTER_LEAD.match(text, end).end()
            else:
                sections.append((kind, text[start:at]))
                start = _SPACE.match(text, end).end()
            kind = tag
        at = end
    sections.append((kind, text[start:at]))
    said = next((kind for kind, body in sections if kind != "note" and body.strip()), None)
    if lead == "note" and said:
        lead = said                   # a note first, then something to say: that is how it is delivered
    elif lead and not said:
        lead = "note"                 # nothing to say beside its note: the answer is that note
    return lead, sections


def _spoken_sections(lead, sections):
    # A note alone is said whole where the operator hears every answer (Talk, the watch): never silence.
    whole_note = not any(kind != "note" and body.strip() for kind, body in sections)
    return [(kind != "note" or whole_note, body) for kind, body in sections]


def split(text: str, *, partial: bool = False) -> Parts:
    """Remove tags and separate what is shown from what is said. Partial drafts hide an arriving tag."""
    lead, sections = _sections(text, partial=partial)
    shown = "".join(body for _, body in sections)
    aloud = "".join(body for spoken, body in _spoken_sections(lead, sections) if spoken)
    return Parts(lead, shown, aloud.strip())


def leading_prefix(text: str) -> str:
    """The leading tag and the whitespace removed with it."""
    at = 0
    for raw, tag, leading in _Scanner().scan(text, final=True):
        if leading:
            return text[:_AFTER_LEAD.match(text, at + len(raw)).end()]
        if tag or not raw.isspace():
            break
        at += len(raw)
    return ""


def shown_offset(text: str, aloud_chars: int) -> int:
    """Map a character count in stripped speech to an offset in stripped display text."""
    if not aloud_chars:
        return 0
    lead, sections = _sections(text)
    shown = "".join(body for _, body in sections)
    selected = _spoken_sections(lead, sections)
    aloud = "".join(body for spoken, body in selected if spoken)
    aloud_chars += len(aloud) - len(aloud.lstrip())
    offset = 0
    for spoken, body in selected:
        if spoken:
            if aloud_chars <= len(body):
                return offset + aloud_chars - (len(shown) - len(shown.lstrip()))
            aloud_chars -= len(body)
        offset += len(body)
    return offset


class Stream:
    """Keep the first tag of each step for the Mac and omit notes when the step has something to say. A note that
    comes first waits: it is let through at the step's end, and only if nothing was to be said. The tag goes out in
    the one spelling every app reads, "[voice] ", with a space so that no "(" after it makes a link."""
    def __init__(self):
        self._reset()

    def _reset(self):
        self._scanner = _Scanner()
        self._kind = None
        self._speech = self._skip_space = False
        self._opening = ""            # the tag and spaces before the first word said
        self._note = ""               # the note before it, with its tag

    def _read(self, text, *, final=False):
        out = []
        for raw, tag, _ in self._scanner.scan(text, final=final):
            if tag:
                self._skip_space = True
                if not self._speech:
                    self._opening = "" if tag == "note" else f"[{tag}] "
                    if tag == "note":
                        self._note = self._note or "[note] "
                self._kind = tag
                continue
            if self._skip_space:
                raw = raw.lstrip(" \t")
                self._skip_space = not raw
            if self._kind == "note":
                if not self._speech:
                    self._note += raw
            elif not self._speech and not raw.strip():
                self._opening += raw
            else:
                out += [self._opening, raw]
                self._opening, self._speech = "", True
        return "".join(out)

    def feed(self, piece: str) -> str:
        return self._read(piece)

    def finish(self) -> str:
        out = self._read("", final=True)
        if not self._speech:
            out += self._note or self._opening
        self._reset()
        return out

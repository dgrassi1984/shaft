"""Co-work delivery tags. The chat shows every section, and the draft stream skips notes after speech."""
from __future__ import annotations

import re
from collections import deque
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
    """Yield text and tags in order, waiting for one character after a possible tag. A tag after an open backtick
    waits for the rest of its line: a matching backtick makes it code, the line's end makes it a tag."""
    def __init__(self):
        self.held = ""
        self.leading = True
        self.after_tag = False
        self.line = "start"
        self.sentence = ""
        self.fence = ""               # the marks that opened the code block being read
        self.fence_line = False       # still on the line that opened it
        self.closing = False
        self.run = ""
        self.run_at_start = self.run_escaped = self.escaped = False
        self.open = []                # lengths of this line's backtick runs with no match yet
        self.code = 0                 # length of the run that ends the inline code being read
        self.waiting = ""             # a tag after an open backtick, and the text after it
        self.rest = ""
        self.ticks = 0                # backticks at the end of that text

    def _end_run(self):
        run, self.run = self.run, ""
        if self.fence_line and run[0] == "`" == self.fence[0]:
            self.open, self.fence, self.fence_line = [len(self.fence)], "", False      # ```code``` within a line
        if self.fence:
            self.closing = self.run_at_start and run[0] == self.fence[0] and len(run) >= len(self.fence)
        elif self.run_at_start and len(run) >= 3:
            self.fence, self.fence_line = run, True
        elif run[0] == "`":
            size = len(run)
            if size == self.code:
                self.code = 0
            if size in self.open:
                del self.open[self.open.index(size):]
            elif size > self.run_escaped:
                self.open.append(size - self.run_escaped)

    def _plain(self, char):
        if char in "`~":
            if not self.run:
                self.run_at_start = self.line in ("start", "list", "marker")
                self.run_escaped = self.escaped
            self.run += char
        self.escaped = char == "\\" and not self.escaped
        if char == "\n":
            if self.closing:
                self.fence, self.closing = "", False
            self.line, self.sentence = "start", ""
            self.fence_line, self.open, self.code = False, [], 0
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
        queue = deque(text)
        while queue or (final and (self.held or self.waiting)):
            char = queue.popleft() if queue else ""
            if self.waiting:
                size = self.ticks
                code = char != "`" and size in self.open
                if char and char != "\n" and not code:
                    self.rest += char
                    self.ticks = self.ticks + 1 if char == "`" else 0
                    continue
                raw, rest, self.waiting, self.rest, self.ticks = self.waiting, self.rest, "", "", 0
                queue.extendleft(reversed(rest + char))
                if code:
                    self.code = size
                    yield self._literal(raw)
                else:
                    self.open = []
                    yield self._tag(raw)
                continue
            if self.held:
                if char and self.held.lower() + char.lower() in _PREFIXES:
                    self.held += char
                    continue
                raw, self.held = self.held, ""
                kind = _TAGS.get(raw.lower())
                if not kind or char in _LINK or (kind == "done" and self.line == "list"):
                    yield self._literal(raw)
                elif self.open:
                    self.waiting = raw
                    queue.extendleft(char)
                    continue
                else:
                    yield self._tag(raw)
            if not char:
                continue
            if self.run and char != self.run[0]:
                self._end_run()
            if (not self.fence and not self.code and char in "[*" and
                    (self.leading or self.after_tag or self.line in ("start", "list") or self.sentence == "space")):
                self.held = char
            else:
                self._plain(char)
                yield char, None, False

    def _tag(self, text):
        leading = self.leading
        self.leading, self.after_tag, self.sentence = False, True, ""
        self.line = "start" if self.line == "start" else ""       # a fence may open right after the tag
        return text, _TAGS[text.lower()], leading

    def _literal(self, text):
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
    """Keep the first tag of each step for the Mac and omit notes when the reply has something to say. A note that
    comes first waits: it is let through at the end of the reply's last step, and only if nothing of the whole reply was
    said. Of any other only the tag goes out, so that the Mac knows the step was one. The words to be said never wait for
    it. The tag goes out in the one spelling every app reads, "[voice] ", with a space so that no "(" after it makes a
    link."""
    def __init__(self):
        self._said = False            # an earlier step of this reply had something to say
        self._unsaid = ""             # the last note let by without a word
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

    def unanswered(self) -> bool:
        """Only a note was written so far, before a tool call, and it was not said."""
        return bool(self._unsaid) and not (self._said or self._speech or self._note)

    def forget(self) -> None:
        """The reply failed: a note is not said in place of what went wrong."""
        self._note = self._unsaid = ""

    def finish(self, last: bool = True) -> str:
        """The step is over; `last`: and the reply with it."""
        out = self._read("", final=True)
        note = self._note if self._note[len("[note] "):].strip() else self._unsaid or self._note
        if self._speech:
            self._said = True
        elif last and note and not self._said:
            out += note
            self._said = True
        elif self._note:
            out += "[note] "
            self._unsaid = self._note
        else:
            out += self._opening
        self._reset()
        return out

"""How a spoken sentence is said. An instance may begin it with "[tone: happy]" or "[tone: happy strong]", put a word
between asterisks to lean on it, and write "[pause: short]" or "[pause: long]" where a pause belongs. web_chat takes
all of these out of what it shows, streams and saves, and remembers here which sentence had which. The apps ask for a
sentence's audio by its text (app_api._speech), as they always did: how it is said is found again from that text, so no app
carries it and none can read a mark aloud. A sentence not found is plain, and so is one it last wrote without a mark."""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import NamedTuple

from . import delivery_tags

TONES = ("happy", "warm", "curious", "puzzled", "firm", "urgent", "calm", "sorry", "ironic")
# An instance answering in Italian may translate the word.
_ALIASES = {"contento": "happy", "felice": "happy", "sad": "sorry", "dispiaciuto": "sorry", "triste": "sorry",
            "urgente": "urgent", "calmo": "calm", "confused": "puzzled", "perplesso": "puzzled",
            "caldo": "warm", "affettuoso": "warm", "curioso": "curious", "fermo": "firm", "deciso": "firm",
            "ironico": "ironic", "ironica": "ironic", "sarcastic": "ironic"}
_STRONG = {"strong", "forte"}
_PAUSES = {"short": "short", "corta": "short", "breve": "short", "long": "long", "lunga": "long"}
_PAUSE_WORD = "|".join(_PAUSES)
_END_SEP = r"(?:[ \t]+|[ \t]*[_-][ \t]*)"
_MARK = re.compile(r"\[[ \t]*(?:ton[eo][ \t]*:(?P<tone>[^\]\n]{0,30})|paus[ea](?:[ \t]*:(?P<pause>[^\]\n]{0,30})|"
                   rf"[ \t]+(?P<bare>{_PAUSE_WORD}))?[ \t]*|(?P<end>end{_END_SEP}talk)[ \t]*)\]", re.IGNORECASE)
_END_OPEN = rf"(?:e|en|end(?:[ \t]*|{_END_SEP}(?:t(?:a(?:l(?:k[ \t]*)?)?)?)?))"
# A mark still arriving: its first letters, or its name and what may follow it.
_OPEN = re.compile(r"\[[ \t]*(?:t(?:on?)?|p(?:a(?:us?)?)?|(?:ton[eo]|paus[ea])[ \t]*(?::[^\]\n]{0,31})?|"
                   rf"paus[ea][ \t]+[a-z]{{1,5}}[ \t]*|{_END_OPEN})?\Z", re.IGNORECASE)
_CUT = re.compile(r"\[[ \t]*(?:ton[eo]|paus[ea])(?![a-z])", re.IGNORECASE)
_END_CUT = re.compile(rf"\[[ \t]*(?=end){_END_OPEN}\Z", re.IGNORECASE)
_END_OPENING = re.compile(rf"\[[ \t]*{_END_OPEN}\Z", re.IGNORECASE)
_END_CLOSERS = ".,!?…:;\"'”’»›)]}*"
# One to four words between single asterisks: never bold, a list's bullet, a product or code.
_LEAN = re.compile(r"(?<![^\s(\[\"“«'’])\*([^\W\d_](?:[^*\n`]{0,38}[^\W_])?)\*(?![\w*])")
_LEAN_OPEN = re.compile(r"(?<![^\s(\[\"“«'’])\*(?:[^\W\d_][^*\n`]{0,39}\*?)?\Z|[`~]+\Z")      # one still arriving, or a code's fence
_CODE = re.compile(r"`+|~{3,}|\n")
_CODE_OR_LEAN = re.compile(rf"(?P<code>{_CODE.pattern})|(?:{_LEAN.pattern})")
_PAUSE_CHARS = {"short": "\x01", "long": "\x02"}
_PAUSE_KINDS = {char: kind for kind, char in _PAUSE_CHARS.items()}
_PAUSE_AT = re.compile("[\x01\x02]")
_SENTENCE_END = re.compile(r"([.!?…]+)[\"'”’)\]»*_~\x01\x02]*(?=\s|\Z)|\n")  # SpeechText.swift closers
# After these a full stop ends nothing (SpeechText.swift: abbreviations).
_ABBREVIATION = re.compile(r"(?<![^\s(\"'“‘*_\[{])(?:e\.g|i\.e|etc|vs|dr|mrs?|ms|prof|[js]r|approx|c[af]|st|no|ecc|(?:p\.)?es|sigg?|"
                           r"sig\.[rn]a|dott(?:\.ssa)?|proff|ing|avv|cfr|pagg?|fig|tel)\Z", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")
_KEPT_WORD = re.compile(r"[^\W_]+|[\x00\x01\x02]")
_LINK = re.compile(r"\[([^\]\n]*)\]([\x01\x02]*)\([^)\n]*\)")   # read a link's words, with any pause after them
LEANT = "\x00"        # in a kept text, on both sides of the words leant on
KEPT_CHARS = 20_000   # of one text
KEPT_S = 3600         # a sentence is asked for within seconds; the watch, or a replay, a little later
SAME_WORDS = 4        # this many first words alike are the same sentence, though the app wrote a number out


class Said(NamedTuple):
    """How a sentence is said."""
    tone: str | None = None                  # one of TONES
    strong: bool = False
    lean: tuple[str, int] | None = None      # the word leant on, lower case, and how many times the sentence had it before
    turn: bool = False                       # the sentence before it was said in another tone
    later: bool = False                      # there was a sentence before it
    before: str | None = None               # the pause before this sentence
    pauses: tuple[tuple[str, int, str], ...] = ()  # word, how many times it came before, and the pause after it


PLAIN = Said()


class Reader:
    """One streamed text: `feed` returns it without marks, holding back what may still become one. `lean`: the instance
    was told that asterisks lean on a word (its voice has tones); otherwise they are its own and stay."""

    def __init__(self, name: str | None = None, lean: bool = True):
        self.name, self.lean = name, lean
        self._afresh()

    def _afresh(self) -> None:
        self.held, self.after_mark, self.parts = "", False, None
        self.end_gap: str | None = None
        self.space, self.before_space = "", ""
        self.kept = 0             # characters remembered
        self.last = ""            # the last character read: an asterisk after a letter leans on nothing
        self.fence = ""           # the backticks that opened the code being read: its asterisks are its own

    def feed(self, text: str) -> str:
        text, out, at = self.held + text, [], 0
        for m in _MARK.finditer(text):
            before = text[at:m.start()]
            at = m.end()
            plain = before.rstrip() if m["end"] is not None else before
            out.append(self._plain(plain))
            if m["end"] is not None:
                self.end_gap = self.space or before[len(plain):] or self.end_gap or ""
                if self.space:
                    self.last, self.space = self.before_space, ""
            elif m["tone"] is not None:
                self._keep(_tone(m["tone"]), "")
            else:
                kind = (m["pause"] or m["bare"] or "").strip().lower()
                self._keep(..., _PAUSE_CHARS[_PAUSES.get(kind, "short")])
            self.after_mark = True
        text = text[at:]
        openings = [m[0] for m in (_OPEN.search(text),
                    self.lean and _LEAN_OPEN.search(self.last + text, len(self.last))) if m]
        opening = max(openings, key=len, default="")      # each reaches the end: the longest began first
        plain = text[:len(text) - len(opening)].rstrip()   # a final end mark takes its preceding space with it
        self.held = text[len(plain):]
        out.append(self._plain(plain))
        return "".join(out)

    def finish(self, cut: bool = False) -> str:
        """The text ended: what was held back is no mark, unless it was cut in the middle of one (a reply stopped).
        `cut`: the reply was stopped or broke off, so "[e" was the end mark's beginning. The next text starts afresh."""
        if cut and (begun := _END_OPENING.search(self.held)):         # also behind an asterisk held back
            out = self._plain(self.held[:begun.start()].rstrip())
            self._afresh()
            return out
        opening = self.held.lstrip()
        text = self.held
        if _CUT.match(opening):
            text = self.held[:len(self.held) - len(opening)]
        out = "" if _END_CUT.fullmatch(opening) else self._plain(text) + self.space
        self._afresh()
        return out

    def _plain(self, text: str) -> str:
        if self.end_gap is not None:
            if not text.strip():
                self.end_gap = self.end_gap or text
                return ""
            if self.last and not text[0].isspace() and text[0] not in _END_CLOSERS:
                text = self.end_gap + text
            self.end_gap = None
        if text and self.after_mark:              # the space after a mark goes with it, never the one between two words
            if not self.last or self.last.isspace():
                text = text.lstrip(" \t")
            elif self.last.isalnum() and text[0].isalnum():
                text = " " + text
            self.after_mark = not text
        out = self._unleant(text) if self.lean else text
        if text:
            self._keep(..., out)
            out = out.replace(LEANT, "")
            self.last = out[-1:] or self.last
        plain = out.rstrip()
        if not plain:
            self.space += out
            return ""
        self.before_space = plain[-1]
        plain, self.space = self.space + plain, out[len(plain):]
        return plain

    def _unleant(self, text: str) -> str:
        """`text` with LEANT in place of the asterisks around a word leant on."""
        text, at, out = self.last + text, len(self.last), []
        while at < len(text):
            pattern = _CODE if self.fence else _CODE_OR_LEAN
            match = pattern.search(text, at)
            if not match:
                out.append(text[at:])
                break
            if pattern is _CODE_OR_LEAN and match.lastgroup != "code":
                out += [text[at:match.start()], LEANT, match[2], LEANT]
            else:
                if match[0] == "\n":
                    self.fence = self.fence if len(self.fence) > 2 else ""      # inline code ends with its line
                elif not self.fence:
                    self.fence = match[0]
                elif self.fence == match[0]:
                    self.fence = ""
                out.append(text[at:match.end()])
            at = match.end()
        return "".join(out)

    def _keep(self, tone, text: str) -> None:
        """Remember `text`, in the part a mark began (`tone`: the mark itself, None for one that names no tone)."""
        if not self.name:
            return
        with _lock:
            if self.parts is None:
                self.parts = [[None, ""]]
                _texts.setdefault(self.name, deque(maxlen=32)).append((time.monotonic(), self.parts))
            if tone is not ...:
                self.parts.append([tone, ""])
            kept = text[:KEPT_CHARS - self.kept]
            self.parts[-1][1] += kept
            self.kept += len(kept)


# By instance: (when, [[(tone, strong), text with emphasis and pauses], ...])
_texts: dict[str, deque] = {}
_lock = threading.Lock()


def _tone(mark: str) -> tuple[str, bool] | None:
    words = re.findall(r"\w+", mark.lower())
    tone = _ALIASES.get(words[0], words[0]) if words else ""
    return (tone, any(w in _STRONG for w in words[1:])) if tone in TONES else None


def strip(text: str, lean: bool = True, cut: bool = False) -> str:
    reader = Reader(lean=lean)
    return reader.feed(text) + reader.finish(cut)


def ends_talk(text: str) -> bool:
    """Whether a spoken answer asks to close Talk after its last words."""
    for mark in reversed(list(_MARK.finditer(text))):
        if mark["end"] is not None:
            tail = _MARK.sub("", text[mark.end():])
            # A quote closed after it: the mark is part of what is quoted.
            if any(not (c.isspace() or c in _END_CLOSERS and c not in "\"'”’»›") for c in tail):
                return False
            before = text[:mark.start()]
            return bool(_WORD.search(_MARK.sub("", before))) and not _is_shown(text[:mark.start() + 1])
    return False


def _is_shown(text: str) -> bool:
    """Whether `text` ends inside a quotation or code, which show a mark and do not mean it."""
    *before, line = text.split("\n")
    for above in (line, *reversed(before)):                      # a quotation goes on to the end of its paragraph
        if not above.strip():
            break
        if re.match(r" {0,3}>", above):
            return True
    # Indented code: after an empty line, or from the start. A heading ends there too. Under a line of text the indent is only a wrapped line.
    if re.match(r"(?: {4}| {0,3}\t)", line):
        above = next((b for b in reversed(before) if not re.match(r"(?: {4}| {0,3}\t)", b)), "")
        if not above.strip() or re.match(r" {0,3}#{1,6}(?:\s|$)", above):
            return True
    return _in_code(text)


def _in_code(text: str) -> bool:
    fence, inline = "", ""
    for line in text.split("\n"):
        line = re.sub(r"^(?: {0,3}>[ \t]?)+", "", line)
        run = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if run and run[1][0] == fence[0] and len(run[1]) >= len(fence) and not run[2].strip():
                fence = ""
        elif run and (run[1][0] == "~" or "`" not in run[2]):
            fence, inline = run[1], ""
        elif not line.strip():
            inline = ""
        else:
            for ticks in re.finditer(r"`+", line):
                if inline == ticks[0]:
                    inline = ""
                elif not inline:
                    before = line[:ticks.start()]
                    if (len(before) - len(before.rstrip("\\"))) % 2 == 0:
                        inline = ticks[0]
    return bool(fence or inline)


def _words(text: str) -> list[str]:
    return _WORD.findall(_LINK.sub(r"\1", text).lower())


def _starts(words: list[str], first: list[str], whole: list[str]) -> bool:
    """Whether `words` are the marked sentence `first`, or more: the app does not end a sentence at "Sig."."""
    return words == first or (len(words) > len(first) and words == whole[:len(words)])


def _spoken(text: str) -> str:
    end = len(delivery_tags.leading_prefix(_PAUSE_AT.sub("", text)))
    for m in _PAUSE_AT.finditer(text):
        if m.start() >= end:
            break
        end += 1
    return "".join(_PAUSE_AT.findall(text[:end])) + _LINK.sub(r"\1\2", text[end:]).lstrip()


def _index(text: str) -> tuple[list[str], list[int], list[int], list[tuple[int, str]]]:
    """The words of a _spoken text, and where among them are emphasis, pauses and sentence ends."""
    words, ends, marks, pauses = [], [], [], []
    for m in _KEPT_WORD.finditer(text):
        word = m[0]
        if word == LEANT:
            marks.append(len(words) - 1)
        elif word in _PAUSE_KINDS:
            pauses.append((len(words), _PAUSE_KINDS[word]))
        else:
            words.append(word.lower())
            ends.append(m.end())
    stops = [m.end() for m in _SENTENCE_END.finditer(text)
             if not (m[1] == "." and _ABBREVIATION.search(text[max(0, m.start() - 12):m.start()]))]
    sentence_ends, n = [], 0
    for stop in (*stops, len(text)):
        before = n
        while n < len(ends) and ends[n] <= stop:
            n += 1
        if n > before:
            sentence_ends.append(n)
    return words, marks[1::2], sentence_ends, pauses


def of(name: str, sentence: str) -> Said:
    """How `name` said this sentence, in the last text of its that has it."""
    asked = _words(sentence)
    if not asked:
        return PLAIN
    with _lock:
        texts = [[tuple(p) for p in parts] for at, parts in _texts.get(name, ()) if time.monotonic() - at < KEPT_S]
    for parts in reversed(texts):
        said, leans, marked = [], [], []
        starts = {}                                   # where each sentence starts, and its tone
        pauses = {}
        for tone, text in parts:
            (whole, leant, ends, stops), at = _index(_spoken(text)), len(said)
            for n, kind in stops:
                if pauses.get(at + n) != "long":
                    pauses[at + n] = kind
            if not whole:
                continue
            leans += [at + k for k in leant]
            said += whole
            starts |= {at: tone, **{at + n: None for n in ends[:-1]}}
            if tone:
                marked.append((tone, at, whole[:ends[0]], whole))

        def found(at: int, tone: tuple[str, bool] | None, size: int) -> Said:
            leant = next((k for k in leans if at <= k < at + size), None)
            before = [t for start, t in starts.items() if start < at]
            inner, seen = [], {}
            if pauses:
                for k in range(at, at + min(size, len(asked)) - 1):
                    word = said[k]
                    count = seen.get(word, 0)
                    if kind := pauses.get(k + 1):
                        inner.append((word, count, kind))
                    seen[word] = count + 1
            turn = bool(before) and at in starts and before[-1] != tone
            return Said(*(tone or (None, False)), later=at > 0, turn=turn,
                        lean=None if leant is None else (said[leant], said[at:leant].count(said[leant])),
                        before=pauses.get(at) if at else None, pauses=tuple(inner))

        size = len(asked)
        for tone, at, first, _ in marked:
            if asked == first:
                return found(at, tone, size)
        plain = [k for k in range(len(said) - size + 1) if said[k:k + size] == asked]
        alone = [k for k in plain if k in starts and (k + size in starts or k + size == len(said))]
        if alone:                                     # a sentence of its own, said plainly here
            return found(alone[0], None, size)
        for tone, at, first, whole in marked:
            if _starts(asked, first, whole):
                return found(at, tone, size)
        if plain:
            return found(min(plain, key=lambda k: k not in starts), None, size)
        for tone, at, first, _ in marked:
            if size >= SAME_WORDS and asked[:SAME_WORDS] == first[:SAME_WORDS]:
                return found(at, tone, len(first))
    return PLAIN

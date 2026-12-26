"""How a spoken sentence is said. An instance that is heard aloud may begin a sentence with a mark, "[tone: happy]" or
"[tone: happy strong]", and put one word between asterisks to lean on it (template prompts.TONE_NOTE). web_chat takes both
out of everything it shows, streams and saves, and remembers here which sentence had which. The apps ask for a sentence's
audio by its text (app_api._speech), as they always did: how it is said is found again from that text, so no app carries it
and none can read a mark aloud. A sentence not found is plain, and so is one it last wrote without a mark."""
from __future__ import annotations

import re
import threading
import time
from bisect import bisect_right
from collections import deque
from typing import NamedTuple

TONES = ("happy", "warm", "curious", "puzzled", "firm", "urgent", "calm", "sorry")
# An instance answering in Italian may translate the word.
_ALIASES = {"contento": "happy", "felice": "happy", "sad": "sorry", "dispiaciuto": "sorry", "triste": "sorry",
            "urgente": "urgent", "calmo": "calm", "confused": "puzzled", "perplesso": "puzzled",
            "caldo": "warm", "affettuoso": "warm", "curioso": "curious", "fermo": "firm", "deciso": "firm"}
_STRONG = {"strong", "forte"}
_MARK = re.compile(r"\[[ \t]*ton[eo][ \t]*:([^\]\n]{0,30})\]", re.IGNORECASE)
_OPEN = re.compile(r"\[[ \t]*(?:t(?:o(?:n(?:[eo][ \t]*(?::[^\]\n]{0,30})?)?)?)?)?\Z", re.IGNORECASE)   # a mark still arriving
# One to four words between single asterisks: never bold, a list's bullet, a product or code.
_LEAN = re.compile(r"(?<![^\s(\[\"“«'’])\*([^\W\d_](?:[^*\n`]{0,38}[^\W_])?)\*(?![\w*])")
_LEAN_OPEN = re.compile(r"(?<![^\s(\[\"“«'’])\*(?:[^\W\d_][^*\n`]{0,39}\*?)?\Z|[`~]+\Z")      # one still arriving, or a code's fence
_CODE = re.compile(r"`+|~{3,}|\n")
_CUT = re.compile(r"\[[ \t]*ton[eo]", re.IGNORECASE)
_SENTENCE_END = re.compile(r"([.!?…]+)[\"'”’)\]»*_~]*(?=\s|\Z)|\n")      # as the apps end one (SpeechText.swift: closers)
# After these a full stop ends nothing (SpeechText.swift: abbreviations).
_ABBREVIATION = re.compile(r"(?<![^\s(\"'“‘*_\[{])(?:e\.g|i\.e|etc|vs|dr|mrs?|ms|prof|[js]r|approx|c[af]|st|no|ecc|(?:p\.)?es|sigg?|"
                           r"sig\.[rn]a|dott(?:\.ssa)?|proff|ing|avv|cfr|pagg?|fig|tel)\Z", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")
_DELIVERY = re.compile(r"\A\s*\*{0,2}\[(?:done|voice|note|fatto|voce|nota)\](?!\()\*{0,2}\s*", re.IGNORECASE)   # Co-work's: never spoken
_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")               # the app reads a link's words, not its address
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


PLAIN = Said()


class Reader:
    """One streamed text: `feed` returns it without marks, holding back what may still become one. `lean`: the instance
    was told that asterisks lean on a word (its voice has tones); otherwise they are its own and stay."""

    def __init__(self, name: str | None = None, lean: bool = True):
        self.name, self.lean = name, lean
        self._afresh()

    def _afresh(self) -> None:
        self.held, self.after_mark, self.parts = "", False, None
        self.last = ""            # the last character read: an asterisk after a letter leans on nothing
        self.fence = ""           # the backticks that opened the code being read: its asterisks are its own

    def feed(self, text: str) -> str:
        text, out = self.held + text, ""
        while m := _MARK.search(text):
            out += self._plain(text[:m.start()])
            self._keep(_tone(m[1]), "")
            self.after_mark = True
            text = text[m.end():]
        openings = [m[0] for m in (_OPEN.search(text), self.lean and _LEAN_OPEN.search(self.last + text, len(self.last))) if m]
        self.held = max(openings, key=len, default="")      # each reaches the end: the longest began first
        return out + self._plain(text[:len(text) - len(self.held)])

    def finish(self) -> str:
        """The text ended: what was held back is no mark, unless it was cut in the middle of one (a reply stopped).
        The next text starts afresh."""
        out = "" if _CUT.match(self.held) else self._plain(self.held)
        self._afresh()
        return out

    def _plain(self, text: str) -> str:
        if text and self.after_mark:              # the space after a mark goes with it
            text, self.after_mark = text[1:] if text[0] == " " else text, False
        out = self._unleant(text) if self.lean else text
        if text:
            self._keep(..., out)
            self.last = text[-1]
        return out.replace(LEANT, "")

    def _unleant(self, text: str) -> str:
        """`text` with LEANT in place of the asterisks around a word leant on."""
        text, at, out = self.last + text, len(self.last), ""
        while at < len(text):
            code = _CODE.search(text, at)
            lean = None if self.fence else _LEAN.search(text, at)
            if lean and not (code and code.start() < lean.start()):
                out += text[at:lean.start()] + LEANT + lean[1] + LEANT
                at = lean.end()
            elif code:
                if code[0] == "\n":
                    self.fence = self.fence if len(self.fence) > 2 else ""      # inline code ends with its line
                elif not self.fence:
                    self.fence = code[0]
                elif self.fence == code[0]:
                    self.fence = ""
                out += text[at:code.end()]
                at = code.end()
            else:
                return out + text[at:]
        return out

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
            room = KEPT_CHARS - sum(len(p[1]) for p in self.parts)
            self.parts[-1][1] += text[:max(0, room)]


# By instance, what it last said aloud: (when, [[(tone, strong), the text after its mark, LEANT kept], ...])
_texts: dict[str, deque] = {}
_lock = threading.Lock()


def _tone(mark: str) -> tuple[str, bool] | None:
    words = re.findall(r"\w+", mark.lower())
    tone = _ALIASES.get(words[0], words[0]) if words else ""
    return (tone, any(w in _STRONG for w in words[1:])) if tone in TONES else None


def strip(text: str, lean: bool = True) -> str:
    reader = Reader(lean=lean)
    return reader.feed(text) + reader.finish()


def _words(text: str) -> list[str]:
    return _WORD.findall(_LINK.sub(r"\1", text).lower())


def _starts(words: list[str], first: list[str], whole: list[str]) -> bool:
    """Whether `words` are the marked sentence `first`, or more: the app does not end a sentence at "Sig."."""
    return words == first or (len(words) > len(first) and words == whole[:len(words)])


def _spoken(text: str) -> str:
    return _DELIVERY.sub("", _LINK.sub(r"\1", text)).lstrip()


def _index(text: str) -> tuple[list[str], list[int], list[int]]:
    """The words of a _spoken text; the places among them of those leant on (the last between each pair of LEANT); and
    how many words there are at each sentence's end."""
    words = list(_WORD.finditer(text))
    ends = [m.end() for m in words]
    marks = [m.start() for m in re.finditer(LEANT, text)]
    leans = [bisect_right(ends, at) - 1 for at in marks[1::2]]
    stops = [m.end() for m in _SENTENCE_END.finditer(text)
             if not (m[1] == "." and _ABBREVIATION.search(text[max(0, m.start() - 12):m.start()]))]
    return [m[0].lower() for m in words], leans, sorted({bisect_right(ends, at) for at in (*stops, len(text))} - {0})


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
        for tone, text in parts:
            (whole, leant, ends), at = _index(_spoken(text)), len(said)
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
            return Said(*(tone or (None, False)), later=at > 0, turn=bool(before) and at in starts and before[-1] != tone,
                        lean=None if leant is None else (said[leant], said[at:leant].count(said[leant])))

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

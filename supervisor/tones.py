"""The tone of a spoken sentence. An instance that is heard aloud may begin a sentence with a mark, "[tone: happy]"
(template prompts.TONE_NOTE). web_chat takes the marks out of everything it shows, streams and saves, and remembers here
which sentence had which. The apps ask for a sentence's audio by its text (app_api._speech), as they always did: the tone
is found again from that text, so no app carries it and none can read a mark aloud. A sentence not found is neutral, and
so is one it last wrote without a mark."""
from __future__ import annotations

import re
import threading
import time
from collections import deque

TONES = ("happy", "sorry", "urgent", "calm", "puzzled")
# An instance answering in Italian may translate the word.
_ALIASES = {"contento": "happy", "felice": "happy", "sad": "sorry", "dispiaciuto": "sorry", "triste": "sorry",
            "urgente": "urgent", "calmo": "calm", "confused": "puzzled", "perplesso": "puzzled"}
_MARK = re.compile(r"\[[ \t]*ton[eo][ \t]*:([^\]\n]{0,30})\]", re.IGNORECASE)
_OPEN = re.compile(r"\[[ \t]*(?:t(?:o(?:n(?:[eo][ \t]*(?::[^\]\n]{0,30})?)?)?)?)?\Z", re.IGNORECASE)   # a mark still arriving
_CUT = re.compile(r"\[[ \t]*ton[eo]", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?…]+(?=\s|\Z)|\n")
_DELIVERY = re.compile(r"\A\s*\*{0,2}\[\w+\](?!\()\*{0,2}\s*")   # a Co-work tag written after the mark: never spoken
_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")               # the app reads a link's words, not its address
KEPT_CHARS = 20_000   # of one text
KEPT_S = 3600         # a sentence is asked for within seconds; the watch, or a replay, a little later
SAME_WORDS = 4        # this many first words alike are the same sentence, though the app wrote a number out


class Reader:
    """One streamed text: `feed` returns it without marks, holding back what may still become one."""

    def __init__(self, name: str | None = None):
        self.name, self.held, self.after_mark, self.parts = name, "", False, None

    def feed(self, text: str) -> str:
        text, out = self.held + text, ""
        while m := _MARK.search(text):
            out += self._plain(text[:m.start()])
            word = m[1].strip().lower()
            word = _ALIASES.get(word, word)
            self._keep(word if word in TONES else None, "")
            self.after_mark = True
            text = text[m.end():]
        opening = _OPEN.search(text)
        self.held = opening[0] if opening else ""
        return out + self._plain(text[:len(text) - len(self.held)])

    def finish(self) -> str:
        """The text ended: what was held back is no mark, unless it was cut in the middle of one (a reply stopped).
        The next text starts afresh."""
        out, self.held = "" if _CUT.match(self.held) else self._plain(self.held), ""
        self.after_mark, self.parts = False, None
        return out

    def _plain(self, text: str) -> str:
        if text and self.after_mark:              # the space after a mark goes with it
            text, self.after_mark = text[1:] if text[0] == " " else text, False
        if text:
            self._keep(..., text)
        return text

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


_texts: dict[str, deque] = {}     # by instance, what it last said aloud: (when, [[tone, the text after its mark], ...])
_lock = threading.Lock()


def strip(text: str) -> str:
    reader = Reader()
    return reader.feed(text) + reader.finish()


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _LINK.sub(r"\1", text).lower())


def _starts(words: list[str], first: list[str], whole: list[str]) -> bool:
    """Whether `words` are the marked sentence `first`, or more: the app does not end a sentence at "Sig."."""
    return words == first or (len(words) > len(first) and words == whole[:len(words)])


def of(name: str, sentence: str) -> str | None:
    """The tone `name` gave this sentence, in the last text of its that has it."""
    asked = _words(sentence)
    if not asked:
        return None
    with _lock:
        texts = [[tuple(p) for p in parts] for at, parts in _texts.get(name, ()) if time.monotonic() - at < KEPT_S]
    for parts in reversed(texts):
        marked = []
        for tone, text in parts:
            if tone:
                text = _DELIVERY.sub("", text).lstrip()
                end = _SENTENCE_END.search(text)
                marked.append((tone, _words(text[:end.end()] if end else text), _words(text)))
        for tone, first, whole in marked:
            if first and _starts(asked, first, whole):
                return tone
        if f" {' '.join(asked)} " in f" {' '.join(w for _, text in parts for w in _words(text))} ":
            return None                           # said here plainly
        for tone, first, _ in marked:
            if len(asked) >= SAME_WORDS and asked[:SAME_WORDS] == first[:SAME_WORDS]:
                return tone
    return None

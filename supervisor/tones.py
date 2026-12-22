"""The tone of a spoken sentence. An instance that is heard aloud may begin a sentence with a mark, "[tone: happy]"
(template prompts.TONE_NOTE). web_chat takes the marks out of everything it shows, streams and saves, and remembers here
which sentence had which. The apps ask for a sentence's audio by its text (app_api._speech), as they always did: the tone
is found again from that text, so no app carries it and none can read a mark aloud. A sentence not found is neutral."""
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
_DELIVERY = re.compile(r"\A\*{0,2}\[\w+\]\*{0,2}\s*")        # a Co-work tag written after the mark: never spoken
KEPT_CHARS = 400      # of the text after a mark: more than a sentence's worth
KEPT_S = 3600         # a sentence is asked for within seconds; the watch, or a replay, a little later
SAME_WORDS = 4        # this many first words alike are the same sentence, though the app wrote a link or a number out


class Reader:
    """One streamed text: `feed` returns it without marks, holding back what may still become one."""

    def __init__(self, name: str | None = None):
        self.name, self.held, self.after_mark, self.mark = name, "", False, None

    def feed(self, text: str) -> str:
        text, out = self.held + text, ""
        while m := _MARK.search(text):
            out += self._plain(text[:m.start()])
            word = m[1].strip().lower()
            word = _ALIASES.get(word, word)
            self.mark = {"tone": word, "text": "", "at": time.monotonic()} if word in TONES else None
            if self.mark and self.name:
                with _lock:
                    _marks.setdefault(self.name, deque(maxlen=64)).append(self.mark)
            self.after_mark = True
            text = text[m.end():]
        opening = _OPEN.search(text)
        self.held = opening[0] if opening else ""
        return out + self._plain(text[:len(text) - len(self.held)])

    def finish(self) -> str:
        """The text ended: what was held back is no mark, unless it was cut in the middle of one (a reply stopped).
        The next text starts afresh."""
        out, self.held = "" if _CUT.match(self.held) else self._plain(self.held), ""
        self.after_mark, self.mark = False, None
        return out

    def _plain(self, text: str) -> str:
        if text and self.after_mark:              # the space after a mark goes with it
            text, self.after_mark = text[1:] if text[0] == " " else text, False
        if self.mark and len(self.mark["text"]) < KEPT_CHARS:
            self.mark["text"] += text
        return text


_marks: dict[str, deque] = {}
_lock = threading.Lock()


def strip(text: str) -> str:
    reader = Reader()
    return reader.feed(text) + reader.finish()


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def of(name: str, sentence: str) -> str | None:
    """The tone `name` gave this sentence lately, or None."""
    asked = _words(sentence)
    with _lock:
        marks = [m for m in _marks.get(name, ()) if time.monotonic() - m["at"] < KEPT_S]
    for mark in reversed(marks):
        text = _DELIVERY.sub("", mark["text"].lstrip())
        end = _SENTENCE_END.search(text)
        first, whole = _words(text[:end.end()] if end else text), _words(text)
        if not asked or not first:
            continue
        # The app's sentence can be longer than `first`: it does not end one at "Sig."
        if asked == first or (len(asked) > len(first) and asked == whole[:len(asked)]) or (
                len(asked) >= SAME_WORDS and asked[:SAME_WORDS] == whole[:SAME_WORDS]):
            return mark["tone"]
    return None

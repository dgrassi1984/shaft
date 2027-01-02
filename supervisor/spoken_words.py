"""The words of a spoken message that are a message by themselves, in Italian and English."""
from __future__ import annotations

import re

# The same as SpokenNoise.interrupting in the apps (test_voice_position compares them): words that interrupt when said alone.
INTERRUPTING = frozenset((
    "no nope yes yeah ok okay stop wait hold hey sorry enough right pause quiet "
    "sì si basta fermati fermo ferma aspetta aspe ehi senti scusa scusami giusto esatto pausa zitto silenzio zitta").split())
# And what is said to answer, take back or end: no app needs these.
PHRASES = ("lascia stare", "lasciamo stare", "lascia perdere", "lasciamo perdere", "anzi no", "fa niente", "non fa niente", "lascialo stare", "va bene", "non importa", "come non detto", "niente", "annulla", "grazie",
           "never mind", "nevermind", "forget it", "leave it", "all right", "alright", "cancel", "nothing", "thanks", "thank you")


_SEND = re.compile(r"\b(?:mand(?!\w*at[oaie]\b)[aio]\w*|invi|invio|invia(?!t[oaie]\b)\w*|spedi(?!t[oaie]\b)\w*|"
                   r"inoltra(?!t[oaie]\b)\w*|send|forward)\b", re.IGNORECASE)


def says_to_send(text: str) -> bool:
    """It names the sending ("manda quella bozza"), unlike a word that only agrees ("ok")."""
    return bool(_SEND.search(text))


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def _opening(words: list[str]) -> int:
    """How many of the first words are one of the above."""
    if words and words[0] in INTERRUPTING:
        return 1
    return next((len(p) for p in map(str.split, PHRASES) if words[:len(p)] == p), 0)


def stands_alone(text: str) -> bool:
    """Nothing but such words ("Sì", "ok va bene"): what comes next does not complete it."""
    words = _words(text)
    while words and (n := _opening(words)):
        words = words[n:]
    return not words


def starts_anew(text: str) -> bool:
    """It answers or takes back what was said before ("no", "stop, leave it"): it does not complete it."""
    words = _words(text)
    return not words or _opening(words) > 0

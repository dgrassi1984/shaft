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


# An order to send, whole: nothing else may be said with it ("don't send it", "I'll send it", "send me the weather").
_YES = r"(?:sì|si|ok|okay|va bene|bene|perfetto|yes|yeah)"
_NOW = r"(?:pure|adesso|ora|subito)"
_SEND = re.compile(
    rf"(?:{_YES} )*(?:"
    rf"(?:manda|invia|spedisci)(?: ?l[ao])?(?: {_NOW})*(?: (?:(?:la|quella|questa) bozza|(?:il|quel|questo) messaggio|quell[ao]|quest[ao]))?"
    rf"(?: {_NOW})*|"
    r"send(?: (?:it|that|this|(?:the|that|this) (?:draft|message)))?(?: now)?"
    r")(?: (?:grazie|per favore|please|thanks|thank you))*")


def says_to_send(text: str) -> bool:
    """The whole of it is an order to send ("sì, manda quella bozza"): with any other word, or as a question, it is not."""
    return "?" not in text and _SEND.fullmatch(" ".join(_words(text))) is not None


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

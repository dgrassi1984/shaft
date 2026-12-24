"""Device-measured spoken manner (pauses, ending pitch, stress, pace, loudness). Stdlib only.

Measurements travel beside a spoken message's text, never inside it, and reach the instance only as a
separate note on spoken turns and interjections.
"""
from __future__ import annotations

import json
import math
import unicodedata

MAX_BYTES = 16 * 1024
MAX_PHRASES = 40
MAX_STRESSED = 2
MAX_PHRASE_CHARS = 120
MAX_LINES_CHARS = 4000

ENDINGS = ("rising", "falling", "level")
PITCHES = ("higher", "lower")
LOUDNESSES = ("louder", "softer")
PACES = ("faster", "slower")
CONFIDENCES = ("medium", "high")
READS_AS = ("question",)
READS_AS_CONFIDENCES = ("low", "medium")


class _NonFiniteError(ValueError):
    pass


def _reject_nonfinite(token: str):
    raise _NonFiniteError("Manner numbers must be finite.")


def _words(text: str) -> list[str]:
    norm = unicodedata.normalize("NFC", text).casefold()
    return "".join(ch if ch.isalnum() else " " for ch in norm).split()


def _has_contiguous(haystack: list[str], needle: list[str]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    n = len(needle)
    return any(haystack[i:i + n] == needle for i in range(len(haystack) - n + 1))


def _is_phrase_word(word: str, phrase_text: str, phrase_words: list[str]) -> bool:
    if not word or any(ch.isspace() for ch in word):
        return False
    parts = _words(word)
    if not parts:
        return False
    if len(parts) == 1:
        return parts[0] in phrase_words
    return any(_words(tok) == parts for tok in phrase_text.split())


def _num(value, low: float, high: float, message: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(message)
    if not low <= value <= high:
        raise ValueError(message)
    return float(value)


def _enum(value, allowed: tuple[str, ...], message: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(message)
    return value


def parse(raw: str, text: str) -> dict | None:
    """Validate and filter a spoken-manner JSON payload against the operator's text."""
    if not isinstance(raw, str):
        raise ValueError("Manner must be a JSON string.")
    try:
        encoded = raw.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Manner is not valid UTF-8.") from None
    if len(encoded) > MAX_BYTES:
        raise ValueError("Manner exceeds 16 KB.")
    try:
        data = json.loads(raw, parse_constant=_reject_nonfinite)
    except _NonFiniteError:
        raise
    except (ValueError, RecursionError):
        raise ValueError("Manner is not valid JSON.") from None
    if not isinstance(data, dict):
        raise ValueError("Manner must be a JSON object.")
    raw_phrases = data.get("phrases")
    if not isinstance(raw_phrases, list):
        raise ValueError("Manner must contain a phrases list.")
    if len(raw_phrases) > MAX_PHRASES:
        raise ValueError("Manner has too many phrases.")

    msg_words = _words(text) if isinstance(text, str) else []
    kept: list[dict] = []
    for item in raw_phrases:
        if not isinstance(item, dict):
            raise ValueError("Each phrase must be a JSON object.")
        phrase_text = item.get("text")
        if not isinstance(phrase_text, str):
            raise ValueError("Each phrase must have a text string.")
        confidence = _enum(item.get("confidence"), CONFIDENCES, "Phrase confidence must be medium or high.")

        phrase: dict = {"text": phrase_text, "confidence": confidence}
        phrase_words = _words(phrase_text)

        if "pause_before_s" in item:
            phrase["pause_before_s"] = _num(item["pause_before_s"], 0, 60,
                                            "pause_before_s must be a number from 0 to 60.")
        if "ending" in item:
            phrase["ending"] = _enum(item["ending"], ENDINGS, "ending must be rising, falling or level.")
        if "ending_st" in item:
            phrase["ending_st"] = _num(item["ending_st"], -36, 36, "ending_st must be a number from -36 to 36.")
        if "pitch" in item:
            phrase["pitch"] = _enum(item["pitch"], PITCHES, "pitch must be higher or lower.")
        if "loudness" in item:
            phrase["loudness"] = _enum(item["loudness"], LOUDNESSES, "loudness must be louder or softer.")
        if "pace" in item:
            phrase["pace"] = _enum(item["pace"], PACES, "pace must be faster or slower.")
        if "stressed" in item:
            raw_stressed = item["stressed"]
            if not isinstance(raw_stressed, list) or len(raw_stressed) > MAX_STRESSED:
                raise ValueError("stressed must be a list of at most 2 words.")
            cleaned: list[str] = []
            for word in raw_stressed:
                if not isinstance(word, str):
                    raise ValueError("stressed must be a list of at most 2 words.")
                stripped = word.strip()
                if _is_phrase_word(stripped, phrase_text, phrase_words):
                    cleaned.append(stripped)
            if cleaned:
                phrase["stressed"] = cleaned
        if "reads_as" in item:
            phrase["reads_as"] = _enum(item["reads_as"], READS_AS, "reads_as must be question.")
        if "reads_as_confidence" in item:
            rc = _enum(item["reads_as_confidence"], READS_AS_CONFIDENCES,
                       "reads_as_confidence must be low or medium.")
            if "reads_as" in phrase:
                phrase["reads_as_confidence"] = rc

        if len(phrase) <= 2:
            continue
        if not _has_contiguous(msg_words, phrase_words):
            continue
        kept.append(phrase)
    return {"phrases": kept} if kept else None


def merge(manners: list[dict | None]) -> dict | None:
    """Combine spoken-manner dicts from messages queued or answered together, in order."""
    phrases: list[dict] = []
    for item in manners:
        if not isinstance(item, dict):
            continue
        for phrase in item.get("phrases") or []:
            if isinstance(phrase, dict):
                copy = dict(phrase)
                if isinstance(copy.get("stressed"), list):
                    copy["stressed"] = list(copy["stressed"])
                phrases.append(copy)
                if len(phrases) >= MAX_PHRASES:
                    return {"phrases": phrases}
    return {"phrases": phrases} if phrases else None


def _collapse(text: str, limit: int = MAX_PHRASE_CHARS) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit - 1].rstrip() + "…"


def _semitones(value: float) -> str:
    rounded = round(float(value), 1)
    if rounded == 0:
        return "0.0 semitones"
    return f"{rounded:+.1f} semitones"


def _phrase_line(phrase: dict) -> str:
    parts: list[str] = []
    if "pause_before_s" in phrase:
        parts.append(f"after a pause of {float(phrase['pause_before_s']):.1f} s")
    ending = phrase.get("ending")
    has_st = "ending_st" in phrase
    if ending:
        verb = {"rising": "rises", "falling": "falls", "level": "stays level"}[ending]
        clause = f"the pitch {verb} at the end"
        if has_st:
            clause += f" ({_semitones(phrase['ending_st'])})"
        parts.append(clause)
    elif has_st:
        parts.append(f"pitch change at the end ({_semitones(phrase['ending_st'])})")
    if stressed := phrase.get("stressed"):
        words = [" ".join(w.split()) for w in stressed]
        if len(words) == 1:
            parts.append(f"stress on «{words[0]}»")
        else:
            parts.append(f"stress on «{words[0]}» and «{words[1]}»")
    if pitch := phrase.get("pitch"):
        parts.append(f"{pitch} pitch than usual")
    if loudness := phrase.get("loudness"):
        parts.append(f"{loudness} than usual")
    if pace := phrase.get("pace"):
        parts.append(f"{pace} than usual")
    if phrase.get("reads_as"):
        clause = "it may be a question"
        if rc := phrase.get("reads_as_confidence"):
            clause += f" ({rc} confidence)"
        parts.append(clause)
    if not parts:
        return ""
    line = f"- «{_collapse(phrase['text'])}»: {'; '.join(parts)}"
    if phrase.get("confidence") == "medium":
        line += " (measured with medium confidence)"
    return line


def lines(manner: dict | None) -> str:
    """Format a parsed spoken-manner dict as one English line per phrase, at most 4000 characters."""
    if not isinstance(manner, dict):
        return ""
    out: list[str] = []
    total = 0
    for phrase in manner.get("phrases") or []:
        if not isinstance(phrase, dict) or not isinstance(phrase.get("text"), str):
            continue
        line = _phrase_line(phrase)
        if not line:
            continue
        need = len(line) + (1 if out else 0)
        if total + need > MAX_LINES_CHARS:
            break
        out.append(line)
        total += need
    return "\n".join(out)

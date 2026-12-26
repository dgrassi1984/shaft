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
MAX_TURN_PREFIX_CHARS = 40
MAX_LINES_CHARS = 2000

ENDINGS = ("rising", "falling", "level")
PITCHES = ("higher", "lower")
LOUDNESSES = ("louder", "softer")
PACES = ("faster", "slower")
PITCH_RANGES = ("wider", "narrower")
CONFIDENCES = ("medium", "high")
READS_AS = ("question",)
READS_AS_CONFIDENCES = ("low", "medium")
NOT_COMPARED_KEYS = ("pitch", "loudness", "pace", "pauses")
NOT_COMPARED_REASONS = ("learning", "input_changed", "unmeasured")
NOT_COMPARED_ORDER = ("input_changed", "learning", "unmeasured")
NOT_COMPARED_TEXT = {
    "input_changed": "the microphone or its level changed",
    "learning": "not enough speech heard yet",
    "unmeasured": "could not be measured this time",
}
FINAL_LINE = "What is not mentioned was ordinary or could not be measured: do not read it as a flat delivery."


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


def _parse_turn(raw_turn) -> dict:
    if not isinstance(raw_turn, dict):
        raise ValueError("turn must be a JSON object.")
    turn: dict = {}
    if "pitch" in raw_turn:
        turn["pitch"] = _enum(raw_turn["pitch"], PITCHES, "turn pitch must be higher or lower.")
    if "pitch_st" in raw_turn:
        ps = _num(raw_turn["pitch_st"], -36, 36, "turn pitch_st must be a number from -36 to 36.")
        if "pitch" in turn:
            turn["pitch_st"] = ps
    if "loudness" in raw_turn:
        turn["loudness"] = _enum(raw_turn["loudness"], LOUDNESSES, "turn loudness must be louder or softer.")
    if "loudness_db" in raw_turn:
        ld = _num(raw_turn["loudness_db"], -60, 60, "turn loudness_db must be a number from -60 to 60.")
        if "loudness" in turn:
            turn["loudness_db"] = ld
    if "pace" in raw_turn:
        turn["pace"] = _enum(raw_turn["pace"], PACES, "turn pace must be faster or slower.")
    if "pace_pct" in raw_turn:
        pp = _num(raw_turn["pace_pct"], -95, 400, "turn pace_pct must be a number from -95 to 400.")
        if "pace" in turn:
            turn["pace_pct"] = pp
    if "pitch_range" in raw_turn:
        turn["pitch_range"] = _enum(raw_turn["pitch_range"], PITCH_RANGES,
                                    "turn pitch_range must be wider or narrower.")
    if "pitch_range_st" in raw_turn:
        prs = _num(raw_turn["pitch_range_st"], 0, 60, "turn pitch_range_st must be a number from 0 to 60.")
        if "pitch_range" in turn:
            turn["pitch_range_st"] = prs
    if "pitch_range_usual_st" in raw_turn:
        pru = _num(raw_turn["pitch_range_usual_st"], 0, 60,
                   "turn pitch_range_usual_st must be a number from 0 to 60.")
        if "pitch_range" in turn:
            turn["pitch_range_usual_st"] = pru
    return turn


def _parse_not_compared(raw_nc) -> dict[str, str]:
    if not isinstance(raw_nc, dict):
        raise ValueError("not_compared must be a JSON object.")
    out: dict[str, str] = {}
    for key, value in raw_nc.items():
        if key not in NOT_COMPARED_KEYS:
            continue
        out[key] = _enum(value, NOT_COMPARED_REASONS,
                         "not_compared reason must be learning, input_changed or unmeasured.")
    return out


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
        if "pause_usual_s" in item:
            pu = _num(item["pause_usual_s"], 0, 60, "pause_usual_s must be a number from 0 to 60.")
            if "pause_before_s" in phrase:
                phrase["pause_usual_s"] = pu
        if "ending" in item:
            phrase["ending"] = _enum(item["ending"], ENDINGS, "ending must be rising, falling or level.")
        if "ending_st" in item:
            phrase["ending_st"] = _num(item["ending_st"], -36, 36, "ending_st must be a number from -36 to 36.")
        if "pitch" in item:
            phrase["pitch"] = _enum(item["pitch"], PITCHES, "pitch must be higher or lower.")
        if "pitch_st" in item:
            ps = _num(item["pitch_st"], -36, 36, "pitch_st must be a number from -36 to 36.")
            if "pitch" in phrase:
                phrase["pitch_st"] = ps
        if "loudness" in item:
            phrase["loudness"] = _enum(item["loudness"], LOUDNESSES, "loudness must be louder or softer.")
        if "loudness_db" in item:
            ld = _num(item["loudness_db"], -60, 60, "loudness_db must be a number from -60 to 60.")
            if "loudness" in phrase:
                phrase["loudness_db"] = ld
        if "pace" in item:
            phrase["pace"] = _enum(item["pace"], PACES, "pace must be faster or slower.")
        if "pace_pct" in item:
            pp = _num(item["pace_pct"], -95, 400, "pace_pct must be a number from -95 to 400.")
            if "pace" in phrase:
                phrase["pace_pct"] = pp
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

    turn = _parse_turn(data["turn"]) if "turn" in data else {}
    not_compared = _parse_not_compared(data["not_compared"]) if "not_compared" in data else {}
    unmeasured = 0
    if "unmeasured" in data:
        raw_unm = data["unmeasured"]
        if isinstance(raw_unm, bool) or not isinstance(raw_unm, int) or not 0 <= raw_unm <= 1000:
            raise ValueError("unmeasured must be an integer from 0 to 1000.")
        unmeasured = raw_unm

    if not kept and not turn:
        return None
    result: dict = {"phrases": kept}
    if turn:
        result["turn"] = turn
    if not_compared:
        result["not_compared"] = not_compared
    if unmeasured:
        result["unmeasured"] = unmeasured
    return result


def _copy_phrase(phrase: dict) -> dict:
    copied = dict(phrase)
    if isinstance(copied.get("stressed"), list):
        copied["stressed"] = list(copied["stressed"])
    return copied


def _copy_part(part: dict, phrase_limit: int | None = None) -> dict:
    raw_phrases = [p for p in (part.get("phrases") or []) if isinstance(p, dict)]
    if phrase_limit is not None:
        raw_phrases = raw_phrases[:phrase_limit]
    out: dict = {"phrases": [_copy_phrase(p) for p in raw_phrases]}
    if isinstance(part.get("turn"), dict) and part["turn"]:
        out["turn"] = dict(part["turn"])
    if isinstance(part.get("not_compared"), dict) and part["not_compared"]:
        out["not_compared"] = dict(part["not_compared"])
    unm = part.get("unmeasured")
    if not isinstance(unm, bool) and isinstance(unm, int) and unm > 0:
        out["unmeasured"] = unm
    return out


def _has_part_content(part: dict) -> bool:
    return bool(part.get("phrases") or part.get("turn"))


def _has_part_meta(part: dict) -> bool:
    return bool(part.get("turn") or part.get("not_compared") or part.get("unmeasured"))


def _flatten_parts(items) -> list[dict]:
    flat: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sub = item.get("parts")
        if isinstance(sub, list) and sub:
            flat.extend(_flatten_parts(sub))
            continue
        part = _copy_part(item)
        if _has_part_content(part):
            flat.append(part)
    return flat


def merge(manners: list[dict | None]) -> dict | None:
    """Combine spoken-manner dicts from messages queued or answered together, in order."""
    raw_parts = _flatten_parts(manners)
    if not raw_parts:
        return None
    if len(raw_parts) == 1:
        only = _copy_part(raw_parts[0], phrase_limit=MAX_PHRASES)
        return only if _has_part_content(only) else None
    if not any(_has_part_meta(p) for p in raw_parts):
        phrases: list[dict] = []
        for p in raw_parts:
            for phrase in p["phrases"]:
                phrases.append(_copy_phrase(phrase))
                if len(phrases) >= MAX_PHRASES:
                    return {"phrases": phrases}
        return {"phrases": phrases} if phrases else None
    all_phrases: list[dict] = []
    parts: list[dict] = []
    for p in raw_parts:
        if len(parts) >= MAX_PHRASES:
            break
        remaining = MAX_PHRASES - len(all_phrases)
        capped = _copy_part(p, phrase_limit=remaining)
        if not _has_part_content(capped):
            continue
        all_phrases.extend(_copy_phrase(ph) for ph in capped["phrases"])
        parts.append(capped)
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return {"phrases": all_phrases, "parts": parts}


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


def _join_names(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _turn_line(turn: dict, *, prefix: str = "") -> str:
    if not isinstance(turn, dict):
        return ""
    parts: list[str] = []
    if pace := turn.get("pace"):
        if "pace_pct" in turn:
            parts.append(f"{abs(float(turn['pace_pct'])):.0f}% {pace} than usual")
        else:
            parts.append(f"{pace} than usual")
    if pitch := turn.get("pitch"):
        if "pitch_st" in turn:
            parts.append(f"pitch {abs(float(turn['pitch_st'])):.1f} semitones {pitch} than usual")
        else:
            parts.append(f"{pitch} pitch than usual")
    if loudness := turn.get("loudness"):
        if "loudness_db" in turn:
            parts.append(f"{abs(float(turn['loudness_db'])):.0f} dB {loudness} than usual")
        else:
            parts.append(f"{loudness} than usual")
    if pr := turn.get("pitch_range"):
        clause = f"{pr} pitch range than usual"
        has_st = "pitch_range_st" in turn
        has_usual = "pitch_range_usual_st" in turn
        if has_st and has_usual:
            clause += (f" ({float(turn['pitch_range_st']):.1f} semitones, "
                       f"usually {float(turn['pitch_range_usual_st']):.1f})")
        elif has_st:
            clause += f" ({float(turn['pitch_range_st']):.1f} semitones)"
        elif has_usual:
            clause += f" (usually {float(turn['pitch_range_usual_st']):.1f} semitones)"
        parts.append(clause)
    if not parts:
        return ""
    label = f"Whole message starting «{prefix}»" if prefix else "Whole message"
    return f"- {label}: {'; '.join(parts)}"


def _phrase_line(phrase: dict) -> str:
    parts: list[str] = []
    if "pause_before_s" in phrase:
        clause = f"after a pause of {float(phrase['pause_before_s']):.1f} s"
        if "pause_usual_s" in phrase:
            clause += f" (usually {float(phrase['pause_usual_s']):.1f} s)"
        parts.append(clause)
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
        if "pitch_st" in phrase:
            parts.append(f"{abs(float(phrase['pitch_st'])):.1f} semitones {pitch} pitch than usual")
        else:
            parts.append(f"{pitch} pitch than usual")
    if loudness := phrase.get("loudness"):
        if "loudness_db" in phrase:
            parts.append(f"{abs(float(phrase['loudness_db'])):.0f} dB {loudness} than usual")
        else:
            parts.append(f"{loudness} than usual")
    if pace := phrase.get("pace"):
        if "pace_pct" in phrase:
            parts.append(f"{abs(float(phrase['pace_pct'])):.0f}% {pace} than usual")
        else:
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


def _is_low_priority_phrase(phrase: dict) -> bool:
    if phrase.get("ending") not in ("falling", "level"):
        return False
    if "?" in phrase.get("text", ""):
        return False
    if any(k in phrase for k in ("pause_before_s", "pitch", "loudness", "pace", "reads_as")):
        return False
    if phrase.get("stressed"):
        return False
    return True


def _not_compared_line(not_compared, phrases: list[dict]) -> str:
    if not isinstance(not_compared, dict) or not not_compared:
        return ""
    has_bare_pause = any(
        isinstance(p, dict) and "pause_before_s" in p and "pause_usual_s" not in p
        for p in phrases
    )
    by_reason: dict[str, list[str]] = {}
    for cue in NOT_COMPARED_KEYS:
        reason = not_compared.get(cue)
        if reason not in NOT_COMPARED_TEXT:
            continue
        if cue == "pauses" and not has_bare_pause:
            continue
        by_reason.setdefault(reason, []).append(cue)
    if not by_reason:
        return ""
    groups = [
        f"{_join_names(by_reason[r])} ({NOT_COMPARED_TEXT[r]})"
        for r in NOT_COMPARED_ORDER if r in by_reason
    ]
    return f"- Not compared with their usual voice: {', '.join(groups)}"


def _unmeasured_line(unmeasured) -> str:
    if isinstance(unmeasured, bool) or not isinstance(unmeasured, int) or unmeasured <= 0:
        return ""
    noun = "part" if unmeasured == 1 else "parts"
    return f"- {unmeasured} other {noun} could not be measured (noise or another sound)"


def _render_parts(parts: list[dict], dropped_phrases: int) -> str:
    out: list[str] = []
    for part in parts:
        if part["turn"]:
            out.append(part["turn"])
        for line, _low in part["phrases"]:
            out.append(line)
        if part["not_compared"]:
            out.append(part["not_compared"])
        if part["unmeasured"]:
            out.append(part["unmeasured"])
    if dropped_phrases:
        noun = "phrase" if dropped_phrases == 1 else "phrases"
        out.append(f"- {dropped_phrases} more {noun} left out")
    if not out:
        return ""
    out.append(FINAL_LINE)
    return "\n".join(out)


def lines(manner: dict | None) -> str:
    """Format a parsed spoken-manner dict as English lines, at most 2000 characters."""
    if not isinstance(manner, dict):
        return ""
    raw_parts = manner.get("parts")
    if isinstance(raw_parts, list) and raw_parts:
        source = [p for p in raw_parts if isinstance(p, dict)]
        merged = True
    else:
        source = [manner]
        merged = False

    rendered: list[dict] = []
    for part in source:
        raw_phrases = [p for p in (part.get("phrases") or [])
                       if isinstance(p, dict) and isinstance(p.get("text"), str)]
        prefix = ""
        if merged:
            for ph in raw_phrases:
                prefix = _collapse(ph["text"], MAX_TURN_PREFIX_CHARS)
                if prefix:
                    break
        turn_line = _turn_line(part.get("turn"), prefix=prefix) if part.get("turn") else ""
        phrase_entries: list[tuple[str, bool]] = []
        for ph in raw_phrases:
            line = _phrase_line(ph)
            if line:
                phrase_entries.append((line, _is_low_priority_phrase(ph)))
        nc_line = _not_compared_line(part.get("not_compared"), raw_phrases)
        unm_line = _unmeasured_line(part.get("unmeasured"))
        if turn_line or phrase_entries or nc_line or unm_line:
            rendered.append({
                "turn": turn_line,
                "phrases": phrase_entries,
                "not_compared": nc_line,
                "unmeasured": unm_line,
            })

    if not rendered:
        return ""

    dropped = 0
    text = _render_parts(rendered, dropped)
    if len(text) <= MAX_LINES_CHARS:
        return text

    for part in rendered:
        original = list(part["phrases"])
        keep: list[tuple[str, bool]] = []
        for idx, entry in enumerate(original):
            if entry[1]:
                dropped += 1
                part["phrases"] = keep + original[idx + 1:]
                text = _render_parts(rendered, dropped)
                if len(text) <= MAX_LINES_CHARS:
                    return text
            else:
                keep.append(entry)
        part["phrases"] = keep

    for part in rendered:
        while part["phrases"]:
            part["phrases"].pop(0)
            dropped += 1
            text = _render_parts(rendered, dropped)
            if len(text) <= MAX_LINES_CHARS:
                return text

    while rendered and len(text) > MAX_LINES_CHARS:
        rendered.pop(0)
        text = _render_parts(rendered, dropped)

    return text

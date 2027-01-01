"""Device-reported voices, assignments and operator decisions on instance proposals."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from . import core, speech, tones

LANGUAGES = ("en", "it")
MIN_SPEED = 0.5
MAX_SPEED = 2.0
DEFAULT_SPEED = 1.0
SELF_SETTINGS = {
    "voice_speed": f"A number from {MIN_SPEED} to {MAX_SPEED}.",
    "voice_en": "An English voice identifier from list_voices.",
    "voice_it": "An Italian voice identifier from list_voices.",
    "voice_emotion": "on or off: whether a sentence can be said in a tone, with a voice marked emotion.",
}


class Refused(ValueError):
    pass


def _now():
    return datetime.now().astimezone().isoformat()


def _read():
    try:
        data = json.loads((core.SUP_DIR / "voices.json").read_text())
    except FileNotFoundError:
        return {"platforms": {}, "assignments": {}, "proposals": {}, "speeds": {}, "emotion": {}, "hears_manner": {}}
    data.setdefault("speeds", {})
    data.setdefault("emotion", {})
    data.setdefault("hears_manner", {})
    return data


def _save(data):
    # Same lock + temporary file + replace pattern as core._update_tool_settings.
    path = core.SUP_DIR / "voices.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".voices-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _language(language):
    if language not in LANGUAGES:
        raise Refused(f"unknown language {language!r}; expected en or it")


def report(platform: str, voices: list[dict]) -> None:
    if platform not in ("ios", "macos"):
        raise Refused(f"unknown platform {platform!r}; expected ios or macos")
    if not isinstance(voices, list):
        raise Refused("voices must be a list")
    for voice in voices:
        if not isinstance(voice, dict):
            raise Refused("each voice must be an object")
        for field in ("identifier", "name", "language"):
            if not isinstance(voice.get(field), str) or not voice[field].strip():
                raise Refused(f"voice {field} must be a non-empty string")
        if voice["identifier"].startswith("server:"):
            raise Refused("Server voice identifiers are reserved for the server.")
        if not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", voice["language"]):
            raise Refused(f"invalid voice language {voice['language']!r}")
        if voice.get("quality") not in ("default", "enhanced", "premium"):
            raise Refused(f"invalid voice quality {voice.get('quality')!r}")
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        data["platforms"][platform] = {"voices": voices, "reported": _now()}
        _save(data)


def _available(data, language):
    if language is not None:
        _language(language)
    platforms = {platform: [v for v in row["voices"] if not v["identifier"].startswith("server:")]
                 for platform, row in data["platforms"].items() if platform != "server"}
    if server := speech.available():
        platforms["server"] = server
    return {platform: [v for v in rows
                       if language is None or v["language"].split("-")[0].lower() == language]
            for platform, rows in platforms.items()}


def available(language: str | None = None) -> dict[str, list[dict]]:
    return _available(_read(), language)


def get(name: str) -> dict[str, dict | None]:
    held = _read()["assignments"].get(name, {})
    return {language: held.get(language) for language in LANGUAGES}


def _choice(data, name, language, identifier):
    _language(language)
    voice = next((v for rows in _available(data, None).values() for v in rows
                  if v["identifier"] == identifier), None)
    if voice is None:
        raise Refused(f"identifier {identifier!r} is not in any reported voice list")
    if voice["language"].split("-")[0].lower() != language:
        raise Refused(f"identifier {identifier!r} speaks {voice['language']}, not {language}")
    for owner, held in data["assignments"].items():
        if owner != name and held.get(language, {}).get("identifier") == identifier:
            raise Refused(f"identifier {identifier!r} is taken by instance {owner} for language {language}")
    return voice


def _assign(data, name, language, identifier, by):
    if by not in ("operator", "instance"):
        raise Refused(f"unknown assignment author {by!r}; expected operator or instance")
    voice = _choice(data, name, language, identifier)
    row = {"identifier": identifier, "name": voice["name"], "by": by, "ts": _now()}
    data["assignments"].setdefault(name, {})[language] = row
    return row


def assign(name: str, language: str, identifier: str, by: str) -> dict:
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        row = _assign(data, name, language, identifier, by)
        _save(data)
    return row


def clear(name: str, language: str) -> None:
    _language(language)
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        data["assignments"].get(name, {}).pop(language, None)
        _save(data)


def speed(name: str) -> float:
    return float(_read().get("speeds", {}).get(name, DEFAULT_SPEED))


def _rounded_speed(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Refused(f"speed must be a number between {MIN_SPEED} and {MAX_SPEED}")
    if not MIN_SPEED <= value <= MAX_SPEED:
        raise Refused(f"speed {value} is outside {MIN_SPEED}..{MAX_SPEED}")
    return round(float(value), 2)


def _store_speed(data, name, rounded):
    speeds = data["speeds"]
    if rounded == DEFAULT_SPEED:
        speeds.pop(name, None)
    else:
        speeds[name] = rounded


def set_speed(name: str, value) -> float:
    rounded = _rounded_speed(value)
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        _store_speed(data, name, rounded)
        _save(data)
    return rounded


def _store_emotion(data, name, on):
    if not isinstance(on, bool):
        raise Refused("emotion must be true or false")
    if on:
        data["emotion"].pop(name, None)
    else:
        data["emotion"][name] = False


def set_emotion(name: str, on: bool) -> None:
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        _store_emotion(data, name, on)
        _save(data)


def emotion(name: str) -> dict:
    """`on`: the operator's switch. `available`: a voice assigned to the instance can say a sentence in a tone."""
    data = _read()
    return {"on": data["emotion"].get(name, True),
            "available": any(speech.emotional(row["identifier"]) for row in data["assignments"].get(name, {}).values())}


def _store_hears_manner(data, name, on):
    if not isinstance(on, bool):
        raise Refused("hears_manner must be true or false")
    if on:
        data["hears_manner"].pop(name, None)
    else:
        data["hears_manner"][name] = False


def set_hears_manner(name: str, on: bool) -> None:
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        _store_hears_manner(data, name, on)
        _save(data)


def hears_manner(name: str) -> bool:
    """The operator's switch: whether spoken-manner notes reach this instance. Default on."""
    return _read()["hears_manner"].get(name, True)


def tones_wanted(name: str) -> bool:
    return all(emotion(name).values())


def said_as(identifier: str, sentence: str) -> tones.Said | None:
    """How the instance speaking with this voice says the sentence; None when it speaks without emotion, or for a voice
    no instance has. One voice is one instance's per language."""
    data = _read()
    owner = next((name for name, held in data["assignments"].items()
                  if any(row["identifier"] == identifier for row in held.values())), None)
    return tones.of(owner, sentence) if owner and data["emotion"].get(owner, True) else None


def _setting_value(data, name, setting):
    if setting == "voice_emotion":
        return "on" if data["emotion"].get(name, True) else "off"
    if setting == "voice_speed":
        return float(data["speeds"].get(name, DEFAULT_SPEED))
    row = data["assignments"].get(name, {}).get(setting.removeprefix("voice_"))
    return {"identifier": row["identifier"], "name": row["name"]} if row else None


def self_settings(name: str) -> dict:
    data = _read()
    return {setting: {"value": _setting_value(data, name, setting), "allowed": allowed}
            for setting, allowed in SELF_SETTINGS.items()}


def _change_self_setting(data, name, setting, value):
    if not isinstance(setting, str) or setting not in SELF_SETTINGS:
        raise Refused(f"setting must be one of {', '.join(SELF_SETTINGS)}")
    before = _setting_value(data, name, setting)
    if setting == "voice_speed":
        try:
            rounded = _rounded_speed(float(value) if isinstance(value, str) else value)
        except (ValueError, OverflowError):
            raise Refused(f"voice_speed must be a number in {MIN_SPEED}..{MAX_SPEED}. Current value: {before}.") from None
        _store_speed(data, name, rounded)
    elif setting == "voice_emotion":
        if value not in ("on", "off"):
            raise Refused(f"voice_emotion is on or off. Current value: {before}.")
        _store_emotion(data, name, value == "on")
    else:
        if not isinstance(value, str):
            raise Refused(f"{setting} requires a voice identifier from list_voices")
        # Use the same assignment as assign(), in this transaction with the before value.
        _assign(data, name, setting.removeprefix("voice_"), value, by="instance")
    return {"setting": setting, "before": before, "after": _setting_value(data, name, setting),
            "message": "Confirm the change to the operator in one short sentence."}


def change_self_setting(name: str, setting: str, value, *, simulate: bool = False) -> dict:
    if simulate:
        return _change_self_setting(_read(), name, setting, value)
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        answer = _change_self_setting(data, name, setting, value)
        _save(data)
        core.log(f"{name}: {setting} {answer['before']!r} -> {answer['after']!r}")
    return answer


def _proposal(data, name, language, identifier, why):
    voice = _choice(data, name, language, identifier)
    return {"id": uuid.uuid4().hex, "language": language, "identifier": identifier, "name": voice["name"],
            "why": why, "ts": _now(), "state": "open"}


def propose(name: str, language: str, identifier: str, why: str) -> dict:
    from . import action_ticket
    action_ticket.check_hidden(why, "why", refused=Refused)
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        row = _proposal(data, name, language, identifier, why)
        data["proposals"][name] = [p for p in data["proposals"].get(name, [])
                                   if p["language"] != language or p["state"] != "open"] + [row]
        _save(data)
    return row


def proposals(name: str) -> list[dict]:
    return _read()["proposals"].get(name, [])


def decide(name: str, pid: str, accept: bool, reason: str = "") -> dict:
    from . import messages
    with core.config_lock(core.SUP_DIR / "voices.json"):
        data = _read()
        row = next((p for p in data["proposals"].get(name, []) if p["id"] == pid), None)
        if row is None:
            raise Refused(f"unknown voice proposal {pid!r} for instance {name}")
        if row["state"] != "open":
            raise Refused(f"voice proposal {pid!r} is already {row['state']}")
        if accept:
            _assign(data, name, row["language"], row["identifier"], "instance")
        row.update(state="accepted" if accept else "rejected", reason=reason, decided_at=_now())
        _save(data)
    # Match calendar_proposals._outcome: deliver after unlocking; failure cannot undo the decision.
    try:
        messages.deliver_background(name, f"Voice proposal {pid} {row['state']}: {row['name']} "
                                    f"({row['identifier']}) for {row['language']}.\n{reason}", shown="voice approval", settled=True)
    except Exception as e:
        core.log(f"voice proposal {pid}: outcome not delivered to {name}: {e}")
    return row


def _for_instance(name, language):
    data = _read()
    result = _available(data, language)
    for rows in result.values():
        for voice in rows:
            lang = language or voice["language"].split("-")[0].lower()
            owner = next((owner for owner, held in data["assignments"].items()
                          if held.get(lang, {}).get("identifier") == voice["identifier"]), None)
            voice.update(current=owner == name, taken_by=owner if owner != name else None)
    return result

"""Better dictation: a clip the apps dictated is transcribed again here, by Listen's Whisper on this Mac, with the
operator's own words as hints (POST /app/v1/transcribe). The apps show Apple's on-device text while he speaks and put
this one in its place when it comes back; nothing leaves this Mac, and neither the audio nor the text is kept or logged
(only the clip's length and how sure the model was of it, in supervisor.log). A clip the model mostly failed on is
refused, so the app keeps Apple's text rather than invented words. An app that sends the same clip again has no other
text of it (the Apple Watch, or a field where Apple heard nothing): it is given the likeliest words, and a spoken message
made of them tells the instance that they are unsure (`was_unsure`).

One refiner process (dictate_worker.py, `.venv-listen`'s Python) is started on the first clip and kept while clips
come; it ends by itself after a quiet while. Clips take turns: a dictation is a few seconds of audio.
"""
from __future__ import annotations

import hashlib
import io
import json
import secrets
import subprocess
import tempfile
import threading
import time
import wave
from collections import deque
from pathlib import Path

from .core import PROJECT, knob, log

MAX_SECONDS = 120
TIMEOUT_S, _ = knob(
    "SHAFT_DICTATION_TIMEOUT_S", "60", lambda v: max(5, int(v)), "seconds a dictated clip may take to be transcribed "
    "again on this Mac (the first one loads the model) before the app keeps its own text",
    group="Meetings", services=("web",))
LANGUAGES = {"it": "it", "en": "en"}
MOSTLY = 0.5        # the share of a clip the model may fail on before its text is refused
AGAIN_S = 600       # how long a refused clip, and unsure words given all the same, are remembered (in memory only)
_memory = threading.Lock()
_refused: deque[tuple[float, str, int, str]] = deque(maxlen=128)   # when, instance, the sound's bytes and digest
_unsure: deque[dict] = deque(maxlen=128)                           # {"at", "instance", "text", "mid"}

NOT_SET_UP = "Dictation is refined by Listen's speech model, and Listen is not set up on this Mac (shaft listen on)."


class Refused(ValueError):
    """A clip that cannot be transcribed here: the app keeps its own text."""


class _Refiner:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None

    def python(self) -> Path:
        path = PROJECT / ".venv-listen" / "bin" / "python"
        if not path.is_file():
            raise Refused(NOT_SET_UP)
        return path

    def ask(self, request: dict) -> dict:
        with self.lock:                          # clips take turns: one model, one process
            for attempt in (1, 2):               # a process that ended while idle is started again once
                if self.proc is None or self.proc.poll() is not None:
                    self.proc = subprocess.Popen(
                        [str(self.python()), "-E", "-s", "-m", "supervisor.dictate_worker"], cwd=PROJECT,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                try:
                    self.proc.stdin.write(json.dumps(request) + "\n")
                    self.proc.stdin.flush()
                    line = _readline(self.proc, TIMEOUT_S)
                except (BrokenPipeError, OSError):
                    line = ""
                if line:
                    return json.loads(line)
                self.stop()
                if attempt == 2:
                    raise Refused("The speech model did not answer in time.")
        raise AssertionError("unreachable")

    def stop(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            self.proc = None


def _readline(proc: subprocess.Popen, timeout: float) -> str:
    """One line from the process, or "" when it ended or took longer than `timeout`."""
    out: list[str] = []
    reader = threading.Thread(target=lambda: out.append(proc.stdout.readline()), daemon=True)
    reader.start()
    reader.join(timeout)
    return out[0] if out else ""


_refiner = _Refiner()


def hints(instance: str = "") -> str:
    """The words Whisper is prompted with: Listen's vocabulary, the people it knows by voice and the instances' names
    (the one dictated to last, so it is kept when the hints are cut)."""
    from . import listen_worker
    from .core import instance_names
    names = [n for n in instance_names() if n != instance] + ([instance] if instance else [])
    return listen_worker.hints(people=[n.capitalize() for n in names])


def check_clip(data: bytes) -> None:
    """A clip is 16 kHz mono 16-bit WAV, at most MAX_SECONDS: what the apps record. Anything else is refused."""
    try:
        with wave.open(io.BytesIO(data)) as clip:
            ok = (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) == (1, 2, 16000)
            seconds = clip.getnframes() / 16000
    except (wave.Error, EOFError):
        raise Refused("The clip is not a WAV file.") from None
    if not ok:
        raise Refused("The clip must be 16 kHz mono 16-bit WAV.")
    if not 0.2 <= seconds <= MAX_SECONDS:
        raise Refused(f"The clip must last between 0.2 and {MAX_SECONDS} seconds.")


def warm() -> None:
    """Load the model now (a dictation just began), so its clip is answered in a fraction of a second, not after the
    four seconds a cold load takes. Runs in the background; a failure only means the clip waits for the load."""
    def run():
        try:
            _refiner.ask({"id": secrets.token_hex(8), "warm": True})
        except (Refused, OSError, ValueError) as e:
            log(f"dictation: warm-up did not run ({e})")
    threading.Thread(target=run, daemon=True).start()


def _sound(data: bytes) -> bytes:
    with wave.open(io.BytesIO(data)) as clip:
        return clip.readframes(clip.getnframes())


def _sent_again(sound: bytes, instance: str) -> bool:
    """Whether this sound was refused a moment ago. The Watch may add what was said since, so it may be longer now."""
    since = time.monotonic() - AGAIN_S
    with _memory:
        return any(at > since and who == instance and size <= len(sound)
                   and hashlib.sha256(sound[:size]).hexdigest() == digest for at, who, size, digest in _refused)


def was_unsure(instance: str, text: str, mid: str) -> bool:
    """Whether the spoken message `mid` is made of words given though the model was unsure of them. The first message
    with these words takes them, so the same words said later are not marked; sent again, it is still marked."""
    since, words = time.monotonic() - AGAIN_S, " ".join(text.split())
    with _memory:
        for row in _unsure:
            if row["at"] > since and (row["instance"], row["text"]) == (instance, words) and row["mid"] in ("", mid):
                row["mid"] = mid
                return True
    return False


def transcribe(data: bytes, language: str, instance: str = "") -> str:
    """The clip's text as Whisper hears it here, in `language` (it or en). Raises Refused."""
    if language not in LANGUAGES:
        raise Refused("language is it or en.")
    check_clip(data)
    with tempfile.TemporaryDirectory(prefix="shaft-dictation-") as folder:
        wav = Path(folder) / "clip.wav"
        wav.write_bytes(data)
        answer = _refiner.ask({"id": secrets.token_hex(8), "wav": str(wav), "language": LANGUAGES[language],
                               "prompt": hints(instance)})
    if "error" in answer:
        log(f"dictation: the speech model failed on a clip ({answer['error']})")
        raise Refused("The speech model could not transcribe the clip.")
    check = answer.get("check") or {}
    log(f"dictation: {check.get('seconds')} s in {language}, logprob {check.get('logprob')}, failed on "
        f"{check.get('failed')} of it, {'with' if check.get('hints') else 'without'} the hints")
    text = answer.get("text", "")
    if check.get("failed", 0) > MOSTLY:
        sound = _sound(data)
        if not text or not _sent_again(sound, instance):
            with _memory:
                _refused.append((time.monotonic(), instance, len(sound), hashlib.sha256(sound).hexdigest()))
            raise Refused("The speech model was not sure of the clip's words.")
        log("dictation: the clip came again, so its unsure words are given")
        with _memory:
            _unsure.append({"at": time.monotonic(), "instance": instance, "text": " ".join(text.split()), "mid": ""})
    return text

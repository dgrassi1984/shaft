"""The dictation refiner: Listen's own Whisper (listen_worker.ASR) kept loaded for short dictated clips.

Run by dictation.py with `.venv-listen`'s Python, one process at a time: one JSON request per line on stdin
({"id", "wav", "language", "prompt"}), one JSON answer per line on stdout ({"id", "text", "check"} or {"id", "error"}). The model
is loaded on the first request and kept while requests come; the process ends when stdin closes or after IDLE_S without
one, so the gigabyte and a half it holds is given back. The language is always given: Whisper left to detect it turns
an Italian sentence with English words into English (bake-off notes, 2026-12-14). Text and audio are never logged.

Whisper's own answer to words it is unsure of is to draw them again at random (temperatures 0.2 to 1.0), which invents
words, and the hints make it unsure more often. A clip is never decoded that way here: when the pass with the hints
fails where they count (the first window), the clip is decoded once more without them, and the pass that is sure of
more of the clip is kept. An answer also carries "check": numbers on how sure the model was ({"seconds", "logprob", "failed", "hints"}).
"""
from __future__ import annotations

import json
import select
import sys
import time

IDLE_S = 600
LOGPROB_FLOOR = -1.0        # Whisper's own thresholds for a window it got wrong
COMPRESSION_CEILING = 2.4
NO_SPEECH = 0.6


def _failed(segment: dict) -> bool:
    """Whether this segment's words are not to be trusted: they repeat themselves, or Whisper was unsure of them and
    does not take the window for silence."""
    if segment["compression_ratio"] > COMPRESSION_CEILING:
        return True
    return segment["avg_logprob"] < LOGPROB_FLOOR and segment["no_speech_prob"] <= NO_SPEECH


def _span(segment: dict) -> float:
    return max(0.01, segment["end"] - segment["start"])


def _sure(result: dict) -> float:
    """The seconds of speech with words to be trusted: a pass that drops speech as silence gains nothing by it."""
    return sum(_span(s) for s in result["segments"] if s["text"].strip() and not _failed(s))


def _check(result: dict, seconds: float, hints: bool) -> dict:
    """How sure the model was of `result`: the mean log probability and the share of the text's time that failed."""
    segments = result["segments"]
    spans = [_span(s) for s in segments]
    total = sum(spans)
    return {"seconds": round(seconds, 1), "hints": hints,
            "logprob": round(sum(s["avg_logprob"] * d for s, d in zip(segments, spans)) / total, 2) if segments else 0.0,
            "failed": round(sum(d for s, d in zip(segments, spans) if _failed(s)) / total, 2) if segments else 0.0}


def one_pass(samples, language: str, prompt: str | None) -> dict:
    """Whisper once over the clip, its likeliest words only (temperature 0: no random retries)."""
    import mlx_whisper
    from .listen_worker import ASR
    return mlx_whisper.transcribe(samples, path_or_hf_repo=ASR, language=language, initial_prompt=prompt, verbose=None,
                                  temperature=0.0, condition_on_previous_text=False)


def decode(run, prompt: str, seconds: float) -> dict:
    """The clip's {"text", "check"}. `run(prompt)` is one pass of the model at temperature 0."""
    result = run(prompt or None)
    check = _check(result, seconds, bool(prompt))
    if prompt and any(_failed(s) for s in result["segments"] if s["seek"] == 0):    # later windows never see the hints
        plain = run(None)
        if _sure(plain) > _sure(result):
            result, check = plain, _check(plain, seconds, False)
    return {"text": result["text"].strip(), "check": check}


def main() -> int:
    from .listen_worker import ASR, CACHE_BYTES
    loaded = False
    last = time.monotonic()
    while True:
        ready, _, _ = select.select([sys.stdin], [], [], 5)
        if not ready:
            if time.monotonic() - last > IDLE_S:
                return 0
            continue
        line = sys.stdin.readline()
        if not line:
            return 0
        last = time.monotonic()
        request = {}
        try:
            request = json.loads(line)
            import mlx_whisper
            if not loaded:
                import mlx.core as mx
                mx.set_cache_limit(CACHE_BYTES)
                loaded = True
            if request.get("warm"):              # dictation began: load the model now, while the operator speaks
                import numpy
                mlx_whisper.transcribe(numpy.zeros(16000, dtype="float32"), path_or_hf_repo=ASR, language="en",
                                       verbose=None)
                sys.stdout.write(json.dumps({"id": request.get("id"), "warm": True}) + "\n")
                sys.stdout.flush()
                continue
            import soundfile
            samples, _ = soundfile.read(request["wav"], dtype="float32")
            answer = {"id": request.get("id"),
                      **decode(lambda prompt: one_pass(samples, request["language"], prompt),
                               request.get("prompt") or "", len(samples) / 16000)}
        except Exception as error:  # noqa: BLE001 -- one bad clip answers with its error; the next one still runs
            answer = {"id": request.get("id"), "error": f"{type(error).__name__}"}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(main())

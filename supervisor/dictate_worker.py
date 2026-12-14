"""The dictation refiner: Listen's own Whisper (listen_worker.ASR) kept loaded for short dictated clips.

Run by dictation.py with `.venv-listen`'s Python, one process at a time: one JSON request per line on stdin
({"id", "wav", "language", "prompt"}), one JSON answer per line on stdout ({"id", "text"} or {"id", "error"}). The model
is loaded on the first request and kept while requests come; the process ends when stdin closes or after IDLE_S without
one, so the gigabyte and a half it holds is given back. The language is always given: Whisper left to detect it turns
an Italian sentence with English words into English (bake-off notes, 2026-12-14). Text and audio are never logged.
"""
from __future__ import annotations

import json
import select
import sys
import time

IDLE_S = 600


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
            result = mlx_whisper.transcribe(samples, path_or_hf_repo=ASR, language=request["language"],
                                            initial_prompt=request.get("prompt") or None, verbose=None,
                                            condition_on_previous_text=False)
            answer = {"id": request.get("id"), "text": result["text"].strip()}
        except Exception as error:  # noqa: BLE001 -- one bad clip answers with its error; the next one still runs
            answer = {"id": request.get("id"), "error": f"{type(error).__name__}"}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(main())

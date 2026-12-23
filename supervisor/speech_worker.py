"""Pocket worker protocol, and stdin lifetime for the official ZONOS MLX server."""
from __future__ import annotations

import json
import os
import queue
import runpy
import sys
import threading
import time


ENGLISH_MODEL = "english_2026-10"
ENGLISH_WAIT_S = 5


def _watch_parent(requests=None):
    """Read cancel while the model is working. EOF also stops a worker whose parent was killed."""
    stop = None
    try:
        for line in sys.stdin.buffer:
            if requests is None:
                continue
            data = json.loads(line)
            if data.get("cancel"):
                if stop is not None:
                    stop.set()
            else:
                stop = threading.Event()
                requests.put((data, stop))
    finally:                     # also on a line cut short by the service's end
        os._exit(0)


def _pocket():
    # Keep C and Python library output away from the protocol, including during imports and model load.
    with os.fdopen(os.dup(1), "wb") as out:
        os.dup2(2, 1)
        from .speech import FRAME, SegmentPause, prepare, respell, segments

        def send(kind, data=b""):
            out.write(FRAME.pack(kind, len(data)))
            out.write(data)
            out.flush()

        requests = queue.Queue()
        threading.Thread(target=_watch_parent, args=(requests,), daemon=True).start()
        try:
            from pocket_tts import TTSModel

            model = TTSModel.load_model(language="italian_24l")
        except Exception:
            send(b"X")
            return

        try:
            from zyphra_textnorm import Normalizer

            normalizer = Normalizer()
        except Exception:
            normalizer = None
        send(b"R", model.sample_rate.to_bytes(4, "big"))
        states = {}
        english = {}                 # "model" once loaded; it stays empty when the model is not on this Mac
        english_states = {}
        loader = []

        def load_english():
            try:
                candidate = TTSModel.load_model(language=ENGLISH_MODEL)
                if candidate.sample_rate == model.sample_rate:
                    english["model"] = candidate
            except Exception:
                pass

        def start_loader():
            loader.append(threading.Thread(target=load_english, daemon=True))
            loader[0].start()

        def english_ready(voice, stop):
            """The English model can say it. On a busy Mac a load can outlast the service's patience: no longer wait."""
            if not loader:
                start_loader()
            deadline = time.monotonic() + ENGLISH_WAIT_S
            while loader[0].is_alive() and not stop.is_set() and time.monotonic() < deadline:
                loader[0].join(0.1)                  # in slices: a cancel is answered within a second
            if english.get("model") and voice not in english_states:
                try:
                    english_states[voice] = english["model"].get_state_for_audio_prompt(voice)
                except Exception:                    # a partial download can lack the voice
                    english.clear()
            return "model" in english

        while True:
            data, stop = requests.get()
            try:
                voice = data["voice"]
                parts = segments(data["text"])
                if any(lang == "en" for lang, _ in parts) and not english_ready(voice, stop):
                    parts = [("it", data["text"])]      # in one breath, as the Italian model says it
                for i, (lang, text) in enumerate(parts):
                    if not any(char.isalnum() for char in text):
                        continue
                    active, cache = (english["model"], english_states) if lang == "en" else (model, states)
                    if stop.is_set():
                        break
                    if lang == "it":
                        text = prepare(text)
                    if normalizer is not None:
                        try:
                            text = normalizer.normalize(text, lang)
                        except Exception:
                            pass
                    if lang == "it":
                        text = respell(text, "pocket")
                    if voice not in cache:
                        cache[voice] = active.get_state_for_audio_prompt(voice)
                    if stop.is_set():
                        break
                    pause = SegmentPause(active.sample_rate, i == 0, i == len(parts) - 1)
                    for chunk in active.generate_audio_stream(cache[voice], text, stop=stop):
                        if not stop.is_set():
                            pcm = (chunk.numpy().clip(-1, 1) * 32767).astype("<i2").tobytes()
                            for pcm in pause.feed(pcm):
                                if stop.is_set():
                                    break
                                send(b"A", pcm)
                    for pcm in pause.finish():
                        if stop.is_set():
                            break
                        send(b"A", pcm)
                send(b"E")
                if not loader:                       # ready before the first English sentence
                    start_loader()
            except Exception:
                send(b"X")
                return


def _setup():
    from pocket_tts import TTSModel
    from zyphra_textnorm import Normalizer

    from .speech import POCKET_VOICES

    model = TTSModel.load_model(language="italian_24l")
    giovanni = model.get_state_for_audio_prompt(POCKET_VOICES[0])
    for voice in POCKET_VOICES[1:]:
        model.get_state_for_audio_prompt(voice)
    text = Normalizer().normalize("Ciao.", "it")
    if not sum(chunk.numel() for chunk in model.generate_audio_stream(giovanni, text)):
        raise RuntimeError("The Pocket setup check returned no audio.")
    del model, giovanni
    try:
        model = TTSModel.load_model(language=ENGLISH_MODEL)
        for voice in POCKET_VOICES:
            model.get_state_for_audio_prompt(voice)
    except Exception:
        print("Pocket English model or voices could not be downloaded. Italian speech is available.", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--setup"]:
        _setup()
    elif sys.argv[1:2] == ["--zonos"]:
        del sys.argv[1]
        sys.path.pop(0)          # run as a file, this folder's calendar.py would stand for Python's own
        threading.Thread(target=_watch_parent, daemon=True).start()
        runpy.run_module("zonos3_mlx", run_name="__main__", alter_sys=True)
    else:
        _pocket()

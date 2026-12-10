"""Pocket worker protocol, and stdin lifetime for the official ZONOS MLX server."""
from __future__ import annotations

import json
import os
import queue
import runpy
import sys
import threading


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
        from .speech import FRAME, prepare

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
        while True:
            data, stop = requests.get()
            try:
                voice = data["voice"]
                text = prepare(data["text"])
                if normalizer is not None:
                    try:
                        text = normalizer.normalize(text, "it")
                    except Exception:
                        pass
                if voice not in states:
                    states[voice] = model.get_state_for_audio_prompt(voice)
                for chunk in model.generate_audio_stream(states[voice], text, stop=stop):
                    if not stop.is_set():
                        pcm = (chunk.numpy().clip(-1, 1) * 32767).astype("<i2").tobytes()
                        if pcm:
                            send(b"A", pcm)
                send(b"E")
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

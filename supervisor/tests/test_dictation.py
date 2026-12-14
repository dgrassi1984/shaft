"""Dictation refined on this Mac: the clip checks, the refiner's protocol and the app route (dictation.py)."""
from __future__ import annotations

import io
import json
import sys
import wave
from pathlib import Path
from unittest import mock

from supervisor import dictation
from supervisor.tests.test_app_api import AppTest


def clip(seconds=1.0, rate=16000, channels=1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate) * channels)
    return out.getvalue()


class DictationTest(AppTest):
    def post(self, data: bytes | None, **fields):
        parts = [f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()]
        if data is not None:
            parts.append(b'--B\r\nContent-Disposition: form-data; name="audio"; filename="clip.wav"\r\n'
                         b"Content-Type: audio/wav\r\n\r\n" + data + b"\r\n")
        return self.api("/app/v1/transcribe", "POST", body=b"".join(parts) + b"--B--\r\n",
                        headers={"content-type": "multipart/form-data; boundary=B"})

    def test_route_returns_the_refined_text(self):
        with mock.patch.object(dictation, "transcribe", return_value="Ricordami il deploy.") as run:
            r = self.post(clip(), language="it", instance="wisp")
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body)["text"], "Ricordami il deploy.")
        self.assertEqual(run.call_args.args[1:], ("it", "wisp"))

    def test_route_refusals(self):
        self.assertEqual(self.post(None, language="it").status, 400)
        self.assertEqual(self.post(clip(), language="it", instance="../x").status, 400)
        self.assertEqual(self.post(clip(rate=44100), language="it").status, 422)
        self.assertEqual(self.post(clip(seconds=0.05), language="it").status, 422)
        self.assertEqual(self.post(clip(), language="fr").status, 422)
        with mock.patch.object(dictation._Refiner, "python", side_effect=dictation.Refused(dictation.NOT_SET_UP)):
            self.assertEqual(self.post(clip(), language="en").status, 503)

    def test_hints_put_the_instance_dictated_to_last(self):
        with mock.patch("supervisor.core.instance_names", return_value=["ada", "wisp", "tundra"]):
            hints = dictation.hints("wisp")
        self.assertTrue(hints.endswith("Wisp."), hints)

    def test_the_refiner_protocol_and_a_failing_clip(self):
        """The real worker, run by a Python without mlx: it answers with the error's class only (never text), and
        the next clip still gets an answer from the same process."""
        refiner = dictation._Refiner()
        self.addCleanup(refiner.stop)
        wav = self.sup / "clip.wav"
        wav.write_bytes(clip())
        with mock.patch.object(dictation._Refiner, "python", lambda self: Path(sys.executable)):
            first = refiner.ask({"id": "a", "wav": str(wav), "language": "it", "prompt": ""})
            proc = refiner.proc
            second = refiner.ask({"id": "b", "wav": str(wav), "language": "it", "prompt": ""})
        self.assertEqual((first["id"], second["id"]), ("a", "b"))
        self.assertIn("error", first)
        self.assertIs(refiner.proc, proc)

    def test_warm_route_starts_the_load_in_the_background(self):
        with mock.patch.object(dictation, "warm") as warm:
            r = self.api("/app/v1/transcribe/warm", "POST", body=b"")
        self.assertEqual(r.status, 202, r.body)
        warm.assert_called_once()

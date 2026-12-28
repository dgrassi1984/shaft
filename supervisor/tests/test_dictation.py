"""Dictation refined on this Mac: the clip checks, the refiner's protocol and the app route (dictation.py)."""
from __future__ import annotations

import io
import json
import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

from supervisor import dictate_worker, dictation
from supervisor.tests.test_app_api import AppTest


def clip(seconds=1.0, rate=16000, channels=1, frame=b"\0\0") -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frame * int(seconds * rate) * channels)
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


def segment(start=0.0, end=5.0, logprob=-0.2, ratio=1.3, silence=0.0, seek=0, text="x") -> dict:
    return {"seek": seek, "text": text, "start": start, "end": end, "avg_logprob": logprob, "compression_ratio": ratio, "no_speech_prob": silence}


class UnsureWordsTest(unittest.TestCase):
    """2026-12-28: dictations came back with invented words. Whisper was unsure with the hints and drew the words again
    at random."""

    def decode(self, *results, prompt="Ada, Wisp."):
        asked = []

        def run(given):
            asked.append(given)
            return results[len(asked) - 1]
        return dictate_worker.decode(run, prompt, 5.0), asked

    def test_a_sure_clip_is_decoded_once_with_the_hints(self):
        answer, asked = self.decode({"text": " Ciao Wisp. ", "segments": [segment()]})
        self.assertEqual((answer["text"], asked), ("Ciao Wisp.", ["Ada, Wisp."]))
        self.assertEqual(answer["check"], {"seconds": 5.0, "logprob": -0.2, "failed": 0.0, "hints": True})

    def test_a_clip_that_fails_with_the_hints_is_decoded_without_them(self):
        for bad in (segment(logprob=-1.7), segment(ratio=8.0)):
            answer, asked = self.decode({"text": "geo mia", "segments": [bad]},
                                        {"text": "Dov'era una volta", "segments": [segment(logprob=-0.4)]})
            self.assertEqual((answer["text"], asked), ("Dov'era una volta", ["Ada, Wisp.", None]))
            self.assertFalse(answer["check"]["hints"])

    def test_the_hinted_text_stays_when_the_other_pass_is_no_better_or_empty(self):
        half = [segment(0, 5), segment(5, 10, logprob=-2)]
        for other in ({"text": "x", "segments": [segment(logprob=-2)]}, {"text": "", "segments": []}):
            answer, _ = self.decode({"text": "hinted", "segments": half}, other)
            self.assertEqual((answer["text"], answer["check"]["failed"]), ("hinted", 0.5))

    def test_silence_is_not_a_failure(self):
        answer, asked = self.decode({"text": "", "segments": [segment(logprob=-3, silence=0.9)]})
        self.assertEqual((answer["text"], len(asked)), ("", 1))

    def test_a_loop_is_a_failure_even_in_a_window_taken_for_silence(self):
        answer, asked = self.decode({"text": "no no no", "segments": [segment(ratio=5.0, silence=0.7)]},
                                    {"text": "No.", "segments": [segment()]})
        self.assertEqual((answer["text"], len(asked)), ("No.", 2))

    def test_a_pass_that_dropped_speech_as_silence_does_not_win(self):
        hinted = [segment(0, 25, logprob=-2), segment(25, 35, seek=3000)]
        answer, _ = self.decode({"text": "all of it", "segments": hinted},
                                {"text": "the end", "segments": [segment(25, 35, seek=3000)]})
        self.assertEqual((answer["text"], answer["check"]["failed"]), ("all of it", 0.71))

    def test_a_failure_the_hints_cannot_have_caused_is_not_decoded_again(self):
        _, asked = self.decode({"text": "x", "segments": [segment(0, 30), segment(30, 40, logprob=-2, seek=3000)]})
        self.assertEqual(len(asked), 1)

    def test_the_model_never_samples(self):
        """Whisper's default is a ladder of random retries."""
        model = mock.Mock()
        with mock.patch.dict(sys.modules, {"mlx_whisper": model, "supervisor.listen_worker": mock.Mock(ASR="m")}):
            dictate_worker.one_pass([0.0], "it", "Ada.")
        self.assertEqual(model.transcribe.call_args.kwargs["temperature"], 0.0)
        self.assertEqual(model.transcribe.call_args.kwargs["initial_prompt"], "Ada.")

    def test_a_clip_mostly_failed_is_refused_and_the_log_never_holds_its_words(self):
        for failed, refused in ((0.5, False), (0.6, True)):
            answer = {"text": "segretissimo", "check": {"seconds": 5.0, "logprob": -1.2, "failed": failed, "hints": True}}
            with mock.patch.object(dictation._refiner, "ask", return_value=answer), \
                    mock.patch.object(dictation, "hints", return_value=""), \
                    mock.patch.object(dictation, "log") as log:
                if refused:
                    with self.assertRaises(dictation.Refused):
                        dictation.transcribe(clip(), "it")
                else:
                    self.assertEqual(dictation.transcribe(clip(), "it"), "segretissimo")
            self.assertIn("logprob -1.2", log.call_args.args[0])
            self.assertNotIn("segretissimo", str(log.call_args_list))


class UnsureWordsSentAgainTest(AppTest):
    """A phrase said to the Apple Watch was lost when the model was mostly unsure of it: the Watch has no other text, and
    forgets the clip after its second refusal."""

    def setUp(self):
        super().setUp()
        dictation._refused.clear()
        dictation._unsure.clear()
        self.enterContext(mock.patch.object(dictation, "hints", return_value=""))
        self.ask = self.enterContext(mock.patch.object(dictation._refiner, "ask"))
        self.answer("Compra il pane", 0.9)

    post = DictationTest.post

    def answer(self, text, failed):
        self.ask.return_value = {"text": text, "check": {"seconds": 1.0, "logprob": -1.4, "failed": failed, "hints": False}}

    def status(self, data, instance="wisp"):
        return self.post(data, language="it", instance=instance).status

    def test_the_second_time_the_words_are_given_and_the_first_message_with_them_is_marked(self):
        self.assertEqual(self.status(clip()), 422)
        r = self.post(clip(), language="it", instance="wisp")
        self.assertEqual((r.status, json.loads(r.body)["text"]), (200, "Compra il pane"))
        self.assertFalse(dictation.was_unsure("ada", "Compra il pane", "m0"))
        self.assertTrue(dictation.was_unsure("wisp", "Compra  il pane ", "m1"))
        self.assertTrue(dictation.was_unsure("wisp", "Compra il pane", "m1"))      # its answer was lost: sent again
        self.assertFalse(dictation.was_unsure("wisp", "Compra il pane", "m2"))     # said again later

    def test_the_watch_may_add_what_was_said_since(self):
        self.assertEqual((self.status(clip(1.0)), self.status(clip(2.0))), (422, 200))

    def test_another_clip_another_instance_or_an_old_one_is_refused_as_before(self):
        self.assertEqual(self.status(clip()), 422)
        self.assertEqual(self.status(clip(frame=b"\2\0")), 422)
        self.assertEqual(self.status(clip(), instance="ada"), 422)
        with mock.patch.object(dictation.time, "monotonic", return_value=dictation.time.monotonic() + dictation.AGAIN_S + 1):
            self.assertEqual(self.status(clip()), 422)

    def test_no_words_are_refused_every_time_and_sure_ones_are_never_marked(self):
        self.answer("", 0.9)
        self.assertEqual([self.status(clip()) for _ in range(3)], [422] * 3)
        self.answer("Compra il pane", 0.1)
        self.assertEqual(self.status(clip()), 200)
        self.assertFalse(dictation.was_unsure("wisp", "Compra il pane", "m1"))

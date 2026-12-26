"""The even volume of a streamed voice (loudness.py): a sentence ZONOS says much quieter than the last is brought up."""
from __future__ import annotations

import array
import math
import unittest
from unittest import mock

from supervisor import loudness

RATE = 44100


def voice(db: float, seconds: float = 2.0, lead: float = 0.05) -> array.array:
    """A tone of that level, after a silence, its volume moving as a voice's does."""
    top = 10 ** (db / 20) * math.sqrt(2)
    return array.array("f", [0.0] * round(lead * RATE) + [
        top * (1 + 0.3 * math.sin(i / RATE * 20)) * math.sin(i / RATE * 2 * math.pi * 150)
        for i in range(round(seconds * RATE))])


def level(samples, start: float = 0.05) -> float:
    part = samples[round(start * RATE):]
    return 10 * math.log10(sum(x * x for x in part) / len(part))


def said(samples: array.array, size: int = 5000) -> tuple[array.array, float]:
    """The levelled audio, and how much of it had come in when the first of it went out."""
    leveler, raw, out, first = loudness.Leveler(RATE), samples.tobytes(), b"", None
    for i in range(0, len(raw), size * 4):
        out += leveler.feed(raw[i:i + size * 4])
        if out and first is None:
            first = (i / 4 + size) / RATE
    out += leveler.finish()
    got = array.array("f")
    got.frombytes(out)
    return got, first or len(samples) / RATE


class LevelerTest(unittest.TestCase):
    def test_a_sentence_11_db_quieter_than_the_last_comes_out_as_loud(self):
        """Bug guarded: after a lively "yours!" the next sentence dropped by 11 dB (the operator, 2026-12-26)."""
        loud, quiet = said(voice(-21))[0], said(voice(-32))[0]
        self.assertLess(abs(level(loud) - level(quiet)), 1)
        self.assertLess(abs(level(quiet, 0.05) - loudness.TARGET_DB), 1.5)

    def test_it_is_level_from_the_first_word_and_starts_soon(self):
        out, first = said(voice(-32))
        self.assertLess(abs(level(out[:round(0.5 * RATE)]) - loudness.TARGET_DB), 2)
        self.assertLess(first, 0.05 + loudness.ENOUGH_S + 0.15)

    def test_a_click_neither_holds_the_sentence_back_nor_makes_it_quieter(self):
        """Bug guarded (Codex review): after one loud block the quieter voice was no voice, and nothing came out."""
        click = array.array("f", [0.6 * math.sin(i / 47) for i in range(441)])
        out, first = said(click + voice(-31, 3.0, 0))
        self.assertLess(first, 2 * loudness.ENOUGH_S)
        self.assertGreater(level(out, 0.1), -31 + 5)

    def test_the_first_sentence_waits_less_than_a_later_one(self):
        for later, wait in loudness.WAIT_S.items():
            now = [100.0]
            with mock.patch.object(loudness.time, "monotonic", lambda: now[0]):
                leveler, sound = loudness.Leveler(RATE, later), voice(-25, 0.5).tobytes()
                self.assertEqual(leveler.feed(sound), b"")
                now[0] += wait + 0.01
                self.assertTrue(leveler.feed(sound))

    def test_every_sample_comes_out_once_however_the_stream_is_cut(self):
        for seconds in (0.0, 0.003, 0.1, 0.7):
            sound = voice(-25, seconds)
            whole = said(sound, 10 ** 6)[0]
            self.assertEqual(len(whole), len(sound))
            self.assertEqual(said(sound, 337)[0], whole)

    def test_silence_stays_silence_and_a_whisper_is_not_blown_up(self):
        self.assertEqual(max(said(array.array("f", [0.0] * RATE))[0]), 0.0)
        self.assertLess(level(said(voice(-45))[0]), -45 + loudness.GAIN_DB[1] + 0.5)

    def test_no_peak_is_clipped_and_no_sample_is_not_a_number(self):
        sound = voice(-32)
        sound[RATE] = 0.9
        sound[RATE + 1] = float("nan")
        out = said(sound)[0]
        self.assertLessEqual(max(abs(x) for x in out), 1.0)
        self.assertTrue(all(math.isfinite(x) for x in out))


if __name__ == "__main__":
    unittest.main()

"""A fast decode made the ETA nearly identical for recordings of very different lengths."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import listen_worker, meetings


class ProgressETATest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(meetings, "_root", return_value=root))
        (root / ".listen-rates.json").write_text(json.dumps({
            "decode": [0.005], "segment": [0.02], "embed": [0.06], "transcribe": [0.12], "finish": [0.01],
        }))
        self.row = {"id": "m-1", "mode": "inperson", "started": "2026-01-01T00:00:00Z"}
        self.now = 0.0
        self.enterContext(mock.patch.object(listen_worker.time, "monotonic", lambda: self.now))
        self.write = self.enterContext(mock.patch.object(meetings, "set_progress"))

    def test_fast_decode_uses_learned_rates_for_the_remaining_eta(self):
        for end, eta in (("01:00", 756), ("03:00", 2268)):
            with self.subTest(end=end):
                self.now = 0.0
                progress = listen_worker.Progress({**self.row, "ended": f"2026-01-01T{end}:00Z"})
                progress.step("decode")
                self.now = 1.0
                progress.step("segment")
                self.assertEqual(self.write.call_args.args[1]["eta_seconds"], eta)

    def test_eta_uses_measured_pace_after_a_minute_of_expected_work(self):
        for decode_seconds in (1, 18, 780):
            with self.subTest(decode_seconds=decode_seconds):
                self.now = 0.0
                progress = listen_worker.Progress({**self.row, "ended": "2026-01-01T01:00:00Z"})
                progress.step("decode")
                self.now = float(decode_seconds)
                progress.step("segment")
                self.now += 144.0
                progress.within(1.0)
                # 72 expected post-decode seconds took 144 wall seconds, so the remaining 684 seconds double.
                self.assertEqual(self.write.call_args.args[1]["eta_seconds"], 1368)

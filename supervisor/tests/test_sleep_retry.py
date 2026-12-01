"""#108: the 12-01 sleep stopped for repeating and nothing retried it."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import runner


class SleepRetryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        now = datetime.now()
        self.episode = self.root / "memory" / "episodes" / f"{now:%Y-%m-%d}.jsonl"
        self.episode.parent.mkdir(parents=True)
        self.journal = self.root / "memory" / "journal.md"
        self.at_launch = []
        self.log = self.enterContext(mock.patch.object(runner, "log"))
        self.enterContext(mock.patch.object(runner, "commit_state"))
        self.enterContext(mock.patch.object(runner, "instance_root", return_value=self.root))
        self.enterContext(mock.patch.object(runner, "run_lock"))
        self.enterContext(mock.patch.object(runner, "datetime", wraps=datetime, now=lambda: now))
        self.now = now

    def append_episode(self, ended_by):
        tools = [{"tool": "read_file", "args": '{"path": "memory/corrections.jsonl"}',
                  "result": "(repeat: not run)"}] if ended_by == "repeating" else []
        with self.episode.open("a") as out:
            out.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "kind": "sleep",
                                  "ended_by": ended_by, "tools": tools}) + "\n")

    def sleeps(self, *outcomes):
        pending = iter(outcomes)

        def fake_run(*args, **kwargs):
            self.at_launch.append(self.journal.read_text() if self.journal.exists() else "")
            code, ended_by = next(pending)
            if ended_by:
                self.append_episode(ended_by)
            return code

        with mock.patch.object(runner, "_run", side_effect=fake_run):
            return runner.run_agent("example", "sleep", ["sleep"], interactive=False)

    def test_repeating_sleep_retries_once_naming_the_repeated_call(self):
        self.assertEqual(self.sleeps((1, "repeating"), (0, "answer")), 0)
        self.assertEqual(len(self.at_launch), 2)
        self.assertIn('read_file("memory/corrections.jsonl")', self.at_launch[1])
        self.assertIn("continue from the next unfinished step", self.at_launch[1])

    def test_success_or_unrelated_crash_does_not_retry_a_stale_repeat(self):
        self.append_episode("repeating")
        for code, ended_by in ((0, "answer"), (1, None), (1, "limit")):
            with self.subTest(code=code, ended_by=ended_by):
                self.at_launch.clear()
                self.assertEqual(self.sleeps((code, ended_by)), code)
                self.assertEqual(len(self.at_launch), 1)

    def test_second_repeat_leaves_pending_steps_and_exhausts_the_nights_retry(self):
        self.assertEqual(self.sleeps((1, "repeating"), (1, "repeating")), 1)
        self.assertEqual(len(self.at_launch), 2)
        journal = self.journal.read_text()
        self.assertIn("Supervisor: sleep retry failed", journal)
        self.assertIn("did not finish", journal)
        self.assertIn("In my next sleep, start with", journal)
        self.assertIn("sleep retry failed", " ".join(call.args[0] for call in self.log.call_args_list))

        self.assertEqual(self.sleeps((1, "repeating")), 1)
        self.assertEqual(len(self.at_launch), 3)

    def test_a_sleep_episode_from_before_the_attempt_is_not_this_attempts(self):
        with self.episode.open("a") as out:   # last night's repeating row: an earlier time, so no retry for it now
            out.write(json.dumps({"ts": "2000-01-01T04:05:00", "kind": "sleep", "ended_by": "repeating"}) + "\n")
        self.assertEqual(self.sleeps((1, None)), 1)
        self.assertEqual(len(self.at_launch), 1)

    def test_a_repeat_late_in_the_night_is_not_retried(self):
        with mock.patch.object(runner.time, "monotonic", side_effect=[0, runner.SLEEP_TIMEOUT_S]):
            self.assertEqual(self.sleeps((1, "repeating")), 1)
        self.assertEqual(len(self.at_launch), 1)

    def test_retry_that_crashes_also_leaves_pending_steps(self):
        self.assertEqual(self.sleeps((1, "repeating"), (1, None)), 1)
        self.assertEqual(len(self.at_launch), 2)
        self.assertIn("did not finish", self.journal.read_text())

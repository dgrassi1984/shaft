"""#102: a driven reply (one chat turn, kind "api") held the instance's run lock from 13:12 to 22:27 on 2026-11-24; every
wake of the instance, the due promises' among them, was skipped for nine hours. A driven run now has a budget, and output
left open after the agent exited no longer keeps the driver (and the lock) waiting."""
from __future__ import annotations

import os
import signal
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from supervisor import runner


def _kill(proc, root):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class BoundDriven(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for patch in (mock.patch.object(runner, "DRIVEN_POLL_S", 0.05),
                      mock.patch.object(runner, "DRIVEN_LINGER_S", 0.2),
                      mock.patch.object(runner, "_end_run", side_effect=_kill),
                      mock.patch.object(runner, "log")):
            patch.start()
            self.addCleanup(patch.stop)

    def _proc(self, script: str) -> subprocess.Popen:
        proc = subprocess.Popen(["/bin/sh", "-c", script], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                start_new_session=True)
        self.addCleanup(lambda: (_kill(proc, None), proc.stdout.close(), proc.wait()))
        return proc

    def test_a_reply_past_its_budget_is_ended_and_says_so(self):
        proc, overran = self._proc("sleep 30"), threading.Event()
        done, watch = runner._bound_driven("tundra", "api", proc, self.root, 0.3, overran)
        self.addCleanup(watch.join, 5)
        self.addCleanup(done.set)
        self.assertIsNotNone(proc.wait(timeout=5), "the run outlived its budget")
        self.assertTrue(overran.is_set())

    def test_output_held_open_after_the_agent_exited_lets_the_driver_go(self):
        # The agent exits; a child it left behind keeps the pipe open, so a driver reading to EOF would wait for ever.
        proc, overran = self._proc("sleep 30 & echo answered; exit 0"), threading.Event()
        done, watch = runner._bound_driven("tundra", "api", proc, self.root, None, overran)
        self.addCleanup(watch.join, 5)
        self.addCleanup(done.set)
        read = threading.Thread(target=proc.stdout.read, daemon=True)
        read.start()
        read.join(timeout=5)
        self.assertFalse(read.is_alive(), "the driver was still waiting on output after the agent had exited")
        self.assertFalse(overran.is_set(), "a run that ended on its own is not an overrun")

    def test_a_reply_that_ends_in_time_is_left_alone(self):
        proc, overran = self._proc("echo answered"), threading.Event()
        done, watch = runner._bound_driven("tundra", "api", proc, self.root, 30, overran)
        self.addCleanup(watch.join, 5)
        self.addCleanup(done.set)
        proc.stdout.read()
        proc.wait(timeout=5)
        done.set()
        time.sleep(0.2)   # the watch looks a few more times before it sees `done`
        runner._end_run.assert_not_called()
        self.assertFalse(overran.is_set())

    def test_a_driven_chat_turn_gets_the_cycle_budget_and_a_terminal_talk_none(self):
        seen = {}

        def launch(name, root, kind, agent_args, budget, code, talk_id=None):
            seen[kind] = budget
            raise RuntimeError("stop here")

        with mock.patch.object(runner, "_launch", side_effect=launch), \
                mock.patch.object(runner, "_snapshot", return_value={}), \
                mock.patch.object(runner, "_reconcile", return_value=None), \
                mock.patch.object(runner, "_clean_tmp"), mock.patch.object(runner, "describe_knobs", return_value=""):
            for kind, driver in (("api", lambda p: None), ("talk", None)):
                with self.assertRaises(RuntimeError):
                    runner._run("tundra", self.root, kind, ["answer"], True, driver=driver)
        self.assertEqual(seen, {"api": runner.CYCLE_TIMEOUT_S, "talk": None})


if __name__ == "__main__":
    unittest.main()

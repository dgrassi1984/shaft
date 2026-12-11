import os
import select
import subprocess
import unittest
from contextlib import closing
from unittest import mock

from supervisor.tests import process_helpers


class AssertProcessGoneTest(unittest.TestCase):
    def test_waits_until_a_zombie_is_reaped(self):
        with subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE) as proc, closing(select.kqueue()) as queue:
            exit_event = select.kevent(proc.pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD,
                                       fflags=select.KQ_NOTE_EXIT)
            queue.control([exit_event], 0)
            proc.stdin.close()
            self.assertTrue(queue.control(None, 1, 5), "child did not exit")
            os.kill(proc.pid, 0)  # Exited, but still ours to reap.
            with mock.patch.object(process_helpers, "sleep", side_effect=lambda _: proc.wait()) as pause:
                process_helpers.assert_process_gone(self, proc.pid)
            pause.assert_called_once()

    def test_fails_if_the_process_is_still_running(self):
        with subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE) as proc:
            with self.assertRaisesRegex(AssertionError, rf"PID {proc.pid} still exists"):
                process_helpers.assert_process_gone(self, proc.pid, timeout=0.02)

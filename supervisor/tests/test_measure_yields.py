"""Bug, 2026-12-02: the operator asked his instance a question at 15:32 and it did not start answering until 15:38.
Its cycle had ended at 15:15, but the measurement after it (judges, stats, surprise ledger) held the instance's run
lock for 23 minutes on a loaded Mac, and a reply cannot pause measurement the way it pauses a cycle. Measurement now
gives the instance to a reply as soon as one asks, and takes it back before the one step that changes the instance."""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


class MeasurementYieldsToRepliesTest(unittest.TestCase):
    def setUp(self):
        from supervisor import metrics, runner
        self.runner, self.metrics = runner, metrics
        sup = Path(tempfile.mkdtemp(prefix="shaft-sup-")).resolve()
        self.addCleanup(shutil.rmtree, sup, True)
        for p in (mock.patch.object(runner, "SUP_DIR", sup), mock.patch.object(runner, "log"),
                  mock.patch.object(metrics, "log"), mock.patch.object(runner._YieldToReplies, "POLL_S", 0.05)):
            p.start()
            self.addCleanup(p.stop)

    def _after_cycle(self, slow_step, seen: dict, held):
        """after_cycle with every step stubbed: write_stats runs `slow_step`, check_probation records the lock."""
        from supervisor import judge_probe, predictions, unrecorded
        stub = lambda name: 0
        with mock.patch.object(self.metrics, "judge_pending", stub), mock.patch.object(judge_probe, "run", stub), \
             mock.patch.object(predictions, "score", stub), mock.patch.object(unrecorded, "run", stub), \
             mock.patch.object(self.metrics, "use_regrade_run", stub), \
             mock.patch.object(self.metrics, "write_stats", slow_step), \
             mock.patch.object(self.metrics, "check_probation",
                               lambda name: seen.update(probation_held=held.stack is not None)):
            with self.runner._YieldToReplies("shaft", "live", held) as yielding:
                self.metrics.after_cycle("shaft", take_back=yielding.take_back)
        seen["held_after"] = held.stack is not None

    def test_a_reply_gets_the_instance_during_measurement_and_probation_waits_for_it(self):
        runner = self.runner
        held = runner._Held("shaft", "live")
        held.acquire(wait=True)
        self.addCleanup(held.release)
        seen, reply = {}, {}

        def operator_asks():   # a reply registers mid-measurement, then waits for the run lock like a real one
            with runner.Reply("shaft", "web"):
                t0 = time.monotonic()
                with runner.run_lock("shaft", wait=True, kind="api"):
                    reply["waited"] = time.monotonic() - t0
                    time.sleep(0.3)
                    reply["done"] = time.monotonic()

        def slow_stats(name):   # the 22-minute write_stats of 2026-12-02, shortened
            asker = threading.Thread(target=operator_asks)
            asker.start()
            asker.join(timeout=10)
            seen["reply_done_during_stats"] = "done" in reply

        self._after_cycle(slow_stats, seen, held)
        self.assertTrue(seen["reply_done_during_stats"])   # it did not wait for the step to end
        self.assertLess(reply["waited"], 2)
        self.assertTrue(seen["probation_held"])            # the code-changing step ran with the instance back
        self.assertTrue(seen["held_after"])                # and the scrub and commit after it keep it

    def test_without_a_reply_measurement_keeps_the_instance(self):
        runner = self.runner
        held = runner._Held("shaft", "live")
        held.acquire(wait=True)
        self.addCleanup(held.release)
        seen = {}

        def slow_stats(name):
            time.sleep(0.3)
            seen["busy_during"] = runner.is_busy("shaft")

        self._after_cycle(slow_stats, seen, held)
        self.assertTrue(seen["busy_during"])
        self.assertTrue(seen["probation_held"])
        self.assertTrue(seen["held_after"])

    def test_a_slow_step_is_logged_with_its_time(self):
        held = self.runner._Held("shaft", "live")
        held.acquire(wait=True)
        self.addCleanup(held.release)
        with mock.patch.object(self.metrics, "MEASURE_SLOW_S", 0.1):
            self._after_cycle(lambda name: time.sleep(0.2), {}, held)
        logged = [c.args[0] for c in self.metrics.log.call_args_list]
        self.assertTrue(any("after_cycle write_stats took" in line for line in logged), logged)


if __name__ == "__main__":
    unittest.main()

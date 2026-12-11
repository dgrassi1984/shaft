"""Bug, 2026-12-02: the operator asked his instance a question at 15:32 and it did not start answering until 15:38.
Its cycle had ended at 15:15, but the measurement after it (judges, stats, surprise ledger) held the instance's run
lock for 23 minutes on a loaded Mac, and a reply cannot pause measurement the way it pauses a cycle. Measurement now
gives the instance to a reply as soon as one asks, and takes it back before the one step that changes the instance."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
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
        stub = lambda name, *a, **kw: 0
        with mock.patch.object(self.metrics, "judge_pending", stub), mock.patch.object(judge_probe, "run", stub), \
             mock.patch.object(judge_probe, "prepare", stub), \
             mock.patch.object(predictions, "score", stub), mock.patch.object(unrecorded, "run", stub), \
             mock.patch.object(self.metrics, "use_regrade_run", stub), \
             mock.patch.object(self.metrics, "_after_cycle_stats", slow_step), \
             mock.patch.object(self.metrics, "check_probation",
                               lambda name: seen.update(probation_held=held.stack is not None)):
            with self.runner._YieldToReplies("shaft", "live", held) as yielding:
                self.metrics.after_cycle("shaft", yielding=yielding)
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

        def other_run(reply=False):   # another process, while the instance is lent: a sleep, or a reply's turn
            take = ("with runner.Reply('shaft', 'api'), runner.run_lock('shaft', wait=False, kind='api'): "
                    if reply else "with runner.run_lock('shaft', wait=False, kind='sleep'): ")
            code = ("import sys; from pathlib import Path; from supervisor import runner; "
                    f"runner.SUP_DIR = Path({str(runner.SUP_DIR)!r})\n"
                    f"try:\n {take}print('took it')\n"
                    "except runner.Busy: print('busy')")
            return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20,
                                  cwd=Path(__file__).resolve().parents[2]).stdout.strip()

        def slow_stats(name):   # the 22-minute write_stats of 2026-12-02, shortened
            asker = threading.Thread(target=operator_asks)
            with runner.Reply("shaft", "web"):     # the reply registers, the watcher lends it the instance
                for _ in range(100):
                    if not runner.is_busy("shaft"):
                        break
                    time.sleep(0.05)
                seen["lent"] = "shaft" in runner._measuring_here
                seen["other_run"] = other_run()
                seen["other_reply"] = other_run(reply=True)
            asker.start()
            asker.join(timeout=10)
            seen["reply_done_during_stats"] = "done" in reply

        self._after_cycle(slow_stats, seen, held)
        self.assertTrue(seen["lent"])
        self.assertEqual(seen["other_run"], "busy")         # only a reply gets the lent instance
        self.assertEqual(seen["other_reply"], "took it")    # from any process
        self.assertTrue(seen["reply_done_during_stats"])   # it did not wait for the step to end
        self.assertLess(reply["waited"], 2)
        self.assertTrue(seen["probation_held"])            # the code-changing step ran with the instance back
        self.assertTrue(seen["held_after"])                # and the scrub and commit after it keep it
        self.assertFalse(runner._measuring_elsewhere("shaft"))   # given back: the marker no longer counts

    def test_the_judges_read_the_cycle_before_a_reply_may_have_the_instance(self):
        """A reply waiting already must not change the files the judge builds its case from (Codex review), and gets
        the instance while the judges are asked (2026-12-03: 70–406 s of judge calls held it)."""
        from supervisor import judge_probe, predictions, unrecorded
        runner = self.runner
        held = runner._Held("shaft", "live")
        held.acquire(wait=True)
        self.addCleanup(held.release)
        seen = {}

        def judge(name, lend=None):
            time.sleep(0.3)                     # reading the cases: the waiting reply must not have it yet
            seen["read_held"] = held.stack is not None and runner.is_busy("shaft")
            lend()
            for _ in range(100):                # the judge calls: the reply gets the instance meanwhile
                if yielding.given_at is not None:
                    break
                time.sleep(0.05)
            seen["lent_during_judges"] = yielding.given_at is not None
            return 0
        stub = lambda name, *a, **kw: 0
        with runner.Reply("shaft", "web"), mock.patch.object(self.metrics, "judge_pending", judge), \
             mock.patch.object(judge_probe, "run", stub), mock.patch.object(judge_probe, "prepare", stub), \
             mock.patch.object(predictions, "score", stub), \
             mock.patch.object(unrecorded, "run", stub), mock.patch.object(self.metrics, "use_regrade_run", stub), \
             mock.patch.object(self.metrics, "_after_cycle_stats", stub), \
             mock.patch.object(self.metrics, "check_probation", stub):
            yielding = runner._YieldToReplies("shaft", "live", held)
            done = threading.Event()

            def measure():
                with yielding:
                    self.metrics.after_cycle("shaft", yielding=yielding)
                done.set()
            t = threading.Thread(target=measure)
            t.start()
            for _ in range(100):
                if seen.get("lent_during_judges") is not None:
                    break
                time.sleep(0.05)
        t.join(timeout=10)
        self.assertTrue(seen["read_held"])
        self.assertTrue(seen["lent_during_judges"])
        self.assertTrue(done.is_set())

    def test_a_live_run_measures_with_the_yield_wired_in(self):
        """The runner, not only the test, hands after_cycle a yielder."""
        runner = self.runner
        root = runner.SUP_DIR / "inst"
        root.mkdir()
        broker = mock.Mock(handoffs=[], config_writes=[], counts={})
        got = {}
        with mock.patch.object(runner, "_launch", return_value=(broker, [sys.executable, "-c", "pass"], {})), \
             mock.patch.object(runner, "_snapshot", return_value={}), mock.patch.object(runner, "_reconcile"), \
             mock.patch.object(runner, "_settle", return_value=True), mock.patch.object(runner, "_tell_broken"), \
             mock.patch.object(runner, "_scrub_mind"), mock.patch.object(runner, "commit_state", return_value=True), \
             mock.patch.object(runner, "instance_root", return_value=root), \
             mock.patch.object(runner, "PROJECT", Path(__file__).resolve().parents[2]), \
             mock.patch.object(self.metrics, "after_cycle", lambda name, yielding=None: got.update(y=yielding)):
            self.assertEqual(runner.run_agent("shaft", "live", ["live"], False), 0)
        self.assertIsInstance(got.get("y"), runner._YieldToReplies)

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

    def test_a_crashed_measurement_blocks_nobody(self):
        """Codex review: a marker left by a measurement that died, or naming a pid reused since, must not count."""
        runner = self.runner
        marker = runner.SUP_DIR / "locks" / "shaft.measuring"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{os.getppid()} live 15:38\n")   # a live pid, but nobody holds the file
        self.assertFalse(runner._measuring_elsewhere("shaft"))
        with runner.run_lock("shaft", wait=False, kind="sleep"):
            pass


if __name__ == "__main__":
    unittest.main()

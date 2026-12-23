"""A gate gives way to the operator's next reply (2026-12-23: it waited 138 and 456 s for the previous reply's tests)."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from supervisor import alongside, autonomy, gate, gate_held, runner
from supervisor.tests import test_gate as tg
from supervisor.tests import test_run_transaction as trx
from supervisor.tests.test_gate_held import EDITS, NEW, OTHER, HeldCase

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]
EDITS_AGENT = "import pathlib\npathlib.Path('shaft/zz_own.py').write_text('X = 1\\n')\n"


class StageTest(unittest.TestCase):
    def test_a_running_stage_stops_at_once_and_leaves_nothing_running(self):
        wanted, seen = threading.Event(), []
        real = subprocess.Popen

        def popen(*a, **k):
            seen.append(real(*a, **k))
            return seen[-1]
        threading.Timer(1, wanted.set).start()
        t0 = time.monotonic()
        with mock.patch.object(gate.subprocess, "Popen", popen), gate.giving_way(wanted.is_set, True), \
                self.assertRaises(gate.GaveWay):
            gate._stage("x", SLEEP, 60)
        self.assertLess(time.monotonic() - t0, 30)
        self.assertIsNotNone(seen[0].poll())

    def test_only_the_shared_part_stops_for_a_change_that_must_be_checked_first(self):
        with gate.giving_way(lambda: True, False):
            with self.assertRaises(gate.SharedDeferred):
                gate._stage("x", SLEEP, 60, shared=True)
            self.assertEqual(gate._stage("x", [sys.executable, "-c", "print(1)"], 60).stdout, "1\n")

    def test_input_and_output_are_whole_when_nobody_waits(self):
        code = "import sys, time; s = sys.stdin.read(); time.sleep(1.2); print(len(s)); print('y' * 200000)"
        with gate.giving_way(lambda: False, True):
            out = gate._stage("x", [sys.executable, "-c", code], 60, input="z" * 300000).stdout
        self.assertEqual(out, "300000\n" + "y" * 200000 + "\n")
        with gate.giving_way(lambda: False, True), self.assertRaises(gate.StageTimedOut):
            gate._stage("x", SLEEP, 1)

    def test_who_waits_cannot_be_read_the_gate_goes_on(self):
        with gate.giving_way(mock.Mock(side_effect=OSError), True):
            self.assertEqual(gate._stage("x", [sys.executable, "-c", "print(1)"], 60).stdout, "1\n")


class GateTest(tg.SharedFixtureCase):
    def test_no_verdict_and_never_the_change_s_failure(self):
        with mock.patch("supervisor.core.log"), gate.giving_way(lambda: True, True):
            ok, out = self.gate()
        self.assertFalse(ok)
        self.assertTrue(out.gave_way and out.waits, out)
        self.assertEqual((out.cause, self.runs()), ("baseline", 0))

    def test_a_shared_part_stopped_for_a_reply_says_so(self):
        with mock.patch("supervisor.core.log"), gate.giving_way(lambda: True, False):
            ok, out = self.gate()
        self.assertEqual((ok, out.waits, out.for_reply, out.gave_way, self.runs()), (False, True, True, False, 0))
        self.assertIn("-- instance part: 1 tests --", out)


class WaitingRepliesTest(HeldCase):
    def test_a_reply_waits_until_it_has_the_instance_and_talk_itself_never_does(self):
        with self.patched(), runner.Reply("kiln", alongside.TALKING):
            self.assertEqual(runner.waiting_replies("kiln"), [])
            with runner.Reply("kiln", "api") as reply:
                self.assertEqual(len(runner.waiting_replies("kiln")), 1)
                reply.served()
                self.assertEqual(runner.waiting_replies("kiln"), [])
                self.assertEqual(len(runner.replying("kiln")), 2)         # a cycle still leaves it the instance


class GivesWayTest(HeldCase):
    """The settle, with a stand-in gate that asks what the real one's stages ask."""
    waiting = False

    def fake_gate(self, root, home, env_root=None, data_root=None):
        self.gave = gate._GIVE_WAY.get()
        if self.waiting and gate._wanted():
            out = gate.Output("== gate stopped ==", "baseline", "its checks were stopped for a reply to the operator")
            out.waits = out.gave_way = True
            return False, out
        return super().fake_gate(root, home, env_root, data_root)

    def setUp(self):
        super().setUp()
        p = mock.patch.object(runner, "waiting_replies", side_effect=lambda n: ["x"] * self.waiting)
        p.start()
        self.addCleanup(p.stop)

    def give_way(self) -> dict:
        self.waiting = True
        self.assertEqual(self.cycle(EDITS), 0)
        held, = self.held()
        return held

    def test_a_plugin_change_stays_on_the_code_unchecked_uncommitted_and_said_so(self):
        held = self.give_way()
        self.assertEqual(self.plugin(), NEW)
        self.assertNotEqual(self.code_status(), "")
        self.assertTrue(held["on_code"] and held["gave_way"])
        self.assertEqual(self.told(), [])                                 # a message would wake it
        self.assertIn("neither checked nor committed yet", (self.root / "memory/journal.md").read_text())

    def test_a_change_of_the_agent_is_checked_before_the_next_reply(self):
        self.waiting = True
        self.assertEqual(self.cycle(EDITS_AGENT), 0)
        self.assertFalse(self.gave[1])
        self.assertEqual(self.held(), [])

    def test_the_re_gate_gives_way_too_spends_no_try_and_ends_when_idle(self):
        self.give_way()
        for _ in range(gate_held.TRIES + 1):
            self.regate()
        held, = self.held()
        self.assertEqual((held["tries"], held["gave_way"], self.plugin(), self.told()), (0, True, NEW, []))
        self.waiting = False
        self.regate()
        self.assertEqual((self.held(), self.code_status(), self.plugin()), ([], "", NEW))
        self.assertIn("re-gated: kept", self.told()[-1])

    def test_a_failed_commit_leaves_it_unchecked(self):
        self.give_way()
        with mock.patch.object(runner, "commit_state", return_value=False):
            self.regate()
        held, = self.held()
        self.assertTrue(held["gave_way"])

    def test_what_an_interrupted_run_left_is_gated_first_when_it_gives_way(self):
        self.hold_one()                                                   # one held off the code, before it
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests/test_zz.py").write_text("# left\n")
        self.waiting = True
        self.regate()                                                     # both stop for the reply, the new one first
        old, new = self.held()
        self.assertEqual((old["tries"], old["on_code"], new["gave_way"]), (0, False, True))
        self.assertEqual(len([c for c in self.logs().splitlines() if "re-gating held" in c]), 1)
        self.assertIn(new["id"], self.logs())

    def test_a_failing_change_is_put_back_at_its_re_gate(self):
        self.give_way()
        self.waiting, self.verdict = False, "candidate"
        self.regate()
        self.assertEqual((self.held(), self.plugin()), ([], trx.COMMITTED))
        self.assertIn("re-gated: failed", self.told()[-1])

    def test_a_later_change_is_judged_with_it_never_on_top_of_it(self):
        second = "import pathlib\npathlib.Path('tests').mkdir(exist_ok=True)\npathlib.Path('tests/test_zz.py').write_text('# mine\\n')\n"
        for verdict in ("candidate", "pass"):
            with self.subTest(verdict=verdict):
                self.give_way()
                self.assertEqual(self.cycle(second), 0)                   # it gives way too: one held change, both files
                held, = self.held()
                self.assertEqual(sorted(held["files"]), ["plugins/text_stats/main.py", "tests/test_zz.py"])
                self.waiting, self.verdict = False, verdict
                self.assertEqual(self.cycle(second.replace("mine", "mine, better")), 0)
                kept = verdict == "pass"
                self.assertEqual(self.plugin(), NEW if kept else trx.COMMITTED)
                self.assertEqual((self.root / "tests/test_zz.py").exists(), kept)
                self.assertEqual(self.code_status(), "")
                self.regate()                                             # nothing is left of either
                self.assertEqual((self.held(), self.plugin()), ([], NEW if kept else trx.COMMITTED))

    def test_a_config_line_never_carries_it_in_unchecked(self):
        self.give_way()
        self.waiting = False
        code = dict(gate.snapshot(self.root))
        with self.patched():
            base, unchecked = runner._with_unchecked("kiln", code)
            self.assertEqual(base["plugins/text_stats/main.py"].decode(), trx.COMMITTED)
            before = runner._snapshot(self.root, code)
            self.verdict = "candidate"
            runner._settle("kiln", self.root, "live", before, [], [{"key": "X", "old": None, "new": "1"}])
        self.assertEqual((len(unchecked), self.plugin(), self.held()), (1, trx.COMMITTED, []))

    def test_replaced_or_undone_it_is_no_longer_held(self):
        for text in (OTHER, trx.COMMITTED):
            with self.subTest(text=text):
                self.give_way()
                self.waiting = False
                self.assertEqual(self.cycle("import pathlib\n"
                                            f"pathlib.Path('plugins/text_stats/main.py').write_text({text!r})\n"), 0)
                self.assertEqual((self.held(), self.plugin(), self.code_status()), ([], text, ""))

    def test_it_cannot_be_withdrawn_unchecked(self):
        held = self.give_way()
        with self.patched(), self.assertRaisesRegex(ValueError, "put its files back"):
            gate_held.withdraw("kiln", held["id"], "not wanted")
        self.assertTrue(self.rows()[-1]["gave_way"])                      # what a trial replay answers from
        self.assertEqual(len(self.held()), 1)

    def test_the_comparison_with_the_code_before_it_gives_way_too(self):
        self.verdict = "candidate"
        with mock.patch.object(runner, "_cause", side_effect=gate.GaveWay("instance part")):
            self.assertEqual(self.cycle(EDITS), 0)
        held, = self.held()
        self.assertTrue(held["gave_way"])
        self.assertEqual(self.plugin(), NEW)

    def test_one_held_off_the_code_goes_back_there(self):
        self.hold_one()
        self.waiting = True
        self.regate()
        held, = self.held()
        self.assertEqual((held["tries"], held["on_code"], self.plugin()), (0, False, trx.COMMITTED))

    def test_a_verdict_not_reached_twice_is_no_longer_hurried(self):
        self.give_way()
        self.waiting, self.verdict = False, "baseline"
        self.regate()
        held, = self.held()
        self.assertEqual((held["tries"], held["gave_way"]), (1, False))


class SchedulerTest(unittest.TestCase):
    def test_it_is_gated_again_a_minute_after_the_last_attempt_not_an_hour(self):
        for gave_way, starts in ((True, 1), (False, 0)):
            with self.subTest(gave_way=gave_way):
                started, st = [], autonomy.WarmState()
                st.regated_pass["kiln"] = "p"
                st.regated_at["kiln"] = time.monotonic() - autonomy.GAVE_WAY_RETRY_S - 1
                with mock.patch.object(gate_held, "waiting", return_value=["kiln"]), \
                        mock.patch.object(gate_held, "pending", return_value=[{"id": "1", "gave_way": gave_way}]), \
                        mock.patch.object(autonomy, "_awake", return_value=""), \
                        mock.patch.object(autonomy, "paused", return_value=False), \
                        mock.patch.object(autonomy, "restart_request", return_value=None), \
                        mock.patch.object(gate, "commits_id", return_value="c"), \
                        mock.patch.object(gate, "shared_key", return_value={}), \
                        mock.patch.object(gate, "recorded_pass", return_value={"passed_at": "p"}):
                    autonomy.regate_recorded({}, st, lambda a: started.append(a) or object())
                self.assertEqual(len(started), starts)

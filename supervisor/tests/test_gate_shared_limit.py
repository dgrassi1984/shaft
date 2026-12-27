"""#243: the shared supervisor tests' time limit comes from their recent passing runs, and a change whose only failure
is that limit running out stays on the instance's code instead of being taken off.

Measured 2026-11-13..20: 71 of 164 hourly warm-ups timed out at the fixed 300 s, green runs had crept from about 120 s
to 250-299 s at the same test count, and five instance changes were reverted with the timeout as their only cause (one
waited 7 h 21 for its re-gate). An instance's own test of its live data also rolled back six template merges."""
from __future__ import annotations

import io
import json
import shutil
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
import unittest

from supervisor import broker as broker_mod, core, gate, gate_held, runner as runner_mod
from supervisor import __main__ as cli
from supervisor.tests import test_gate as tg
from supervisor.tests import test_run_transaction as trx
from supervisor.tests.test_gate_held import EDITS, EDITS_OTHER, NEW, OTHER, OWN_FAIL, HeldCase

OWN_TEST = ("import unittest\n\nclass T(unittest.TestCase):\n"
            "    def test_own(self):\n        self.fail('mine')\n")


class SharedLimitTest(unittest.TestCase):
    """shared_limit learns from PARTS_LOG: the passing shared runs no other run of a part overlapped."""

    def setUp(self):
        self.sup = Path(tempfile.mkdtemp(prefix="shaft-limit-"))
        self.addCleanup(shutil.rmtree, self.sup, True)
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        self.now = datetime.now()

    def run_(self, start_min: float, seconds: float, part="shared", ok=True, tests=4900, **more):
        start = self.now - timedelta(minutes=start_min)
        with (self.sup / gate.PARTS_LOG).open("a") as f:
            f.write(json.dumps({"part": part, "label": "abc", "start": start.isoformat(timespec="milliseconds"),
                                "end": (start + timedelta(seconds=seconds)).isoformat(timespec="milliseconds"),
                                "ok": ok, "tests_run": tests, "limit_s": 300, "pid": 1, **more}) + "\n")

    def test_too_few_runs_keep_the_stage_limit_and_say_so(self):
        for i in range(gate.LIMIT_RUNS - 1):
            self.run_(60 * (i + 1), 250)
        limit, how, runs = gate.shared_limit(300)
        self.assertEqual(limit, 300)
        self.assertEqual(len(runs), gate.LIMIT_RUNS - 1)
        self.assertIn(f"{gate.LIMIT_RUNS - 1} of the {gate.LIMIT_RUNS} passing runs measured alone", how)

    def test_bug243_limit_is_twice_the_95th_percentile_of_alone_passing_runs(self):
        for i, s in enumerate((200, 210, 220, 230, 240, 250, 260, 270, 280, 290)):
            self.run_(60 * (i + 1), s)
        limit, how, runs = gate.shared_limit(300)
        self.assertEqual(limit, 2 * 290)          # the 95th percentile of ten is the largest
        self.assertGreater(limit, 300, "the fixed 300 s that timed out 71 of 164 warm-ups")
        self.assertEqual(len(runs), 10)
        self.assertIn("passing runs measured alone", how)

    def test_overlapped_failed_timed_out_old_and_empty_runs_are_not_learned_from(self):
        for i in range(5):
            self.run_(60 * (i + 1), 100)
        self.run_(10, 900)                         # overlapped by an instance part of another gate
        self.run_(8, 30, part="instance")
        self.run_(500, 900, ok=False)              # failed
        self.run_(520, 900, ok=None)               # timed out
        self.run_(60 * 24 * (gate.LIMIT_DAYS + 1), 900)   # too old
        self.run_(540, 900, tests=0)               # ran no test
        limit, _, runs = gate.shared_limit(150)
        self.assertEqual(limit, 200)
        self.assertEqual({r["seconds"] for r in runs}, {100})

    def test_a_run_begun_before_the_window_still_overlaps_one_inside_it(self):
        """Codex review: a part that began before the 14-day cutoff was dropped before the overlap check."""
        days = 60 * 24 * gate.LIMIT_DAYS
        for i in range(5):
            self.run_(60 * (i + 1), 100)
        self.run_(days - 1, 600)                   # inside the window, by a minute
        self.run_(days + 2, 600, part="instance")  # began before it, ran across that run
        self.assertNotIn(600, {r["seconds"] for r in gate._alone_passes()})

    def test_an_instances_own_tests_have_a_limit_of_their_own(self):
        for i in range(6):
            self.run_(60 * (i + 1), 200, part=gate.OWN, instance="wisp")
            self.run_(60 * (i + 1) + 20, 20, part=gate.OWN, instance="kiln")
        self.assertEqual(gate.own_limit("wisp", 300)[0], 400)
        self.assertEqual(gate.own_limit("kiln", 300)[0], 300)
        self.assertEqual(gate.own_limit("new", 300)[0], 300)
        self.assertEqual(gate.shared_limit(300)[2], [])              # and are no run of the shared part

    def test_never_under_the_stage_limit(self):
        for i in range(6):
            self.run_(60 * (i + 1), 20)
        self.assertEqual(gate.shared_limit(300)[0], 300)


class OwnTestsLateTest(tg.SharedFixtureCase):
    """The real gate: an instance's own tests are recorded under its name, and running out of time is no finding."""

    def own(self, body: str, **gate_options):
        (self.inst / "tests").mkdir()
        (self.inst / "tests" / "test_own.py").write_text(
            "import time, unittest\n\nclass T(unittest.TestCase):\n    def test_own(self):\n        " + body + "\n")
        sup = Path(tempfile.mkdtemp(prefix="shaft-own-late-"))
        self.addCleanup(shutil.rmtree, sup, True)
        with mock.patch.object(core, "SUP_DIR", sup), mock.patch("supervisor.core.log"):
            ok, out = self.gate(**gate_options)
        rows = [json.loads(line) for line in (sup / gate.PARTS_LOG).read_text().splitlines()]
        return ok, out, [(r["instance"], r["ok"], r["tests_run"]) for r in rows if r["part"] == gate.OWN]

    def test_a_pass_is_recorded_with_its_tests(self):
        ok, out, rows = self.own("pass", timeout_s=60)
        self.assertTrue(ok, out)
        self.assertEqual(rows, [(self.inst.name, True, 1)])

    def test_out_of_time_is_late_not_a_failure_found(self):
        # Only the sleeping own tests need a short limit.
        real = gate.own_limit
        with mock.patch.object(gate, "own_limit", side_effect=lambda instance, floor_s: real(instance, 6)):
            ok, out, rows = self.own("time.sleep(60)")
        self.assertFalse(ok)
        self.assertTrue(out.late, out)
        self.assertEqual(out.cause, "candidate")                     # the instance's own change is still not kept
        self.assertEqual(rows, [(self.inst.name, None, None)])

    def test_patience_gives_more_than_the_limit_whatever_set_it(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-patience-"))
        self.addCleanup(shutil.rmtree, sup, True)
        (self.inst / "tests").mkdir()
        (self.inst / "tests" / "test_own.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n"
                                                         "    def test_own(self):\n        pass\n")
        with mock.patch.object(core, "SUP_DIR", sup), mock.patch("supervisor.core.log"), \
                mock.patch.object(gate, "own_limit", return_value=(1000, "derived", [])):
            gate.run_tests(self.inst, Path.home(), patience=3)
        rows = [json.loads(line) for line in (sup / gate.PARTS_LOG).read_text().splitlines()]
        self.assertEqual([r["limit_s"] for r in rows if r["part"] == gate.OWN], [3000])

    def test_a_failed_test_is_never_late(self):
        ok, out, _ = self.own("self.fail('mine')", timeout_s=60)
        self.assertFalse(ok)
        self.assertFalse(out.late)


class WaitsTest(tg.SharedFixtureCase):
    """The real gate: a shared part out of time no longer stops the checks of the change."""

    def gate_hanging(self) -> gate.Output:
        self.hang_flag.write_text("x")
        sup = Path(tempfile.mkdtemp(prefix="shaft-waits-"))
        self.addCleanup(shutil.rmtree, sup, True)
        # Only the deliberately hanging shared part needs a short limit.
        real = gate.shared_limit
        with mock.patch.object(core, "SUP_DIR", sup), mock.patch("supervisor.core.log"), \
                mock.patch.object(gate, "shared_limit", side_effect=lambda floor_s: real(3)):
            ok, out = self.gate()
        self.assertFalse(ok, out)
        rows = [json.loads(line) for line in (sup / gate.PARTS_LOG).read_text().splitlines()]
        self.assertEqual([(r["part"], r["ok"]) for r in rows][:1], [("shared", None)])   # the timeout is recorded
        return out

    def test_bug243_shared_timeout_alone_waits_and_the_change_s_checks_ran(self):
        out = self.gate_hanging()
        self.assertTrue(out.waits, out)
        self.assertEqual(out.cause, "baseline")
        self.assertIn("ran out of time", out.why)
        self.assertIn("-- instance part: 1 tests --", out)          # the check that reads the change still ran
        self.assertIn("its limit: 3 s, the stage limit", out)        # and the gate says how its limit was set

    def test_a_failing_check_of_the_change_beside_it_is_the_change_s(self):
        (self.inst / "tests").mkdir()
        (self.inst / "tests" / "test_own.py").write_text(OWN_TEST)
        out = self.gate_hanging()
        self.assertFalse(out.waits)
        self.assertEqual(out.cause, "candidate")

    def test_own_tests_alone_name_what_fails(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-own-alone-"))
        self.addCleanup(shutil.rmtree, sup, True)
        with mock.patch("supervisor.core.log"), mock.patch.object(core, "SUP_DIR", sup):
            self.assertIsNone(gate.own_tests_failures(self.inst, Path.home(), env_root=self.inst))   # no tests
            (self.inst / "tests").mkdir()
            (self.inst / "tests" / "test_own.py").write_text(OWN_TEST)
            got = gate.own_tests_failures(self.inst, Path.home(), env_root=self.inst)
        self.assertTrue(got and "test_own" in next(iter(got)), got)
        self.assertIn("AssertionError: mine", next(iter(got.values())))


class DeferredBeforeReplyTest(tg.SharedFixtureCase):
    """Regression 2026-12-15: the operator's reply waited 648 s while the settle before it ran the shared supervisor
    tests (a warm-up had failed on a flake under load 38, so no pass was recorded). Under gate.shared_deferred the
    shared part is read from its record or not run at all, and the change is held on the code (#243)."""

    def deferred_gate(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-deferred-"))
        self.addCleanup(shutil.rmtree, sup, True)
        with mock.patch.object(core, "SUP_DIR", sup), mock.patch("supervisor.core.log"), gate.shared_deferred():
            ok, out = self.gate()
        parts = sup / gate.PARTS_LOG
        rows = [json.loads(line) for line in parts.read_text().splitlines()] if parts.exists() else []
        return ok, out, [r["part"] for r in rows]

    def test_no_record_the_shared_part_is_not_run_and_the_change_waits(self):
        ok, out, parts = self.deferred_gate()
        self.assertFalse(ok, out)
        self.assertEqual(self.runs(), 0, "the shared tests ran while the operator waited for his reply")
        self.assertNotIn("shared", parts)
        self.assertTrue(out.waits, out)                               # held on the code, never reverted for it
        self.assertEqual(out.cause, "baseline")
        self.assertIn("no current pass of the shared supervisor tests", out.why)
        self.assertIn("-- instance part: 1 tests --", out)            # the check that reads the change still ran
        self.assertFalse(self.record().exists())

    def test_a_recorded_pass_is_read_as_usual(self):
        self.assertTrue(self.gate()[0])
        ok, out, _ = self.deferred_gate()
        self.assertTrue(ok, out)
        self.assertEqual(self.runs(), 1)
        self.assertIn("not run again --", out)

    def test_a_failing_check_of_the_change_is_still_the_change_s(self):
        (self.inst / "tests").mkdir()
        (self.inst / "tests" / "test_own.py").write_text(OWN_TEST)
        ok, out, _ = self.deferred_gate()
        self.assertFalse(ok)
        self.assertFalse(out.waits)
        self.assertEqual(out.cause, "candidate")

    def test_the_mode_ends_with_its_context(self):
        with gate.shared_deferred():
            self.assertTrue(gate._DEFER_SHARED.get())
        self.assertFalse(gate._DEFER_SHARED.get())
        self.assertTrue(self.gate()[0])                               # outside it, the shared part runs as before
        self.assertEqual(self.runs(), 1)


class HoldOnCodeCase(HeldCase):
    def fake_gate(self, root, home, env_root=None, data_root=None):
        if self.verdict != "waits":
            return super().fake_gate(root, home, env_root, data_root)
        self.gated.append((root / "plugins" / "text_stats" / "main.py").read_text())
        out = gate.Output("== supervisor invariants (abc) ==\n-- shared part: timed out --\n-- instance part: 1 tests --\n",
                          "baseline", "the shared supervisor tests ran out of time (300 s)", [])
        out.waits = True
        return False, out

    def hold_on_code(self) -> dict:
        self.verdict = "waits"
        self.assertEqual(self.cycle(EDITS), 0)
        held, = self.held()
        return held


class HoldOnCodeTest(HoldOnCodeCase):
    def test_bug243_timeout_only_change_stays_on_the_code_uncommitted(self):
        held = self.hold_on_code()
        self.assertEqual(self.plugin(), NEW, "reverted although only the shared tests' clock failed (#243)")
        self.assertNotEqual(self.code_status(), "", "held on the code is not committed")
        self.assertTrue(held["on_code"])
        self.assertEqual(self.rows()[-1]["outcome"], "held")
        told, = self.told()
        self.assertIn("held on my code", told)
        self.assertIn("I can use it now", told)
        self.assertIn("still on my code", self.record())

    def test_the_next_run_starts_from_it_without_gating_it(self):
        self.hold_on_code()
        gated = len(self.gated)
        self.verdict = "pass"
        self.assertEqual(self.cycle(), 0)                    # not refused: its code is not "unapproved"
        self.assertEqual(self.plugin(), NEW)
        self.assertEqual(len(self.gated), gated)             # nothing of it gated by the next run
        self.assertEqual(len(self.held()), 1)

    def test_re_gate_on_green_keeps_and_commits_it(self):
        held = self.hold_on_code()
        self.verdict = "pass"
        self.regate()
        self.assertEqual(self.plugin(), NEW)
        self.assertEqual(self.code_status(), "", "kept but not committed")
        self.assertEqual(self.held(), [])
        self.assertIn("re-gated: kept", self.told()[-1])
        self.assertEqual(self.rows()[-1]["result"], "kept")
        self.assertEqual(self.gated[-1], NEW)
        self.assertIn(held["id"], self.logs())

    def test_re_gate_that_fails_on_the_change_puts_its_base_back(self):
        self.hold_on_code()
        self.verdict = "candidate"
        self.regate()
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.assertEqual(self.held(), [])
        self.assertIn("re-gated: failed", self.told()[-1])
        self.assertIn(OWN_FAIL, self.told()[-1])

    def test_out_of_time_again_it_stays_on_the_code_and_counts_a_try(self):
        self.hold_on_code()
        self.regate()                                        # verdict still "waits"
        held, = self.held()
        self.assertEqual(held["tries"], 1)
        self.assertTrue(held["on_code"])
        self.assertEqual(self.plugin(), NEW)
        self.assertIn("stays on my code", self.told()[-1])

    def test_a_red_baseline_at_its_re_gate_takes_it_off_and_holds_it_as_before(self):
        self.hold_on_code()
        self.verdict = "baseline"
        self.regate()
        held, = self.held()
        self.assertFalse(held["on_code"])
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.verdict = "pass"
        self.regate()                                        # held off the code: put back and gated as before
        self.assertEqual(self.plugin(), NEW)
        self.assertEqual(self.held(), [])

    def test_a_run_that_changes_nothing_never_approves_it(self):
        """Codex review: a no-edit run recorded the held bytes as approved, so dropping the hold left them ungated."""
        held = self.hold_on_code()
        self.verdict = "pass"
        self.assertEqual(self.cycle(), 0)                    # changes nothing: no gate
        with mock.patch.object(core, "SUP_DIR", self.sup):
            gate_held.drop("kiln", held["id"])               # as a withdrawal would
        gated = len(self.gated)
        self.assertEqual(self.cycle(), 0)
        self.assertEqual(len(self.gated), gated + 1)         # the next run's reconcile gates it, never takes it as approved
        self.assertEqual(self.gated[-1], NEW)

    def test_a_later_passing_change_commits_it_with_it(self):
        """Codex review: a later change that may depend on it was committed without it."""
        self.hold_on_code()
        self.verdict = "pass"
        self.assertEqual(self.cycle("import pathlib\npathlib.Path('shaft/extra.py').write_text('X = 1\\n')\n"), 0)
        self.assertEqual(self.plugin(), NEW)
        self.assertEqual(self.code_status(), "", "the held file left out of the later commit")
        self.assertEqual(self.held(), [])
        self.assertIn("passed the gate with a later change", self.told()[-1])

    def test_a_re_gate_whose_commit_fails_stays_held(self):
        """Codex review: a failed commit was reported kept and the hold dropped."""
        self.hold_on_code()
        self.verdict = "pass"
        with mock.patch.object(runner_mod, "commit_state", return_value=False):
            self.regate()
        self.assertEqual(len(self.held()), 1)
        self.assertIn("could not be committed", self.told()[-1])

    def test_withdrawing_it_says_it_is_still_on_the_code(self):
        held = self.hold_on_code()
        with mock.patch.object(core, "SUP_DIR", self.sup):
            answer = gate_held.withdrawal("kiln", held["id"], "not needed", gate_held.pending("kiln"))[1]
        self.assertIn("still on my code", answer)

    def test_superseded_by_a_later_kept_change_it_is_dropped(self):
        self.hold_on_code()
        self.verdict = "pass"
        self.assertEqual(self.cycle(EDITS_OTHER), 0)         # the same file written again, and kept
        self.assertEqual(self.plugin(), OTHER)
        self.regate()
        self.assertEqual(self.plugin(), OTHER)
        self.assertEqual(self.held(), [])
        self.assertIn("superseded", self.told()[-1])


class TemplateMergeTest(unittest.TestCase):
    """shaft update: the instance's own tests failing the same way before the merge never roll it back."""
    NAME = "FAIL: test_live_file_has_no_undated_row (t.T)"

    def output(self, own_only=True):
        out = gate.Output("== instance tests ==\nFAIL", "candidate", "my own tests fail", [self.NAME])
        out.own_only = own_only
        return out

    def check(self, after, before, own_only=True, pre_merge=None):
        with mock.patch("supervisor.protected.copy") as copy, \
                mock.patch.object(gate, "own_tests_failures", side_effect=[after, before]) as own, \
                mock.patch.object(cli, "log"):
            copy.return_value.__enter__.return_value = Path("/tmp/copy")
            got = cli._fails_without_merge("kiln", Path("/tmp/kiln"), {} if pre_merge is None else pre_merge,
                                           self.output(own_only))
        return got, own

    def test_bug243_a_live_data_test_failing_the_same_way_before_the_merge_keeps_the_merge(self):
        same = {self.NAME: "AssertionError: Lists differ: [] != ['- an undated row']"}
        got, own = self.check(same, dict(same))
        self.assertEqual(got, [self.NAME])
        self.assertEqual(own.call_count, 2)

    def test_the_same_test_failing_another_way_rolls_it_back(self):
        """Codex review: the header alone is not the failure. FileNotFoundError before, AttributeError after."""
        got, _ = self.check({self.NAME: "AttributeError: 'module' object has no attribute 'x'"},
                            {self.NAME: "FileNotFoundError: notes/topics.md"})
        self.assertEqual(got, [])

    def test_a_test_the_merge_broke_still_rolls_it_back(self):
        self.assertEqual(self.check({self.NAME: "AssertionError: x"}, {})[0], [])
        self.assertEqual(self.check({self.NAME: "AssertionError: x"}, None)[0], [])   # could not tell

    def test_only_when_the_own_tests_are_the_only_failure(self):
        got, own = self.check({}, {}, own_only=False)
        self.assertEqual(got, [])
        own.assert_not_called()

    def test_signatures_read_the_exception_not_the_header(self):
        report = ("======================================================================\n"
                  "ERROR: test_a (t.T.test_a)\n"
                  "----------------------------------------------------------------------\n"
                  "Traceback (most recent call last):\n  File \"t.py\", line 3, in test_a\n    open('x')\n"
                  "FileNotFoundError: [Errno 2] No such file: 'x' at 0x10abc\n\n"
                  "======================================================================\n"
                  "FAIL: test_b (t.T.test_b)\n"
                  "----------------------------------------------------------------------\n"
                  "Traceback (most recent call last):\n  File \"t.py\", line 6, in test_b\n    self.assertEqual(1, 2)\n"
                  "AssertionError: 1 != 2\n\n"
                  "----------------------------------------------------------------------\nRan 2 tests in 0.001s\n")
        self.assertEqual(gate.failure_signatures(report), {
            "ERROR: test_a (t.T.test_a)": "FileNotFoundError: [Errno 2] No such file: 'x' at 0x…",
            "FAIL: test_b (t.T.test_b)": "AssertionError: 1 != 2"})


class ChannelRetryTest(unittest.TestCase):
    def test_a_retry_closes_only_the_session_that_failed(self):
        """Codex review of #241: two requests timing out on one step; the second must not close the first's new one."""
        import threading
        b = broker_mod.Broker.__new__(broker_mod.Broker)
        b.name, b._log, b._channel_lock = "kiln", mock.Mock(), threading.Lock()
        failed, replacement = mock.Mock(), mock.Mock()
        b.channel = replacement
        with mock.patch("supervisor.core.log"):
            b._channel_retry("codex/gpt-6-astra", failed)
        self.assertIs(b.channel, replacement)
        replacement.close.assert_not_called()
        failed.close.assert_called_once()


class BudgetReportTest(unittest.TestCase):
    def test_budget_reports_the_shared_limit_and_its_runs(self):
        runs = [{"label": "abc", "start": "2026-11-20T03:00:00.000", "seconds": 140.0}] * 5
        part = (True, "", "", 4900, 120.0)
        with mock.patch.object(gate, "committed_tree", return_value=(Path("/tmp/t"), "abc")), \
                mock.patch.object(gate, "shared_limit", return_value=(400, "400 s: 2 × the 95% of 5 passing runs", runs)), \
                mock.patch.object(gate, "_part", return_value=part) as ran, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(gate.budget(300), 0)
        text = out.getvalue()
        self.assertIn("shared part's limit: 400 s: 2 × the 95% of 5 passing runs", text)
        self.assertIn("from: 11-20 03:00 140s", text)
        self.assertEqual([c.args[0] for c in ran.call_args_list], ["instance", "shared"])
        self.assertEqual(ran.call_args_list[1].args[3], 400)   # the shared part runs within its own limit


if __name__ == "__main__":
    unittest.main()


class StackedHoldsTest(unittest.TestCase):
    """Codex review of the deferred shared tests (2026-12-15): with the settle before each reply holding a change on
    the code, two holds can stack on one file and two independent holds can be re-gated in one pass."""

    def setUp(self):
        self.sup = Path(tempfile.mkdtemp(prefix="shaft-stacked-"))
        self.addCleanup(shutil.rmtree, self.sup, True)
        patcher = mock.patch.object(core, "SUP_DIR", self.sup)
        patcher.start()
        self.addCleanup(patcher.stop)

    def hold(self, before: dict, after: dict, paths: list[str]) -> str:
        hid = gate_held.save("ember", "abc", before, after, paths, "deferred", [], on_code=True)
        import time
        time.sleep(0.002)   # ids sort by time
        return hid

    def test_a_no_change_settle_never_approves_the_middle_of_two_stacked_holds(self):
        a, b, c = {"p.py": b"A"}, {"p.py": b"B"}, {"p.py": b"C"}
        self.hold(a, b, ["p.py"])                               # one reply: A held as B
        self.hold(b, c, ["p.py"])                               # the next: B held as C
        got = runner_mod._without_held("ember", dict(c), None, committed=False)
        self.assertEqual(got, a, "B, never through a shared pass, was recorded as approved")

    def test_a_hold_kept_as_a_rider_is_not_re_gated_from_its_stale_record(self):
        first = self.hold({"a.py": b"A0"}, {"a.py": b"A1"}, ["a.py"])
        second = self.hold({"b.py": b"B0"}, {"b.py": b"B1"}, ["b.py"])
        code = {"a.py": b"A1", "b.py": b"B1"}
        settled = []

        def settle(name, root, kind, before, *a, regating=None, outcome=None, **k):
            settled.append(regating["id"])
            gate_held.drop(name, second)                        # kept with the first, as _retire_riders does
            outcome["result"] = "kept"
            return True

        root = Path(tempfile.mkdtemp(prefix="shaft-stacked-root-"))
        self.addCleanup(shutil.rmtree, root, True)
        with mock.patch.object(runner_mod, "_reconcile", return_value=code), \
                mock.patch.object(runner_mod, "_snapshot", side_effect=lambda r, c=None: c), \
                mock.patch.object(runner_mod, "_settle", side_effect=settle), \
                mock.patch.object(runner_mod, "_tell"), mock.patch.object(runner_mod, "log"), \
                mock.patch.object(runner_mod, "instance_root", return_value=root), \
                mock.patch("supervisor.core.paused", return_value=False), \
                mock.patch.object(runner_mod, "run_lock", return_value=mock.MagicMock()):
            runner_mod.regate_held("ember")                     # raised FileNotFoundError on the second's base
        self.assertEqual(settled, [first])
        self.assertEqual(gate_held.pending("ember"), [])

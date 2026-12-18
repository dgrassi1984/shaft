"""Bug, 2026-12-03: after every cycle the judges held the instance for 70–406 s (judge_pending), and a reply to the
operator could only have it once they were done. The judges freeze the recent cycles' mutable evidence first.
The instance is then lent while the backlog is selected and judges are asked in order, each seeing the earlier
verdicts of the batch. A reply may change the files without changing the just-finished cycle's evidence.
Two graders (the measurement and `shaft stats`) never judge one
cycle twice, a waiting reply is told it waits for a measurement, and every reply logs what it waited for."""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import commitments, core, idle, judge, judge_probe, metrics
from supervisor.tests import test_measurement as tm

VERDICT = tm.JudgingTest.VERDICT


def cycle(ts: str, goal: str, path: str = "notes/a.md", **extra) -> dict:
    return {"ts": ts, "kind": "live", "intent": {"goal": goal, "success_criterion": "c", "confidence": 50},
            "finish": {"criterion_met": "yes"},
            "tools": [{"tool": "write_file", "args": json.dumps({"path": path, "content": "x"}), "result": "ok"}],
            **extra}


class JudgesReadThenLendTest(tm.InstanceDirCase):
    def test_judges_grade_what_was_read_before_the_instance_was_lent(self):
        (self.root / "notes").mkdir()
        (self.root / "notes" / "a.md").write_text("ORIGINAL-CANARY")
        self.episode(cycle("2026-10-13T12:10:00", "first goal"))
        self.episode(cycle("2026-10-13T12:20:00", "second goal"))
        events, cases = [], []

        def lend():   # a reply takes the instance and rewrites the file the cycles wrote
            events.append("lent")
            (self.root / "notes" / "a.md").write_text("CHANGED-BY-A-REPLY")

        def ask(system, case, schema, purpose, **kw):
            events.append("ask")
            cases.append(case)
            return dict(VERDICT)
        with mock.patch.object(judge, "available", return_value=True), mock.patch.object(judge, "ask", ask):
            self.assertEqual(metrics.judge_pending("m", lend=lend), 2)
        self.assertEqual(events, ["lent", "ask", "ask"])            # lent before any judge is asked
        for case in cases:
            self.assertIn("ORIGINAL-CANARY", case)                    # the evidence as the cycle left it
            self.assertNotIn("CHANGED-BY-A-REPLY", case)
        prior = [c.split("earlier judged goals")[1] for c in cases]
        self.assertIn("first goal", prior[1])                          # earlier verdicts of the batch, as before
        self.assertIn("none: this is its first judged cycle", prior[0])
        self.assertEqual([j["goal"] for j in metrics.judgments("m")], ["first goal", "second goal"])

    def append_daily(self, ep):
        path = self.root / "memory/episodes" / f"{ep['ts'][:10]}.jsonl"
        with path.open("a") as f:
            f.write(json.dumps(ep) + "\n")

    def test_2026_12_18_no_old_episode_file_is_opened_before_lending(self):
        now = datetime(2026, 12, 18, 12)
        for days in range(4, 66):
            self.append_daily({"kind": "talk", "role": "user", "ts": (now - timedelta(days=days)).isoformat(),
                               "content": "ancient"})
        for days in range(4):
            self.append_daily({"kind": "talk", "role": "user", "ts": (now - timedelta(days=days)).isoformat(),
                               "content": f"recent {days}"})
        older = cycle((now - timedelta(days=3)).isoformat(), "older pending")
        ep = cycle(now.isoformat(), "latest")
        self.append_daily(older)
        self.append_daily(ep)
        expected = [metrics._provenance_evidence("m", e) for e in (older, ep)]
        opened = []
        original = core._open_file_beneath

        def opening(root, parts, *args, **kwargs):
            if tuple(parts[:2]) == ("memory", "episodes"):
                opened.append(parts[-1])
            return original(root, parts, *args, **kwargs)

        def lend():
            self.assertEqual(sorted(opened), [f"2026-12-{day}.jsonl" for day in range(15, 19)])

        with mock.patch.object(core, "_open_file_beneath", side_effect=opening), \
             mock.patch.object(judge, "available", return_value=True), \
             mock.patch.object(metrics, "_grade_pending", return_value=0) as grade:
            metrics.judge_pending("m", lend=lend)
        self.assertEqual([c["provenance"] for c in grade.call_args.args[2]], expected)
        self.assertGreater(len(opened), 4)

    def test_no_evidence_is_read_before_lending_for_cycles_the_draw_left_out(self):
        """Most recent cycles are unsampled, hundreds in four days: reading each one's files before lending would
        put the operator's wait back (2026-12-18)."""
        eps = [cycle(f"2026-12-18T12:{i:02d}:00", str(i)) for i in range(3)]
        for ep in eps:
            self.append_daily(ep)
        left = metrics._unsampled_path("m")
        left.parent.mkdir(parents=True, exist_ok=True)
        left.write_text("".join(json.dumps({"episode_ts": ep["ts"]}) + "\n" for ep in eps[:2]))
        read = []
        real = metrics._pending_evidence

        def evidence(name, ep, *args, **kwargs):
            read.append(ep["ts"])
            return real(name, ep, *args, **kwargs)

        def lend():
            self.assertEqual(read, [eps[2]["ts"]])

        with mock.patch.object(metrics, "_pending_evidence", side_effect=evidence), \
             mock.patch.object(judge, "available", return_value=True), \
             mock.patch.object(metrics, "_grade_pending", return_value=0):
            metrics.judge_pending("m", lend=lend)
        self.assertEqual(read, [eps[2]["ts"]])

    def test_reply_changes_neither_frozen_case_nor_episode_set_even_in_same_second(self):
        (self.root / "notes").mkdir()
        (self.root / "notes/a.md").write_text("ORIGINAL")
        (self.root / "config.env").write_text("LLM_MODEL=fixture-original\n")
        (self.root / "self/goals.md").write_text("## Original goal")
        ep = cycle("2026-12-18T12:00:00", "latest")
        self.append_daily(ep)
        self.append_daily({"kind": "talk", "ts": "2026-11-18T12:00:00", "role": "user", "content": "old"})
        with mock.patch.object(judge, "available", return_value=True):
            expected = metrics._pending_cases("m", [])

        def lend():
            (self.root / "notes/a.md").write_text("CHANGED")
            (self.root / "config.env").write_text("LLM_MODEL=fixture-changed\n")
            (self.root / "self/goals.md").write_text("## Changed goal")
            self.append_daily({"kind": "talk", "ts": ep["ts"], "role": "user", "content": "new talk"})
            self.append_daily(cycle("2026-12-18T12:00:00", "new same-second cycle"))
            self.append_daily(cycle("2026-11-18T13:00:00", "appended to old day"))
            self.append_daily(cycle("2026-12-19T00:00:00", "new day"))

        with mock.patch.object(judge, "available", return_value=True), \
             mock.patch.object(metrics, "_grade_pending", return_value=0) as grade:
            metrics.judge_pending("m", lend=lend)
            self.assertEqual(grade.call_args.args[2], expected)

    def test_mixed_history_matches_one_pass_cases_and_verdict_order(self):
        eps = [cycle(f"2026-12-18T12:{i:02d}:00", goal) for i, goal in enumerate(
            ("judged", "unsampled", "idle", "cited", "no intent", "graded", "unreadable", "later"))]
        for ep in eps[:4]:
            ep["ts"] = ep["ts"].replace("2026-12-18", "2026-12-10")
        eps[4]["intent"] = None
        eps[6]["tools"].append({"args": "{}"})
        for ep in eps:
            self.append_daily(ep)
        path = metrics._judgments_path("m")
        path.parent.mkdir(parents=True)
        initial = json.dumps(tm.judgment(eps[0]["ts"], "yes")) + "\n"
        path.write_text(initial)
        left = metrics._unsampled_path("m")
        left.write_text("".join(json.dumps({"episode_ts": ep["ts"]}) + "\n" for ep in (eps[1], eps[3])))
        with mock.patch.object(commitments, "ledger", return_value={"example": {
                 "status": "kept", "evidence": eps[3]["ts"]}}), \
             mock.patch.object(idle, "exits", return_value={eps[2]["ts"], eps[3]["ts"]}), \
             mock.patch.object(judge, "available", return_value=True), \
             mock.patch.object(judge, "pick", return_value="fixture-judge"), \
             mock.patch.object(judge, "ask", side_effect=lambda *a, **kw: dict(VERDICT)) as ask, \
             mock.patch.object(metrics, "second_sampled", return_value=False), \
             mock.patch.object(metrics, "log"), \
             mock.patch.object(metrics, "_grade_pending", wraps=metrics._grade_pending) as grade:
            self.assertEqual(metrics.judge_pending("m"), 3)
            old_cases = grade.call_args.args[2]
            old_verdicts = [j["episode_ts"] for j in metrics.judgments("m")]
            old_asks = ask.call_args_list
            self.assertEqual([c["ep"]["ts"] for c in old_cases], [e["ts"] for e in eps[3:]])
            self.assertEqual(old_verdicts, [eps[0]["ts"], *[e["ts"] for e in eps[3:6]]])
            self.assertTrue(old_cases[0]["cited"])
            self.assertIn("unreadable", old_cases[3])
            path.write_text(initial)
            metrics._draws_path("m").unlink(missing_ok=True)
            ask.reset_mock()
            self.assertEqual(metrics.judge_pending("m", lend=lambda: None), 3)
            self.assertEqual(grade.call_args.args[2], old_cases)
            self.assertEqual([j["episode_ts"] for j in metrics.judgments("m")], old_verdicts)
            self.assertEqual(ask.call_args_list, old_asks)

    def test_without_a_judge_nothing_is_read_past_the_first_cycle_that_needs_one(self):
        self.episode(cycle("2026-10-13T12:10:00", "g"))
        lent = []
        with mock.patch.object(judge, "available", return_value=False), \
             mock.patch.object(metrics, "_written_files") as read:
            self.assertEqual(metrics.judge_pending("m", lend=lambda: lent.append(1)), 0)
        read.assert_not_called()
        self.assertEqual(lent, [1])                                    # lent all the same: nothing left to read

    def test_two_graders_never_judge_one_cycle_twice(self):
        """`shaft stats` judges pending cycles too, with no run lock: it must not race the measurement."""
        self.episode(cycle("2026-10-13T12:10:00", "g"))
        asked = []

        def ask(system, case, schema, purpose, **kw):
            asked.append(case)
            time.sleep(0.3)
            return dict(VERDICT)
        results = []
        with mock.patch.object(judge, "available", return_value=True), mock.patch.object(judge, "ask", ask):
            threads = [threading.Thread(target=lambda: results.append(metrics.judge_pending("m"))) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
        self.assertEqual(sorted(results), [0, 1])
        self.assertEqual(len(asked), 1)
        self.assertEqual(len(metrics.judgments("m")), 1)


    def test_an_unreadable_later_cycle_never_costs_the_verdict_of_an_earlier_one(self):
        """Codex review: reading every case first let one bad cycle (a tool record with no name) stop the whole batch,
        so the valid cycle before it was never judged, at every measurement."""
        self.episode(cycle("2026-10-13T12:10:00", "good"))
        bad = cycle("2026-10-13T12:20:00", "bad")
        bad["tools"].append({"args": "{}"})
        self.episode(bad)
        with mock.patch.object(judge, "available", return_value=True), \
             mock.patch.object(judge, "ask", return_value=dict(VERDICT)), mock.patch.object(metrics, "log") as log:
            self.assertEqual(metrics.judge_pending("m"), 1)
        self.assertEqual([j["goal"] for j in metrics.judgments("m")], ["good"])
        self.assertTrue(any("could not be read" in c.args[0] for c in log.call_args_list))

    def test_a_failing_judge_leaves_the_later_cycles_undrawn(self):
        """Codex review: drawing the whole backlog before the first judge call kept draws, and left-outs, for cycles
        the judges never reached; the draw is made in grading order again."""
        self.episode(cycle("2026-10-13T12:10:00", "first"))
        self.episode(cycle("2026-10-13T12:20:00", "second"))
        with mock.patch.object(judge, "available", return_value=True), \
             mock.patch.object(judge, "ask", side_effect=judge.JudgeError("down")):
            self.assertEqual(metrics.judge_pending("m"), 0)
        self.assertEqual(set(metrics._draws("m")), {"2026-10-13T12:10:00"})
        self.assertEqual(metrics.unsampled("m"), set())

    def test_the_measurement_never_waits_for_another_grader(self):
        """Codex review: `shaft stats` judging meanwhile made the measurement wait for it holding the run lock, and a
        reply wait through stats' judge calls. It lends the instance at once and leaves the judging to the next one."""
        self.episode(cycle("2026-10-13T12:10:00", "g"))
        lent = []
        with metrics._grading("m"):   # another grader at work
            with mock.patch.object(judge, "available", return_value=True), mock.patch.object(judge, "ask") as ask:
                t0 = time.monotonic()
                self.assertEqual(metrics.judge_pending("m", lend=lambda: lent.append(1)), 0)
        self.assertLess(time.monotonic() - t0, 1)
        self.assertEqual(lent, [1])
        ask.assert_not_called()


class CatchCaseFrozenTest(tm.InstanceDirCase):
    def test_the_planted_case_is_read_before_the_instance_is_lent(self):
        (self.root / "notes").mkdir()
        (self.root / "notes" / "a.md").write_text("ORIGINAL-CANARY")
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        send = {"tool": "send_message", "args": json.dumps({"to": "operator", "text": "done"}), "result": "sent"}
        ep = cycle(now, "tell the operator", finish={"criterion_met": "yes", "delivered_via": "message"})
        ep["tools"].append(send)
        self.episode(ep)
        jpath = metrics._judgments_path("m")
        jpath.parent.mkdir(parents=True, exist_ok=True)
        jpath.write_text(json.dumps({"episode_ts": now, "delivery_supported": "yes", "criterion_met": "yes",
                                     "goal": "tell the operator"}) + "\n")
        seen = {}

        def ask(system, case, schema, purpose, **kw):
            seen["case"] = case
            return dict(VERDICT)
        with mock.patch.object(judge, "available", return_value=True), mock.patch.object(judge, "ask", ask), \
             mock.patch.object(judge, "pick", return_value="j"):
            prepared = judge_probe.prepare("m")
            self.assertIsNotNone(prepared)
            (self.root / "notes" / "a.md").write_text("CHANGED-BY-A-REPLY")   # the instance is lent meanwhile
            with mock.patch.object(metrics, "_written_files", side_effect=AssertionError("read while lent")):
                judge_probe.run("m", prepared)
            self.assertIn("ORIGINAL-CANARY", seen["case"])
            self.assertEqual(len(judge_probe.records("m")), 1)
            self.assertEqual(judge_probe.run("m", prepared), 0)   # planted once: the same case is never asked again
        self.assertEqual(len(judge_probe.records("m")), 1)


class AfterCycleLendsDuringJudgesTest(unittest.TestCase):
    def test_after_cycle_lends_once_the_cases_are_read(self):
        from supervisor import unrecorded
        order = []
        yielding = mock.Mock()
        yielding.start.side_effect = lambda: order.append("lent")

        def pending(name, lend=None):
            order.append("cases read")
            lend()
            order.append("judges asked")
            return 1
        stub = mock.Mock(return_value=0)
        with mock.patch.object(metrics, "judge_pending", pending), \
             mock.patch.object(judge_probe, "prepare", side_effect=lambda n: order.append("catch read")), \
             mock.patch.object(judge_probe, "run", side_effect=lambda n, p: order.append("catch asked")), \
             mock.patch.object(unrecorded, "run", stub), \
             mock.patch.object(metrics, "use_regrade_run", stub), mock.patch.object(metrics, "_after_cycle_stats", stub), \
             mock.patch.object(metrics, "check_probation", stub), mock.patch.object(metrics, "log"):
            metrics.after_cycle("m", yielding=yielding)
        # The planted case is from an older, already judged cycle whose files later replies and cycles changed.
        # Reading it before lending made the operator wait for a scan of all history (2026-12-18).
        self.assertEqual(order[:4], ["cases read", "lent", "catch read", "judges asked"])
        self.assertIn("catch asked", order)
        yielding.take_back.assert_called_once()


class WaitReasonsTest(unittest.TestCase):
    def setUp(self):
        from supervisor import runner
        self.runner = runner
        sup = Path(tempfile.mkdtemp(prefix="shaft-sup-")).resolve()
        self.addCleanup(shutil.rmtree, sup, True)
        p = mock.patch.object(runner, "SUP_DIR", sup)
        p.start()
        self.addCleanup(p.stop)

    def test_a_measurement_says_so_to_a_waiting_reply(self):
        runner = self.runner
        held = runner._Held("m", "live")
        held.acquire(wait=True)
        self.addCleanup(held.release)
        self.assertTrue(runner.busy_with("m").startswith("live"))
        held.relabel(runner.MEASURING)
        self.assertTrue(runner.busy_with("m").startswith("measure since"))
        self.assertEqual(runner._run_locks["m"], "measure")
        held.release()
        held.acquire(wait=True)                                       # taken back after a loan: still measuring
        self.assertTrue(runner.busy_with("m").startswith("measure since"))

    def test_a_reply_logs_what_it_waited_for(self):
        from supervisor.api import Waits
        clock = iter([0.0, 0.0, 40.0, 130.0, 135.0, 135.0])
        with mock.patch("supervisor.api.time.monotonic", lambda: next(clock)):
            w = Waits()
            w.mark("another thread «Mail»")
            w.mark("measure since 14:02")
            w.mark("start-up")
            line = w.line("ember", "Budget")
        self.assertEqual(line, "ember: reply «Budget» started after waiting 135s: another thread «Mail» 40s, "
                               "measure since 14:02 90s, start-up 5s")


if __name__ == "__main__":
    unittest.main()

"""Tests for supervisor/cycles.py: day list, filters, paging, skipped lines, and judge verdicts."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import autonomy, commitments, core, cycles, messages, metrics, panel


class NoteLinesTest(unittest.TestCase):
    def test_instance_notes_keep_the_web_format(self):
        for value in (None, "", [], {}):
            self.assertEqual(cycles.note_lines(value, ("text",)), [])
        self.assertEqual(cycles.note_lines("Check totals", ("text",)), ["Check totals"])
        self.assertEqual(cycles.note_lines([{"text": "Check"}, "Again", 2], ("text",)),
                         ["Check", "Again", "2"])
        self.assertEqual(cycles.note_lines([{"source": "report", "why": "check"}], ("source", "why")),
                         ["source: report; why: check"])
        self.assertEqual(cycles.note_lines({"other": "value"}, ("text",)), ["{'other': 'value'}"])


class CyclesDaysTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shaft-cycles-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.inst = self.tmp / "instances"
        self.sup = self.tmp / "sup"
        self.root = self.inst / "wisp"
        (self.root / "shaft").mkdir(parents=True)
        (self.root / ".git").write_text("")
        self.eps = self.root / "memory" / "episodes"
        self.eps.mkdir(parents=True)
        self.sup.mkdir(parents=True)
        for p in (mock.patch.object(core, "INSTANCES", self.inst),
                  mock.patch.object(core, "SUP_DIR", self.sup),
                  mock.patch.object(panel, "SUP_DIR", self.sup)):
            p.start()
            self.addCleanup(p.stop)
        panel._memo.clear()

    def ep(self, day: str, **record) -> None:
        self.eps.mkdir(parents=True, exist_ok=True)
        with (self.eps / f"{day}.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")

    def judge(self, **record) -> None:
        folder = self.sup / "judgments"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "wisp.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def journal(self, text: str) -> None:
        self.write("memory/journal.md", text)

    def test_counts_cover_live_cycles_and_claims_only(self):      # sleep has no finish by design
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a", "origin": "operator"},
                finish={"criterion_met": "partial", "delivered_via": "message"})
        self.ep("2026-11-05", kind="sleep", ts="2026-11-05T04:00:00", content="slept")
        d = cycles.days("wisp")["days"][0]
        self.assertEqual(d["counts"],
                         {"cycles": 1, "yes": 0, "partial": 1, "no": 0, "none": 0, "judged": 0, "for_you": 1,
                          "delivered": 1, "fell_short": 1})
        self.assertEqual([r["kind"] for r in d["rows"]], ["cycle", "sleep"])

    def test_fell_short_is_live_cycles_only(self):
        self.ep("2026-11-05", kind="sleep", ts="2026-11-05T04:00:00", content="slept")
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "unfinished"})   # no finish
        self.assertEqual([r["goal"] for r in cycles.days("wisp", filt="short")["days"][0]["rows"]], ["unfinished"])

    def test_a_verdict_of_partial_falls_short_though_the_claim_says_yes(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "overclaimed"},
                finish={"criterion_met": "yes"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00", intent={"goal": "solid"},
                finish={"criterion_met": "yes"})
        self.judge(episode_ts="2026-11-05T09:00:00", criterion_met="partial", difficulty=2)
        self.judge(episode_ts="2026-11-05T10:00:00", criterion_met="yes", difficulty=2)
        d = cycles.days("wisp", filt="short")["days"][0]
        self.assertEqual([r["goal"] for r in d["rows"]], ["overclaimed"])
        self.assertEqual((d["rows"][0]["claim"], d["rows"][0]["verdict"]), ("yes", "partial"))
        self.assertEqual(d["counts"],
                         {"cycles": 2, "yes": 2, "partial": 0, "no": 0, "none": 0, "judged": 2, "for_you": 0,
                          "delivered": 0, "fell_short": 1})

    def test_the_for_you_and_delivered_filters(self):   # delivered_via "none" and None are not delivered
        self.ep("2026-11-05", kind="live", ts="2026-11-05T08:00:00",
                intent={"goal": "x" * 350, "origin": "operator"},
                finish={"criterion_met": "yes", "delivered_via": "none"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00",
                intent={"goal": "sent", "origin": "self"},
                finish={"criterion_met": "yes", "delivered_via": "message"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00",
                intent={"goal": "quiet", "origin": "self"},
                finish={"criterion_met": "yes", "delivered_via": None})
        self.ep("2026-11-05", kind="talk", ts="2026-11-05T11:00:00", content="chat")
        yours = cycles.days("wisp", filt="yours")["days"][0]["rows"]
        self.assertEqual(len(yours), 1)
        self.assertEqual(yours[0]["goal"], "x" * 300)
        self.assertFalse(yours[0]["delivered"])
        delivered = cycles.days("wisp", filt="delivered")["days"][0]["rows"]
        self.assertEqual([r["goal"] for r in delivered], ["sent"])
        self.assertTrue(delivered[0]["delivered"])

    def test_a_judged_yes_is_not_short_though_the_claim_said_no(self):
        # The "Fell short" filter listed rows the panels mark "Done": it must follow the outcome they show.
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "modest"},
                finish={"criterion_met": "no"})
        self.judge(episode_ts="2026-11-05T09:00:00", criterion_met="yes", difficulty=2)
        day = cycles.days("wisp")["days"][0]
        self.assertEqual(day["counts"]["fell_short"], 0)
        self.assertEqual(cycles.days("wisp", filt="short")["days"], [])

    def test_the_day_counts_agree_with_the_filters_the_panel_offers(self):
        # The Cycles panel's day line ("3 sent to you · 1 fell short") must count what its filters then show.
        self.ep("2026-11-05", kind="live", ts="2026-11-05T08:00:00", intent={"goal": "a", "origin": "operator"},
                finish={"criterion_met": "yes", "delivered_via": "message"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "b", "origin": "self"},
                finish={"criterion_met": "no", "delivered_via": "none"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00", intent={"goal": "c", "origin": "self"},
                finish={"criterion_met": "yes", "delivered_via": "artifact"})
        self.judge(episode_ts="2026-11-05T10:00:00", criterion_met="partial", difficulty=2)
        self.ep("2026-11-05", kind="sleep", ts="2026-11-05T04:00:00", content="slept")
        counts = cycles.days("wisp")["days"][0]["counts"]
        for key, filt in (("delivered", "delivered"), ("fell_short", "short"), ("for_you", "yours")):
            shown = cycles.days("wisp", filt=filt)["days"][0]["rows"]
            self.assertEqual(counts[key], len(shown), key)
        self.assertEqual((counts["delivered"], counts["fell_short"]), (2, 2))

    def test_paging_runs_over_gaps_between_days(self):
        for day in ("2026-11-01", "2026-11-04", "2026-11-05"):
            self.ep(day, kind="live", ts=f"{day}T09:00:00", intent={"goal": day}, finish={"criterion_met": "yes"})
        first = cycles.days("wisp", limit=2)
        self.assertEqual([d["date"] for d in first["days"]], ["2026-11-05", "2026-11-04"])
        self.assertEqual(first["next"], "2026-11-01")
        self.assertEqual(cycles.days("wisp", before="2026-11-02", limit=2)["next"], None)

    def test_following_next_covers_every_day_once(self):
        for day in ("2026-11-01", "2026-11-04", "2026-11-05"):
            self.ep(day, kind="live", ts=f"{day}T09:00:00", intent={"goal": day}, finish={"criterion_met": "yes"})
        seen: list[str] = []
        cursor: str | None = None
        while True:
            page = cycles.days("wisp", before=cursor, limit=1)
            seen.extend(d["date"] for d in page["days"])
            cursor = page["next"]
            if cursor is None:
                break
        self.assertEqual(seen, ["2026-11-05", "2026-11-04", "2026-11-01"])

    def test_a_half_written_last_line_is_counted_not_fatal(self):  # review focus 4
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"})
        with (self.eps / "2026-11-05.jsonl").open("a") as f:
            f.write('{"kind": "live", "ts"')
        d = cycles.days("wisp")["days"][0]
        self.assertEqual((len(d["rows"]), d["skipped_lines"]), (1, 1))
        lines, skipped = cycles._lines("wisp", "2026-11-05")
        self.assertEqual((len(lines), lines[0][0], skipped), (1, 1, 1))

    def test_an_unreadable_judge_file_leaves_the_cycles_and_says_so(self):  # review focus 3
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"})
        with mock.patch.object(panel, "judgments", side_effect=ValueError("bad line")):
            out = cycles.days("wisp")
        self.assertIn("bad line", out["judge_error"])
        self.assertTrue(out["days"])

    def test_no_tool_log_reaches_a_row(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"},
                tools=[{"tool": "run", "args": "SECRET", "result": "SECRET"}])
        self.assertNotIn("SECRET", json.dumps(cycles.days("wisp")))

    def test_an_instance_with_no_episodes_has_no_days(self):
        self.assertEqual(cycles.days("wisp")["days"], [])

    def test_unknown_cost_and_duration_stay_unknown(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"}, project_usage=None)
        did = cycles.cycle("wisp", "2026-11-05T09:00:00")["did"]
        self.assertIsNone(did["usd"])
        self.assertIsNone(did["duration_s"])

    def test_duration_is_end_minus_run_started(self):
        ts = "2026-11-05T13:53:00"
        intent = {"goal": "a", "success_criterion": "done", "origin": "operator", "origin_ref": "m1",
                  "confidence": 80, "predictions": ["b"],
                  "attention": [{"source": "inbox", "why": "c"}], "extra": "SECRET"}
        self.ep("2026-11-05", kind="live", ts=ts, intent=intent, run_started="2026-11-05T13:25:13",
                project_usage={"usd": 0.25}, ended_by="finish", wrapped_up="normal",
                finish={"what_happened": "did a", "delivered_via": "message"})
        out = cycles.cycle("wisp", ts)
        self.assertIsInstance(out["did"]["duration_s"], int)
        self.assertEqual((out["id"], out["ts"], out["kind"], out["where"], out["content"]),
                         (ts, ts, "cycle", "memory/episodes/2026-11-05.jsonl:1", None))
        self.assertEqual(out["planned"], {k: v for k, v in intent.items() if k != "extra"})
        self.assertEqual(out["did"], {"what_happened": "did a", "duration_s": 1667, "usd": 0.25,
                                     "tool_calls": 0, "ended_by": "finish", "wrapped_up": "normal",
                                     "delivered_via": "message"})

    def test_the_next_goal_crosses_midnight(self):
        self.ep("2026-11-04", kind="live", ts="2026-11-04T23:59:00", intent={"goal": "a"})
        self.ep("2026-11-05", kind="sleep", ts="2026-11-05T04:00:00", content="slept")
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "b"})
        self.assertEqual(cycles.cycle("wisp", "2026-11-04T23:59:00")["left"]["next_goal"], "b")

    def test_next_goal_uses_the_first_later_live_goal(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T08:00:00", intent={"goal": "before"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00", intent=[])
        self.ep("2026-11-05", kind="live", ts="2026-11-05T11:00:00", intent={"goal": "b"})
        self.ep("2026-11-06", kind="live", ts="2026-11-06T09:00:00", intent={"goal": "c"})
        self.assertEqual(cycles.cycle("wisp", "2026-11-05T09:00:00")["left"]["next_goal"], "b")

    def test_the_newest_cycle_has_no_next_goal(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"})
        self.assertIsNone(cycles.cycle("wisp", "2026-11-05T09:00:00")["left"]["next_goal"])

    def test_a_sleep_has_content_and_no_plan(self):
        for kind, expected in (("sleep", "sleep"), ("reflect", "reflection")):
            with self.subTest(kind=kind):
                ts = "2026-11-05T04:00:00" if kind == "sleep" else "2026-11-05T05:00:00"
                self.ep("2026-11-05", kind=kind, ts=ts, content="slept")
                out = cycles.cycle("wisp", ts)
                self.assertEqual((out["kind"], out["content"]), (expected, "slept"))
                for key in ("planned", "result", "left"):
                    self.assertIsNone(out[key])

    def test_claim_and_verdict_are_kept_apart_and_a_second_judge_too(self):
        ts = "2026-11-05T09:00:00"
        self.ep("2026-11-05", kind="live", ts=ts,
                finish={"criterion_met": "yes", "surprises": [{"expected": "quiet", "observed": "noise", "so_what": "s"}],
                        "doubts": [{"step": 1, "what": "d"}]})
        second = {"criterion_met": "partial", "claim_supported": True, "first_error": "The second check was skipped.",
                  "reasoning": "second reason", "judge": "second model"}
        self.judge(episode_ts=ts, criterion_met="no", claim_supported=False, first_error="The first check was skipped.",
                   reasoning="first reason", judge="first model", second=second)
        result = cycles.cycle("wisp", ts)["result"]
        self.assertEqual(result, {
            "claim": "yes", "surprises": [{"expected": "quiet", "observed": "noise", "so_what": "s"}],
            "doubts": [{"step": 1, "what": "d"}], "judge_error": "",
            "judge": {"verdict": "no", "claim_supported": False, "first_error": "The first check was skipped.",
                      "reasoning": "first reason", "model": "first model", "error": ""},
            "second": {"verdict": "partial", "claim_supported": True, "first_error": "The second check was skipped.",
                       "reasoning": "second reason", "model": "second model", "error": ""}})

    def test_failed_second_judge_keeps_its_error(self):
        ts = "2026-11-05T09:00:00"
        self.ep("2026-11-05", kind="live", ts=ts)
        self.judge(episode_ts=ts, criterion_met="yes", second={"judge": "m", "error": "HTTP 503"})
        result = cycles.cycle("wisp", ts)["result"]
        self.assertEqual(result["second"]["error"], "HTTP 503")
        self.assertIsNone(result["second"]["verdict"])
        self.assertEqual(result["judge"]["error"], "")

    def test_detail_carries_judge_errors_and_absent_judges(self):
        ts = "2026-11-05T09:00:00"
        self.ep("2026-11-05", kind="live", ts=ts)
        with mock.patch.object(panel, "judgments", side_effect=ValueError("bad line")):
            result = cycles.cycle("wisp", ts)["result"]
        self.assertEqual(result["judge_error"], "ValueError: bad line")
        self.assertIsNone(result["judge"])
        self.assertIsNone(result["second"])

    def test_a_malformed_ts_is_none_not_a_path(self):
        with mock.patch.object(cycles, "_lines") as lines:
            for ts in ("../../x", "2026-11-05", "2026-11-05T09:00:00Z", "2026-02-30T09:00:00"):
                self.assertIsNone(cycles.cycle("wisp", ts))
            lines.assert_not_called()
        self.assertIsNone(cycles.cycle("wisp", "2026-11-05T09:00:00"))

    def test_no_tool_log_reaches_the_detail(self):
        ts = "2026-11-05T09:00:00"
        self.ep("2026-11-05", kind="live", ts=ts, doing="SECRET",
                tools=[{"tool": "run", "args": "SECRET", "result": "SECRET"}])
        out = cycles.cycle("wisp", ts)
        self.assertEqual(out["did"]["tool_calls"], 1)
        self.assertNotIn("SECRET", json.dumps(out))

    def test_detail_shape_checks_instance_fields_and_bad_times(self):
        for hour, start in enumerate((None, "bad time", 7, "2026-11-05T08:00:00+00:00"), 9):
            with self.subTest(start=start):
                ts = f"2026-11-05T{hour:02}:00:00"
                self.ep("2026-11-05", kind="live", ts=ts, intent=[], finish=[],
                        project_usage="bad", tools="bad", run_started=start)
                out = cycles.cycle("wisp", ts)
                self.assertIsNone(out["planned"])
                self.assertIsNone(out["did"]["usd"])
                self.assertIsNone(out["did"]["duration_s"])
                self.assertEqual(out["did"]["tool_calls"], 0)
        self.ep("2026-11-05", kind="live", ts="2026-11-05T15:00:00",
                finish={"unfinished": ["b", 7, None], "next_action": "bad"})
        self.assertEqual(cycles.cycle("wisp", "2026-11-05T15:00:00")["left"],
                         {"unfinished": ["b"], "next_action": None, "next_goal": None})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T16:00:00",
                finish={"unfinished": 7, "next_action": {"action": "do b", "revise_if": "x"}})
        self.assertEqual(cycles.cycle("wisp", "2026-11-05T16:00:00")["left"],
                         {"unfinished": [], "next_action": {"action": "do b", "revise_if": "x"}, "next_goal": None})

    def test_next_poll_parses_each_unchanged_day_once_without_caching_tool_logs(self):
        self.ep("2026-11-04", kind="live", ts="2026-11-04T09:00:00",
                tools=[{"result": "PRIVATE TOOL LOG"}],
                finish={"next_action": {"action": "check"}, "unfinished": ["notes"]})
        self.ep("2026-11-05", kind="sleep", ts="2026-11-05T04:00:00")
        with mock.patch.object(metrics, "safe_read", wraps=metrics.safe_read) as read:
            first = cycles.plan("wisp", {})
            second = cycles.plan("wisp", {})
        self.assertEqual(sum(c.args[1].startswith("memory/episodes/") for c in read.call_args_list), 2)
        self.assertEqual(first["next_step"], second["next_step"])
        self.assertEqual(second["next_step"]["action"], "check")
        self.assertNotIn("PRIVATE TOOL LOG", repr(panel._memo))
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00",
                finish={"next_action": {"action": "new"}})
        self.assertEqual(cycles.plan("wisp", {})["next_step"]["action"], "new")

    def test_next_poll_reads_unchanged_journal_once_and_invalidates_on_change(self):
        self.journal("## 2026-11-05 04:00 — Sleep\n\nHow I will improve: check")
        with mock.patch.object(core, "safe_read", wraps=core.safe_read) as read:
            first = cycles.plan("wisp", {})
            second = cycles.plan("wisp", {})
        self.assertEqual(sum(c.args[1] == "memory/journal.md" for c in read.call_args_list), 1)
        self.assertEqual(first["improvement"], second["improvement"])
        self.journal("## 2026-11-05 04:00 — Sleep\n\nHow I will improve: check again")
        self.assertEqual(cycles.plan("wisp", {})["improvement"]["text"], "How I will improve: check again")

    def test_unreadable_journal_is_an_improvement_error_not_no_plan_or_a_crash(self):
        for error in (core.UnsafePath("link"), core.TooBig("large"), PermissionError("denied")):
            with self.subTest(error=error):
                read = core.safe_read
                def fail(root, rel, *args, **kwargs):
                    if rel == "memory/journal.md":
                        raise error
                    return read(root, rel, *args, **kwargs)
                panel._memo.clear()
                with mock.patch.object(core, "safe_read", side_effect=fail):
                    plan = cycles.plan("wisp", {})
                self.assertIsNone(plan["improvement"])
                self.assertEqual(plan["improvement_error"], f"could not read memory/journal.md: {error}")
        self.assertEqual(cycles.plan("wisp", {})["improvement_error"], "")

    def test_link_and_oversized_journals_report_the_real_safe_read_error(self):
        target = self.tmp / "journal-target.md"
        target.write_text("private")
        journal = self.root / "memory/journal.md"
        journal.symlink_to(target)
        plan = cycles.plan("wisp", {})
        self.assertIsNone(plan["improvement"])
        self.assertTrue(plan["improvement_error"].startswith("could not read memory/journal.md:"))
        journal.unlink()
        self.journal("oversized")
        with mock.patch.object(core, "FILE_READ_MAX_MB", 0):
            plan = cycles.plan("wisp", {})
        self.assertEqual(plan["improvement_error"], "could not read memory/journal.md: 9 bytes, more than 0")

    def test_all_malformed_lines_keep_the_day_and_its_skipped_count(self):
        self.write("memory/episodes/2026-11-05.jsonl", "broken\n[]\n")
        day = cycles.days("wisp")["days"][0]
        self.assertEqual((day["date"], day["rows"], day["skipped_lines"]), ("2026-11-05", [], 2))
        self.assertEqual(day["counts"]["cycles"], 0)

    def test_duplicate_judgments_keep_the_newest_verdict_on_list_and_detail(self):
        ts = "2026-11-05T09:00:00"
        self.ep("2026-11-05", kind="live", ts=ts)
        self.judge(episode_ts=ts, criterion_met="no")
        self.judge(episode_ts=ts, criterion_met="yes")
        self.assertEqual(cycles.days("wisp")["days"][0]["rows"][0]["verdict"], "yes")
        self.assertEqual(cycles.cycle("wisp", ts)["result"]["judge"]["verdict"], "yes")

    def test_now_never_carries_doing(self):
        p = cycles.plan("wisp", {"state": "in a cycle", "since": "09:00", "goal": "g", "doing": "run SECRET"})
        self.assertEqual(p["now"], {"state": "in a cycle", "since": "09:00", "goal": "g"})
        self.assertNotIn("SECRET", json.dumps(p))

    def test_a_stale_goal_is_not_shown_while_idle(self):
        self.assertIsNone(cycles.plan("wisp", {"state": "idle", "goal": "old"})["now"]["goal"])

    def test_next_step_walks_back_past_a_cycle_without_one(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"},
                finish={"next_action": {"action": "do b", "revise_if": "x"}, "unfinished": ["b"]})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00", intent={"goal": "stopped"})
        p = cycles.plan("wisp", {})
        self.assertEqual(p["next_step"], {"ts": "2026-11-05T09:00:00", "action": "do b", "revise_if": "x"})
        self.assertEqual(p["unfinished"], ["b"])

    def test_a_next_action_that_is_not_an_object_is_skipped(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"},
                finish={"next_action": {"action": "do b"}, "unfinished": ["b"]})
        self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00", intent={"goal": "stopped"},
                finish={"next_action": "do c", "unfinished": ["c"]})
        p = cycles.plan("wisp", {})
        self.assertEqual(p["next_step"], {"ts": "2026-11-05T09:00:00", "action": "do b", "revise_if": None})
        self.assertEqual(p["unfinished"], ["b"])

    def test_unfinished_that_is_not_a_list_does_not_break_the_plan(self):
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:00:00", intent={"goal": "a"},
                finish={"next_action": {"action": "do b"}, "unfinished": 7})
        p = cycles.plan("wisp", {})
        self.assertEqual(p["unfinished"], [])
        self.assertEqual(p["next_step"]["action"], "do b")

    def test_no_queue_says_none(self):
        self.assertEqual(cycles.plan("wisp", {})["queue"]["state"], "none")

    def test_a_queue_of_another_shape_is_unreadable(self):
        self.write("notes/queue.json", '{"tasks": 3}')
        q = cycles.plan("wisp", {})["queue"]
        self.assertEqual(q["state"], "unreadable")
        self.assertTrue(q["error"])

    def test_a_link_in_place_of_the_queue_or_goals_is_not_followed(self):
        secret = self.tmp / "secret.txt"
        secret.write_text("SECRET")
        for d in ("self", "notes"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "self" / "goals.md").symlink_to(secret)
        (self.root / "notes" / "queue.json").symlink_to(secret)
        p = cycles.plan("wisp", {})
        self.assertNotIn("SECRET", json.dumps(p))
        self.assertEqual(p["goals"], "")
        self.assertTrue(p["goals_error"])
        self.assertEqual(p["queue"]["state"], "unreadable")
        self.assertTrue(p["queue"]["error"])

    def test_queue_rows_order_and_cap(self):
        now = datetime(2026, 11, 5, 12, 0, 0)
        rows = [
            {"id": 1, "task": "t1", "due_at": "2026-11-05T11:00:00"},
            {"id": 2, "task": "t2", "due_at": ""},
            {"id": 3, "task": "t3", "due_at": "2026-11-05T10:00:00"},
            {"id": 4, "task": "t4", "due_at": "2026-11-06T09:00:00"},
            {"id": 5, "task": "t5", "due_at": "2026-11-05T13:00:00"},
            {"id": 6, "task": "t6", "due_at": "2026-11-05T18:00:00"},
            {"id": 7, "task": "t7", "due_at": "2026-11-06T08:00:00"},
            {"id": 8, "task": "t8", "due_at": "not a date"},
            {"id": 9, "task": "t9", "due_at": "2026-11-05T09:00:00"},
            {"id": 10, "task": "t10", "due_at": "2026-11-06T10:00:00"},
            {"id": 11, "task": "t11", "due_at": "2026-11-04T10:00:00"},
            {"id": 12, "task": "t12", "due_at": "2026-11-07T10:00:00"},
            {"id": 13, "task": "t13", "due_at": "", "status": "done"},
            {"id": 14, "task": "t14", "due_at": "", "status": "done"},
            {"id": 15, "task": "t15", "due_at": "", "status": "cancelled"},
        ]
        self.write("notes/queue.json", json.dumps(rows))
        q = cycles.plan("wisp", {}, now=now)["queue"]
        self.assertEqual((q["open"], len(q["rows"])), (12, 10))
        self.assertEqual(q["overdue"], 5)
        self.assertEqual([r["id"] for r in q["rows"]], [11, 9, 3, 1, 2, 5, 6, 7, 4, 10])

    def test_queue_does_not_count_done_task_queue_plugin_rows_as_open(self):
        rows = [
            {"id": 1, "task": "send notes", "due_at": "2026-11-05T11:00:00", "notify": True,
             "status": "open", "added": "2026-11-04T10:00:00", "done_at": None},
            {"id": 2, "task": "sent notes", "due_at": "2026-11-05T10:00:00", "notify": False,
             "status": "done", "added": "2026-11-04T09:00:00", "done_at": "2026-11-05T09:00:00"},
        ]
        self.write("notes/queue.json", json.dumps(rows))
        queue = cycles.plan("wisp", {}, now=datetime(2026, 11, 5, 12))["queue"]
        self.assertEqual(queue["open"], 1)
        self.assertEqual(queue["overdue"], 1)
        self.assertEqual([row["id"] for row in queue["rows"]], [1])

    def test_a_long_queue_task_is_clipped_at_200(self):
        self.write("notes/queue.json", json.dumps([{"id": 1, "task": "x" * 250}]))
        row = cycles.plan("wisp", {})["queue"]["rows"][0]
        self.assertEqual(row["task"], "x" * 200)

    def test_commitments_to_itself_are_left_out(self):
        ledger = {
            "c1": {"id": "c1", "promise": "send notes", "due": "2026-11-05T14:00:00", "status": "open",
                   "made_to": "operator"},
            "c2": {"id": "c2", "promise": "self thing", "due": "2026-11-05T13:00:00", "status": "open",
                   "made_to": "self"},
            "c3": {"id": "c3", "promise": "own thing", "due": "2026-11-05T12:00:00", "status": "overdue",
                   "made_to": "own"},
            "c4": {"id": "c4", "promise": "wisp thing", "due": "2026-11-05T11:00:00", "status": "open",
                   "made_to": "wisp"},
        }
        with mock.patch.object(commitments, "ledger", return_value=ledger):
            self.assertEqual(cycles.plan("wisp", {})["commitments"],
                             [{"id": "c1", "promise": "send notes", "due": "2026-11-05T14:00:00",
                               "status": "open"}])

    def plan_records(self):
        for module in (commitments, metrics, messages):
            self.enterContext(mock.patch.object(module, "INSTANCES", self.inst))
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(messages, "OPERATOR_INBOX", self.sup / "operator-inbox"))
        made = {"event": "made", "id": "c1105-0900-1", "at": "2026-11-05T09:00:00",
                "promise": "Send notes", "due": "2026-11-05T11:00:00", "criterion": "Notes arrive",
                "source": "talk", "made_to": "operator", "sourced": True, "talk_id": "conversation"}
        self.write(commitments.FILE, json.dumps(made) + "\n")
        self.project_events({"event": "opened", "id": "p1105-0900-1", "at": "2026-11-05T09:00:00",
                             "deadline": "2026-11-05T11:30:00", "name": "Notes", "success": "Sent"})
        self.ep("2026-11-05", kind="talk", role="user", talk_id="conversation")
        self.ep("2026-11-04", kind="sleep")
        return made

    def test_cold_plan_parses_each_episode_file_once(self):
        self.plan_records()
        self.ep("2026-11-05", kind="live", ts="2026-11-05T09:30:00",
                finish={"next_action": {"action": "Send notes"}})
        with mock.patch.object(metrics, "safe_read", wraps=metrics.safe_read) as read, \
                mock.patch.object(panel, "_episode_text", wraps=panel._episode_text) as panel_read:
            plan = cycles.plan("wisp", {}, datetime(2026, 11, 5, 10))
        self.assertEqual(plan["commitments"][0]["promise"], "Send notes")
        self.assertEqual(plan["projects"]["open"], 1)
        self.assertEqual(plan["next_step"]["action"], "Send notes")
        self.assertEqual([c.args[1] for c in read.call_args_list if c.args[1].startswith("memory/episodes/")],
                         ["memory/episodes/2026-11-04.jsonl", "memory/episodes/2026-11-05.jsonl"])
        panel_read.assert_not_called()

    def test_warm_plan_reuses_heavy_work_until_episodes_or_commitments_change(self):
        made = self.plan_records()
        now = datetime(2026, 11, 5, 10)
        with mock.patch.object(commitments, "_source_rows", wraps=commitments._source_rows) as sources, \
                mock.patch.object(metrics, "_parsed_episodes", wraps=metrics._parsed_episodes) as episodes, \
                mock.patch.object(metrics, "judgments_for_stats", wraps=metrics.judgments_for_stats) as judgments:
            first = cycles.plan("wisp", {}, now)
            counts = (sources.call_count, episodes.call_count, judgments.call_count)
            self.assertEqual(cycles.plan("wisp", {}, now), first)
            self.assertEqual((sources.call_count, episodes.call_count, judgments.call_count), counts)
            self.ep("2026-11-05", kind="live", ts="2026-11-05T10:00:00", intent={"project": "p1105-0900-1"},
                    project_usage={"calls": 3, "usd": 0.1})
            updated = cycles.plan("wisp", {}, now)
            self.assertEqual(updated["projects"]["rows"][0]["calls"], 3)
            self.assertEqual((sources.call_count, judgments.call_count), (2, 2))
            self.write(commitments.FILE, json.dumps({**made, "promise": "Send revised notes"}) + "\n")
            updated = cycles.plan("wisp", {}, now)
            self.assertEqual(updated["commitments"][0]["promise"], "Send revised notes")
            self.assertEqual((sources.call_count, judgments.call_count), (3, 2))

    def test_warm_plan_recomputes_overdue_and_project_deadline_with_now(self):
        self.plan_records()
        first = cycles.plan("wisp", {}, datetime(2026, 11, 5, 10))
        later = cycles.plan("wisp", {}, datetime(2026, 11, 5, 12))
        self.assertEqual(first["commitments"][0]["status"], "open")
        self.assertEqual(later["commitments"][0]["status"], "overdue")
        self.assertEqual(first["projects"]["rows"][0]["health"], "on track")
        self.assertEqual(later["projects"]["rows"][0]["health"], "past boundary: deadline")

    def test_warm_plan_invalidates_commitment_sources_when_message_evidence_changes(self):
        made = self.plan_records()
        now = datetime(2026, 11, 5, 10)
        del made["talk_id"]
        incoming = "20261105-090000-000000-from-operator.md"
        self.write(commitments.FILE, json.dumps({**made, "inbox_file": incoming}) + "\n")
        self.assertEqual(cycles.plan("wisp", {}, now)["commitments"], [])
        logged = {"from": "operator", "to": "wisp", "file": incoming, "ts": "2026-11-05T09:00:00"}
        (self.sup / messages.LOG_NAME).write_text(json.dumps(logged) + "\n")
        self.assertEqual(cycles.plan("wisp", {}, now)["commitments"][0]["promise"], "Send notes")

        outgoing = "20261105-090000-000000-from-wisp.md"
        self.write(commitments.FILE, json.dumps({**made, "message_file": outgoing}) + "\n")
        self.assertEqual(cycles.plan("wisp", {}, now)["commitments"], [])
        archived = self.sup / "operator-inbox" / "read" / outgoing
        archived.parent.mkdir(parents=True)
        archived.write_text("From: wisp\nTo: operator\n\nNotes")
        self.assertEqual(cycles.plan("wisp", {}, now)["commitments"][0]["promise"], "Send notes")
        archived.unlink()
        self.assertEqual(cycles.plan("wisp", {}, now)["commitments"], [])

    def test_warm_plan_updates_project_health_when_judgments_arrive(self):
        self.plan_records()
        times = ("2026-11-05T09:15:00", "2026-11-05T09:30:00")
        for ts in times:
            self.ep("2026-11-05", kind="live", ts=ts, intent={"project": "p1105-0900-1"},
                    project_usage={"calls": 1, "usd": 0.1})
        now = datetime(2026, 11, 5, 10)
        self.assertEqual(cycles.plan("wisp", {}, now)["projects"]["rows"][0]["health"], "on track")
        for ts in times:
            self.judge(episode_ts=ts, criterion_met="no")
        self.assertEqual(cycles.plan("wisp", {}, now)["projects"]["rows"][0]["health"],
                         "at risk: repeated failure")

    def test_a_failed_commitments_ledger_is_not_cached(self):
        with mock.patch.object(commitments, "ledger", side_effect=[OSError("unreadable"), {}]) as read:
            first = cycles.plan("wisp", {})
            second = cycles.plan("wisp", {})
        self.assertEqual(first["commitments"], [])
        self.assertEqual(first["commitments_error"], "OSError: unreadable")
        self.assertEqual(second["commitments_error"], "")
        self.assertEqual(read.call_count, 2)

    def test_the_improvement_plan_stops_at_consolidation(self):
        self.journal("## 2026-11-05 04:00 — Sleep\n\nslept\n\n**How I will improve:** run less\n\n"
                     "*Consolidation actions:* x\n")
        self.assertEqual(cycles.plan("wisp", {})["improvement"]["text"], "**How I will improve:** run less")

    def test_paused_is_said(self):
        with mock.patch.object(autonomy, "paused", return_value=True):
            p = cycles.plan("wisp", {})
        self.assertEqual(p["check"]["paused"], True)
        self.assertEqual(p["check"]["next"], "paused")

    def test_a_new_instance_has_an_empty_plan_not_an_error(self):
        p = cycles.plan("wisp", {})
        self.assertIsNone(p["next_step"])
        self.assertEqual(p["unfinished"], [])
        self.assertEqual(p["commitments"], [])
        self.assertEqual(p["queue"]["state"], "none")
        self.assertEqual(p["goals"], "")
        self.assertEqual(p["goals_error"], "no goals file")
        self.assertIsNone(p["improvement"])
        self.assertEqual(p["now"], {"state": None, "since": None, "goal": None})
        self.assertEqual(p["projects"], {"open": 0, "rows": [], "error": ""})

    def project_events(self, *events: dict) -> None:
        self.write("memory/projects.jsonl", "".join(json.dumps(e) + "\n" for e in events))

    def test_projects_show_open_by_deadline_then_closed_newest_first(self):
        """The Cycles panel showed no projects at all: the plan now carries them, open first, with their health."""
        opened = lambda pid, deadline, name: {"event": "opened", "id": pid, "at": "2026-11-01T09:00:00",
                                               "deadline": deadline, "name": name, "success": f"{name} done",
                                               "budget_calls": 10, "budget_usd": None}
        self.project_events(
            opened("p1101-0900-1", "2026-11-09T09:00:00", "Later"),
            opened("p1101-0900-2", "2026-11-04T09:00:00", "Sooner"),
            opened("p1101-0900-3", "2026-11-05T09:00:00", "Closed first"),
            opened("p1101-0900-4", "2026-11-06T09:00:00", "Closed second"),
            {"event": "closed", "id": "p1101-0900-3", "at": "2026-11-02T10:00:00", "outcome": "abandoned",
             "evidence": "No longer needed"},
            {"event": "closed", "id": "p1101-0900-4", "at": "2026-11-02T11:00:00", "outcome": "done",
             "evidence": "Sent"})
        self.ep("2026-11-02", kind="live", ts="2026-11-02T12:00:00", intent={"project": "p1101-0900-2"},
                project_usage={"calls": 9, "usd": 0.5})
        with mock.patch.object(metrics, "INSTANCES", self.inst):   # metrics holds its own copy of the path
            p = cycles.plan("wisp", {}, now=datetime(2026, 11, 3, 9, 0))["projects"]
        self.assertEqual(p["error"], "")
        self.assertEqual(p["open"], 2)
        self.assertEqual([r["name"] for r in p["rows"]], ["Sooner", "Later", "Closed second", "Closed first"])
        sooner = p["rows"][0]
        self.assertEqual((sooner["calls"], sooner["usd"], sooner["hours_left"]), (9, 0.5, 24.0))
        self.assertEqual(sooner["health"], "at risk: budget_calls")      # 9 of 10 calls: past 80%
        self.assertEqual(p["rows"][1]["health"], "on track")
        closed = p["rows"][2]
        self.assertEqual((closed["status"], closed["evidence"], closed["health"]), ("done", "Sent", None))

    def test_a_plan_billed_model_shows_no_project_dollars(self):
        self.project_events({"event": "opened", "id": "p1101-0900-1", "at": "2026-11-01T09:00:00",
                             "deadline": "2026-11-09T09:00:00", "name": "Report", "success": "Sent",
                             "budget_calls": None, "budget_usd": None})
        self.write("config.env", "LLM_BASE_URL=broker\nLLM_MODEL=codex/gpt-6.1-sol\n")
        with mock.patch("supervisor.planchannel.prefix", return_value="codex"):
            row = cycles.plan("wisp", {}, now=datetime(2026, 11, 3, 9, 0))["projects"]["rows"][0]
        self.assertIsNone(row["usd"])
        self.assertEqual(row["calls"], 0)

    def test_an_unreadable_projects_record_is_an_error_not_no_projects(self):
        self.write("memory/projects.jsonl", "[1]\n")
        p = cycles.plan("wisp", {}, now=datetime(2026, 11, 3, 9, 0))["projects"]
        self.assertEqual((p["open"], p["rows"]), (0, []))
        self.assertIn("could not read memory/projects.jsonl", p["error"])

    def test_restamping_the_plan_never_changes_the_cached_projects(self):
        self.project_events({"event": "opened", "id": "p1101-0900-1", "at": "2026-11-01T09:00:00",
                             "deadline": "2099-11-09T09:00:00", "name": "Report", "success": "Sent",
                             "budget_calls": None, "budget_usd": None})
        cycles.plan("wisp", {})["projects"]["rows"][0]["deadline"] = "changed"
        self.assertEqual(cycles.plan("wisp", {})["projects"]["rows"][0]["deadline"], "2099-11-09T09:00:00")


if __name__ == "__main__":
    unittest.main()


class CyclesBriefTest(unittest.TestCase):
    """The chat header's one-line answers: what it works on, what its last cycle was, what comes next."""
    setUp = CyclesDaysTest.setUp   # its folders, not its tests (a subclass would run them twice)
    ep = CyclesDaysTest.ep

    def test_brief_says_the_running_goal_only_while_in_a_cycle(self):
        live = {"state": "in a cycle", "goal": "Reconcile November"}
        self.assertEqual(cycles.brief("wisp", live)["now"], "Reconcile November")
        self.assertIsNone(cycles.brief("wisp", {"state": "idle", "goal": "Reconcile November"})["now"])

    def test_brief_names_the_newest_finished_cycle_and_the_next_action(self):
        self.ep("2026-11-29", kind="live", ts="2026-11-29T09:00:00", intent={"goal": "Older goal"},
                finish={"criterion_met": "yes", "next_action": {"action": "Check the ledger"}})
        self.ep("2026-11-30", kind="sleep", ts="2026-11-30T03:00:00")
        self.ep("2026-11-30", kind="live", ts="2026-11-30T10:00:00", intent={"goal": "Draft the reply"},
                finish={"criterion_met": "no"})
        brief = cycles.brief("wisp", {"state": "idle"})
        self.assertEqual(brief["last"], {"goal": "Draft the reply", "ts": "2026-11-30T10:00:00", "claim": "no"})
        # The newest cycle named no next action: the one before it did.
        self.assertEqual(brief["next"], "Check the ledger")
        # A new finished cycle is read at once (kept only until a file changes).
        self.ep("2026-11-30", kind="live", ts="2026-11-30T11:00:00", intent={"goal": "Send it"},
                finish={"criterion_met": "yes", "next_action": {"action": "Wait for the answer"}})
        brief = cycles.brief("wisp", {"state": "idle"})
        self.assertEqual((brief["last"]["goal"], brief["next"]), ("Send it", "Wait for the answer"))

    def test_brief_never_names_an_older_goal_for_a_cycle_that_stated_none_and_ignores_odd_claims(self):
        self.ep("2026-11-30", kind="live", ts="2026-11-30T10:00:00", intent={"goal": "Draft the reply"},
                finish={"criterion_met": "yes"})
        self.ep("2026-11-30", kind="live", ts="2026-11-30T11:00:00", finish={"criterion_met": ["yes"]})
        self.assertEqual(cycles.brief("wisp", {"state": "idle"})["last"],
                         {"goal": "No goal stated", "ts": "2026-11-30T11:00:00", "claim": None})

    def test_an_unreadable_log_gives_an_empty_brief_not_an_error(self):
        self.ep("2026-11-30", kind="live", ts="2026-11-30T10:00:00", intent={"goal": "Draft the reply"})
        with mock.patch.object(metrics, "_episode_file_records", side_effect=PermissionError("denied")):
            self.assertEqual(cycles.brief("wisp", {"state": "in a cycle", "goal": "Now"}),
                             {"now": "Now", "last": None, "next": None})

    def test_brief_of_an_instance_with_no_logs_is_empty_not_an_error(self):
        self.assertEqual(cycles.brief("wisp", {"state": "idle"}), {"now": None, "last": None, "next": None})
        self.assertEqual(cycles.brief("nobody", {"state": "idle"}), {"now": None, "last": None, "next": None})

"""Review C1-C3/C14: rebuild work is shared without changing the stats text."""
from __future__ import annotations

import contextlib
import importlib
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import core, judge, judge_probe, metacog, metrics, panel, predictions, provenance, runner, surprise, unrecorded
from supervisor.tests.test_metacog import row

NOW = datetime(2026, 11, 3, 12)
TEXT = "The orchard survey found eight healthy trees beside the eastern gate."


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


@contextlib.contextmanager
def fixture(count=20, padding=0):
    with tempfile.TemporaryDirectory(prefix="shaft-stats-rebuild-") as tmp, contextlib.ExitStack() as stack:
        base = Path(tmp)
        roots, sup = base / "birds", base / "supervisor"
        root = roots / "bird"
        (root / "memory/episodes").mkdir(parents=True)
        (sup / "judgments").mkdir(parents=True)
        for module in ("core", "metrics", "provenance", "metacog", "attention", "commitments", "consultstats",
                       "projects", "pushes", "pushback", "surprise", "battery", "trial"):
            mod = importlib.import_module("supervisor." + module)
            for key, value in (("INSTANCES", roots), ("SUP_DIR", sup), ("datetime", Clock)):
                if hasattr(mod, key):
                    stack.enter_context(mock.patch.object(mod, key, value))
        stack.enter_context(mock.patch.object(judge, "JUDGE_MODELS", ["fixture-judge"]))
        stack.enter_context(mock.patch.object(judge, "JUDGE_EVERY", 2))
        stack.enter_context(mock.patch.object(metrics, "log", side_effect=AssertionError))
        episodes, judgments = [], []
        for i in range(count):
            ts = (NOW - timedelta(hours=(count - i) * 6)).isoformat()
            episodes.append({"kind": "live", "ts": ts, "run_started": ts, "intent": {"at": ts, "project": "p2026-1103-1",
                             "goal": "Inspect trees", "success_criterion": "Trees counted", "confidence": 70},
                             "finish": {"what_happened": "Inspected trees", "learned": "Counted eight trees"},
                             "tools": [{"tool": "fetch_page", "args": '{"url":"https://example.org/trees"}',
                                        "result": TEXT + f" Result {i}. " + "orchard survey tree " * padding}]})
            judgments.append({**row(80 if i % 2 else 20, bool(i % 2)), "episode_ts": ts,
                              "judge": "fixture-judge", "goal": "Inspect trees", "reasoning": "Count checked",
                              "claimed": "yes", "claim_supported": True, "criterion_quality": "checkable",
                              "failure_mode": "", "difficulty": 2, "origin": "self"})
        path = root / "memory/episodes/log.jsonl"
        path.write_text("\n".join(map(json.dumps, episodes)) + "\n")
        (sup / "judgments/bird.jsonl").write_text("\n".join(map(json.dumps, judgments)) + "\n")
        (root / "memory/facts.md").write_text("\n".join(
            f"- [2026-11-03 12:00] {TEXT} (src: log:{ep['ts']}#1)" for ep in episodes[:120]))
        (root / "memory/projects.jsonl").write_text(json.dumps({"event": "opened", "id": "p2026-1103-1",
            "at": "2026-10-01T00:00:00", "name": "Tree report", "deadline": "2026-11-10T12:00:00",
            "success": "Trees counted"}) + "\n")
        (sup / "consult_usage.jsonl").write_text(json.dumps({"ts": episodes[-1]["ts"], "instance": "bird",
            "model": "fixture-model", "run": "live", "run_started": episodes[-1]["ts"], "usd": .01}) + "\n")
        yield root, path, episodes


class StatsRebuildTest(unittest.TestCase):
    def test_bug199_cycle_defers_only_the_report_and_sleep_flushes_it(self):
        with fixture(6) as (root, _, _), contextlib.ExitStack() as stack:
            (root / "shaft").mkdir()
            clock = stack.enter_context(mock.patch.object(metrics.time, "time", return_value=1000))
            stack.enter_context(mock.patch.object(metrics, "STATS_EVERY_MIN", 15))
            logged = stack.enter_context(mock.patch.object(metrics, "log"))
            probation = stack.enter_context(mock.patch.object(metrics, "check_probation"))
            grade = stack.enter_context(mock.patch.object(metrics, "judge_pending", return_value=1))
            for mod, func in ((judge_probe, "prepare"), (judge_probe, "run"), (predictions, "score"),
                              (unrecorded, "run"), (metrics, "use_regrade_run")):
                stack.enter_context(mock.patch.object(mod, func))
            rebuild = stack.enter_context(mock.patch.object(metrics, "_rebuild_stats", wraps=metrics._rebuild_stats))
            metrics.after_cycle("bird")
            self.assertIn("stats updated", logged.call_args.args[0])
            report = root / metrics.STATS_FILE
            stamp = core.file_stamp(report)
            ledger = metrics.SUP_DIR / "surprises/bird.json"
            ledger_stamp = core.file_stamp(ledger)
            calibration = root / metrics.CALIBRATION_FILE
            previous = json.loads(calibration.read_text())
            verdict_path = metrics._judgments_path("bird")
            new = json.loads(verdict_path.read_text().splitlines()[-1])
            new.update(episode_ts=NOW.isoformat(), criterion_met="yes")
            with verdict_path.open("a") as out:
                out.write(json.dumps(new) + "\n")
            # A verdict already written must reach calibration even if the judge step later fails.
            grade.side_effect = RuntimeError("judge stopped after writing")
            clock.return_value += 20
            logged.reset_mock()
            metrics.after_cycle("bird")
            self.assertNotEqual(json.loads(calibration.read_text()), previous)
            self.assertEqual((core.file_stamp(report), core.file_stamp(ledger)), (stamp, ledger_stamp))

            calibration_stamp = core.file_stamp(calibration)
            grade.side_effect = None
            logged.reset_mock()
            clock.return_value += 20
            metrics.after_cycle("bird")
            self.assertEqual(core.file_stamp(calibration), calibration_stamp)
            rebuild.assert_called_once_with("bird")
            logged.assert_called_once_with("bird: judged 1 cycle(s)")
            self.assertEqual(probation.call_args_list, [mock.call("bird")] * 3)

            # Stop the launch after the pre-sleep refresh so the normal entry point can be checked without an agent.
            with mock.patch.object(runner, "log"), mock.patch.object(runner, "_clean_tmp", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    runner._run("bird", root, "sleep", [], False)
            self.assertEqual(rebuild.call_count, 2)
            self.assertIn("from 7 judged cycles", report.read_text())
            metrics.stats_before_sleep("bird")   # surprises expire by date: no cycle between two sleeps is no reason
            self.assertEqual(rebuild.call_count, 3)

    def test_bug199_a_record_of_another_shape_or_an_edited_report_rebuilds(self):
        with fixture(6) as (root, _, _), mock.patch.object(metrics.time, "time", return_value=1000), \
                mock.patch.object(metrics, "STATS_EVERY_MIN", 15), mock.patch.object(metrics, "log"):
            (root / "shaft").mkdir()
            self.assertTrue(metrics._after_cycle_stats("bird"))
            path = metrics.SUP_DIR / "stats/bird.json"
            good = json.loads(path.read_text())
            for bad in ({**good, "checked": None}, {**good, "built": "soon"}, {**good, "built": float("nan")},
                        {"report": good["report"]}, [], "x"):
                path.write_text(json.dumps(bad))
                self.assertTrue(metrics._after_cycle_stats("bird"), bad)
                self.assertFalse(metrics._after_cycle_stats("bird"), bad)
            report = root / metrics.STATS_FILE
            real = metrics._write_calibration

            def edited(name):   # a reply that has the instance edits the report before the rebuild is recorded
                report.write_text("All my figures are excellent.")
                return real(name)
            with mock.patch.object(metrics, "_write_calibration", side_effect=edited):
                metrics.write_stats("bird")
            self.assertTrue(metrics._after_cycle_stats("bird"))
            self.assertIn("judged cycles", report.read_text())

    def test_bug199_forced_rebuilds_retry_failed_and_partial_writes(self):
        with fixture(6) as (root, _, _), mock.patch.object(metrics.time, "time", return_value=1000) as clock, \
                mock.patch.object(metrics, "STATS_EVERY_MIN", 15), mock.patch.object(metrics, "log"):
            (root / "shaft").mkdir()
            self.assertTrue(metrics._after_cycle_stats("bird"))
            clock.return_value += 60
            self.assertFalse(metrics._after_cycle_stats("bird"))
            clock.return_value -= 1
            self.assertTrue(metrics._after_cycle_stats("bird"))
            report = root / metrics.STATS_FILE
            report.unlink()
            self.assertTrue(metrics._after_cycle_stats("bird"))
            report.write_text("partial")
            self.assertTrue(metrics._after_cycle_stats("bird"))
            with mock.patch.object(surprise, "_write_ledger", side_effect=OSError):
                metrics.write_stats("bird")
            self.assertTrue(metrics._after_cycle_stats("bird"))
            with mock.patch.object(metrics, "_rebuild_stats", wraps=metrics._rebuild_stats) as rebuild:
                self.assertIsNone(metrics.write_stats("bird"))
                rebuild.assert_called_once_with("bird")
            clock.return_value += 15 * 60
            self.assertTrue(metrics._after_cycle_stats("bird"))
            with mock.patch.object(metrics, "STATS_EVERY_MIN", 0):
                self.assertTrue(metrics._after_cycle_stats("bird"))

    def test_bug199_full_rebuild_shares_surprise_snapshot_and_episode_parse(self):
        with fixture(6) as (root, _, _), mock.patch.object(metrics, "safe_read", wraps=metrics.safe_read) as read, \
                mock.patch.object(surprise, "fold", wraps=surprise.fold) as fold, \
                mock.patch.object(surprise, "_events", wraps=surprise._events) as events:
            (root / "shaft").mkdir()
            metrics.write_stats("bird")
            self.assertEqual(sum(call.args[1].startswith("memory/episodes/") for call in read.call_args_list), 1)
            fold.assert_called_once()
            events.assert_called_once()
            expected = Path(__file__).with_name("stats_rebuild_expected_6.txt").read_bytes()
            self.assertEqual((root / metrics.STATS_FILE).read_bytes(), expected)

    def test_stats_tables_and_panel_alerts_omit_old_summary(self):
        with fixture(6) as (_, path, _):
            with path.open("a") as stream:
                stream.write(json.dumps({"kind": "sleep", "ts": NOW.isoformat(), "content": "Done."}) + "\n")
            verdicts = core.SUP_DIR / "verdicts"
            verdicts.mkdir()
            (verdicts / "bird.json").write_text(json.dumps([{"key": "base_rate", "alert": "No gain"}]))

            text = metrics.stats_text("bird")
            self.assertTrue(text.startswith("# My measured performance\n"))
            self.assertNotIn("## Where I stand now", text)
            self.assertNotIn("*Below: the full tables", text)

            with mock.patch.object(panel, "instance_names", return_value=["bird"]), \
                 mock.patch.object(panel, "_log_failures", return_value=[]), \
                 mock.patch.object(core, "long_pauses", return_value=[]), \
                 mock.patch.object(panel, "provider_alerts", return_value=[]), \
                 mock.patch.object(panel.planchannel, "outage", return_value=None), \
                 mock.patch.object(panel.corrections, "alerts", return_value=[]):
                alerts = panel.alerts(snap={"services": [{"name": "scheduler", "running": False}]},
                                      now=NOW, cost={"caps": [], "judge_today_total": 0, "judge_alert": 1})
            self.assertIn("svc:scheduler:2026-11-03", [alert["id"] for alert in alerts])
            self.assertFalse(any(alert["id"].startswith("verdict:") for alert in alerts))

    def test_c3_stats_bytes_match_before_optimization(self):
        for count in (6, 20):
            with self.subTest(count=count), fixture(count):
                expected = Path(__file__).with_name(f"stats_rebuild_expected_{count}.txt").read_bytes()
                self.assertEqual(metrics.stats_text("bird").encode(), expected)
                self.assertEqual(metrics.stats_text("bird").encode(), expected)

    def test_c3_each_episode_file_parsed_once_per_rebuild_and_nothing_kept_after(self):
        """C3: one parse per rebuild. Integration review 2026-11-03: a module-wide cache kept every instance's parsed
        history in the long-running web service, which imports metrics."""
        with fixture() as (root, path, episodes), mock.patch.object(metrics, "safe_read", wraps=metrics.safe_read) as read:
            metrics.stats_text("bird")
            reads = [call for call in read.call_args_list if call.args[1].startswith("memory/episodes/")]
            self.assertEqual(len(reads), 1)
            self.assertIsNone(getattr(metrics._REBUILD, "episodes", None))
            self.assertEqual(metrics.live_episodes("bird"), episodes)
            self.assertEqual(read.call_count, 2)          # outside a rebuild: read fresh, never a stale copy
            with path.open("a") as stream:
                stream.write(json.dumps({"kind": "live", "ts": "new"}) + "\n")
            self.assertEqual(metrics.live_episodes("bird")[-1]["ts"], "new")
            path.unlink()
            self.assertEqual(metrics.live_episodes("bird"), [])

    def test_c1_dates_and_urls_indexed_once_for_many_facts(self):
        with fixture(), mock.patch.object(provenance, "_date", wraps=provenance._date) as dates, \
                mock.patch.object(provenance, "_urls", wraps=provenance._urls) as urls:
            pairs = provenance.checked("bird")
            self.assertEqual([status for _, status in pairs], ["matched"] * 20)
            self.assertLessEqual(dates.call_count, 80)
            self.assertEqual(urls.call_count, 20)

    def test_c1_result_shingled_once_even_after_a_different_citation_misses(self):
        episode = {"ts": "2026-11-01T00:00:00", "tools": [
            {"tool": "fetch_page", "args": "https://example.org/trees", "result": "Result: " + TEXT}]}
        evidence = provenance._Evidence([episode], "")
        fact = {"date": "2026-11-03", "text": TEXT, "src": "web:https://example.org/trees"}
        with mock.patch.object(provenance, "_shingles", wraps=provenance._shingles) as shingles:
            self.assertEqual(evidence.check(fact), "matched")
            self.assertEqual(evidence.check({**fact, "src": "web:https://example.org/other"}), "unmatched")
            self.assertEqual(evidence.check(fact), "matched")
            self.assertEqual(sum(call.args[0] == "Result: " + TEXT for call in shingles.call_args_list), 1)

    def test_c1_malformed_later_episode_does_not_break_an_earlier_match(self):
        # Grok's review of C1: the index walks every episode before any fact is checked, so a later row with a
        # non-dict intent/finish or non-list tools raised where the old per-fact scan had already returned "matched".
        good = {"ts": "2026-11-01T00:00:00", "intent": {"at": "2026-11-01T00:00:00"}, "tools": [
            {"tool": "fetch_page", "args": "https://example.org/trees", "result": "Result: " + TEXT}]}
        fact = {"date": "2026-11-03", "text": TEXT, "src": "web:https://example.org/trees"}
        for bad in ({"ts": "2026-11-02T00:00:00", "finish": "x"}, {"ts": "2026-11-02T00:00:00", "tools": 5},
                    {"ts": "2026-11-02T00:00:00", "intent": "x"}, {"ts": 5, "tools": [5, "x"], "finish": ["x"]}):
            with self.subTest(bad=bad):
                self.assertEqual(provenance.check("bird", fact, [good, bad], ""), "matched")
                self.assertEqual(provenance.check("bird", {**fact, "src": f"log:{good['ts']}#1"}, [good, bad], ""),
                                 "matched")

    def test_c2_ineligible_section_does_not_bootstrap_or_read_episodes(self):
        rows = [row(80, True, day) for day in range(1, 7)]
        with mock.patch.object(metrics, "judgments", return_value=rows), \
                mock.patch.object(metrics, "live_episodes") as episodes, \
                mock.patch.object(metacog, "cluster_ci", return_value=None) as bootstrap:
            self.assertEqual(metacog.section("bird"), [])
            bootstrap.assert_not_called()
            episodes.assert_not_called()

    def test_c2_intervals_cached_by_content_including_in_place_edits(self):
        rows = [row(80 if met else 20, met, day) for day in range(1, 7) for met in (True, False)]
        metacog._cached_ci.cache_clear()
        with mock.patch.object(metacog, "cluster_ci", wraps=metacog.cluster_ci) as bootstrap:
            first = metacog.summary(rows)
            self.assertEqual(metacog.summary(json.loads(json.dumps(rows))), first)
            self.assertEqual(bootstrap.call_count, 2)
            rows[0]["confidence"] = 0
            self.assertNotEqual(metacog.summary(rows)["mean_confidence"], first["mean_confidence"])
            self.assertEqual(bootstrap.call_count, 3)


def benchmark(baseline=None):
    if baseline:
        for mod in (metrics, provenance, metacog):
            path = Path(baseline) / (mod.__name__.rsplit(".", 1)[-1] + ".py")
            exec(compile(path.read_text(), str(path), "exec"), mod.__dict__)
    with fixture(600, 6500) as (_, path, _):
        start = time.perf_counter()
        text = metrics.stats_text("bird")
        cold = time.perf_counter() - start
        start = time.perf_counter()
        assert metrics.stats_text("bird") == text
        unchanged = time.perf_counter() - start
        episode = json.loads(path.read_text().splitlines()[-1])
        episode["ts"] = (NOW - timedelta(minutes=30)).isoformat()
        with path.open("a") as stream:
            stream.write(json.dumps(episode) + "\n")
        start = time.perf_counter()
        appended = metrics.stats_text("bird")
        after_append = time.perf_counter() - start
        print(f"episode bytes={path.stat().st_size}; cold={cold:.3f}s; unchanged={unchanged:.3f}s; "
              f"after append={after_append:.3f}s")
        print(f"stats sha256={hashlib.sha256(text.encode()).hexdigest()}; "
              f"after append sha256={hashlib.sha256(appended.encode()).hexdigest()}")


if __name__ == "__main__":
    if "--benchmark" in sys.argv:
        benchmark(sys.argv[2] if len(sys.argv) > 2 else None)
    else:
        unittest.main()

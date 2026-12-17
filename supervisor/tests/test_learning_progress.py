"""Learning progress uses paired outcomes from the current battery version."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import battery, learning_progress, metrics, surprise

START = datetime(2026, 10, 1, 2)
NAME = "example"


class LearningProgressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shaft-learning-progress-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        roots = base / "roots"
        self.root = roots / NAME
        self.root.mkdir(parents=True)
        self.enterContext(mock.patch.object(battery, "SUP_DIR", base / "supervisor"))
        self.enterContext(mock.patch.object(battery, "VERSION", "v1"))
        self.enterContext(mock.patch.object(metrics, "INSTANCES", roots))

    def row(self, day, arm, score, region="research", **fields):
        return {"at": (START + timedelta(days=day)).isoformat(), "arm": arm, "item": f"{region}/held-out",
                "category": region, "version": "v1", "status": "scored", "score": score,
                "grade": {"effectiveness": score}, **fields}

    def pair(self, day, instance, control=0, region="research", **fields):
        for arm, score in (("instance", instance), ("control", control)):
            battery._append(NAME, self.row(day, arm, score, region, **fields))

    def test_pairs_by_date_and_item_and_uses_the_last_scored_arm(self):
        self.pair(2, 8, 1, item="research/other")
        self.pair(2, 4, 2)
        battery._append(NAME, self.row(2, "instance", 9, at="2026-10-03T03:00:00"))
        battery._append(NAME, self.row(2, "control", 4, at="2026-10-03T03:30:00"))
        battery._append(NAME, self.row(2, "instance", 1, status="unjudged"))
        battery._append(NAME, self.row(2, "instance", 0, item="research/unpaired"))
        battery._append(NAME, self.row(3, "control", 10, item="research/unpaired"))
        self.pair(2, 0, 10, version="v0")
        for region in ("recall", "self"):
            self.pair(2, 10, region=region)
        self.pair(0, 2, 4)
        battery._append(NAME, self.row(1, "instance", 0, "coding", tests={"passed": 3, "total": 4}))
        battery._append(NAME, self.row(1, "control", 10, "coding", tests={"passed": 1, "total": 4}))
        self.assertEqual(learning_progress.nights(NAME), {
            "coding": [((START + timedelta(days=1)).date(), 5)],
            "research": [(START.date(), -2), ((START + timedelta(days=2)).date(), 6)],
        })

    def test_ready_uses_the_last_min_nights_and_actual_day_gaps(self):
        self.pair(0, 10)
        for n in range(20):
            self.pair(2 * n + 2, n / 2, region="research", model=f"model-{n}")
        result = learning_progress.progress(NAME)["regions"]["research"]
        self.assertEqual(result["nights"], learning_progress.MIN_NIGHTS)
        self.assertTrue(result["ready"])
        self.assertEqual(result["slope_per_week"], 1.75)
        self.assertEqual(result["signal"], "learning")
        self.assertLessEqual(result["p"], 0.05)
        self.assertEqual(result["p"], learning_progress.progress(NAME)["regions"]["research"]["p"])

    def test_falling_and_flat_noise(self):
        for n in range(20):
            self.pair(n, (20 - n) / 2, region="coding")
            self.pair(n, 5 + (-1) ** n, control=5)
        rows = learning_progress.progress(NAME)["regions"]
        self.assertEqual(rows["coding"]["slope_per_week"], -3.5)
        self.assertEqual(rows["coding"]["signal"], "forgetting")
        self.assertLessEqual(rows["coding"]["p"], 0.05)
        self.assertEqual(rows["research"]["signal"], "none")
        self.assertGreater(rows["research"]["p"], 0.05)

    def test_file_schema_and_stats_lines_below_the_gate(self):
        m = learning_progress.MIN_NIGHTS
        self.assertIn(f"research: 0 of {m} paired nights", battery.report(NAME))
        for n in range(m - 1):
            self.pair(n, 6, 4)
        not_ready = {"ready": False, "slope_per_week": None, "p": None, "signal": "none"}
        self.assertTrue(learning_progress.write_file(NAME))
        content = (self.root / learning_progress.FILE).read_text()
        self.assertEqual(json.loads(content), {"question": "paired-advantage-v1", "min_nights": m, "version": "v1",
                                              "regions": {"coding": {"nights": 0, **not_ready},
                                                          "research": {"nights": m - 1, **not_ready}}})
        self.assertIn(f"- research: {m - 1} of {m} paired nights — not ranked yet", learning_progress.stats_lines(NAME))

    def test_reports_show_the_same_learning_progress_lines(self):
        for n in range(20):
            self.pair(n, n / 2)
        with mock.patch.object(battery, "stats_lines", return_value=["## Capability battery", ""]):
            lines = learning_progress.stats_lines(NAME)
            self.assertRegex(lines[2], rf"research: \+3\.50 points/week over the last {learning_progress.MIN_NIGHTS} nights .*p = .*: learning")
            self.assertEqual(metrics._battery_section(NAME), ["## Capability battery", ""] + lines)
            self.assertIn("\n".join(lines), battery.report(NAME))

    def test_failed_progress_write_keeps_other_feedback_and_invalidates_the_rebuild(self):
        path = self.root / learning_progress.FILE
        path.mkdir(parents=True)
        with mock.patch.object(metrics, "_stats_text", return_value="stats\n"), \
                mock.patch.object(metrics, "judgments_for_stats", return_value=[]), \
                mock.patch.object(surprise, "_Snapshot"), mock.patch.object(surprise, "_write_ledger") as ledger, \
                mock.patch.object(metrics, "log") as log:
            self.assertEqual(metrics._rebuild_stats(NAME), "")
            self.assertIn(f"could not write {learning_progress.FILE}", log.call_args.args[0])
            self.assertEqual((self.root / metrics.STATS_FILE).read_text(), "stats\n")
            self.assertTrue((self.root / metrics.CALIBRATION_FILE).is_file())
            ledger.assert_called_once()
            path.rmdir()
            self.assertTrue(metrics._rebuild_stats(NAME))
            self.assertTrue(path.is_file())

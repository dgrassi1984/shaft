"""Operator-authored battery sets and version-scoped score readers."""
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from supervisor import __main__ as cli
from supervisor import battery, core, learning_progress, metrics, panel


class BatterySetsTest(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(battery, "SUP_DIR", state))
        self.enterContext(mock.patch.object(panel, "SUP_DIR", state))
        self.enterContext(mock.patch.object(battery, "VERSION", "v1"))
        self.v1 = battery.items_dir()
        self.v2 = self.v1.with_name("v2")

    def write(self, version, name, text):
        path = version / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def command(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out), \
                mock.patch.object(cli, "instance_names", side_effect=AssertionError("listed instances")):
            status = cli.main(["battery", *args])
        return status, out.getvalue()

    def test_new_carries_over_only_self_items_and_refuses_to_replace_a_set(self):
        self.write(self.v1, "self/x.json", '{"prompt":"x","truth":"last_sleep"}')
        for path in ("coding/x.json", "research/x.json", "recall-x.json"):
            self.write(self.v1, path, "x")
        status, out = self.command("new", "v2")
        self.assertEqual(status, 0)
        self.assertIn("shaft battery check v2", out)
        self.assertEqual(battery.items_dir(), self.v1)
        self.assertEqual(sorted(p.name for p in self.v2.iterdir()), ["coding", "research", "self"])
        for cat in ("coding", "research"):
            self.assertEqual(list((self.v2 / cat).iterdir()), [])
        self.assertEqual((self.v2 / "self/x.json").read_bytes(), (self.v1 / "self/x.json").read_bytes())
        self.write(self.v2, "research/x.json", "x")
        with self.assertRaisesRegex(SystemExit, "already exists"):
            self.command("new", "v2")
        self.assertEqual((self.v2 / "research/x.json").read_text(), "x")

    def test_both_verbs_and_setting_reject_path_components_and_invalid_names(self):
        setting = core.KNOBS["SHAFT_BATTERY_VERSION"]
        for name in ("..", "../x", "/x", "x y", "x,y", ""):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    setting.parse(name)
                for action in ("new", "check"):
                    with self.assertRaisesRegex(SystemExit, "one folder name"):
                        self.command(action, name)
        self.assertFalse(self.v2.parent.exists())

    def test_check_accepts_shared_self_items_and_never_runs_or_writes(self):
        self.write(self.v1, "self/x.json", '{"prompt":"x","truth":"last_sleep"}')
        self.command("new", "v2")
        self.write(self.v2, "coding/x.json", '{"prompt":"x"}')
        self.write(self.v2, "coding/x/hidden/test_hidden_x.py", "x")
        self.write(self.v2, "research/x.json", '{"prompt":"x","key":"x"}')
        paths = {p: p.read_bytes() for p in self.v2.rglob("*") if p.is_file()}
        with mock.patch.object(battery, "run_hidden_tests", side_effect=AssertionError("ran tests")), \
                mock.patch.object(battery, "run", side_effect=AssertionError("ran exam")):
            self.assertEqual(self.command("check", "v2")[0], 0)
        self.assertEqual({p: p.read_bytes() for p in self.v2.rglob("*") if p.is_file()}, paths)

    def test_check_lists_bad_json_missing_fields_types_and_missing_tests(self):
        self.write(self.v2, "coding/x.json", '{"prompt":1,"reference":false,"hidden_tests":true,"max_steps":"x"}')
        self.write(self.v2, "coding/x/hidden/helper.py", "x")
        self.write(self.v2, "research/a.json", '{"prompt":"x","key":"  "}')
        self.write(self.v2, "research/b.json", '{"prompt":"x"}')
        self.write(self.v2, "research/c.json", '{"prompt":"x","key":')
        self.write(self.v2, "self/x.json", '{"prompt":"x","truth":"x"}')
        status, out = self.command("check", "v2")
        self.assertEqual(status, 1)
        for name, message in (("coding/x.json", "prompt"), ("coding/x.json", "reference"),
                              ("coding/x.json", "hidden_tests"), ("coding/x.json", "max_steps"),
                              ("coding/x/hidden", "test_hidden*.py"), ("research/a.json", "key"),
                              ("research/b.json", "key"), ("research/c.json", "valid JSON"),
                              ("self/x.json", "truth selector")):
            self.assertRegex(out, rf"{re.escape(name)}: [^\n]*{re.escape(message)}")

    def test_check_refuses_linked_item_files_without_printing_their_contents(self):
        self.write(self.v1, "research/x.json", '{"prompt":"xxx","key":"yyy"}')
        (self.v2 / "research").mkdir(parents=True)
        (self.v2 / "research/x.json").symlink_to(self.v1 / "research/x.json")
        status, out = self.command("check", "v2")
        self.assertEqual(status, 1)
        self.assertIn("research/x.json: symbolic links are not allowed", out)
        self.assertNotIn("xxx", out)
        self.assertNotIn("yyy", out)

    def test_check_rejects_empty_categories_and_duplicate_recall_ids(self):
        self.write(self.v2, "recall-x.json", json.dumps({
            "generated": "2026-01-01T00:00:00",
            "questions": [{"id": "x", "prompt": "x", "answer": "x"}] * 2,
        }))
        status, out = self.command("check", "v2")
        self.assertEqual(status, 1)
        self.assertIn("coding: add at least one coding item", out)
        self.assertIn("research: add at least one research item", out)
        self.assertIn("recall-x.json: duplicate item id 'recall/x'", out)

    def test_check_hashes_content_across_names_and_formats_without_printing_it(self):
        self.write(self.v1, "research/a.json", '{"prompt":"xxx","key":"yyy","id":"a"}')
        self.write(self.v2, "research/b.json", '{ "key": "yyy", "prompt": "xxx" }')
        self.write(self.v2, "research/a.json", '{"key":"zzz","prompt":"xxx"}')
        status, out = self.command("check", "v2")
        self.assertEqual(status, 1)
        self.assertIn("research/b.json: item 'research/b' duplicates content", out)
        self.assertNotIn("research/a.json", out)
        for secret in ("xxx", "yyy", "zzz"):
            self.assertNotIn(secret, out)

    def test_report_panel_stats_and_learning_progress_exclude_previous_version(self):
        self.v2.mkdir(parents=True)
        common = {"at": "2026-01-01T02:00:00", "category": "research", "item": "research/x",
                  "status": "scored", "checksum": battery.checksum("x"), "model": "x", "judge": "x"}
        old = {**common, "version": "v1", "arm": "control", "score": 9,
               "grade": {"effectiveness": 9, "reasoning": "old result"}}
        new = {**common, "version": "v2", "arm": "instance", "score": 5,
               "grade": {"effectiveness": 5, "reasoning": "current result"}}
        for row in (new, old):
            battery._append("x", row)
            self.write(battery.base().parent, f"evals/battery-x-{row['version']}.json", '{"name":"x"}')
        with mock.patch.object(battery, "VERSION", "v2"), \
                mock.patch.object(battery, "instance_config", return_value={"LLM_MODEL": "x"}), \
                mock.patch.object(battery.judge, "rotation", return_value="x"):
            self.assertTrue(battery._same_era(new, battery.era("x")))
            self.assertFalse(battery._same_era(old, battery.era("x")))
            report = battery.report("x")
            self.assertIn("current result", report)
            self.assertNotIn("old result", report)
            self.assertEqual(panel.battery_status("x")["results"], [new])
            self.assertEqual(panel.evals("x"), [])
            lines = "\n".join(metrics._battery_section("x"))
            self.assertIn("research: **5.0**", lines)
            self.assertNotIn("control 9.0", lines)
            self.assertEqual(learning_progress.nights("x")["research"], [])

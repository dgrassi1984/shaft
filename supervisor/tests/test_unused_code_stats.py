import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import attention, metrics


class CodeAndAttentionStatsTest(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = project / "instances" / "example"
        self.sup = project / "supervisor"
        self.template = project / "template"
        self.enterContext(mock.patch.multiple(metrics, INSTANCES=self.root.parent, SUP_DIR=self.sup,
                                              TEMPLATE=self.template))
        self.now = datetime.now().replace(microsecond=0)

    def write(self, rel, text, root=None):
        path = (root or self.root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def plugin(self, name, source=""):
        self.write(f"plugins/{name}/main.py", source)
        self.write(f"plugins/{name}/plugin.json", "{}")

    def episodes(self, *rows):
        """One file per day, as the instance writes them: the section reads only the last UNUSED_DAYS days' files."""
        by_day = {}
        for row in rows:
            by_day.setdefault(row["ts"][:10], []).append(row)
        for day, day_rows in by_day.items():
            self.write(f"memory/episodes/{day}.jsonl", "".join(json.dumps(row) + "\n" for row in day_rows))

    def unused(self, when):
        with mock.patch.object(metrics, "datetime", wraps=datetime) as clock:
            clock.now.return_value = when
            return "\n".join(metrics._unused_code_section("example"))

    def test_used_plugins_are_excluded_but_old_and_unseen_plugins_are_listed(self):
        for plugin in ("called", "scheduled", "stale", "unseen", "skipped", "repaired"):
            self.plugin(plugin)
        later = self.now + timedelta(days=metrics.UNUSED_DAYS + 2)
        self.episodes({"kind": "live", "ts": later.isoformat(), "tools": [{"tool": "called"}]},
                      {"kind": "live", "ts": self.now.isoformat(), "tools": [{"tool": "stale"}]})
        self.write("jobs/example.jsonl",
                   json.dumps({"ts": later.isoformat(), "plugin": "scheduled", "exit": 1}) + "\n"
                   + json.dumps({"ts": later.isoformat(), "plugin": "skipped", "skipped": "busy"}) + "\n"
                   + json.dumps({"ts": later.isoformat(), "plugin": "repaired", "hash": "schedule",
                                 "fixed": "checked repair"}) + "\n",
                   root=self.sup)
        report = self.unused(later)
        self.assertNotIn("plugins/called/", report)
        self.assertNotIn("plugins/scheduled/", report)
        self.assertIn(f"`plugins/stale/` — not used in {metrics.UNUSED_DAYS} days", report)   # older than the window read
        self.assertIn(f"`plugins/unseen/` — not used in {metrics.UNUSED_DAYS} days", report)
        self.assertIn(f"`plugins/skipped/` — not used in {metrics.UNUSED_DAYS} days", report)
        self.assertIn(f"`plugins/repaired/` — not used in {metrics.UNUSED_DAYS} days", report)

    def test_modules_used_only_by_plugin_imports_are_excluded(self):
        self.plugin("report", "from shaft import helper")
        for name, source in (("helper", "import shaft.transitive"), ("transitive", ""), ("unused", ""),
                             ("dotted", ""), ("script", ""), ("inherited", "")):
            self.write(f"shaft/{name}.py", source)
        self.write("shaft/inherited.py", "", root=self.template)
        later = self.now + timedelta(days=metrics.UNUSED_DAYS + 2)
        self.episodes({"kind": "live", "ts": later.isoformat(), "tools": [{"tool": "report"}]},
                      {"kind": "talk", "ts": later.isoformat(), "tools": [
                          {"tool": "run", "args": json.dumps({"command": "python -m shaft.dotted"})},
                          {"tool": "run", "args": json.dumps({"command": "python shaft/script.py"})}]})
        self.assertEqual([line for line in self.unused(later).splitlines() if line.startswith("- ")],
                         [f"- `shaft/unused.py` — not used in {metrics.UNUSED_DAYS} days"])

    def test_conversation_calls_relative_imports_and_odd_args_count_or_are_skipped(self):
        """Review: a plugin called only in conversations, and a module imported as `from . import x`, were listed as
        unused; a non-string `run` args aborted the whole section."""
        self.plugin("chatty")
        self.write("shaft/main_mod.py", "from . import rel\nfrom .other import thing\n")
        for name in ("rel", "other"):
            self.write(f"shaft/{name}.py", "")
        later = self.now + timedelta(days=metrics.UNUSED_DAYS + 2)
        self.episodes({"kind": "talk", "ts": later.isoformat(), "tools": [
            {"tool": "chatty"}, {"tool": "run", "args": [1]},
            {"tool": "run", "args": json.dumps({"command": "python -m shaft.main_mod"})}]})
        self.assertEqual(self.unused(later), "")

    def test_young_code_does_not_count_as_unused(self):
        self.plugin("new")
        self.write("shaft/new.py", "")
        self.assertEqual(self.unused(self.now + timedelta(days=1)), "")

    def test_attention_off_names_the_last_declaration_instead_of_showing_totals(self):
        self.write("config.env", 'ATTENTION_SCHEMA="off" # instance switch\n')
        self.episodes({"kind": "live", "ts": self.now.isoformat(),
                       "intent": {"attention": [{"source": "notes"}]}})
        self.assertEqual(attention.section("example"), [f"Attention schema: off; last declared on {self.now:%Y-%m-%d}"])

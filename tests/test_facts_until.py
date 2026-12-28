import importlib
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


AT = datetime(2026, 12, 28, 12, 30)


def setUpModule():
    global clock, config, facts, memory, prompts, sleep, tools
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    clock, config, facts, memory, prompts, sleep, tools = (
        importlib.import_module(f"shaft.{name}")
        for name in ("clock", "config", "facts", "memory", "prompts", "sleep", "tools"))


def fact(text, stamp="2026-10-01 09:00", until="", source="operator"):
    expiry = f" (until: {until})" if until else ""
    return f"- [{stamp}] {text}{expiry} (src: {source})"


class FactsUntilTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = sleep.State(self.root)
        self.path = self.root / "memory" / "facts.md"
        self.path.parent.mkdir()
        self.archive = self.path.with_name("facts-archive.md")
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(clock, "now", return_value=AT))
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        values.update(NAME="test", OPERATOR_NAME="Sam")
        self.cfg = config.Config(self.root, values)
        self.toolbox = tools.Toolbox(self.root)

    def run_tool(self, name, **args):
        return self.toolbox.run(name, json.dumps(args))

    def test_remember_validates_until_and_keeps_legacy_format(self):
        definition = self.toolbox.spec_of("remember")["function"]
        self.assertIn("until", definition["parameters"]["properties"])
        self.assertNotIn("until", definition["parameters"]["required"])
        self.assertIn("last day it matters", definition["description"])
        for value in ("2026-12-27", "2026-02-29", "2026-12-2", "20261229", "soon", 4):
            with self.subTest(until=value):
                result = self.run_tool("remember", fact="Delivery", source="operator", until=value)
                self.assertTrue(result.startswith("ERROR:"))
                self.assertIn(repr(value), result)
                self.assertFalse(self.path.exists())

        # A model may fill an optional argument with "": no last day, not an error.
        self.assertEqual(self.run_tool("remember", fact="Rule", source="operator", until=""), "remembered")
        self.assertNotIn("until", self.path.read_text())
        self.path.unlink()

        permanent = "Rule mentions (until: soon)"
        self.assertEqual(self.run_tool("remember", fact=permanent, source="operator"), "remembered")
        delivery = self.run_tool("remember", fact="Delivery", source="operator", until="2026-12-28")
        self.assertEqual(delivery, "remembered")
        lines = [fact(permanent, "2026-12-28 12:30"), fact("Delivery", "2026-12-28 12:30", "2026-12-28")]
        self.assertEqual(self.path.read_text(), "# Facts I have learned\n\n" + "\n".join(lines) + "\n")
        self.assertIsNone(facts.fact_until(lines[0]))
        self.assertEqual(self.toolbox._fact_match(lines[0]), lines[0])
        self.assertEqual(prompts.context_sections(self.state, self.cfg, AT)["facts"], self.path.read_text().strip())

    def test_supersede_and_rewrite_exact_dated_lines(self):
        old = fact("Kiln delivery Tuesday", until="2026-12-28", source="web:https://example.invalid/Kiln_(delivery)")
        self.path.write_text(old + "\n")
        result = self.run_tool("remember", fact="Kiln delivery Wednesday", source="operator", supersedes=old,
                               until="2026-12-30")
        self.assertIn("retired " + old, result)
        replacement = fact("Kiln delivery Wednesday (supersedes: [2026-10-01 09:00])",
                           "2026-12-28 12:30", "2026-12-30")
        self.assertEqual(self.toolbox._fact_match(replacement), replacement)
        self.assertIn(old + " (superseded by [2026-12-28 12:30]", self.archive.read_text())
        sources = tools.SOURCE.findall(self.archive.read_text())
        self.assertEqual(sources, ["web:https://example.invalid/Kiln_(delivery)"])
        past = old.replace("2026-12-28", "2026-12-27")
        result = self.run_tool("rewrite_facts", facts=past + "\n" + replacement)
        self.assertEqual(result, "facts consolidated: 1 -> 2 (0 archived in memory/facts-archive.md)")
        self.assertEqual(self.path.read_text().splitlines()[2:], [past, replacement])
        self.assertNotIn(past, prompts.context_sections(self.state, self.cfg, AT)["facts"])

    def test_over_budget_keeps_all_30_old_lasting_facts(self):
        lasting = [fact(f"Rule {i:02} " + "keep this lasting instruction " * 2) for i in range(30)]
        dated = [fact(f"News {i:02} " + "a delivery update " * 3, f"2026-12-28 10:{i:02}", "2026-12-31")
                 for i in range(60)]
        self.path.write_text("\n".join(lasting + dated))
        shown = prompts.context_sections(self.state, self.cfg, AT)["facts"].splitlines()
        omitted = len(lasting) + len(dated) - len(shown) + 1
        self.assertGreater(omitted, 0)
        self.assertEqual(shown[:-1], lasting + dated[omitted:])
        self.assertIn(f"{omitted} facts left out", shown[-1])
        self.assertIn("search_memory", shown[-1])
        self.assertIn("consolidate in the next sleep", shown[-1])
        self.assertLessEqual(len("\n".join(shown)), tools.FACTS_SHOWN_CHARS)

    def test_priority_uses_fact_stamp_and_output_uses_file_order(self):
        newer = fact("Newest rule", "2026-10-03 09:00")
        news = fact("Newest news", "2026-10-04 09:00", "2026-12-31")
        middle = fact("Middle rule", "2026-10-02 09:00")
        older = fact("Oldest rule", "2026-10-01 09:00")
        text = "\n".join([newer, news, middle, older])
        self.assertEqual(prompts.facts_text(text, len(text), AT.date()), text)
        text += "\n" + fact("Extra " + "long " * 40, until="2026-12-31")
        self.assertEqual(prompts.facts_text(text, 181, AT.date()).splitlines()[:-1], [newer, middle])

    def test_kept_prompt_and_sources_use_the_same_day(self):
        yesterday = AT.replace(day=27)
        ending = fact("Orchard nomination", until="2026-12-27")
        self.path.write_text(ending)
        for at, expected in ((yesterday, ending), (AT, "(none yet)")):
            self.assertEqual(prompts.context_sections(self.state, self.cfg, at)["facts"], expected)
            self.assertEqual(prompts.sources(self.state, self.cfg, at)["facts"], expected)
        with patch.object(prompts, "allot", wraps=prompts.allot) as allot:
            prompts.context_sections(self.state, self.cfg, AT)
        self.assertEqual(allot.call_args.args[0]["facts"], len("(none yet)"))

    def test_sleep_archives_expired_facts_before_consolidation(self):
        ending = fact("Orchard nomination", until="2026-12-27")
        today = fact("Kiln delivery", until="2026-12-28")
        lasting = fact("Use the orchard gate")
        self.path.write_text(f"# Facts\n\n{ending}\n{today}\n{lasting}\n")
        self.archive.write_text("## Previous archive\n\n" + fact("Previous line") + "\n")
        self.assertNotIn(ending, prompts.context_sections(self.state, self.cfg, AT)["facts"])

        def finish(_client, messages, _toolbox, **_kwargs):
            self.assertIn(f"## Expired, 2026-12-28 12:30\n\n{ending}\n", self.archive.read_text())
            self.assertEqual(self.path.read_text(), f"# Facts\n\n{today}\n{lasting}\n")
            self.assertNotIn(ending, messages[0]["content"])
            return SimpleNamespace(ended_by="answer", reply=SimpleNamespace(content="No changes."))

        with (patch.object(sleep.agent, "run", side_effect=finish) as model,
              patch.object(sleep, "entry_problems", return_value=[])):
            sleep.run(self.cfg, self.state, None)
            model.assert_called_once()
        archived = self.archive.read_text()
        self.assertIn("## Previous archive", archived)
        sleep._archive_expired_facts(self.state, AT)
        self.assertEqual(self.archive.read_text(), archived)
        with patch.object(memory, "_semantic", return_value=[]):
            hits = memory.search(self.root, "nomination")
        self.assertEqual(hits[0].text, ending[2:])
        self.assertTrue(hits[0].source.startswith("memory/facts-archive.md, src operator"))

    def test_expiry_retry_preserves_lines_and_missing_file_is_safe(self):
        sleep._archive_expired_facts(self.state, AT)
        self.assertFalse(self.archive.exists())
        ending = fact("Orchard nomination", until="2026-12-27")
        self.path.write_text(ending)
        atomic_write = sleep._atomic_write

        def write(path, text):
            if path == self.path:
                raise OSError("active file write failed")
            atomic_write(path, text)

        with patch.object(sleep, "_atomic_write", side_effect=write), self.assertRaises(OSError):
            sleep._archive_expired_facts(self.state, AT)
        self.assertEqual(self.path.read_text(), ending)
        self.assertIn(ending, self.archive.read_text())
        sleep._archive_expired_facts(self.state, AT.replace(day=29))
        self.assertEqual(self.path.read_text(), "")
        self.assertEqual(self.archive.read_text().count(ending), 1)

    def test_expiry_retry_after_a_retired_fact_archives_once(self):
        ending = fact("Orchard nomination", until="2026-12-27")
        self.path.write_text(ending)
        with patch.object(sleep, "_atomic_write", side_effect=[None, OSError("active file write failed")]) as write, \
                self.assertRaises(OSError):
            sleep._archive_expired_facts(self.state, AT)
        self.archive.write_text(write.call_args_list[0].args[1] + "\n## Retired\n\n" + fact("Old rule") + "\n")
        sleep._archive_expired_facts(self.state, AT)
        self.assertEqual(self.archive.read_text().count(ending), 1)

    def test_text_around_the_facts_survives_the_budget(self):
        """Over the budget every line that was not a fact vanished: a wrapped fact lost its second half and source."""
        wrapped = "- [2026-01-01 09:00] The kiln comes with the stand\n  and the shelf (src: operator)"
        self.path.write_text("\n".join(["# Facts", "Spare key under the pot", "", wrapped]
                                       + [fact("News " + "n" * 200, until="2026-12-31") for _ in range(60)]))
        shown = prompts.context_sections(self.state, self.cfg, AT)["facts"]
        self.assertTrue(shown.startswith("# Facts\nSpare key under the pot\n"), shown[:200])
        self.assertIn(wrapped, shown)
        self.assertLessEqual(len(shown), 9000)

    def test_a_last_day_written_in_the_fact_is_refused(self):
        result = self.run_tool("remember", fact="The form reads (until: 2026-12-27)", source="operator")
        self.assertTrue(result.startswith("ERROR"), result)

    def test_remember_and_sleep_report_active_overage(self):
        expired = fact("Past news " + "p" * 6500, until="2026-12-27")
        self.path.write_text(expired + "\n")
        self.assertEqual(self.run_tool("remember", fact="Standing rule", source="operator"), "remembered")
        new = "News " + "n" * 9100
        result = self.run_tool("remember", fact=new, source="operator", until="2026-12-29")
        current = self.path.read_text().splitlines()[1:]
        size = len("\n".join(current))
        self.assertIn(f"{size - tools.FACTS_SHOWN_CHARS} characters over", result)
        self.assertIn("Lasting facts stay in view first", result)
        self.assertIn("rewrite_facts in the next sleep", result)
        self.assertIn(new, current[1])
        self.assertTrue(self.run_tool("rewrite_facts", facts="\n".join(current)).startswith("ERROR:"))

        finished = SimpleNamespace(ended_by="answer", reply=SimpleNamespace(content="Done."))
        with (patch.object(sleep.agent, "run", return_value=finished) as model,
              patch.object(sleep, "entry_problems", return_value=[])):
            sleep.run(self.cfg, self.state, None)
        step_one = model.call_args.args[1][1]["content"].split("\n2.", 1)[0]
        self.assertIn("Give momentary facts an until", step_one)
        self.assertIn(f"Your active facts are {size} characters", step_one)
        self.assertIn("down to 6000 characters or fewer", step_one)

    def test_all_90_skills_are_named_at_full_and_allotted_caps(self):
        folder = self.root / "skills"
        folder.mkdir()
        names = [f"skill-{i:02}.md" for i in range(90)]
        for name in names:
            (folder / name).write_text("# " + "Long description " * 8 + "\n")
        full = prompts.context_sections(self.state, self.cfg, AT)
        self.assertEqual(full["skills"], prompts._skills(self.root, 6000))
        self.cfg.CONTEXT_CHARS = sum(len(full[name]) for name in prompts.SECTIONS if name != "skills") + 2500
        reduced = prompts.context_sections(self.state, self.cfg, AT)["skills"]
        self.assertLess(len(reduced), len(full["skills"]))
        expected = [f"- skills/{name}" for name in names]
        for shown in (full["skills"], reduced):
            self.assertEqual([line.split(":")[0] for line in shown.splitlines()], expected)
            lengths = {len(line.partition(": ")[2]) for line in shown.splitlines()}
            self.assertEqual(len(lengths), 1)
        self.assertGreater(len(full["skills"]) + len(names), 6000)
        self.assertEqual(prompts._skills(self.root, 1500), ", ".join(names))
        self.assertIn("list_files skills", prompts._skills(self.root, 20))

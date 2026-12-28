import importlib
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global corrections, memory
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    corrections = importlib.import_module("shaft.corrections")
    memory = importlib.import_module("shaft.memory")


NOW = datetime(2026, 12, 17, 9)


class CorrectionKindsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def record(self, text, **args):
        return corrections.record(self.root, {
            "what_was_wrong": text, "what_operator_said": text, "when": NOW.isoformat(), **args,
        }, "conversation-1", NOW)

    def test_revision_is_not_linked_to_a_mistake(self):
        mistake = self.record("Title needs a date", kind="mistake").split()[1]
        refused = self.record("Title needs a deadline", kind="revision", reopens=mistake)
        self.assertTrue(refused.startswith("ERROR: not recorded: reopens"), refused)
        self.assertEqual(list(corrections.fold(self.root)), [mistake])
        with patch.object(memory, "_embed", return_value=[[1, 0], [1, 0]]) as embed:
            revision = self.record("Title needs a deadline", kind="revision").split()[1]
        embed.assert_not_called()
        self.assertIsNone(corrections.fold(self.root)[revision]["reopens"])
        event = json.loads((self.root / corrections.FILE).read_text().splitlines()[-1])
        self.assertEqual(event["kind"], "revision")

    def test_old_rows_read_as_mistakes(self):
        cid = "k1217-0900-1"
        path = self.root / corrections.FILE
        path.parent.mkdir()
        path.write_text(json.dumps({
            "event": "recorded", "id": cid, "what_was_wrong": "Wrong date",
            "what_operator_said": "Use the invoice date", "when": NOW.isoformat(),
            "conversation": "conversation-1",
        }) + "\n")
        self.assertEqual(corrections.fold(self.root)[cid]["kind"], "mistake")
        repeat = self.record("Used the wrong date again", kind="mistake", reopens=cid).split()[1]
        self.assertEqual(corrections.fold(self.root)[repeat]["reopens"], cid)
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["kind"], "mistake")

    def test_block_lists_mistakes_and_counts_open_revisions(self):
        self.record("Wrong invoice date", kind="mistake")
        revision = self.record("Shorten the opening paragraph", kind="revision", reopens="none").split()[1]
        closed = self.record("Change the heading", kind="revision", reopens=revision).split()[1]
        corrections.close(self.root, {"id": closed, "closed_by": "fact", "evidence": "Updated draft"}, NOW)
        block = corrections.block(self.root, NOW)
        self.assertIn("reopened 0 of 1 in 7 days", block)
        self.assertIn("Open revisions: 1", block.splitlines())
        self.assertIn("Wrong invoice date", block)
        self.assertNotIn("Shorten the opening paragraph", block)
        self.assertNotIn("Change the heading", block)

    def test_reopening_revision_closes_without_what_failed(self):
        first = self.record("Shorten the opening paragraph", kind="revision").split()[1]
        with patch.object(memory, "_embed", return_value=[[1, 0], [1, 0]]):
            result = self.record("Shorten the first sentence too", kind="revision")
        revision = result.split()[1]
        self.assertEqual(corrections.fold(self.root)[revision]["reopens"], first)
        self.assertNotIn("what_failed", result)
        result = corrections.close(self.root, {"id": revision, "closed_by": "fact", "evidence": "Edited draft"}, NOW)
        self.assertEqual(result, f"closed correction {revision} (fact)")
        self.assertEqual(corrections.fold(self.root)[revision]["status"], "closed")

    def test_search_and_closest_label_both_kinds(self):
        self.record("Wrong invoice date", kind="mistake")
        self.record("Shorten the invoice heading", kind="revision", reopens="none")
        with patch.object(memory, "_semantic", return_value=[]):
            hits = corrections.search(self.root, "invoice")
            closest = corrections.closest(self.root, "invoice")
        self.assertCountEqual([hit["kind"] for hit in hits], ["mistake", "revision"])
        self.assertIn(", mistake)", closest)
        self.assertIn(", revision)", closest)

    def test_record_requires_kind_with_no_schema_default(self):
        parameters = corrections.RECORD["function"]["parameters"]
        self.assertIn("kind", parameters["required"])
        self.assertNotIn("default", parameters["properties"]["kind"])
        result = self.record("Wrong invoice date")
        self.assertTrue(result.startswith("ERROR: not recorded: kind"))
        self.assertIn("mistake, revision or update", result)
        self.assertIn("was it wrong when I did it, given what I could have known?", result)
        self.assertFalse((self.root / corrections.FILE).exists())

    def test_update_searches_only_current_facts_notes_and_skills(self):
        for path in ("notes/report.md", "notes/backup.md", "skills/reports.md", "self/self.md",
                     "memory/facts.md", "memory/facts-archive.md", "memory/digests.md"):
            file = self.root / path
            file.parent.mkdir(exist_ok=True)
            file.write_text("- [2026-12-01 09:00] The report goes out on Tuesday. " + "x" * 170)
        with patch.object(memory, "_embed") as embed:
            result = self.record("The report goes out on Tuesday.", kind="update",
                                 what_operator_said="The report now goes out on Friday.")
        embed.assert_not_called()   # it answers at once, whatever the embedding service is doing
        passages = result.splitlines()[2:-1]
        self.assertEqual(len(passages), 4)
        self.assertIn("notes/report.md: - [2026-12-01 09:00] The report goes out on Tuesday.", result)
        self.assertNotIn("self/self.md:", result)   # every prompt already carries it whole
        self.assertIn("skills/reports.md:", result)
        self.assertIn("fact, src", result)
        self.assertNotIn("memory/facts-archive.md", result)
        self.assertNotIn("memory/digests.md", result)
        self.assertTrue(all(len(line.split(": ", 1)[1]) == 160 for line in passages))
        self.assertIn("In your next cycle or sleep", result)
        self.assertIn("remember(fact, source, supersedes)", result)
        self.assertIn("closed_by='fact'", result)

    def test_update_is_recorded_if_search_raises(self):
        with patch.object(memory, "corpus", side_effect=OSError("search unavailable")):
            result = self.record("The venue changed", kind="update")
        self.assertEqual(corrections.fold(self.root)[result.split()[1]]["kind"], "update")
        self.assertIn("In your next cycle or sleep", result)

    def test_a_retried_writeup_records_a_turn_once_whatever_kind_it_gives(self):
        first = self.record("The venue changed", kind="mistake").split()[1]
        self.assertEqual(self.record("The venue changed", kind=" Update "), f"correction {first} already recorded as mistake")
        self.assertEqual(list(corrections.fold(self.root)), [first])

    def test_a_refused_kind_is_named(self):
        self.assertIn("kind 'complaint' is not", self.record("The venue changed", kind="complaint"))

    def test_update_reopens_only_updates_and_closes_without_what_failed(self):
        mistake = self.record("Wrong invoice date", kind="mistake").split()[1]
        with patch.object(memory, "corpus", return_value=[]):
            first = self.record("The venue changed", kind="update", reopens="none").split()[1]
        refused = self.record("The venue changed again", kind="update", reopens=mistake)
        self.assertIn("ERROR: not recorded: reopens", refused)
        with patch.object(memory, "_embed", return_value=[[1, 0], [1, 0]]) as embed, \
                patch.object(memory, "corpus", return_value=[]):
            result = self.record("The venue changed again", kind="update")
        embed.assert_called_once_with(["The venue changed again The venue changed again",
                                       "The venue changed The venue changed"], query=False)
        self.assertIn(f"as reopening {first}", result)
        self.assertIn("what changed:", result)
        self.assertNotIn("what_failed", result)
        cid = result.split()[1]
        result = corrections.close(self.root, {"id": cid, "closed_by": "fact", "evidence": "Updated venue fact"}, NOW)
        self.assertEqual(result, f"closed correction {cid} (fact)")

    def test_block_lists_five_newest_open_updates_after_mistakes(self):
        mistake = self.record("Wrong invoice date", kind="mistake").split()[1]
        with patch.object(memory, "corpus", return_value=[]):
            updates = {
                i: self.record(f"Old venue {i}\n" + "x" * 150, kind="update", reopens="none",
                               what_operator_said=f"New venue {i}",
                               when=(NOW + timedelta(minutes=i)).isoformat()).split()[1]
                for i in (0, 7, 4, 1, 6, 2, 5, 3)
            }
        corrections.close(self.root, {"id": updates[7], "closed_by": "fact", "evidence": "Updated venue fact"}, NOW)
        block = corrections.block(self.root, NOW)
        mistakes, rows = block.split("\nUpdates to bring into my facts and notes, the 5 newest\n")
        self.assertIn(mistake, mistakes)
        self.assertLess(mistakes.index("Open updates: 7"), mistakes.index(mistake))
        self.assertEqual([row.split()[1] for row in rows.splitlines()], [updates[i] for i in (6, 5, 4, 3, 2)])
        self.assertIn("… -> New venue 6", rows)
        self.assertIn("reopened 0 of 1 in 7 days", block)

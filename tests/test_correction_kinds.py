import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from shaft import corrections, memory


NOW = datetime(2026, 12, 17, 9)


class CorrectionKindsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def record(self, text, **args):
        return corrections.record(self.root, {
            "what_was_wrong": text, "what_operator_said": text, "when": NOW.isoformat(), **args,
        }, "conversation-1", NOW)

    def test_revision_is_not_linked_to_a_mistake(self):
        mistake = self.record("Title needs a date").split()[1]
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
        repeat = self.record("Used the wrong date again", reopens=cid).split()[1]
        self.assertEqual(corrections.fold(self.root)[repeat]["reopens"], cid)
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["kind"], "mistake")

    def test_block_lists_mistakes_and_counts_open_revisions(self):
        self.record("Wrong invoice date")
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
        self.record("Wrong invoice date")
        self.record("Shorten the invoice heading", kind="revision", reopens="none")
        with patch.object(memory, "_semantic", return_value=[]):
            hits = corrections.search(self.root, "invoice")
            closest = corrections.closest(self.root, "invoice")
        self.assertCountEqual([hit["kind"] for hit in hits], ["mistake", "revision"])
        self.assertIn(", mistake)", closest)
        self.assertIn(", revision)", closest)

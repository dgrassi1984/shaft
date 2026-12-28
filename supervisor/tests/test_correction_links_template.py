"""#107: two same-topic corrections recorded with reopens empty. A correction recorded with no reopens is compared in
meaning with those of the last 7 days: linked at a cosine of 0.75 or more, the closest named from 0.65."""

import json
import math
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import corrections, memory  # noqa: E402
from shaft.tools import coerce_args  # noqa: E402

START = datetime(2026, 1, 1, 9)
RECAP = ("Included the date in the recap title", "The recap title has the date in it")
RECAP_AGAIN = ("Dated the recap title", "Why did you put the date in the recap's title again?")
NEAR = ("Recap published late", "The recap came after the meeting notes")
UNRELATED = ("The report used the wrong date", "Use the invoice date")


def _unit(angle_deg):
    a = math.radians(angle_deg)
    return [math.cos(a), math.sin(a)]


# what a correction's text embeds to: the cosine between two is the cosine of their angle difference
ANGLES = {RECAP: 0, RECAP_AGAIN: 20, NEAR: 45, UNRELATED: 90}   # cos 20° = 0.94, cos 45° = 0.71, cos 90° = 0


def fake_embed(texts, query):
    by_text = {f"{a} {b}": ANGLES[(a, b)] for a, b in ANGLES}
    return [_unit(by_text[t]) for t in texts]


class CorrectionReopenTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.embed = self.enterContext(mock.patch.object(memory, "_embed", side_effect=fake_embed))

    def record(self, texts, days, **kwargs):
        when = START + timedelta(days=days)
        args = dict(what_was_wrong=texts[0], what_operator_said=texts[1], when=when.isoformat(),
                    kind="mistake", **kwargs)
        result = corrections.record(self.root, coerce_args(args, corrections.RECORD), "example", when)
        self.assertRegex(result, r"^correction k\d{4}-\d{4}-\d+ recorded")
        return result.split()[1], result

    def reopens(self, cid):
        return corrections.fold(self.root)[cid]["reopens"]

    def test_a_repeat_close_in_meaning_is_linked_and_said(self):
        earlier, _ = self.record(RECAP, 0)
        new, result = self.record(RECAP_AGAIN, 7, reopens=None)
        self.assertEqual(self.reopens(new), earlier)
        self.assertIn(f"as reopening {earlier}", result)
        self.assertIn("what_failed", result)

    def test_a_middling_match_is_named_never_linked(self):
        earlier, _ = self.record(RECAP, 0)
        new, result = self.record(NEAR, 1)
        self.assertIsNone(self.reopens(new))
        self.assertIn(f"closest earlier one is {earlier}", result)

    def test_an_unrelated_correction_stays_unlinked_and_unnamed(self):
        self.record(RECAP, 0)
        new, result = self.record(UNRELATED, 1)
        self.assertIsNone(self.reopens(new))
        self.assertEqual(result, f"correction {new} recorded")

    def test_an_explicit_id_wins(self):
        explicit, _ = self.record(UNRELATED, 0)
        self.record(RECAP, 1)
        new, _ = self.record(RECAP_AGAIN, 2, reopens=explicit)
        self.assertEqual(self.reopens(new), explicit)

    def test_none_records_without_a_link_or_a_search(self):
        self.record(RECAP, 0)
        self.embed.reset_mock()
        new, result = self.record(RECAP_AGAIN, 1, reopens="none")
        self.assertEqual(result, f"correction {new} recorded")
        self.assertIsNone(json.loads((self.root / corrections.FILE).read_text().splitlines()[-1])["reopens"])
        self.embed.assert_not_called()

    def test_older_than_seven_days_is_not_compared(self):
        self.record(RECAP, 0)
        new, _ = self.record(RECAP_AGAIN, 8)
        self.assertIsNone(self.reopens(new))

    def test_a_stalled_or_empty_embedding_records_as_sent(self):
        self.record(RECAP, 0)
        self.embed.side_effect = lambda texts, query: []   # an empty reply
        new, result = self.record(RECAP_AGAIN, 1)
        self.assertIsNone(self.reopens(new))
        import threading
        stall = threading.Event()
        self.addCleanup(stall.set)
        self.embed.side_effect = lambda texts, query: stall.wait()   # never answers
        with mock.patch.object(corrections, "EMBED_WAIT_S", 0.1):
            new, result = self.record(RECAP_AGAIN, 2)
        self.assertEqual(result, f"correction {new} recorded")

    def test_no_embedding_service_records_as_sent(self):
        self.record(RECAP, 0)
        self.embed.side_effect = RuntimeError("no embedding service")
        with mock.patch("threading.excepthook"):
            new, result = self.record(RECAP_AGAIN, 1)
        self.assertIsNone(self.reopens(new))
        self.assertEqual(result, f"correction {new} recorded")


if __name__ == "__main__":
    unittest.main()

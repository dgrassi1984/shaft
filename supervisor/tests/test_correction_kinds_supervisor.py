"""The supervisor's reader of an instance's corrections honours their kind (review 2026-12-17).

Edits asked on a draft (kind revision) were recorded as corrections and linked as repeats of each other: the
supervisor's view must keep them apart from mistakes and raise no open-correction alert for them."""
import json
import unittest
from datetime import datetime
from unittest import mock

from supervisor import corrections


def _rec(cid, when, kind=None, reopens=None):
    row = {"event": "recorded", "id": cid, "when": when, "what_was_wrong": "w", "what_operator_said": "s",
           "conversation": "c", "reopens": reopens, "at": when}
    if kind:
        row["kind"] = kind
    return json.dumps(row)


class CorrectionKindsTest(unittest.TestCase):
    def test_rows_before_kinds_are_mistakes_and_links_stay_within_a_kind(self):
        text = "\n".join([_rec("k1217-0900-1", "2026-12-17T09:00:00"),
                          _rec("k1217-0901-1", "2026-12-17T09:01:00", "revision"),
                          _rec("k1217-0902-1", "2026-12-17T09:02:00", "revision", reopens="k1217-0901-1"),
                          _rec("k1217-0903-1", "2026-12-17T09:03:00", "revision", reopens="k1217-0900-1")])
        items = corrections._fold(text)
        self.assertEqual(items["k1217-0900-1"]["kind"], "mistake")
        self.assertEqual(items["k1217-0900-1"]["reopened_by"], [], "a revision counted as a repeat of a mistake")
        self.assertEqual(items["k1217-0901-1"]["reopened_by"], ["k1217-0902-1"])
        self.assertNotIn("k1217-0903-1", items)

    def test_an_unknown_kind_is_skipped_as_the_template_skips_it(self):
        items = corrections._fold(_rec("k1217-0900-1", "2026-12-17T09:00:00", "typo"))
        self.assertEqual(items, {}, "an alert for a row the instance cannot close")

    def test_an_open_revision_raises_no_alert(self):
        text = "\n".join([_rec("k1217-0900-1", "2026-12-17T09:00:00"),
                          _rec("k1217-0901-1", "2026-12-17T09:01:00", "revision")])
        eps = [{"ts": f"2026-12-17T1{i}:00:00", "kind": "live"} for i in range(5)]
        with mock.patch.object(corrections.core, "safe_read", return_value=text), \
                mock.patch.object(corrections.metrics, "live_episodes", return_value=eps):
            out = corrections.alerts("x", 2, datetime(2026, 12, 17, 20))
        self.assertEqual([a["id"] for a in out], ["correction:x:k1217-0900-1"])


if __name__ == "__main__":
    unittest.main()

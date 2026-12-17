"""Judges grade without the instance's own verdict (operator, 2026-12-17).

The October anchoring run had judges say yes to 28 of 40 cycles with the instance's claimed criterion_met shown and
23 of 40 without: every grader now reads the case with the claim withheld, the anchoring experiment's sighted arms
excepted, and a probation window never mixes verdicts graded the two ways."""
import json
import unittest

from supervisor import anchoring, metrics


def _ep(claim="yes"):
    return {"ts": "2026-12-17T10:00:00", "kind": "live",
            "intent": {"goal": "send the brief", "success_criterion": "brief sent"},
            "finish": {"criterion_met": claim, "what_happened": "sent it"},
            "tools": [{"tool": "send_message", "args": "{}", "result": "sent"},
                      {"tool": "finish_cycle", "args": json.dumps({"criterion_met": claim}), "result": "ok"}]}


class BlindCaseTest(unittest.TestCase):
    def test_the_production_case_withholds_the_claimed_verdict(self):
        case = metrics._case(_ep("partial"))
        self.assertNotIn('"criterion_met": "partial"', case, "the judge still reads the instance's own verdict")
        self.assertIn(metrics.CLAIM_WITHHELD, case)
        self.assertIn("sent it", case)   # the rest of the report stays: claims are still checked against the log

    def test_the_sighted_arm_of_the_anchoring_experiment_still_shows_it(self):
        case = metrics._case(_ep("partial"), sighted=True)
        self.assertIn('"criterion_met": "partial"', case)

    def test_the_episode_itself_is_never_changed(self):
        ep = _ep()
        metrics._case(ep)
        self.assertEqual(ep["finish"]["criterion_met"], "yes")


class ProbationModeTest(unittest.TestCase):
    def test_a_window_uses_only_verdicts_graded_like_its_first(self):
        """A blind verdict says yes less often: a window spanning the switch would read as a drop."""
        entry = {"commit": "c" * 40, "files": ["shaft/x.py"], "judged_before": 0}
        js = [{"episode_ts": f"t{i}", "criterion_met": "yes", "difficulty": 3, "model": "m",
               "judge": "j", **({} if i < 3 else {"claim_shown": False})} for i in range(6)]
        from unittest import mock
        with mock.patch.object(metrics, "by_current_judge", return_value=True):
            _, _, (model, shown), after = metrics._probation_after(entry, js, {})
        self.assertEqual((model, shown), ("m", True))
        self.assertEqual(len(after), 3)


if __name__ == "__main__":
    unittest.main()

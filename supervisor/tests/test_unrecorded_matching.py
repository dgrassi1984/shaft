"""#109: unrecorded-order check flagged recorded requests and the instance's own question"""

import json
import unittest
from datetime import timedelta

from supervisor import ledger_mirror, unrecorded
from supervisor.tests import test_unrecorded

NOW = test_unrecorded.NOW
WORDS = test_unrecorded.WORDS
ENDED = NOW - timedelta(hours=1)


class UnrecordedMatchingTest(unittest.TestCase):
    def setUp(self):
        self.fx = test_unrecorded.UnrecordedTest()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def promise(self, **fields):
        return {
            "event": "made", "id": "c1111-1058-1", "at": (ENDED - timedelta(minutes=2)).isoformat(),
            "promise": "Follow up tomorrow", "due": (NOW + timedelta(days=1)).isoformat(),
            "criterion": "The operator receives the report", "made_to": "operator",
            "source": "talk", "talk_id": "talk-1", **fields,
        }

    def check_covered(self, covers, words=WORDS):
        def verdict(system, payload, *args, **kwargs):
            return {"orders": [{"words": words, "recorded": covers(system, json.loads(payload))}]}

        self.fx.ask.side_effect = verdict
        self.assertEqual(unrecorded.run("ember", NOW), 1)
        row, = unrecorded.rows("ember")
        self.assertEqual(row["orders"], [{"words": words, "recorded": True}])
        self.assertEqual(unrecorded.missing("ember", now=NOW), [])
        self.assertEqual(list((self.fx.root / "inbox").glob("*")), [])

    def test_settled_conversation_promise_still_counts_from_the_mirror(self):
        self.fx.talk()
        made = self.promise(promise="Send the checked report")
        settled = {"event": "settled", "id": made["id"], "status": "kept",
                   "at": (NOW - timedelta(minutes=15)).isoformat(), "evidence": "Sent the report"}
        self.fx.append(ledger_mirror.path("ember", "commitments"),
                       [{"seen": row["at"], "row": row} for row in (made, settled)])
        self.check_covered(lambda _, payload: any(
            item["promise"] == "Send the checked report" and item.get("status") == "kept"
            for item in payload["commitments"]))

    def test_self_promise_can_cover_the_request_through_its_criterion(self):
        self.fx.talk()
        self.fx.append(self.fx.root / "memory/commitments.jsonl", [self.promise(made_to="self")])
        self.check_covered(lambda _, payload: any(
            item.get("made_to") == "self" and item.get("criterion") == "The operator receives the report"
            for item in payload["commitments"]))

    def test_next_cycle_can_cite_the_conversation(self):
        self.fx.talk()
        self.fx.episodes([
            {"kind": "live", "ts": (ENDED + timedelta(minutes=10)).isoformat(),
             "intent": {"origin": "operator", "origin_ref": ENDED.date().isoformat()}},
            {"kind": "live", "ts": (ENDED + timedelta(minutes=30)).isoformat(),
             "intent": {"origin": "operator", "origin_ref": "talk-1"}},
        ])
        self.fx.append(self.fx.root / "memory/commitments.jsonl", [
            self.promise(talk_id=None, source="cycle", at=(ENDED + timedelta(minutes=5)).isoformat(),
                         promise="Send the checked report", made_to="self"),
            self.promise(talk_id=None, source="cycle", at=(ENDED + timedelta(minutes=20)).isoformat(),
                         id="c1111-1120-1", promise="Send an unrelated memo"),
        ])
        self.check_covered(lambda _, payload: [item["promise"] for item in payload["commitments"]]
                           == ["Send the checked report"])

    def test_ambiguous_date_does_not_link_a_cycle_promise(self):
        self.fx.talk()
        self.fx.episodes([
            {"kind": "talk", "ts": (ENDED + timedelta(minutes=2)).isoformat(),
             "talk_id": "talk-2", "role": "user", "content": "Please send the draft."},
            {"kind": "live", "ts": (ENDED + timedelta(minutes=10)).isoformat(),
             "intent": {"origin": "operator", "origin_ref": ENDED.date().isoformat()}},
        ])
        self.fx.append(self.fx.root / "memory/commitments.jsonl", [
            self.promise(talk_id=None, source="cycle", at=(ENDED + timedelta(minutes=5)).isoformat(),
                         promise="Send the draft"),
        ])
        self.assertEqual(unrecorded.run("ember", NOW), 1)
        self.assertEqual(json.loads(self.fx.ask.call_args.args[1])["commitments"], [])

    def test_reply_that_delivers_the_requested_item_counts(self):
        request = "Please send the readiness report."
        self.fx.episodes([
            {"kind": "talk", "ts": (ENDED - timedelta(minutes=2)).isoformat(),
             "talk_id": "talk-1", "role": "user", "content": request},
            {"kind": "talk", "ts": (ENDED - timedelta(minutes=1)).isoformat(),
             "talk_id": "talk-1", "role": "assistant", "content": "Here is the report: all checks passed."},
            {"kind": "talk_recovered", "ts": ENDED.isoformat(), "talk_id": "talk-1"},
        ])
        self.check_covered(lambda system, payload: "reply actually delivers" in " ".join(system.split())
                           and "Here is the report: all checks passed." in payload["transcript"], words=request)

    def test_agent_question_is_excluded_and_dropped_request_is_told_once(self):
        question = "Would you like me to prepare the recap?"
        self.fx.talk(user=f"> {question}\n\nWould you like me to\n> Quoted line.\nprepare the recap?\n\n{WORDS}")
        self.fx.episodes([{"kind": "talk", "ts": (ENDED - timedelta(minutes=3)).isoformat(),
                           "talk_id": "talk-1", "role": "assistant", "content": "operator: " + question}])
        self.fx.ask.return_value = {"orders": [{"words": question, "recorded": False},
                                             {"words": WORDS, "recorded": False}]}

        self.assertEqual(unrecorded.run("ember", NOW), 1)
        self.assertEqual(unrecorded.missing("ember", now=NOW),
                         [{"talk_id": "talk-1", "at": NOW.isoformat(), "words": WORDS}])
        self.assertEqual(unrecorded.run("ember", NOW), 0)
        note, = (self.fx.root / "inbox").glob("*-from-supervisor-orders.md")
        self.assertIn(WORDS, note.read_text())
        self.assertNotIn(question, note.read_text())
        self.assertEqual(json.loads(self.fx.ask.call_args.args[1])["operator_turns"],
                         ["Would you like me to", "prepare the recap?\n\n" + WORDS])

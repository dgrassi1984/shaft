"""An instance opens a thread with the operator (send_message's new_thread).

Asked on 2026-12-11 to open a new thread about a topic, an instance answered that it could not: send_message only wrote
in threads that existed."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import broker, event_threads, messages, pinned_cards, web_alerts, web_chat
from supervisor.tests.test_background_messages import Fixture
from supervisor.tests.test_web import ME

TALK = "api-0a1b2c3d4e"
TEXT = "You asked for a place to discuss the trip. I have two dates so far: which suits you?"


class NewThreadTest(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.f.make(self)
        for p in (mock.patch("supervisor.channel.route", return_value=("web", "test")),
                  mock.patch("supervisor.feedback.by_target", return_value={}),
                  mock.patch("supervisor.telegram.reachable", return_value="")):
            p.start()
            self.addCleanup(p.stop)

    def broker(self, talk=None) -> broker.Broker:
        b = broker.Broker("wisp", self.f.project, {}, self.f.project / "broker.log")
        b.talk_id = talk
        return b

    def source(self) -> dict:
        chat = {"id": "web-c0ffee02", "instance": "wisp", "login": ME, "created": "2026-11-10T21:08:48",
                "state": "replying", "title": "Week plan", "reply": None, "talks": [TALK],
                "turns": [{"role": "user", "ts": "2026-11-10T21:11:33", "content": "Open a thread about the trip"}]}
        web_chat.save(chat)
        return chat

    def open(self, b, title="The trip", **extra) -> dict:
        return b.call("send_message", {"to": "operator", "text": TEXT, "new_thread": title, **extra})

    def opened(self) -> list[dict]:
        return [c for c in web_chat.threads("wisp") if c.get("opened_by")]

    def test_asked_in_a_chat_the_thread_holds_the_message_is_pushed_and_knows_where_it_came_from(self):
        source = self.source()
        result = self.open(self.broker(TALK))
        self.assertTrue(result["ok"], result)
        [chat] = self.opened()
        self.assertTrue(result["result"].startswith(
            "delivered to the operator (note) as the first message of the new thread «The trip»;"), result)
        self.assertIn(f"; thread_ids {chat['id']}", result["result"])
        self.assertEqual((web_chat.title(chat), chat["opened_from"]), ("The trip", source["id"]))
        [row] = messages.history()
        self.assertEqual(row["thread"], chat["id"])
        self.assertEqual(web_alerts.event(row)["cid"], chat["id"])                 # the notification opens it
        feed = web_chat.feed("wisp", chat["id"])
        self.assertEqual([(i["type"], i["text"]) for i in feed["items"]], [("sent", TEXT)])
        self.assertFalse(feed["items"][0]["from_cycle"])
        self.assertEqual(web_chat.sent_during("wisp", web_chat.load(source["id"])), [])   # not in the source too
        self.assertEqual(web_chat.from_feed("wisp")["items"], [])

        chat["turns"].append({"role": "user", "ts": "2099-01-01T10:00:00", "content": "The second one"})
        asked = web_chat._api_messages(chat)                                       # its reply: a new conversation
        self.assertIn("from the thread «Week plan»: read_thread(id='web-c0ffee02')", str(asked))
        self.assertIn("[sent in another conversation at ", asked[-2]["content"])
        self.assertTrue(asked[-2]["content"].endswith(TEXT))
        self.assertEqual(asked[-1], {"role": "user", "content": "The second one"})

    def test_a_card_and_a_second_message_go_in_the_new_thread_without_reading_it(self):
        b = self.broker()
        self.assertTrue(self.open(b)["ok"])
        [chat] = self.opened()
        self.assertNotIn("opened_from", chat)
        card = b.call("card_pin", {"id": "dates", "title": "Dates", "body": "Two", "conversation": chat["id"]})
        self.assertTrue(card["ok"], card)
        self.assertEqual([r["id"] for r in pinned_cards.active("wisp", chat["id"])], ["dates"])
        more = b.call("send_message", {"to": "operator", "text": "A third date.", "conversation": chat["id"]})
        self.assertTrue(more["ok"], more)
        self.assertEqual({m["thread"] for m in messages.history()}, {chat["id"]})

    def test_a_message_refused_by_a_standing_order_leaves_no_thread(self):
        b = self.broker()
        with mock.patch.object(b, "_check_orders", side_effect=PermissionError("against an order")):
            self.assertFalse(self.open(b)["ok"])
        self.assertEqual((self.opened(), messages.history()), ([], []))

    def test_the_orders_check_reads_the_title_too(self):
        b = self.broker()
        with mock.patch.object(b, "_check_orders", return_value=(None, "")) as check:
            self.assertTrue(self.open(b)["ok"])
        self.assertIn("The trip", check.call_args[0][0])
        self.assertIn(TEXT, check.call_args[0][0])
        self.assertEqual(messages.history()[0]["text"], TEXT)

    def test_two_calls_side_by_side_open_one_thread_of_a_title(self):
        import threading
        b, both = self.broker(), threading.Barrier(2)
        results = []

        def check(*_):
            both.wait(20)                       # both passed the first look before either opened
            return None, ""
        with mock.patch.object(b, "_check_orders", side_effect=check):
            calls = [threading.Thread(target=lambda: results.append(self.open(b)["ok"])) for _ in range(2)]
            for c in calls:
                c.start()
            for c in calls:
                c.join(30)
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual((len(self.opened()), len(messages.history())), (1, 1))

    def test_what_is_refused(self):
        b = self.broker()
        self.source()
        for extra, why in (({"conversation": "web-c0ffee02"}, "not both"), ({"to": "wisp"}, "for a message to the operator"),
                           ({"new_thread": "x" * 81}, "at most 80"), ({"new_thread": 3}, "must be text"),
                           ({"new_thread": " week  PLAN "}, "open already: read_thread(id='web-c0ffee02')")):
            with self.subTest(extra=extra):
                refused = self.open(b, **extra) if "new_thread" not in extra else self.open(b, extra["new_thread"])
                self.assertFalse(refused["ok"])
                self.assertIn(why, refused["error"])
        self.assertEqual((self.opened(), messages.history()), ([], []))

    def test_three_threads_per_run(self):
        b = self.broker(TALK)
        self.assertEqual([self.open(b, f"Topic {k}")["ok"] for k in range(4)], [True, True, True, False])
        self.assertEqual(len(self.opened()), 3)

    def test_a_cycle_opens_no_more_while_five_wait_for_the_operator_but_a_conversation_does(self):
        for k in range(5):
            self.assertTrue(self.open(self.broker(), f"Topic {k}")["ok"])
        refused = self.open(self.broker(), "Topic 5")
        self.assertFalse(refused["ok"])
        self.assertIn("not written yet in 5 threads you opened", refused["error"])
        self.assertTrue(self.open(self.broker(TALK), "Asked for")["ok"])           # he asked: never "I cannot"
        for chat in self.opened()[:2]:                                             # he wrote in two: room again
            chat["turns"].append({"role": "user", "ts": "2099-01-01T10:00:00", "content": "Yes"})
            web_chat.save(chat)
        self.assertTrue(self.open(self.broker(), "Topic 5")["ok"])

    def test_a_note_for_the_next_cycle_counts_as_an_answer(self):
        self.assertTrue(self.open(self.broker())["ok"])
        [chat] = self.opened()
        self.assertEqual(len(web_chat.unanswered("wisp", [chat])), 1)
        messages.deliver_background("wisp", "Look again", shown="Look again", thread=(chat["id"], "The trip"))
        self.assertTrue(event_threads._noted_in("wisp", chat["id"]))
        self.assertEqual(web_chat.unanswered("wisp", [chat]), [])

    def test_a_replay_opens_nothing_and_answers_as_a_cycle(self):
        b = broker.ReplayBroker.__new__(broker.ReplayBroker)
        b.__dict__.update(self.broker().__dict__)
        import threading
        b._tags, b.trace, b.operator_sent, b.sim_cards = threading.local(), [], 0, {}
        b.as_of, b.sim_orders, b.sim_checks = datetime(2026, 11, 10, 21, 0), [], []
        self.source()                                                              # today's threads are not its past
        result = self.open(b, "Week plan")
        self.assertTrue(result["ok"], result)
        self.assertIn("new thread «Week plan»", result["result"])
        self.assertIn("simulated: not opened", b.trace[0]["tags"])
        self.assertEqual((self.opened(), messages.history()), ([], []))

    def test_the_agent_is_offered_it_and_its_reply_goes_on_after_opening_one(self):
        self.enterContext(mock.patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "template"),
                                                          *sys.path]))
        from shaft import agent
        from shaft.llm import Client
        from shaft.tools import Toolbox
        from supervisor.tests.fakellm import FakeLLM
        self.source()
        b = self.broker(TALK)
        url = b.start()
        self.addCleanup(b.stop)
        fake = FakeLLM([{"tool_calls": [("send_message", {"to": "operator", "text": TEXT, "new_thread": "The trip"})]},
                        {"content": "I opened «The trip»."}])
        self.addCleanup(fake.close)
        with mock.patch.dict("os.environ", {"SHAFT_BROKER_URL": url, "SHAFT_BROKER_TOKEN": b.token,
                                            "SHAFT_ROOT": str(self.f.root), "SHAFT_DEADLINE": ""}):
            box = Toolbox(self.f.root)
            box.corrections_searched = True
            out = agent.run(Client(fake.url, "m", "", 30, self.f.root / "usage.jsonl"),
                            [{"role": "user", "content": "Open a thread about the trip"}], box,
                            max_tokens=100, purpose="talk", max_steps=0, ledger=False)
        self.assertEqual((out.ended_by, out.reply.content), ("answer", "I opened «The trip»."))
        self.assertIn("new_thread", str(fake.requests[0]["tools"]))
        self.assertEqual([web_chat.title(c) for c in self.opened()], ["The trip"])


if __name__ == "__main__":
    unittest.main()

"""Emoji reactions on chat messages: stored apart from the messages, shown on the feed, read by the instance, and
never a message — no delivery, no wake, no push (supervisor/reactions.py)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import app_api, broker, messages, reactions, web, web_chat


class ReactionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shaft-reactions-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.patch(web_chat, "SUP_DIR", self.root)
        self.patch("supervisor.core", "SUP_DIR", self.root)
        self.patch(messages, "SUP_DIR", self.root)
        self.patch("supervisor.feedback", "by_target", return_value={})
        self.push = self.patch("supervisor.webpush", "notify")
        self.patch(web_chat, "log")
        reactions._cache.update(stamp=None, rows={})

    def patch(self, target, name, *args, **kwargs):
        if isinstance(target, str):
            import importlib
            target = importlib.import_module(target)
        p = mock.patch.object(target, name, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def chat(self, cid="web-a", turns=None, state="idle", **more):
        c = dict(id=cid, instance="example", login="operator@example.com", title=cid, created="2026-01-01",
                 state=state, turns=turns if turns is not None else [
                     {"role": "user", "content": "deploy the fix", "ts": "2026-01-01T10:00:00"},
                     {"role": "assistant", "content": "Deployed.", "ts": "2026-01-01T10:01:00"},
                     {"role": "user", "content": "thanks", "ts": "2026-01-01T10:02:00"}], talks=["talk-a"], **more)
        web_chat.save(c)
        return c

    def log_row(self, **row):
        with (self.root / messages.LOG_NAME).open("a") as f:
            f.write(json.dumps(row) + "\n")

    # -- the log -------------------------------------------------------------------------------------------------------
    def test_one_emoji_only(self):
        for ok in ("👍", "❤️", "👍🏽", "🇮🇹", "1️⃣", "✅", "👩‍💻", "🙏"):
            self.assertTrue(reactions.valid_emoji(ok), ok)
        for bad in ("", "ok", "+1", "👍 ", " 👍", "中", "👍ok", "#", "👍" * 17, "👍👍", "…", "🇮", "1"):
            self.assertFalse(reactions.valid_emoji(bad), bad)

    def test_each_side_holds_one_and_can_take_it_back(self):
        target = {"kind": "chat", "chat": "web-a", "k": 1}
        reactions.put("example", reactions.OPERATOR, target, "👍")
        reactions.put("example", reactions.INSTANCE, target, "🙏")
        self.assertEqual(reactions.put("example", reactions.OPERATOR, target, "❤️"),
                         [{"by": "operator", "emoji": "❤️"}, {"by": "instance", "emoji": "🙏"}])
        self.assertEqual(reactions.put("example", reactions.OPERATOR, target, ""),
                         [{"by": "instance", "emoji": "🙏"}])
        self.assertEqual(reactions.of("other", target), [])
        with reactions._file().open("ab") as f:              # a broken line never breaks the feed
            f.write(b"not json\n{}\n")
        self.assertEqual(reactions.of("example", target), [{"by": "instance", "emoji": "🙏"}])
        with self.assertRaises(ValueError):
            reactions.put("example", reactions.OPERATOR, target, "ok")

    # -- the feed ------------------------------------------------------------------------------------------------------
    def test_feed_items_carry_reactions(self):
        c = self.chat()
        self.log_row(ts="2026-01-01T10:03:00", **{"from": "example"}, to="operator", kind="note",
                     file="20260101-100300-000000-from-example.md", text="Backup done.", talk=None)
        reactions.put("example", reactions.OPERATOR, {"kind": "chat", "chat": c["id"], "k": 1}, "👍")
        reactions.put("example", reactions.OPERATOR,
                      {"kind": "message", "file": "20260101-100300-000000-from-example.md"}, "❤️")
        before = web_chat.build("example", web_chat.load(c["id"]), messages.history())
        by_key = {i["key"]: i for i in before["items"]}
        self.assertEqual(by_key["a1"]["reactions"], [{"by": "operator", "emoji": "👍"}])
        self.assertEqual(by_key["u0"]["reactions"], [])
        sent = next(i for i in before["items"] if i["type"] == "sent")
        self.assertEqual(sent["reactions"], [{"by": "operator", "emoji": "❤️"}])
        # a reaction changes the feed's version: a held long-poll returns it
        reactions.put("example", reactions.INSTANCE, {"kind": "chat", "chat": c["id"], "k": 2}, "🙏")
        after = web_chat.build("example", web_chat.load(c["id"]), messages.history())
        self.assertNotEqual(before["version"], after["version"])

    def test_the_operator_reacts_through_the_app_api(self):
        c = self.chat()
        req = mock.Mock(body=json.dumps({"cid": c["id"], "k": 1, "emoji": "👍"}).encode())
        self.patch(app_api, "_body", side_effect=lambda r: json.loads(r.body))
        self.patch(app_api, "_login", return_value="operator@example.com")
        res = app_api._react(req, "example")
        self.assertEqual(json.loads(res.body)["reactions"], [{"by": "operator", "emoji": "👍"}])
        bad = mock.Mock(body=json.dumps({"cid": c["id"], "k": 99, "emoji": "👍"}).encode())
        with self.assertRaises(app_api.Refusal):
            app_api._react(bad, "example")
        word = mock.Mock(body=json.dumps({"cid": c["id"], "k": 1, "emoji": "ok"}).encode())
        with self.assertRaises(app_api.Refusal):
            app_api._react(word, "example")
        self.assertTrue(any(p.endswith("/react") for p, _ in app_api.ROUTES))
        # never a message: nothing logged, no inbox, no push
        self.assertFalse((self.root / messages.LOG_NAME).exists())
        self.push.assert_not_called()

    def test_operator_cannot_react_to_a_message_outside_the_chat(self):
        self.log_row(ts="2026-01-01T10:03:00", **{"from": "operator"}, to="example", kind="note",
                     file="20260101-100300-000000-from-operator.md", text="via telegram", talk=None, via="telegram")
        with self.assertRaises(ValueError):
            web_chat.operator_react("example", "", "👍", file="20260101-100300-000000-from-operator.md")
        with self.assertRaises(ValueError):
            web_chat.operator_react("example", "", "👍", file="nope.md")

    # -- what the instance reads ----------------------------------------------------------------------------------------
    def test_the_instance_reads_reactions_under_the_messages(self):
        c = self.chat()
        reactions.put("example", reactions.OPERATOR, {"kind": "chat", "chat": c["id"], "k": 1}, "👍")
        reactions.put("example", reactions.INSTANCE, {"kind": "chat", "chat": c["id"], "k": 2}, "🙏")
        said = web_chat.dialogue(web_chat.load(c["id"]), [])
        self.assertEqual(said[1][2], "Deployed.\n[the operator reacted 👍]")
        self.assertEqual(said[2][2], "thanks\n[I reacted 🙏]")

    # -- the instance's tool --------------------------------------------------------------------------------------------
    def broker(self, talk_id="talk-a", thread="web-a"):
        b = broker.Broker.__new__(broker.Broker)
        b.name, b.talk_id = "example", talk_id
        b._own_thread = lambda: thread
        return b

    def test_react_in_a_conversation_targets_the_operators_latest_message(self):
        c = self.chat()
        said = self.broker()._react("👍")
        self.assertIn("end your reply with just 👍", said)
        self.assertEqual(reactions.of("example", {"kind": "chat", "chat": c["id"], "k": 2}),
                         [{"by": "instance", "emoji": "👍"}])
        self.assertEqual(self.broker()._react(""), "Took back your reaction on their latest message.")
        self.assertEqual(reactions.of("example", {"kind": "chat", "chat": c["id"], "k": 2}), [])
        with self.assertRaises(ValueError):
            self.broker()._react("ok")
        self.assertFalse((self.root / messages.LOG_NAME).exists())     # not a message

    def test_react_refused_where_the_apps_show_no_reaction(self):
        self.chat(turns=[{"role": "user", "content": "thanks", "ts": "2026-01-01T10:02:00", "via": "voice"}])
        with self.assertRaisesRegex(ValueError, "answer aloud"):
            self.broker()._react("👍")
        with self.assertRaisesRegex(ValueError, "not in the SHAFT apps' chat"):
            self.broker(thread=None)._react("👍")          # a terminal or Telegram conversation
        with self.assertRaisesRegex(ValueError, "name the operator's message"):
            self.broker(talk_id=None, thread=None)._react("👍")   # a cycle

    def test_react_from_a_cycle_on_a_note_left_in_the_apps(self):
        note = "20260101-100300-000000-from-operator.md"
        self.log_row(ts="2026-01-01T10:03:00", **{"from": "operator"}, to="example", kind="note", file=note,
                     text="renew the domain", talk=None, via=messages.BACKGROUND)
        b = self.broker(talk_id=None, thread=None)
        self.assertEqual(b._react("✅", message=f"memory/messages/{note}"), f"Reacted ✅ on their note {note}. Nobody is notified.")
        self.assertEqual(reactions.of("example", {"kind": "message", "file": note}), [{"by": "instance", "emoji": "✅"}])
        self.log_row(ts="2026-01-01T10:04:00", **{"from": "operator"}, to="example", kind="note", file="tg.md",
                     text="from telegram", talk=None, via="telegram")
        with self.assertRaisesRegex(ValueError, "not written in the SHAFT apps"):
            b._react("👍", message="tg.md")

    def test_replay_never_saves_a_reaction(self):
        b = broker.ReplayBroker.__new__(broker.ReplayBroker)
        b.name, b.talk_id = "example", "talk-a"
        self.patch(b, "_tag")
        self.assertIn("Reacted 👍", b._react("👍"))
        self.assertFalse(reactions._file().exists())
        self.assertIn("react", broker.SPECS)

    # -- a reply that was only a reaction -------------------------------------------------------------------------------
    def finish(self, answer, react=True):
        c = self.chat(state="replying")
        started = (datetime.now() - timedelta(seconds=5)).isoformat(timespec="seconds")
        c["reply"] = {"started": started, "docs_before": {}, "waiting": "w"}
        web_chat.save(c)
        self.patch(web_chat, "_docs_now", return_value={})
        self.patch("supervisor.doc_comments", "parse_answer", return_value={"answered": [], "opened": []})
        if react:
            reactions.put("example", reactions.INSTANCE, {"kind": "chat", "chat": c["id"], "k": 2}, "👍")
        web_chat._finish(web_chat.Relay(c["id"]), answer, [], None, 0)
        chat = web_chat.load(c["id"])
        return chat, web_chat.build("example", chat, [])

    def test_a_reaction_only_reply_shows_no_answer_and_pushes_nothing(self):
        # regression: an "ok" reply used to push "<name> replied" to every device
        for words in ("👍", "[reacted]", "Reacted."):
            with self.subTest(words=words):
                self.push.reset_mock()
                chat, model = self.finish(words)
                self.assertTrue(chat["turns"][-1].get("reaction_only"))
                self.assertNotIn("a3", {i["key"] for i in model["items"]})
                self.assertEqual(model["items"][-1]["reactions"], [{"by": "instance", "emoji": "👍"}])
                self.assertEqual(model["last"], "2026-01-01T10:01:00")    # no unread mark for it
                self.push.assert_not_called()
                self.assertIn(web_chat.REACTION_ONLY_TEXT,
                              [text for _, _, text in web_chat.dialogue(chat, [])])
                reactions.put("example", reactions.INSTANCE, {"kind": "chat", "chat": "web-a", "k": 2}, "")

    def test_a_follow_up_reply_that_only_reacts_on_the_late_interjection_is_quiet(self):
        # review: an interjection sent too late (k=1) sits before the answer (k=2); the follow-up started for it
        # (`asked`) reacts on it and its 👍 must not become an answer with a push
        c = self.chat(state="replying", turns=[
            {"role": "user", "content": "deploy it", "ts": "2026-01-01T10:00:00"},
            {"role": "user", "content": "thanks", "ts": "2026-01-01T10:00:30", "interjected": True, "after": 2},
            {"role": "assistant", "content": "Deployed.", "ts": "2026-01-01T10:01:00"}])
        c["reply"] = {"started": (datetime.now() - timedelta(seconds=5)).isoformat(timespec="seconds"),
                      "docs_before": {}, "waiting": "w", "asked": [1], "followup": 1}
        web_chat.save(c)
        self.patch(web_chat, "_docs_now", return_value={})
        self.patch("supervisor.doc_comments", "parse_answer", return_value={"answered": [], "opened": []})
        reactions.put("example", reactions.INSTANCE, {"kind": "chat", "chat": c["id"], "k": 1}, "👍")
        relay = web_chat.Relay(c["id"])
        closed = self.patch(relay, "close_stream")
        web_chat._finish(relay, "👍", [], None, 0)
        self.assertTrue(web_chat.load(c["id"])["turns"][-1].get("reaction_only"))
        self.push.assert_not_called()
        closed.assert_called_once_with("", None)     # the stream shows no answer either

    def test_react_never_reads_another_instances_chat(self):
        self.chat(cid="web-b")
        other = web_chat.load("web-b")
        other["instance"] = "other"
        web_chat.save(other)
        with self.assertRaisesRegex(ValueError, "not one of yours"):
            self.broker(thread="web-b")._react("👍")

    def test_words_after_a_reaction_are_an_answer(self):
        chat, model = self.finish("Glad it worked — I also cleaned the old builds.")
        self.assertFalse(chat["turns"][-1].get("reaction_only"))
        self.assertIn("a3", {i["key"] for i in model["items"]})
        self.push.assert_called_once()

    def test_an_emoji_answer_without_a_reaction_is_an_answer(self):
        chat, _ = self.finish("👍", react=False)
        self.assertFalse(chat["turns"][-1].get("reaction_only"))
        self.push.assert_called_once()


if __name__ == "__main__":
    unittest.main()

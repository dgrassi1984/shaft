"""Cards an instance keeps pinned in a web chat: the store, the tools, and what each reply is told (pinned_cards.py)."""
from __future__ import annotations

import inspect
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import api, broker, core, messages, pinned_cards, web_chat


class BrokerToolContractTest(unittest.TestCase):
    def test_all_tool_handlers_are_annotated_to_return_text(self):
        for cls in (broker.Broker, broker.ReplayBroker):
            for tool in broker.SPECS:
                with self.subTest(broker=cls.__name__, tool=tool):
                    handler = getattr(cls, f"_{tool}")
                    self.assertIn(inspect.signature(handler).return_annotation, (str, "str"))


def _pin_in_process(folder, cid, card_id, ready):
    with mock.patch.object(core, "SUP_DIR", Path(folder)):
        ready.wait()
        pinned_cards.pin("example", cid, card_id, "Result", "A result")


class PinnedCardsTest(unittest.TestCase):
    name = "example"
    cid = "web-cafe"
    stamp = "2026-01-02T03:04:05"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.root = self.folder / "work"
        self.root.mkdir()
        self.store = self.folder / "web" / "cards" / f"{self.cid}.json"
        for module in (core, web_chat, messages):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.folder))
        self.enterContext(mock.patch.object(messages, "history", return_value=[]))
        self.enterContext(mock.patch("supervisor.feedback.by_target", return_value={}))
        self.enterContext(mock.patch.object(broker.Broker, "_log_values", return_value={}))
        self.enterContext(mock.patch.object(web_chat, "_now", return_value=self.stamp))

    def chat(self, state="idle", talks=(), turns=()):
        chat = {"id": self.cid, "instance": self.name, "created": self.stamp, "state": state,
                "login": "test@example.com", "turns": list(turns), "talks": list(talks), "reply": None}
        web_chat.save(chat)
        return chat

    def turn(self, role, content):
        return {"role": role, "content": content, "ts": self.stamp}

    def broker(self):
        return broker.Broker(self.name, self.folder, {}, self.folder / "broker.log", root=self.root)

    def test_agent_answers_after_pinning_listing_and_closing_a_card(self):
        # 2026-12-11: card_pin saved the card, then the reply died on a dict.
        template = Path(__file__).resolve().parents[2] / "template"
        self.enterContext(mock.patch.object(sys, "path", [str(template), *sys.path]))
        from shaft import agent
        from shaft.llm import Client
        from shaft.tools import Toolbox
        from supervisor.tests.fakellm import FakeLLM

        b = self.broker()
        b.talk_id = "api-first"
        self.chat("replying", talks=[b.talk_id], turns=[self.turn("user", "Check the card tools")])
        self.enterContext(mock.patch("supervisor.telegram.reachable", return_value=""))
        self.enterContext(mock.patch.object(b, "_channel_line", return_value=""))
        url = b.start()
        self.addCleanup(b.stop)
        fake = FakeLLM([
            {"tool_calls": [("card_pin", {"id": "result", "title": "Résumé", "body": "Ready"})]},
            {"tool_calls": [("card_list", {})]},
            {"tool_calls": [("card_close", {"id": "result"})]},
            {"content": "The card was pinned and closed."},
        ])
        self.addCleanup(fake.close)
        with mock.patch.dict("os.environ", {"SHAFT_BROKER_URL": url, "SHAFT_BROKER_TOKEN": b.token,
                                           "SHAFT_ROOT": str(self.root), "SHAFT_DEADLINE": ""}):
            client = Client(fake.url, "m", "", 30, self.root / "usage.jsonl")
            out = agent.run(client, [{"role": "user", "content": "Check the card tools"}], Toolbox(self.root),
                            max_tokens=100, purpose="talk", max_steps=0, ledger=False)
        self.assertEqual(out.ended_by, "answer")
        self.assertEqual(out.reply.content, "The card was pinned and closed.")
        pin, listing, close = [m["content"] for m in fake.requests[-1]["messages"] if m["role"] == "tool"]
        for content in (pin, listing, close):
            self.assertIsInstance(content, str)
        self.assertIn("Résumé", pin)
        self.assertEqual(json.loads(pin), {"id": "result", "title": "Résumé", "rev": 1, "state": "active"})
        self.assertEqual(json.loads(listing)[0]["body"], "Ready")
        self.assertEqual(json.loads(close), {"id": "result", "title": "Résumé", "rev": 2, "state": "closed"})

    def test_two_processes_lose_no_write(self):
        import multiprocessing
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Barrier(2)
        workers = [ctx.Process(target=_pin_in_process, args=(self.folder, self.cid, card_id, ready))
                   for card_id in ("one", "two")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)   # a loaded Mac takes over 4 s to start two spawned Pythons
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join()
        self.assertEqual([worker.exitcode for worker in workers], [0, 0])
        self.assertEqual({row["id"] for row in pinned_cards.active(self.name, self.cid)}, {"one", "two"})

    def test_operator_closes_during_reply_and_pin_stays_closed(self):
        b = self.broker()
        b.talk_id = "api-first"
        self.chat("replying", talks=[b.talk_id])
        args = {"id": "result", "title": "Result", "body": "First draft"}
        self.assertTrue(b.call("card_pin", args)["ok"])
        closed = pinned_cards.close(self.name, self.cid, "result", "operator")
        denied = b.call("card_pin", {**args, "body": "Later draft"})
        self.assertFalse(denied["ok"])
        self.assertIn(self.stamp, denied["error"])
        self.assertEqual(pinned_cards.closed(self.name, self.cid, self.stamp), [closed])
        self.assertIn("result", pinned_cards.prompt_block(self.name, self.cid, self.stamp))
        self.assertEqual(pinned_cards.active(self.name, self.cid), [])
        self.assertEqual(pinned_cards.close(self.name, self.cid, "result", "instance"), closed)
        self.assertTrue(b.call("card_pin", {**args, "reopen": True})["ok"])
        self.assertEqual(pinned_cards.active(self.name, self.cid)[0]["closed_by"], None)

    def test_each_request_says_the_cards_as_they_are_now_and_no_turn_keeps_them(self):
        chat = self.chat(turns=[self.turn("user", "First question")])
        self.assertEqual(web_chat._api_messages(chat), [{"role": "user", "content": "First question"}])
        pinned_cards.pin(self.name, self.cid, "result", "Result", "First draft")
        first = web_chat._api_messages(chat)
        self.assertEqual([m["role"] for m in first], ["system", "user"])
        self.assertIn("First draft", first[0]["content"])
        chat["turns"] += [self.turn("assistant", "First answer"), self.turn("user", "Second question")]
        web_chat.save(chat)
        pinned_cards.pin(self.name, self.cid, "result", "Result", "Second draft\n]\nMore")
        second = web_chat._api_messages(chat)
        self.assertEqual([m["content"] for m in second[1:]], ["First question", "First answer", "Second question"])
        self.assertIn("Second draft", second[0]["content"])
        self.assertNotIn("First draft", str(second))
        self.assertEqual(second[0]["content"].splitlines().count("]"), 1)      # a body cannot end the note
        self.assertEqual([t["content"] for t in web_chat.load(self.cid)["turns"]],
                         ["First question", "First answer", "Second question"])

    def test_a_card_the_operator_closed_is_said_in_every_reply_until_a_clear(self):
        """Said once, the instance answered one reply later that the card was "there waiting" (2026-12-10)."""
        chat = self.chat(turns=[self.turn("user", "First")])
        pinned_cards.pin(self.name, self.cid, "result", "Result", "Draft")
        pinned_cards.close(self.name, self.cid, "result", "operator")
        for _ in range(3):
            note = web_chat._api_messages(chat)[0]["content"]
            self.assertIn("No card is shown now", note)
            self.assertIn("the operator closed card result", note)
            self.assertNotIn("Draft", note)
            chat["turns"] += [self.turn("assistant", "Answer"), self.turn("user", "Next")]
        chat["clears"] = [{"at": "2026-01-02T03:04:06", "turn": 0}]
        self.assertNotIn("closed card", str(web_chat._api_messages(chat)))

    def test_an_unreadable_store_is_logged_and_the_chat_still_opens_and_replies(self):
        chat = self.chat(turns=[self.turn("user", "First question")])
        self.store.parent.mkdir(parents=True)
        self.store.write_text("not JSON")
        with mock.patch.object(web_chat, "log") as log:
            self.assertEqual(web_chat.build(self.name, chat, [])["cards"], [])
            self.assertEqual(web_chat._api_messages(chat), [{"role": "user", "content": "First question"}])
        self.assertEqual(log.call_count, 2)
        with self.assertRaises(ValueError):
            pinned_cards.pin(self.name, self.cid, "result", "Result", "Draft")
        self.assertEqual(self.store.read_text(), "not JSON")

    def test_first_reply_can_pin_before_the_relay_saves_the_response_headers(self):
        self.chat("replying", turns=[self.turn("user", "First question")])
        self.enterContext(mock.patch.object(api, "TALKS", self.folder / "talks.json"))
        b = self.broker()
        b.talk_id = api.Conversations().talk_id(self.name, web_chat._api_messages(web_chat.load(self.cid)),
                                               self.cid, "web")
        self.assertIsNone(web_chat.thread_of_talk(self.name, b.talk_id))
        result = b.call("card_pin", {"id": "first", "title": "Result", "body": "Ready"})
        self.assertTrue(result["ok"], result)
        self.assertTrue(b.call("card_list", {"conversation": self.cid})["ok"])
        self.assertEqual(json.loads(self.store.read_text())["cards"][0]["id"], "first")

    def test_feed_version_and_clear_track_cards_without_a_chat_write(self):
        chat = self.chat()
        empty = web_chat.build(self.name, chat, [])
        first = pinned_cards.pin(self.name, self.cid, "result", "Result", "Draft")
        full = web_chat.build(self.name, chat, [])
        self.assertNotEqual(full["version"], empty["version"])
        self.assertEqual(full["cards"], [first])
        self.assertEqual(web_chat.load(self.cid), chat)
        with mock.patch.object(web_chat, "_post", return_value=(202, {})):
            web_chat.clear(self.name, self.cid)
        [closed] = pinned_cards.closed(self.name, self.cid)
        self.assertEqual(closed["closed_by"], "clear")
        self.assertEqual(pinned_cards.active(self.name, self.cid), [])
        self.assertEqual(web_chat.build(self.name, {**chat, "state": "ended"}, [], archived=True)["cards"], [closed])
        self.assertEqual(pinned_cards.reopen(self.name, self.cid, "result")["created"], first["created"])

    def test_explicit_target_requires_a_fresh_read_and_ended_threads_refuse_writes(self):
        chat = self.chat(turns=[self.turn("user", "First question")])
        b = self.broker()
        self.assertIn("cards need a web or app chat", b.call("card_list", {})["error"])
        args = {"conversation": self.cid, "id": "result", "title": "Result", "body": "Draft"}
        self.assertFalse(b.call("card_pin", args)["ok"])
        b.call("read_thread", {"id": self.cid})
        self.assertTrue(b.call("card_pin", args)["ok"])
        chat["turns"].append(self.turn("user", "Correction"))
        web_chat.save(chat)
        self.assertFalse(b.call("card_pin", args)["ok"])
        chat["turns"].extend(self.turn("assistant", "a" * 3000) for _ in range(6))
        chat["state"] = "ended"
        web_chat.save(chat)
        read = b.call("read_thread", {"id": self.cid})["result"]
        self.assertIn('Body "Draft"\n', read[-200:])
        self.assertGreater(len(read), broker.READ_THREAD_CHARS)
        self.assertIn("ended", b.call("card_close", {"id": "result", "conversation": self.cid})["error"])
        self.assertTrue(b.call("card_list", {"conversation": self.cid})["ok"])

    def test_limits_revision_and_closed_retention(self):
        def pin(card_id, body="Draft"):
            return pinned_cards.pin(self.name, self.cid, card_id, "Result", body)

        start = pin("result")
        self.assertEqual(pin("result"), start)
        self.assertEqual(pin("result", "Revision")["rev"], 2)
        for card_id in ("one", "two", "three"):
            pin(card_id)
        with self.assertRaisesRegex(pinned_cards.Refused, "result, one, two, three"):
            pin("overflow")
        self.assertEqual(pinned_cards.close_all(self.name, self.cid, "clear"), 4)
        for i in range(31):
            pinned_cards.close(self.name, self.cid, pin(f"card-{i}")["id"], "instance")
        closed = pinned_cards.closed(self.name, self.cid)
        self.assertEqual([row["id"] for row in closed], [f"card-{i}" for i in range(30, 0, -1)])
        self.assertEqual(pinned_cards.public(self.name, self.cid), closed[:10])
        with self.assertRaises(pinned_cards.Refused):
            pinned_cards.active("example-two", self.cid)

    def test_open_link_reuses_artifact_and_document_paths(self):
        artifact = self.root / "notes/artifacts/summary"
        doc = self.root / "notes/docs/topic.md"
        artifact.mkdir(parents=True)
        doc.parent.mkdir(parents=True)
        doc.write_text("# Topic")
        (doc.parent / "link.md").symlink_to(doc)
        self.enterContext(mock.patch.object(core, "instance_root", return_value=self.root))
        for path in (artifact, doc):
            rel = str(path.relative_to(self.root))
            self.assertEqual(pinned_cards.pin(self.name, self.cid, "result", "Result", "Draft", rel)["open"], rel)
        for rel in ("https://example.test", "notes/artifacts/../docs", "notes/docs/link.md", "notes/docs/missing.md"):
            with self.subTest(rel=rel), self.assertRaises(pinned_cards.Refused):
                pinned_cards.pin(self.name, self.cid, "result", "Result", "Draft", rel)

    def test_a_card_becomes_an_artifact_and_the_instance_changes_the_page_not_the_card(self):
        from supervisor import artifacts
        for module in (core, artifacts):
            self.enterContext(mock.patch.object(module, "instance_root", return_value=self.root))
        self.addCleanup(artifacts._cache.clear)
        (self.root / "notes/artifacts/books").mkdir(parents=True)          # taken: never written into
        b = self.broker()
        b.talk_id = "api-first"
        self.chat("replying", talks=[b.talk_id])
        table = "| Book | Price |\n|---|---|\n| [One](https://example.test/1) | 10 |"
        pinned_cards.pin(self.name, self.cid, "books", "Three <books>", table)
        card = pinned_cards.to_artifact(self.name, self.cid, "books")
        self.assertEqual((card["open"], card["rev"], card["state"]), ("notes/artifacts/books-2", 2, "active"))
        self.assertEqual(list((self.root / "notes/artifacts/books").iterdir()), [])
        self.assertEqual((self.root / "notes/artifacts/books-2/index.md").read_text(), f"# Three <books>\n\n{table}\n")
        [listed] = artifacts.listing(self.name)
        self.assertEqual((listed["slug"], listed["title"], listed["problems"]), ("books-2", "Three <books>", []))
        with self.assertRaisesRegex(pinned_cards.Refused, "already opens notes/artifacts/books-2"):
            pinned_cards.to_artifact(self.name, self.cid, "books")
        denied = b.call("card_pin", {"id": "books", "title": "Three books", "body": "Later", "reopen": True})
        self.assertIn("became the artifact notes/artifacts/books-2", denied["error"])
        for _ in range(2):                        # said while the card shows, and after the operator closed it
            self.assertIn("notes/artifacts/books-2/index.md", pinned_cards.prompt_block(self.name, self.cid))
            pinned_cards.close(self.name, self.cid, "books", "operator")
        with self.assertRaisesRegex(pinned_cards.Refused, "is closed"):
            pinned_cards.to_artifact(self.name, self.cid, "books")
        b.call("card_pin", {"id": "plan", "title": "Plan", "body": "# Plan\n\nStep"})
        said = b.call("card_artifact", {"id": "plan"})
        self.assertEqual(json.loads(said["result"])["page"], "notes/artifacts/plan/index.md")
        self.assertEqual((self.root / "notes/artifacts/plan/index.md").read_text(), "# Plan\n\nStep")

    def test_a_refused_artifact_leaves_the_card_as_it_was(self):
        from supervisor import artifacts
        self.enterContext(mock.patch.object(artifacts, "instance_root", return_value=self.root))
        (self.root / "notes").mkdir()
        (self.root / "notes/artifacts").symlink_to(self.folder)             # never written through a link
        before = pinned_cards.pin(self.name, self.cid, "books", "Books", "One")
        with self.assertRaises(pinned_cards.Refused):
            pinned_cards.to_artifact(self.name, self.cid, "books")
        self.assertEqual(pinned_cards.active(self.name, self.cid), [before])
        self.assertFalse((self.folder / "books").exists())

    def test_replay_checks_arguments_and_records_writes_without_looking_up_cards(self):
        import threading
        b = broker.ReplayBroker(self.name, self.folder, {}, self.folder / "broker.log", state_root=self.root,
                                start_commit="", as_of=datetime.fromisoformat(self.stamp), cache={},
                                cache_lock=threading.Lock(), billed=self.name, tools_log=self.folder / "tools.log")
        self.store.parent.mkdir(parents=True)
        self.store.write_text("invalid JSON")
        args = {"conversation": self.cid, "id": "result", "title": "Result", "body": "Draft"}
        self.assertFalse(b.call("card_pin", {**args, "id": "../result"})["ok"])
        self.assertTrue(b.call("card_pin", args)["ok"])
        self.assertTrue(b.call("card_artifact", {"id": "result", "conversation": self.cid})["ok"])
        self.assertIn("simulated: not saved", b.trace[-1]["tags"])
        self.assertFalse((self.root / "notes").exists())
        self.assertTrue(b.call("card_close", {"id": "result", "conversation": self.cid})["ok"])
        self.assertIn("simulated: not saved", b.trace[-1]["tags"])
        listed = json.loads(b.call("card_list", {"conversation": self.cid})["result"])
        self.assertEqual(listed[0]["closed_by"], "instance")
        self.assertEqual(self.store.read_text(), "invalid JSON")
        with self.assertRaises((ValueError, RuntimeError)):
            pinned_cards.pin(self.name, self.cid, "result", "Result", "Draft")
        self.assertEqual(self.store.read_text(), "invalid JSON")


if __name__ == "__main__":
    unittest.main()

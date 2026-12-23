"""The hidden opening of a new instance and the resume after the operator's first reply.

Setup ends by asking the new instance for its welcome (web_chat.opening): a user turn the operator never sees — the API
needs a request that ends with a user message — so Main's first visible message is the instance's own welcome. The
instance stays paused (`shaft new --paused-until-first-reply`) until the operator has answered it; the reply to that
answer then resumes it (or, with "stay", only clears the marker). The reply to the opening itself never does."""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from pathlib import Path
from unittest import mock

import unittest

from supervisor import actions, broker, core, runner, web_chat, web_views
from supervisor.tests.test_background_messages import Fixture
from supervisor.tests.test_web_chat import ME, ChatTest

WAIT_S = 60
OPENING = "SETUP-ONLY: introduce yourself to the operator and ask what they want from you first."


class OpeningTest(ChatTest):
    def setUp(self):
        super().setUp()
        self.sup = self.dir / "sup"
        self.sup.mkdir(parents=True, exist_ok=True)
        # Never the real CLI: a reply that ends after a test would otherwise run `shaft resume`
        self.workers = {}
        self.run_now = self.patch(mock.patch.object(actions, "run_now", return_value=(True, "resumed wisp."),
                                                   side_effect=self.run_resume))
        run = web_chat._run

        def track(relay):
            self.workers[relay.cid] = threading.current_thread()
            run(relay)

        self.patch(mock.patch.object(web_chat, "_run", track))

    def run_resume(self, args, timeout=60, who="top"):
        """What `shaft resume` does to the flag, when the test's answer is that it worked."""
        if args == ["resume", "wisp"] and self.run_now.return_value[0]:
            core.set_paused("wisp", False)
        return self.run_now.return_value

    def wait_idle(self, cid: str, timeout: float = WAIT_S) -> dict:
        chat = super().wait_idle(cid, timeout)
        # Idle is published before _first_reply runs.
        worker = self.workers[cid]
        worker.join(WAIT_S)
        self.assertFalse(worker.is_alive(), "the reply has not finished")
        return chat

    def end_relays(self):
        left = list(web_chat._relays.values())
        for relay in left:
            relay.stop()
        end = time.monotonic() + WAIT_S
        while any(relay is web_chat._relays.get(relay.cid) for relay in left) and time.monotonic() < end:
            time.sleep(0.05)
        for worker in list(self.workers.values()):
            worker.join(WAIT_S)
            self.assertFalse(worker.is_alive(), "the reply has not finished")

    def patch(self, p):
        """Started now, stopped only after every reply of the test has ended (cleanups run last-in, first-out)."""
        started = p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.end_relays)
        return started

    def paused_until_first_reply(self, then: str) -> None:
        """What `shaft new --paused-until-first-reply <then>` leaves (Task 9)."""
        (self.sup / "paused-wisp").write_text("")
        (self.sup / "first-reply-wisp").write_text(json.dumps({"then": then, "created": "2026-11-12T10:00:00+01:00"}))

    def marker(self):
        return self.sup / "first-reply-wisp"

    def resumes(self) -> list:
        return [c for c in self.run_now.call_args_list if c.args[0][:1] == ["resume"]]

    def wait_for_request(self):
        end = time.monotonic() + WAIT_S
        while not self.api.chats() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(self.api.chats(), "the API did not receive the request")

    def open_and_wait(self) -> dict:
        chat = web_chat.opening("wisp", ME, OPENING)
        return self.wait_idle(chat["id"])

    def test_the_opening_is_never_in_the_feed_nor_the_title(self):
        self.api.hold.set()
        chat = web_chat.opening("wisp", ME, OPENING)
        self.assertTrue(web_chat.is_from(chat))
        self.assertEqual(chat["state"], "replying")
        self.wait_for_request()
        while_replying = web_chat.feed("wisp")
        self.assertEqual([i for i in while_replying["items"] if i["type"] == "user"], [])
        self.assertNotIn("SETUP-ONLY", json.dumps(while_replying))
        self.assertNotIn("line", web_chat.summary("wisp"))          # nothing to show on the rail yet: no "you: …"
        self.api.hold.clear()
        c = self.wait_idle(chat["id"])
        model = web_chat.feed("wisp")
        self.assertEqual([i["type"] for i in model["items"]], ["assistant"])
        self.assertNotIn("SETUP-ONLY", json.dumps(model))
        self.assertNotIn("SETUP-ONLY", str(web_views.chat_feed("wisp", c, web_chat.from_rows("wisp"))))
        self.assertNotIn("SETUP-ONLY", json.dumps(web_chat.summary("wisp")))
        self.assertEqual(web_chat.excerpt(c), ("", 0))              # no operator message in it yet
        self.assertEqual(web_chat.title(c), "wisp")
        self.assertEqual(model["mids"], [])
        # The instance received it all the same — a user message, the request's last, with the docs note
        self.assertEqual(self.api.chats()[0][2]["messages"],
                         [{"role": "user", "content": OPENING + "\n\n" + web_chat.DOCS_NOTE}])
        self.assertEqual(self.api.chats()[0][1]["X-Shaft-Conversation"], chat["id"])

    def test_the_instance_reply_to_the_opening_is_shown(self):
        c = self.open_and_wait()
        model = web_chat.feed("wisp")
        self.assertEqual([(i["type"], i["content"]) for i in model["items"]], [("assistant", "Answer 1.")])
        self.assertIsNone(model["items"][0]["failure"])
        self.assertEqual(model["last"], c["turns"][-1]["ts"])          # unread for the operator: the instance spoke
        self.assertEqual(web_chat.summary("wisp")["line"], "Answer 1.")
        # The operator's answer continues the same conversation; the docs note is not said twice
        web_chat.send("wisp", ME, "hello, I am the operator", [])
        self.wait_idle(c["id"])
        self.assertEqual(self.api.chats()[1][2]["messages"], [
            {"role": "user", "content": OPENING + "\n\n" + web_chat.DOCS_NOTE},
            {"role": "assistant", "content": "Answer 1."},
            {"role": "user", "content": "hello, I am the operator"}])
        self.assertEqual([i["type"] for i in web_chat.feed("wisp")["items"]], ["assistant", "user", "assistant"])
        self.assertEqual(web_chat.excerpt(web_chat.load(c["id"])), ("hello, I am the operator", 1))

    def test_the_opening_is_only_for_a_new_instance_and_never_empty(self):
        with self.assertRaisesRegex(web_chat.Refused, "empty"):
            web_chat.opening("wisp", ME, "   ")
        c = self.open_and_wait()
        # asked again (the app's Try again, final review M2): that chat, nothing asked twice
        with self.assertRaises(web_chat.AlreadyOpened) as again:
            web_chat.opening("wisp", ME, OPENING)
        self.assertEqual(again.exception.chat["id"], c["id"])
        self.assertEqual(len(web_chat.load(c["id"])["turns"]), 2)
        self.assertEqual(len(self.api.chats()), 1)

    def test_the_first_operator_reply_resumes_once(self):
        self.paused_until_first_reply("resume")
        c = self.open_and_wait()
        self.assertEqual(self.resumes(), [])                         # the welcome alone never resumes it
        self.assertTrue(self.marker().exists())
        self.assertTrue(core.paused("wisp"))
        web_chat.send("wisp", ME, "hi", [])
        self.wait_idle(c["id"])
        self.assertEqual(self.resumes(), [mock.call(["resume", "wisp"], who="first reply")])
        self.assertFalse(self.marker().exists())
        self.assertFalse(core.paused("wisp"))
        web_chat.send("wisp", ME, "and again", [])                  # no marker: no second resume
        self.wait_idle(c["id"])
        self.assertEqual(len(self.resumes()), 1)

    def test_a_pause_before_the_first_reply_is_kept(self):
        self.paused_until_first_reply("resume")
        c = self.open_and_wait()
        # An already-paused instance used to lose an explicit pause at its first reply.
        core.set_paused("wisp", True)
        web_chat.send("wisp", ME, "hi", [])
        self.wait_idle(c["id"])
        self.assertTrue(core.paused("wisp"))
        self.assertEqual(self.resumes(), [])
        self.assertFalse(self.marker().exists())

    def test_a_pause_after_a_manual_resume_before_the_first_reply_is_kept(self):
        self.paused_until_first_reply("resume")
        c = self.open_and_wait()
        core.set_paused("wisp", False)
        self.assertFalse(core.paused("wisp"))
        core.set_paused("wisp", True)
        web_chat.send("wisp", ME, "hi", [])
        self.wait_idle(c["id"])
        self.assertTrue(core.paused("wisp"))
        self.assertEqual(self.resumes(), [])
        self.assertFalse(self.marker().exists())

    def test_a_pause_during_the_automatic_resume_waits_and_is_kept(self):
        self.paused_until_first_reply("resume")
        c = self.open_and_wait()
        resuming, release, pausing, paused = (threading.Event() for _ in range(4))

        def resume(args, timeout=60, who="top"):
            resuming.set()
            if not release.wait(WAIT_S):
                return False, "test timed out waiting to resume"
            return self.run_resume(args, timeout, who)

        def pause():
            pausing.set()
            core.set_paused("wisp", True)
            paused.set()

        self.run_now.side_effect = resume
        worker = threading.Thread(target=pause, daemon=True)
        web_chat.send("wisp", ME, "hi", [])
        try:
            self.assertTrue(resuming.wait(WAIT_S))
            worker.start()
            self.assertTrue(pausing.wait(WAIT_S))
            finished_early = paused.wait(0.5)
        finally:
            release.set()
            if worker.ident is not None:
                worker.join(WAIT_S)
        self.wait_idle(c["id"])
        self.assertFalse(worker.is_alive())
        self.assertTrue(paused.is_set())
        self.assertFalse(finished_early)
        self.assertTrue(core.paused("wisp"))
        self.assertEqual(len(self.resumes()), 1)
        self.assertFalse(self.marker().exists())

    def test_a_reply_in_a_thread_counts_as_the_first_reply_too(self):
        self.paused_until_first_reply("resume")
        self.open_and_wait()
        t = web_chat.new_thread("wisp", ME)
        web_chat.send("wisp", ME, "a topic of its own", [], cid=t["id"])
        self.wait_idle(t["id"])
        self.assertEqual(len(self.resumes()), 1)
        self.assertFalse(self.marker().exists())

    def test_two_replies_ending_together_resume_once(self):
        self.paused_until_first_reply("resume")
        together = threading.Barrier(2, timeout=WAIT_S)
        marker, exists = self.marker(), Path.exists

        def see_marker(path):
            found = exists(path)
            if path == marker:
                together.wait()
            return found

        workers = [threading.Thread(target=web_chat._first_reply, args=("wisp",)) for _ in range(2)]
        # Both replies see the marker before either can act on it.
        with mock.patch.object(Path, "exists", see_marker):
            for w in workers:
                w.start()
            for w in workers:
                w.join(WAIT_S)
            self.assertFalse(any(w.is_alive() for w in workers), "first reply did not finish")
        self.assertEqual(len(self.resumes()), 1)
        self.assertFalse(self.marker().exists())

    def test_a_resume_that_fails_keeps_the_marker_for_the_next_reply(self):
        self.paused_until_first_reply("resume")
        c = self.open_and_wait()
        self.run_now.return_value = (False, "error: launchd refused")
        web_chat.send("wisp", ME, "hi", [])
        self.wait_idle(c["id"])
        self.assertEqual(len(self.resumes()), 1)
        self.assertTrue(self.marker().exists())                     # still waiting: the next reply tries again
        self.run_now.return_value = (True, "resumed wisp.")
        web_chat.send("wisp", ME, "hi again", [])
        self.wait_idle(c["id"])
        self.assertEqual(len(self.resumes()), 2)
        self.assertFalse(self.marker().exists())

    def test_stay_keeps_it_paused_and_clears_the_marker(self):
        self.paused_until_first_reply("stay")
        c = self.open_and_wait()
        self.assertTrue(self.marker().exists())
        web_chat.send("wisp", ME, "hi", [])
        self.wait_idle(c["id"])
        self.assertEqual(self.resumes(), [])
        self.assertFalse(self.marker().exists())
        self.assertTrue(core.paused("wisp"))

    def test_a_failed_opening_keeps_the_instance_paused(self):
        """Review Focus 3: the welcome reply fails (the API down here). The chat shows the failure with Retry; Retry
        asks for the welcome again, still hidden; the instance stays paused and the marker stays."""
        self.paused_until_first_reply("resume")
        port = self.api.server.server_address[1]
        with socket.socket() as s:                                    # a port nothing listens on: connection refused
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        with mock.patch.object(web_chat, "_api_conn",
                               lambda timeout: http.client.HTTPConnection("127.0.0.1", closed, timeout=timeout)):
            c = self.open_and_wait()
        self.assertTrue(web_chat.failed(c))
        model = web_chat.feed("wisp")
        self.assertEqual([i["type"] for i in model["items"]], ["assistant"])
        failure = model["items"][0]["failure"]
        self.assertEqual(failure["kind"], "connection")
        self.assertIn("No external actions ran", failure["action"])      # refused before it was posted: nothing ran
        retry = failure["retry"]
        self.assertIsNotNone(retry)
        self.assertEqual((retry["text"], retry["retry_of"], retry["confirm"]), (web_chat.OPENING_RETRY, 1, None))
        self.assertEqual(failure["links"], [])                            # nothing ran: one tap, nothing to check
        self.assertNotIn("SETUP-ONLY", json.dumps(model))
        rendered = str(web_views.chat_feed("wisp", c, web_chat.from_rows("wisp")))
        self.assertIn("data-retry-of=\"1\"", rendered)
        self.assertNotIn("SETUP-ONLY", rendered)
        self.assertEqual(self.resumes(), [])
        self.assertTrue(core.paused("wisp"))
        self.assertTrue(self.marker().exists())
        # Retry, as the page and the apps send it: the opening runs again, hidden; the failed try folds
        self.assertEqual(port, self.api.server.server_address[1])
        chat, said = web_chat.send("wisp", ME, retry["text"], [], mid="m-retry", retry_of=str(retry["retry_of"]))
        self.assertEqual(said, "sent to wisp")
        c = self.wait_idle(chat["id"])
        self.assertEqual(self.api.chats()[-1][2]["messages"],
                         [{"role": "user", "content": OPENING + "\n\n" + web_chat.DOCS_NOTE}])
        model = web_chat.feed("wisp")
        self.assertEqual([i["type"] for i in model["items"]], ["retried", "assistant"])
        self.assertNotIn(web_chat.OPENING_RETRY, json.dumps(model["items"]))
        self.assertIn("m-retry", model["mids"])                      # the client's "sending" copy has arrived
        self.assertEqual(self.resumes(), [])                         # the welcome, even retried, never resumes it
        self.assertTrue(self.marker().exists())
        self.assertTrue(core.paused("wisp"))

    def test_a_failed_opening_where_actions_may_have_run_asks_first_and_keeps_the_failed_try(self):
        """As any Retry: when the request may have run tools (here the connection reset after it was sent), Retry asks
        first and the failed try stays — in view and in the conversation; only a failure where nothing ran folds."""
        self.paused_until_first_reply("resume")
        conn = mock.Mock()
        conn.request.side_effect = ConnectionResetError("reset by peer")
        with mock.patch.object(web_chat, "_api_conn", return_value=conn):
            c = self.open_and_wait()
        self.assertFalse(c["turns"][-1]["note_retry"])
        failure = web_chat.feed("wisp")["items"][0]["failure"]
        retry = failure["retry"]
        self.assertEqual((retry["text"], retry["retry_of"], retry["confirm"]),
                         (web_chat.OPENING_RETRY, 1, web_chat.RETRY_CONFIRM))
        self.assertIn("Actions may already have run", failure["action"])
        self.assertEqual([x["label"] for x in failure["links"]], ["Activity", "Services"])
        rendered = str(web_views.chat_feed("wisp", c, web_chat.from_rows("wisp")))
        self.assertIn("data-retry-confirm=", rendered)
        self.assertIn('data-retry-of="1"', rendered)                    # the re-ask is known by it, after the confirm
        self.assertNotIn("SETUP-ONLY", rendered)
        # Retry after its confirm, as the page and the apps send it: with retry_of
        chat, said = web_chat.send("wisp", ME, retry["text"], [], mid="m-again", retry_of=str(retry["retry_of"]))
        self.assertEqual(said, "sent to wisp")
        c = self.wait_idle(chat["id"])
        self.assertEqual([t.get("retried", False) for t in c["turns"]], [False, False, False, False])   # nothing folded
        self.assertEqual([(t["role"], bool(t.get("hidden"))) for t in c["turns"]],
                         [("user", True), ("assistant", False), ("user", True), ("assistant", False)])
        self.assertEqual(self.api.chats()[-1][2]["messages"][-1],
                         {"role": "user", "content": OPENING + "\n\n" + web_chat.DOCS_NOTE})
        model = web_chat.feed("wisp")
        self.assertEqual([(i["type"], bool(i["failure"])) for i in model["items"]],
                         [("assistant", True), ("assistant", False)])        # the failed try in view, then the welcome
        self.assertNotIn("SETUP-ONLY", json.dumps(model))
        self.assertIn("m-again", model["mids"])
        self.assertEqual(self.resumes(), [])
        self.assertTrue(self.marker().exists())
        # The old failure's Retry, once the welcome has come: refused, never sent as an operator message
        with self.assertRaisesRegex(web_chat.Refused, "not asked for again"):
            web_chat.send("wisp", ME, retry["text"], [], mid="m-late", retry_of=str(retry["retry_of"]))
        self.assertEqual(len(web_chat.load(c["id"])["turns"]), 4)

    def test_typing_the_retry_phrase_is_an_ordinary_message(self):
        """Only explicit retry intent (retry_of naming the failed opening) asks for the welcome again. The same words
        typed by the operator are their message: stored and sent as typed, shown — after a failed opening, and after
        the welcome alike."""
        conn = mock.Mock()
        conn.request.side_effect = ConnectionResetError("reset by peer")
        with mock.patch.object(web_chat, "_api_conn", return_value=conn):
            c = self.open_and_wait()
        self.assertTrue(web_chat.failed(c))
        chat, said = web_chat.send("wisp", ME, web_chat.OPENING_RETRY, [], mid="m-typed")
        self.assertEqual(said, "sent to wisp")
        c = self.wait_idle(chat["id"])
        self.assertEqual([(t["role"], bool(t.get("hidden"))) for t in c["turns"]],
                         [("user", True), ("assistant", False), ("user", False), ("assistant", False)])
        self.assertEqual(c["turns"][2]["shown"], web_chat.OPENING_RETRY)
        self.assertEqual(self.api.chats()[-1][2]["messages"][-1], {"role": "user", "content": web_chat.OPENING_RETRY})
        self.assertEqual(sum("SETUP-ONLY" in m["content"] for m in self.api.chats()[-1][2]["messages"]), 1)
        items = web_chat.feed("wisp")["items"]
        self.assertEqual([i["type"] for i in items], ["assistant", "user", "assistant"])
        self.assertEqual(items[1]["text"], web_chat.OPENING_RETRY)
        # after the welcome too: an ordinary message, never refused as a stale Retry
        chat, said = web_chat.send("wisp", ME, web_chat.OPENING_RETRY, [], mid="m-typed-2")
        self.assertEqual(said, "sent to wisp")
        c = self.wait_idle(chat["id"])
        self.assertEqual(sum(bool(t.get("hidden")) for t in c["turns"]), 1)
        self.assertEqual(c["turns"][-2]["shown"], web_chat.OPENING_RETRY)

    def test_the_conversation_is_open_while_the_opening_replies(self):
        """The opening's reply is an API conversation like any (keyed by Main's id): the API registers it, so
        runner.open_conversations holds it and no write-up runs under it."""
        talks = self.sup / "api_talks.json"
        from supervisor import api
        for p in (mock.patch.object(api, "TALKS", talks), mock.patch.object(runner, "API_TALKS", talks),
                  mock.patch("supervisor.version.service", return_value={"pid": 1})):
            self.patch(p)
        self.api.hold.set()
        chat = web_chat.opening("wisp", ME, OPENING)
        self.wait_for_request()
        _, headers, body = self.api.chats()[0]
        # What the real API does with this request (api.Handler._chat): its conversation, by X-Shaft-Conversation
        talk = api.Conversations().talk_id(body["model"], body["messages"], headers["X-Shaft-Conversation"],
                                           headers["X-Shaft-Channel"])
        self.assertEqual(web_chat.load(chat["id"])["state"], "replying")
        self.assertIn(chat["id"], [c["id"] for c in web_chat.open_chats("wisp")])
        self.assertEqual(runner.open_conversations("wisp"), {talk: "api"})
        self.assertEqual(api.Conversations().current("wisp", [], chat["id"]), talk)   # the operator's answer: the same
        self.api.hold.clear()
        self.wait_idle(chat["id"])


class ReadThreadTest(unittest.TestCase):
    """The instance reading its Main (broker read_thread): every message is marked as written by its sender — the
    opening by the setup, on the operator's behalf; never by the operator."""

    def setUp(self):
        self.f = Fixture()
        self.f.make(self)
        for p in (mock.patch("supervisor.feedback.by_target", return_value={}),
                  mock.patch.object(web_chat, "_start"),                    # no relay: the turns are what is read
                  mock.patch.object(web_chat, "_docs_now", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def test_read_thread_shows_the_opening_as_from_the_setup_never_the_operator(self):
        chat = web_chat.opening("wisp", ME, OPENING)
        with web_chat._lock(chat["id"]):                              # the welcome, then the operator's answer
            c = web_chat.load(chat["id"])
            c["state"], c["reply"] = "idle", None
            c["turns"] += [{"role": "assistant", "content": "Hello, I am wisp.", "ts": "2099-01-01T10:00:01"},
                           {"role": "user", "content": "hi wisp", "shown": "hi wisp", "ts": "2099-01-01T10:00:02"}]
            web_chat.save(c)
        read = broker.Broker("wisp", self.f.project, {}, self.f.project / "broker.log").call(
            "read_thread", {"id": chat["id"]})
        self.assertTrue(read["ok"], read)
        out = read["result"]
        self.assertTrue(out.startswith("setup, on the operator's behalf ("), out[:80])
        self.assertIn("SETUP-ONLY", out[:out.index("\n\nwisp (")])               # the opening, under setup's name
        self.assertEqual(out.count("\n\noperator ("), 1)                      # only the operator's own "hi wisp"
        self.assertFalse(out.startswith("operator ("))
        self.assertLess(out.index("\n\nwisp ("), out.index("\n\noperator ("))
        self.assertTrue(out.endswith("hi wisp"), out[-80:])
        # The API still reads the opening as a user message; only what the operator wrote counts as theirs
        self.assertEqual([m["role"] for m in web_chat._api_messages(web_chat.load(chat["id"]))],
                         ["user", "assistant", "user"])
        self.assertEqual(web_chat.thread_mark(web_chat.load(chat["id"]))[0], 1)


class SetupNamedInstanceTest(unittest.TestCase):
    """Who wrote a line is its kind, never a name: an instance may be called "setup"."""

    def setUp(self):
        self.f = Fixture()
        self.f.make(self)
        root = self.f.project / "instances" / "setup"
        (root / "shaft").mkdir(parents=True)
        (root / ".git").write_text("gitdir: x")
        for p in (mock.patch("supervisor.feedback.by_target", return_value={}),
                  mock.patch.object(web_chat, "_start"),
                  mock.patch.object(web_chat, "_docs_now", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def test_an_instance_named_setup_is_not_the_setup(self):
        chat = web_chat.opening("setup", ME, OPENING)
        with web_chat._lock(chat["id"]):
            c = web_chat.load(chat["id"])
            c["state"], c["reply"] = "idle", None
            c["turns"] += [{"role": "assistant", "content": "Hello, I am the instance.", "ts": "2099-01-01T10:00:01"}]
            web_chat.save(c)
        senders = [who for *_, who in web_chat.dialogue(web_chat.load(chat["id"]), [], senders=True)]
        self.assertEqual(senders, [{"kind": web_chat.SETUP, "name": "setup"},
                                   {"kind": web_chat.INSTANCE, "name": "setup"}])
        self.assertEqual(web_chat.thread_mark(web_chat.load(chat["id"]))[0], 0)
        read = broker.Broker("setup", self.f.project, {}, self.f.project / "broker.log").call(
            "read_thread", {"id": chat["id"]})
        self.assertTrue(read["ok"], read)
        out = read["result"]
        self.assertTrue(out.startswith("setup, on the operator's behalf ("), out[:80])
        self.assertIn("\n\nsetup (2099-01-01T10:00:01): Hello, I am the instance.", out)
        self.assertEqual(out.count("on the operator's behalf"), 1)            # its own answer is never the setup's


if __name__ == "__main__":
    unittest.main()

"""Issue #70: persisted messages wait for the reply, then become one turn."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import web, web_chat, web_views


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="shaft-queue-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for patch in (mock.patch.object(web_chat, "SUP_DIR", root),
                      mock.patch("supervisor.core.SUP_DIR", root),
                      mock.patch.object(web_chat, "_docs_now", return_value={}),
                      mock.patch.object(web_chat, "log"), mock.patch("supervisor.webpush.notify"),
                      mock.patch.object(web, "_names", return_value=["wisp"])):
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(web_chat, "_start", side_effect=self.start)
        patch.start()
        self.addCleanup(patch.stop)
        self.started = []
        self.addCleanup(web_chat._relays.clear)

    def start(self, cid):
        relay = web_chat.Relay(cid)
        web_chat._relays[cid] = relay
        self.started.append(relay)

    def queue(self, text, mid, cid):
        """Queue in the thread `cid`, as its page does: a message that names no thread goes to Main."""
        body = ''.join(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                       for k, v in {"text": text, "mid": mid, "queue": "1", "cid": cid}.items()) + '--B--\r\n'
        response = web._post(web.Request("POST", "/chat/wisp/send",
                             {"content-type": "multipart/form-data; boundary=B"}, body.encode()), "device")
        self.assertEqual(response.status, 200)
        return web_chat.load(cid)

    def test_issue_70_queue_combines_once_and_dedupes(self):
        """Reverting #70 interjects queued text instead of persisting and sending one next turn."""
        for error, stopped, interject in ((None, False, False), ("failed", False, False),
                                           (None, True, False), (None, False, True)):
            with self.subTest(error=error, stopped=stopped, interject=interject):
                chat = web_chat.new_thread("wisp", "")
                web_chat.send("wisp", "", "start", [], cid=chat["id"])
                relay = self.started[-1]
                relay.stopped = stopped
                if interject:
                    with mock.patch.object(web_chat, "_post", return_value=(202, {})):
                        web_chat.send("wisp", "", "late interjection", [], cid=chat["id"])
                with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post:
                    self.queue("> quote\nfirst", "q1", chat["id"])
                    c = self.queue("second", "q2", chat["id"])
                    self.queue("second", "q2", chat["id"])
                self.assertEqual([t["shown"] for t in c["queued"]], ["> quote\nfirst", "second"])
                sent_at = min(t["ts"] for t in c["queued"])
                self.assertEqual(len(c["turns"]), 2 if interject else 1)
                post.assert_not_called()
                starts = len(self.started)
                with web_chat._inst_lock("wisp"):
                    web_chat._finish(relay, "answer", [], error, 0)
                    web_chat._finish(relay, "answer", [], error, 0)
                c = web_chat.load(chat["id"])
                self.assertEqual(len(self.started), starts + 1)
                self.assertEqual([t["role"] for t in c["turns"]],
                                 ["user", "user", "assistant", "user"] if interject else ["user", "assistant", "user"])
                self.assertEqual(c["turns"][-1]["shown"], "> quote\nfirst\n\nsecond")
                self.assertEqual(c["turns"][-1]["sent_at"], sent_at)
                self.assertEqual(c["queued"], [])
                before = len(c["turns"])
                self.assertEqual(len(self.queue("second", "q2", chat["id"])["turns"]), before)
                c["state"] = "ended"
                web_chat.save(c)

    def test_issue_70_a_restart_mid_reply_sends_what_was_queued(self):
        """Found in review: reap() ended a reply cut by a web-service restart and left its queued messages waiting
        for a reply end that would never come."""
        chat = web_chat.new_thread("wisp", "")
        web_chat.send("wisp", "", "start", [], cid=chat["id"])
        self.queue("after the restart", "q9", chat["id"])
        web_chat._relays.clear()                     # the old web process is gone
        starts = len(self.started)
        web_chat.reap()
        c = web_chat.load(chat["id"])
        self.assertEqual(len(self.started), starts + 1)
        self.assertEqual(c["state"], "replying")
        self.assertEqual(c["queued"], [])
        self.assertEqual(c["turns"][-1]["shown"], "after the restart")
        self.assertIn("interrupted", c["turns"][-2]["note"])

    def test_issue_70_queuing_leaves_doc_notices_for_when_it_is_sent(self):
        """Found in review: queuing took the pending document notices into the queued message, so cancelling it
        meant the instance never heard of them. They are taken when the queue is sent."""
        chat = web_chat.new_thread("wisp", "")
        web_chat.send("wisp", "", "start", [], cid=chat["id"])
        with mock.patch("supervisor.doc_comments.take_notices", return_value=["[a comment notice]"]) as take:
            self.queue("queued", "q8", chat["id"])
            take.assert_not_called()
            with web_chat._inst_lock("wisp"):
                web_chat._finish(self.started[-1], "answer", [], None, 0)
        self.assertIn("[a comment notice]", web_chat.load(chat["id"])["turns"][-1]["content"])

    def test_issue_70_idle_cancel_and_feed(self):
        """Reverting #70 loses queued cancellation, feed status and reload reconciliation."""
        chat = web_chat.new_thread("wisp", "")
        c = self.queue("idle", "idle", chat["id"])
        self.assertEqual(c["turns"][0]["shown"], "idle")
        with mock.patch.object(web_chat, "_post", return_value=(202, {})):
            c = self.queue("<next>", "q1", chat["id"])
        feed = str(web_views.chat_feed("wisp", c, []))
        self.assertLess(feed.index('data-k="live"'), feed.index('data-k="queue-q1"'))
        self.assertIn("queued — sent when this reply ends", feed)
        self.assertIn("&lt;next&gt;", feed)
        self.assertIn('data-post="/chat/wisp/unqueue"', feed)
        page = str(web_views.chat_page("wisp", c, [], [], {}, ["wisp"], "csrf"))
        self.assertIn('&quot;q1&quot;', page)
        response = web._post(web.Request("POST", "/chat/wisp/unqueue", {}, f"mid=q1&cid={chat['id']}".encode()),
                             "device")
        self.assertEqual(response.status, 200)
        self.assertEqual(web_chat.load(c["id"])["queued"], [])

    def test_issue_70_attachments_and_closed_chats(self):
        """Reverting #70 loses combined attachments or starts queued work after a chat was closed."""
        chat = web_chat.new_thread("wisp", "")
        c, _ = web_chat.send("wisp", "", "start", [], cid=chat["id"])
        attachment = {"name": "a.txt", "path": "attachments/a.txt", "bytes": 1}
        with mock.patch("supervisor.messages.from_operator", return_value=([attachment], "\nfile a.txt")):
            web_chat.queue("wisp", "", "one", [("a.txt", b"a")], mid="a", cid=chat["id"])
            web_chat.queue("wisp", "", "two", [("a.txt", b"a")], mid="b", cid=chat["id"])
        web_chat._finish(self.started[-1], "", [], "failed", 0)
        c = web_chat.load(c["id"])
        self.assertEqual(c["turns"][-1]["attachments"], [attachment, attachment])
        self.assertEqual(c["turns"][-1]["content"], "one\nfile a.txt\n\ntwo\nfile a.txt")
        # ({"cleared": …} was a closed chat too until 2026-11-27: the old Clear ended a chat and hid it, so a record
        # with it is always ended; Clear now leaves the chat open and starts it fresh, refused while it replies.)
        for closed in ({"state": "ended"},):
            c.update(closed)
            web_chat.save(c)
            before = len(self.started)
            web_chat._finish(self.started[-1], "", [], None, 0)
            self.assertEqual(len(self.started), before)
            self.assertEqual(web_chat.load(c["id"])["turns"], c["turns"])


class EditQueuedTest(QueueTest):
    """A message queued for after the reply can be edited (requeue) or cancelled (unqueue) until the reply ends, and
    neither is ever claimed once the queue has gone (2026-12-17: unqueue said "cancelled" for a message already sent)."""

    def running(self):
        chat = web_chat.new_thread("wisp", "")
        web_chat.send("wisp", "", "start", [], cid=chat["id"])
        return chat["id"], self.started[-1]

    def test_edit_before_the_reply_ends_is_what_the_instance_gets(self):
        cid, relay = self.running()
        self.queue("frist draft", "q1", cid)
        self.assertEqual(web_chat.requeue("wisp", "q1", "first draft\r\n", cid=cid), "queued message edited")
        c = web_chat.load(cid)
        self.assertEqual(c["queued"][0]["shown"], "first draft")
        self.assertEqual(c["queued"][0]["content"], "first draft")
        self.assertTrue(c["queued"][0]["edited"])
        [q] = web_chat.feed("wisp", cid)["queued"]
        self.assertEqual((q["text"], bool(q["edited"])), ("first draft", True))
        self.assertIn("queued — sent when this reply ends · edited", str(web_views.chat_feed("wisp", c, [])))
        self.assertEqual(web_chat.requeue("wisp", "q1", "first draft", cid=cid), "queued message unchanged")
        with web_chat._inst_lock("wisp"):
            web_chat._finish(relay, "answer", [], None, 0)
        last = web_chat.load(cid)["turns"][-1]
        self.assertEqual((last["shown"], last["content"], last["mid"]), ("first draft", "first draft", "q1"))

    def test_after_the_reply_ended_edit_and_cancel_are_refused_not_claimed(self):
        cid, relay = self.running()
        self.queue("go", "q1", cid)
        with web_chat._inst_lock("wisp"):
            web_chat._finish(relay, "answer", [], None, 0)
        with self.assertRaisesRegex(web_chat.Refused, "already sent: wisp has it now, so it can't be edited"):
            web_chat.requeue("wisp", "q1", "changed", cid=cid)
        with self.assertRaisesRegex(web_chat.Refused, "already sent: wisp has it now, so it can't be cancelled"):
            web_chat.unqueue("wisp", "q1", cid=cid)
        self.assertEqual(web_chat.load(cid)["turns"][-1]["shown"], "go")
        # two queued messages become one turn: each is still known as sent
        cid, relay = self.running()
        self.queue("a", "m1", cid)
        self.queue("b", "m2", cid)
        with web_chat._inst_lock("wisp"):
            web_chat._finish(relay, "answer", [], None, 0)
        for mid in ("m1", "m2"):
            with self.assertRaisesRegex(web_chat.Refused, "already sent"):
                web_chat.requeue("wisp", mid, "x", cid=cid)

    def test_cancelled_then_edited_or_cancelled_again(self):
        cid, _ = self.running()
        self.queue("go", "q1", cid)
        self.assertEqual(web_chat.unqueue("wisp", "q1", cid=cid), "queued message cancelled")
        self.assertEqual(web_chat.unqueue("wisp", "q1", cid=cid), "already cancelled")
        with self.assertRaisesRegex(web_chat.Refused, "no longer queued"):
            web_chat.requeue("wisp", "q1", "x", cid=cid)

    def test_edit_keeps_files_and_what_he_was_looking_at(self):
        cid, relay = self.running()
        attachment = {"name": "a.txt", "path": "attachments/a.txt", "bytes": 1}
        lines = "\n\n[The operator attached, saved in my folder:]\n- attachments/a.txt (1 B)"
        with mock.patch("supervisor.messages.from_operator", return_value=([attachment], lines)), \
                mock.patch("supervisor.deck.looking", return_value=({"deck": "d"}, "[looking at slide 2]")):
            web_chat.queue("wisp", "", "old words", [("a.txt", b"a")], mid="f1", cid=cid)
            web_chat.queue("wisp", "", "", [("a.txt", b"a")], mid="f2", cid=cid)
        web_chat.requeue("wisp", "f1", "new words", cid=cid)
        web_chat.requeue("wisp", "f2", "now with words", cid=cid)
        f1, f2 = web_chat.load(cid)["queued"]
        self.assertEqual(f1["content"], "[looking at slide 2]\n\nnew words" + lines)
        self.assertEqual(f2["content"], "[looking at slide 2]\n\nnow with words" + lines)
        self.assertEqual(f1["attachments"], [attachment])
        web_chat.requeue("wisp", "f1", "", cid=cid)              # files alone may still go
        self.assertEqual(web_chat.load(cid)["queued"][0]["content"], "[looking at slide 2]\n\n" + lines.strip())
        self.queue("plain", "p1", cid)
        with self.assertRaisesRegex(web_chat.Refused, "Cancel takes it back"):
            web_chat.requeue("wisp", "p1", "  ", cid=cid)

    def test_web_and_app_routes(self):
        cid, _ = self.running()
        self.queue("draft", "q1", cid)
        feed = str(web_views.chat_feed("wisp", web_chat.load(cid), []))
        self.assertIn('data-post="/chat/wisp/requeue"', feed)
        response = web._post(web.Request("POST", "/chat/wisp/requeue", {},
                                         f"mid=q1&cid={cid}&text=final".encode()), "device")
        self.assertEqual(response.status, 200)
        self.assertEqual(web_chat.load(cid)["queued"][0]["shown"], "final")
        response = web._post(web.Request("POST", "/chat/wisp/requeue", {},
                                         f"mid=gone&cid={cid}&text=x".encode()), "device")
        self.assertEqual(response.status, 409)

    def test_spoken_manner_storage_queue_merge_interject_switch_and_isolation(self):
        """Spoken manner is stored apart from text, merged across queued turns, carried on _run (including unheard
        interjections) and interject POSTs, suppressed when hears_manner is off, and absent from history, read_thread,
        warm_voice and _api_messages."""
        import json
        from supervisor import manner, voices

        m1 = manner.parse(json.dumps({"phrases": [
            {"text": "va bene", "pause_before_s": 1.2, "ending": "rising", "ending_st": 4.1,
             "stressed": ["bene"], "pace": "slower", "reads_as": "question", "reads_as_confidence": "medium",
             "confidence": "high"},
        ]}), "va bene")
        m2 = manner.parse(json.dumps({"phrases": [
            {"text": "dimmi tu", "loudness": "softer", "confidence": "medium"},
        ]}), "dimmi tu")
        m_late = manner.parse(json.dumps({"phrases": [
            {"text": "aspetta un attimo", "pace": "faster", "confidence": "high"},
        ]}), "aspetta un attimo")

        chat = web_chat.new_thread("wisp", "")
        cid = chat["id"]
        # Typed send ignores manner even if passed directly.
        web_chat.send("wisp", "", "typed", [], mid="t-1", voice=False, cid=cid, manner=m1)
        self.assertNotIn("manner", web_chat.load(cid)["turns"][0])
        with web_chat._inst_lock("wisp"):
            web_chat._finish(self.started[-1], "ok", [], None, 0)

        # Spoken send stores turn["manner"] without altering content or shown; duplicate mid does not add twice.
        web_chat.send("wisp", "", "va bene", [], mid="v-1", voice=True, cid=cid, manner=m1)
        web_chat.send("wisp", "", "va bene", [], mid="v-1", voice=True, cid=cid, manner=m1)
        c = web_chat.load(cid)
        u1 = c["turns"][-1]
        self.assertEqual(u1["shown"], "va bene")
        self.assertEqual(u1["content"], "va bene")
        self.assertEqual(u1["manner"], m1)
        self.assertEqual(web_chat._reply_manner(c), manner.lines(m1))

        # Spoken interjection carries manner on the interject POST when switch is on; omits when switch is off.
        with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post:
            web_chat.send("wisp", "", "aspetta un attimo", [], mid="v-int", voice=True, cid=cid, manner=m_late)
        self.assertEqual(post.call_args.args[1], "interject")
        self.assertEqual(post.call_args.args[2]["manner"], manner.lines(m_late))
        self.assertTrue(post.call_args.args[2]["voice"])
        self.assertEqual(post.call_args.args[2]["messages"][-1]["content"], "aspetta un attimo")

        # Switching hears_manner off takes effect on interject POST and on already-stored turns.
        voices.set_hears_manner("wisp", False)
        with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post_off:
            web_chat.send("wisp", "", "dimmi tu", [], mid="v-int-off", voice=True, cid=cid, manner=m2)
        self.assertNotIn("manner", post_off.call_args.args[2])
        self.assertEqual(web_chat._reply_manner(web_chat.load(cid)), "")
        voices.set_hears_manner("wisp", True)

        # Queue two spoken messages with manners; finish reply with 0 interjections heard so both unheard interjections
        # and the flushed queued turn are answered together in order.
        web_chat.queue("wisp", "", "va bene", [], mid="q-m1", voice=True, cid=cid, manner=m1)
        web_chat.queue("wisp", "", "dimmi tu", [], mid="q-m2", voice=True, cid=cid, manner=m2)
        relay = self.started[-1]
        with web_chat._inst_lock("wisp"):
            web_chat._finish(relay, "first answer", [], None, 0)
        c2 = web_chat.load(cid)
        queued_turn = c2["turns"][-1]
        self.assertEqual(queued_turn["shown"], "va bene\n\ndimmi tu")
        self.assertEqual(queued_turn["content"], "va bene\n\ndimmi tu")
        self.assertEqual([p["text"] for p in queued_turn["manner"]["phrases"]], ["va bene", "dimmi tu"])

        # Follow-up reply's _reply_manner includes unheard interjections (in order) plus the merged queued turn.
        lines = web_chat._reply_manner(c2)
        split_lines = lines.splitlines()
        self.assertEqual([l.split("«", 1)[1].split("»", 1)[0] for l in split_lines[:-1]],
                         ["aspetta un attimo", "dimmi tu", "va bene", "dimmi tu"])
        self.assertEqual(split_lines[-1], manner.FINAL_LINE)

        # Verify _run puts body["manner"] on spoken request, and omits it when switch is off.
        posted = []

        class FakeConn:
            sock = None

            def request(self, method, path, body, headers):
                posted.append(json.loads(body))

            def getresponse(self):
                raise OSError("stop test after capturing body")

            def close(self):
                pass

        with mock.patch.object(web_chat, "_api_conn", return_value=FakeConn()), \
                mock.patch.object(web_chat, "_headers", return_value={}):
            web_chat._run(self.started[-1])
        self.assertEqual(posted[-1]["manner"], lines)
        self.assertIs(posted[-1]["voice"], True)
        self.assertNotIn("semitones", json.dumps(posted[-1]["messages"]))

        # Switch off after storage: _run omits body["manner"].
        c3 = web_chat.load(cid)
        c3["state"] = "replying"
        c3["reply"] = {"started": web_chat._now(), "activity": [], "answer": "", "interjections": 0,
                       "asked": [len(c3["turns"]) - 2], "turn_start": len(c3["turns"])}
        web_chat.save(c3)
        voices.set_hears_manner("wisp", False)
        relay2 = web_chat.Relay(cid)
        web_chat._relays[cid] = relay2
        with mock.patch.object(web_chat, "_api_conn", return_value=FakeConn()), \
                mock.patch.object(web_chat, "_headers", return_value={}):
            web_chat._run(relay2)
        self.assertNotIn("manner", posted[-1])
        voices.set_hears_manner("wisp", True)

        # History (build), read_thread (dialogue and broker._read_thread), warm_voice and _api_messages must NOT
        # contain manner.
        from supervisor import broker
        c_final = web_chat.load(cid)
        self.assertNotIn("manner", json.dumps(web_chat.build("wisp", c_final, [])))
        self.assertNotIn("semitones", json.dumps(web_chat.dialogue(c_final, [])))
        b = broker.Broker("wisp", web_chat.SUP_DIR, {}, web_chat.SUP_DIR / "broker.log", root=web_chat.SUP_DIR)
        read_out = b._read_thread(cid)
        self.assertIn("va bene", read_out)
        self.assertNotIn("semitones", read_out)
        self.assertNotIn("pause", read_out)
        self.assertNotIn("semitones", json.dumps(web_chat._api_messages(c_final, voiced=True)))
        with mock.patch.object(web_chat, "_post", return_value=(200, {})) as warm_post:
            web_chat.warm_voice(c_final, text="va bene")
        self.assertNotIn("manner", warm_post.call_args.args[2])
        self.assertNotIn("semitones", json.dumps(warm_post.call_args.args[2]))

        # A 409-refused interjection arriving before _run reads the chat is also answered by that reply's _reply_manner.
        c4 = web_chat.new_thread("wisp", "")
        web_chat.send("wisp", "", "va bene", [], mid="r409-1", voice=True, cid=c4["id"], manner=m1)
        with mock.patch.object(web_chat, "_post", return_value=(409, {})):
            web_chat.send("wisp", "", "dimmi tu", [], mid="r409-2", voice=True, cid=c4["id"], manner=m2)
        c4_now = web_chat.load(c4["id"])
        c4_lines = web_chat._reply_manner(c4_now).splitlines()
        self.assertEqual([l.split("«", 1)[1].split("»", 1)[0] for l in c4_lines[:-1]],
                         ["va bene", "dimmi tu"])
        self.assertEqual(c4_lines[-1], manner.FINAL_LINE)

        # Turn-only manner (empty phrases, non-empty turn) is stored, rendered, and carried on interject.
        m_turn = manner.parse(json.dumps({"phrases": [], "turn": {"pace": "slower", "pace_pct": -20}}), "piano")
        c5 = web_chat.new_thread("wisp", "")
        web_chat.send("wisp", "", "piano", [], mid="t-only-1", voice=True, cid=c5["id"], manner=m_turn)
        c5_now = web_chat.load(c5["id"])
        self.assertEqual(c5_now["turns"][-1]["manner"], m_turn)
        self.assertEqual(web_chat._reply_manner(c5_now),
                         "- Whole message: 20% slower than usual\n" + manner.FINAL_LINE)
        with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post_turn:
            web_chat.send("wisp", "", "ancora", [], mid="t-only-int", voice=True, cid=c5["id"], manner=m_turn)
        self.assertEqual(post_turn.call_args.args[2]["manner"], manner.lines(m_turn))


class RebodyTest(unittest.TestCase):
    def test_shapes(self):
        mark = "\n\n" + web_chat.ATTACHED_MARK + "\n- f"
        self.assertEqual(web_chat._rebody("a", "a", "b"), "b")
        self.assertEqual(web_chat._rebody("ctx a\n\na" + mark, "a", "b"), "ctx a\n\nb" + mark)
        self.assertEqual(web_chat._rebody(mark.strip(), "", "b"), "b" + mark)
        self.assertEqual(web_chat._rebody("ctx\n\n" + mark.strip(), "", "b"), "ctx\n\nb" + mark)
        self.assertIsNone(web_chat._rebody("a\n\nsomething else", "a", "b"))   # a shape it cannot place for sure
        self.assertIsNone(web_chat._rebody("xa", "a", "b"))
        # his words are the files' lines themselves (Codex review): his copy is edited, not the generated one
        stanza = mark.strip()
        self.assertEqual(web_chat._rebody(stanza + "\n\n" + stanza, stanza, "b"), "b\n\n" + stanza)

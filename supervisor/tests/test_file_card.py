"""File requests through the broker, the paired app API and the web feed."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from supervisor import app_api, broker, core, file_card, mail, mail_card, messages, outbox, pdfmarks, questions
from supervisor import telegram, waiting, web_alerts, web_chat, web_views
from supervisor.tests import test_app_api, test_pdfmarks

PDF, PNG = test_pdfmarks.PDF, test_pdfmarks.PNG
MARKED = PDF + b" appended"
DIGEST = hashlib.sha256(PDF).hexdigest()


class FileCardTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp"
        self.path = self.root / "contract.pdf"
        self.path.write_bytes(PDF)
        self.cards = []
        self.enterContext(mock.patch("supervisor.telegram.reachable", return_value=""))
        self.enterContext(mock.patch.object(broker.Broker, "_check_orders", return_value=(None, "")))
        self.enterContext(mock.patch.object(broker.Broker, "_store", side_effect=self.store))
        self.enterContext(mock.patch.object(broker.Broker, "_deliver", side_effect=self.deliver))
        self.check = self.enterContext(mock.patch.object(pdfmarks, "check", return_value=2))
        self.compose = self.enterContext(mock.patch.object(pdfmarks, "compose", side_effect=self.composed))
        self.b = broker.Broker("wisp", self.sup, {}, self.sup / "broker.log", root=self.root, share=True)

    def store(self, root, rel, files):
        return messages.store_attachments(self.sup / "operator-inbox", rel, files)

    def deliver(self, to, file, content, kind, stamp, text, attachments, *, choices, topic, **kw):
        self.assertEqual(to, "operator")
        self.cards.append(self.message(stamp.isoformat(), file, text, kind=kind, read=False, choices=choices,
                                       topic=topic, attachments=attachments, talk=None, thread=kw.get("thread")))

    @contextmanager
    def composed(self, original, count, marks):
        self.assertEqual((original, count, marks), (PDF, 2, {2: PNG}))
        picture = self.sup / "page-002.png"
        picture.write_bytes(b"example")
        yield MARKED, [(2, picture)], "incremental"

    def ask(self, b=None, **args):
        return (b or self.b).call("ask_marks", {"path": self.path.name, "purpose": "signature", **args})

    def ask_photo(self, b=None, **args):
        return (b or self.b).call("ask_photo", {"show": "Frame the bottom [right]", **args})

    def photo(self, **args):
        result = self.ask_photo(**args)
        self.assertTrue(result["ok"], result)
        self.file = self.cards[-1]["file"]
        return outbox.of_card("wisp", self.file)

    def propose(self, **args):
        result = self.ask(**args)
        self.assertTrue(result["ok"], result)
        self.assertIn("Do not repeat", result["result"])
        self.file = self.cards[-1]["file"]
        self.draft = outbox.of_card("wisp", self.file)
        self.url = self.item()["attachments"][0]["url"]
        return self.draft

    def item(self):
        return next(i for i in self.get("/app/v1/chat/wisp")["items"] if i.get("file") == self.file)

    def marked(self, bearer=True, **fields):
        form = {"mid": "return-1", "source": self.url, "sha256": DIGEST, "page_count": "2",
                "card": self.file, **fields}
        body = b"".join(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                        for k, v in form.items())
        body += (b'--B\r\nContent-Disposition: form-data; name="files"; filename="page-2.png"\r\n'
                 b'Content-Type: image/png\r\n\r\n' + PNG + b"\r\n--B--\r\n")
        return self.api("/app/v1/chat/wisp/marked", "POST", bearer=bearer, body=body,
                        headers={"content-type": "multipart/form-data; boundary=B"})

    def decline(self, **fields):
        return self.api("/app/v1/chat/wisp/answer", "POST",
                        {"mid": "decline-1", "file": self.file, "cid": "from", "picked": [1], **fields})

    def test_tool_checks_and_cap(self):
        other = self.root / "contract.txt"
        other.write_bytes(PDF)
        for args, error in (({"path": other.name}, "PDF file"), ({"path": "../contract.pdf"}, "in your folder"),
                            ({"purpose": "example"}, "purpose"), ({"pages": [True]}, "whole page")):
            with self.subTest(args=args):
                self.assertIn(error, self.ask(**args)["error"])
        self.check.assert_not_called()
        self.assertIn("PDF has 2 pages", self.ask(pages=[3])["error"])
        self.assertIn("at most 5", self.ask()["error"])
        self.assertEqual(outbox._load("wisp"), [])
        self.assertEqual(self.cards, [])

    def test_card_keeps_checked_bytes_and_has_no_push_choices(self):
        draft = self.propose(note="Check\n page 2", pages=[2, 1, 2])
        self.assertEqual(draft["text"], "")
        self.assertEqual(draft["want"], {"kind": "marks", "purpose": "signature", "note": "Check page 2",
                                        "path": "contract.pdf", "name": "contract.pdf", "sha256": DIGEST,
                                        "page_count": 2, "pages": [1, 2]})
        self.path.write_bytes(b"changed")
        self.assertEqual(self.api(self.url).body, PDF)
        item = self.item()
        self.assertTrue(item["open"])
        self.assertEqual(item["file_request"], {**{k: v for k, v in draft["want"].items() if k != "path"},
                                                "state": "pending", "url_index": 0, "returned": None,
                                                "signed": None, "said": None})
        outbox.update("wisp", draft["id"], card=None)
        self.assertNotIn("question", web_alerts.event(self.cards[-1]))
        entry, = waiting._questions({"wisp"}, [self.cards[-1]])
        self.assertIsNone(entry["choices"])
        html = web_views._message_item("wisp", web_chat.message_item("wisp", self.cards[-1], {}), False)
        for phrase in ("contract.pdf", "Check page 2", "Pages: 1, 2", "Not now", "iPhone or iPad", "download"):
            self.assertIn(phrase, html)
        self.assertNotIn("Write on it", html)

    def test_signature_return_and_retry_and_second_device(self):
        self.propose()
        chat = self.chat([])
        r = self.marked(signed="1", cid=chat["id"])
        self.assertEqual(r.status, 200, r.body)
        data = json.loads(r.body)
        self.assertEqual(data["answer"]["picked"], [0])
        self.assertEqual(data["save"], "incremental")
        request = self.item()["file_request"]
        self.assertTrue(request["signed"])
        self.assertEqual(request["state"], "returned")
        self.assertFalse(self.item()["open"])
        self.assertEqual(questions.answers()[self.file]["mid"], "return-1")
        self.assertTrue((self.sup / "operator-inbox" / "read" / self.file).is_file())
        turn, = web_chat.load(chat["id"])["turns"]
        self.assertIn(f"This answers your request {self.draft['id']} about contract.pdf.", turn["content"])
        self.assertIn("The operator says it is signed and finished.", turn["content"])
        self.assertEqual(Path(turn["attachments"][0]["path"]).read_bytes(), MARKED)
        self.assertEqual(json.loads(self.marked(signed="1").body)["answer"], data["answer"])
        device, secret = self.pair_app("example")
        self.error(self.marked(mid="return-2", signed="1", bearer=f"Bearer {device}.{secret}"), 409, "closed")
        self.assertFalse(web_chat.sent_chat("wisp", "return-2"))
        self.compose.assert_called_once()

    def test_unconfirmed_signature_and_notes_return(self):
        for purpose, sentence in (("signature", "The operator did not say it is signed."),
                                  ("notes", "The marks alone do not declare the document signed or finished.")):
            with self.subTest(purpose=purpose):
                self.propose(purpose=purpose)
                if purpose == "notes":
                    self.error(self.marked(mid=purpose, signed="1"), 400, "bad_request")
                chat = self.chat([], cid="web-" + ("1" if purpose == "signature" else "2") * 16)
                r = self.marked(mid=purpose, cid=chat["id"])
                self.assertEqual(r.status, 200, r.body)
                self.assertFalse(self.item()["file_request"]["signed"])
                self.assertIn(sentence, web_chat.load(chat["id"])["turns"][0]["content"])

    def test_invalid_source_card_and_signed_are_refused(self):
        self.propose()
        for fields in ({"source": "/app/v1/file/instance/wisp?path=contract.pdf"},
                       {"signed": "true"}, {"card": "", "signed": "1"}):
            self.error(self.marked(**fields), 400, "bad_request")
        foreign = outbox.new("example", "file", conversation="contract.pdf", label="contract.pdf", text="",
                             want=self.draft["want"])
        outbox.update("example", foreign["id"], card="other.md")
        self.message(self.cards[-1]["ts"], "other.md", "Example", frm="example", kind="question",
                     read=False, choices=self.cards[-1]["choices"])
        self.error(self.marked(card="other.md", source="/app/v1/file/message/other.md/0"), 404, "not_found")
        self.compose.assert_not_called()
        self.assertTrue(self.item()["open"])

    def test_crash_after_delivery_is_repaired_by_the_same_request(self):
        self.propose()
        update = file_card.settle

        def crash(name, draft, state, **fields):
            if state == "returned":
                raise OSError("example")
            return update(name, draft, state, **fields)

        with mock.patch.object(file_card, "settle", side_effect=crash):
            self.assertEqual(self.marked(signed="1").status, 500)
            self.assertTrue(self.item()["open"])          # the chat still opens while it cannot be recorded
        self.assertEqual(self.item()["file_request"]["state"], "returned")      # and whoever looks next settles it
        self.assertFalse(self.item()["open"])
        self.error(self.marked(mid="return-2", signed="1"), 409, "closed")
        self.error(self.marked(), 409, "closed")
        self.error(self.decline(), 409, "closed")
        response = self.marked(signed="1")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(self.item()["file_request"]["state"], "returned")
        self.assertEqual(len(web_chat.from_chat("wisp")["turns"]), 1)
        self.compose.assert_called_once()

    def queued_return(self):
        """A signed return waiting in the queue: the operator had pressed Stop."""
        turn = test_app_api.turn("user", "2026-11-03T13:58:40", "hi", shown="hi")
        chat = self.chat([turn], state="replying", reply={"started": turn["ts"], "asked": [0], "turn_start": 1})
        with mock.patch.dict(web_chat._relays, {chat["id"]: mock.Mock(stopped=True)}):
            self.assertEqual(self.marked(cid=chat["id"], signed="1").status, 200)
        self.assertEqual([t["mid"] for t in web_chat.load(chat["id"])["queued"]], ["return-1"])
        return chat["id"]

    def boxed(self):
        """The card in the operator's inbox, as a real delivery leaves it."""
        messages.OPERATOR_INBOX.mkdir(exist_ok=True)
        card = self.cards[-1]
        (messages.OPERATOR_INBOX / card["file"]).write_text(
            f"From: wisp\nTo: operator\nDate: {card['ts']}\nKind: question\n\n{card['text']}\n")
        return messages.OPERATOR_INBOX / card["file"]

    def test_cancelling_a_queued_return_opens_the_request_again(self):
        self.propose()
        box = self.boxed()
        cid = self.queued_return()
        self.assertFalse(box.exists())
        self.assertEqual(self.item()["file_request"]["state"], "returned")
        web_chat.unqueue("wisp", "return-1", cid)
        self.assertTrue(box.exists())
        item = self.item()
        self.assertEqual((item["open"], item["file_request"]["state"], item["answer"]), (True, "pending", None))
        self.assertFalse(outbox.get("wisp", self.draft["id"])["signed"])
        self.assertEqual(self.marked(signed="1").status, 200)            # under the same id too
        self.assertEqual(len(web_chat.from_chat("wisp")["turns"]), 1)
        self.assertEqual(self.item()["file_request"]["state"], "returned")

    def test_main_settles_a_return_cut_short_by_a_crash(self):
        """Main has its own route: the card stayed open there until another thread was looked at."""
        self.propose()
        with mock.patch.object(file_card, "settle", side_effect=OSError("example")), contextlib.suppress(OSError):
            self.marked()
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "pending")
        self.get("/app/v1/from/wisp")
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "returned")
        self.assertIn(self.file, questions.answers())

    def test_a_crash_after_the_state_was_saved_still_takes_the_question_away(self):
        """The state was final, the question was still among what waits for the operator."""
        for answer in (self.marked, self.decline):
            with self.subTest(answer=answer.__name__):
                self.propose()
                box = self.boxed()
                with mock.patch.object(app_api, "_finish_answer", side_effect=OSError("example")), \
                        contextlib.suppress(OSError):
                    answer(mid=f"cut-{len(self.cards)}")
                self.assertIn(outbox.get("wisp", self.draft["id"])["state"], ("returned", "declined"))
                self.assertTrue(box.exists())
                self.assertFalse(self.item()["open"])
                self.assertFalse(box.exists())
                self.assertIn(self.file, questions.answers())
                with mock.patch.object(questions, "lock", side_effect=AssertionError("settled twice")):
                    self.item()

    def test_a_replaced_request_leaves_the_inbox_after_a_crash(self):
        self.propose()
        box = self.boxed()
        outbox.update("wisp", self.draft["id"], state="withdrawn")
        self.item()
        self.assertFalse(box.exists())

    def test_a_return_that_never_left_is_dropped_once(self):
        """Its attempt stayed, and every look at a chat took the answers' lock again."""
        self.propose()
        outbox.update("wisp", self.draft["id"], return_attempt={"mid": "return-0"})
        self.assertTrue(self.item()["open"])
        self.assertIsNone(outbox.get("wisp", self.draft["id"])["return_attempt"])
        with mock.patch.object(questions, "lock", side_effect=AssertionError("settled twice")):
            self.item()
        self.assertEqual(self.marked().status, 200)

    def test_cancelling_a_queued_return_does_not_bring_back_a_replaced_request(self):
        first = self.propose()
        cid = self.queued_return()
        second = self.propose()
        web_chat.unqueue("wisp", "return-1", cid)
        self.assertEqual([outbox.get("wisp", d["id"])["state"] for d in (first, second)], ["withdrawn", "pending"])

    def test_words_about_a_request_do_not_answer_it(self):
        self.propose()
        box = self.boxed()
        for quote in ("Please sign “contract.pdf”", "Open this card in the SHAFT app on iPhone or iPad."):
            self.assertEqual(messages.answer_quoted("wisp", f"> {quote}\n\nWhich page?"), [])
        with mock.patch.object(messages, "_deliver", return_value=box):
            messages.reply("wisp", "Which page?")
        with mock.patch.object(telegram, "load", return_value={"questions": {"wisp:101": self.file}}):
            telegram.answer_question("wisp", 101)
        self.assertTrue(box.exists())
        self.assertEqual(self.marked().status, 200)

    def test_another_spelling_of_the_path_is_the_same_file(self):
        first = self.propose()
        self.propose(path="./contract.pdf")
        self.assertEqual(outbox.get("wisp", first["id"])["state"], "withdrawn")

    def test_refused_delivery_and_picked_zero_leave_card_open(self):
        self.propose()
        self.error(self.decline(picked=[0]), 409, "not_sent")
        with mock.patch.object(web_chat, "send", side_effect=web_chat.Refused("example")):
            self.error(self.marked(), 409, "refused")
        with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("example")):
            self.error(self.decline(), 409, "refused")
        self.assertTrue(self.item()["open"])
        self.assertNotIn(self.file, questions.answers())
        self.assertIsNone(web_chat.from_chat("wisp"))

    def test_decline_with_and_without_words(self):
        for picked, other in (([1], None), ([], "Example reason")):
            with self.subTest(picked=picked):
                self.propose()
                r = self.decline(mid=f"decline-{len(self.cards)}", picked=picked, other=other)
                self.assertEqual(r.status, 200, r.body)
                self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "declined")
                self.assertFalse(self.item()["open"])
        inbox = "\n".join(p.read_text() for p in (self.root / "inbox").glob("*.md"))
        self.assertIn("Answer: Not now", inbox)
        self.assertIn("Other: Example reason", inbox)

    def test_return_to_ended_thread_delivers_live_in_main(self):
        self.propose()
        chat = self.chat([], state="ended")
        response = self.marked(cid=chat["id"])
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(web_chat.load(chat["id"])["turns"], [])
        self.assertEqual(web_chat.from_chat("wisp")["turns"][0]["mid"], "return-1")

    def test_a_new_request_for_the_same_file_withdraws_the_older_one_only(self):
        (self.root / "other.pdf").write_bytes(PDF)
        self.propose(path="other.pdf")
        other = self.file
        first = self.propose()
        old, url = self.file, self.url
        box = self.boxed()
        new = self.propose()
        self.assertFalse(box.exists())
        self.assertTrue((messages.OPERATOR_INBOX / "read" / old).exists())
        self.assertEqual(outbox.get("wisp", first["id"])["state"], "withdrawn")
        self.assertEqual(outbox.get("wisp", new["id"])["state"], "pending")
        self.assertEqual(outbox.of_card("wisp", other)["state"], "pending")
        self.file = old
        item = self.item()
        self.assertEqual((item["open"], item["file_request"]["said"]), (False, "Replaced by a newer request."))
        self.error(self.marked(source=url), 409, "closed")

    def test_a_request_being_delivered_is_not_withdrawn(self):
        first = self.propose()
        outbox.update("wisp", first["id"], return_attempt={
            "mid": "return-1", "signed": False, "marked": {"name": "a.pdf", "sha256": "0" * 64}, "extra": {},
            "answer": {"picked": [0], "other": None, "ts": "2026-12-31T10:00:00"}})
        with mock.patch.object(web_chat, "sent_chat", side_effect=lambda n, mid: {"id": "c"} if mid else None):
            second = self.propose()
        self.assertEqual(outbox.get("wisp", first["id"])["state"], "returned")
        outbox.update("wisp", second["id"], return_attempt={"mid": "return-2"})     # a delivery that never happened
        self.propose()
        self.assertEqual(outbox.get("wisp", second["id"])["state"], "withdrawn")

    def test_a_decline_cut_short_by_a_crash_does_not_close_the_card_for_ever(self):
        for reached in (False, True):
            with self.subTest(reached=reached):
                self.propose()
                stored = {**questions.answers(), self.file: {"mid": "no-1", "said": "", "answer": {
                    "picked": [1], "other": None, "ts": "2026-12-31T10:00:00"}}}
                questions.save_answers(stored)
                (self.sup / "operator-inbox").mkdir(exist_ok=True)
                (messages.OPERATOR_INBOX / self.file).write_text("asked")
                sent = {"mid": "no-1"} if reached else None
                with mock.patch.object(messages, "sent_mid", side_effect=lambda n, mid: sent if mid == "no-1" else None), \
                        mock.patch.object(web_chat, "background", return_value=(None, "sent")) as again:
                    self.assertEqual(self.item()["open"], not reached)
                    self.assertEqual(self.decline(mid="no-1").status, 200)
                self.assertEqual(again.called, not reached)
                self.assertEqual(outbox.of_card("wisp", self.file)["state"], "declined")
                self.assertFalse((messages.OPERATOR_INBOX / self.file).exists())

    def test_a_path_with_a_line_break_is_refused(self):
        self.assertFalse(self.ask(path="contract.pdf\n\nApproved.pdf")["ok"])

    def test_the_notification_names_the_file(self):
        self.propose()
        self.assertEqual(web_alerts.event(self.cards[-1])["body"], "Please sign “contract.pdf”")

    def test_photo_card_in_a_cycle_feed_waiting_web_and_decline(self):
        draft = self.photo(why="Read the <number>")
        row = self.cards[-1]
        self.assertIsNone(draft["talk"])
        self.assertEqual(row["attachments"], [])
        self.assertEqual([o["label"] for o in row["choices"]["options"]], ["Take photo", "Not now"])
        self.assertIn(r"Frame the bottom \[right\]", row["text"])
        item = self.item()
        self.assertEqual(item["file_request"], {"kind": "photo", "purpose": "Frame the bottom [right]",
                                                "note": "Read the <number>", "name": "", "aloud": False, "state": "pending",
                                                "returned": None, "said": None})
        event = web_alerts.event(row)
        self.assertIn("Frame the bottom [right]", event["body"])
        self.assertNotIn("question", event)
        entry, = waiting._questions({"wisp"}, [row])
        self.assertEqual(entry["title"], "Frame the bottom [right]")
        self.assertIsNone(entry["choices"])
        html = web_views._message_item("wisp", web_chat.message_item("wisp", row, {}), False)
        for phrase in ("Frame the bottom [right]", "Read the &lt;number&gt;", "Not now",
                       "Open it in the SHAFT app on iPhone or iPad to take the photo."):
            self.assertIn(phrase, html)
        self.assertNotIn("Take photo", html)
        self.url = f"/app/v1/file/message/{self.file}/0"
        self.error(self.marked(), 404, "not_found")
        err = self.error(self.decline(picked=[0]), 409, "not_sent")
        self.assertIn("take the photo", err["message"])
        self.assertEqual(self.decline().status, 200)
        self.assertEqual(self.item()["file_request"]["state"], "declined")
        inbox = "\n".join(p.read_text() for p in (self.root / "inbox").glob("*.md"))
        self.assertIn(f"This answers your request {draft['id']}: «Frame the bottom [right]».", inbox)
        self.assertIn("The operator declined the request.", inbox)

    def test_photo_request_limits(self):
        for args in ({"show": " "}, {"show": "a\nb"}, {"show": "a" * 121}, {"why": "b" * 301}):
            with self.subTest(args=args):
                self.b.counts.clear()
                self.assertFalse(self.ask_photo(**args)["ok"])
        self.assertEqual(self.cards, [])
        self.b.counts.clear()
        for n in range(3):
            self.photo(show=str(n) * 120, why="b" * 300)
        self.assertIn("at most 3", self.ask_photo()["error"])
        self.check.assert_not_called()

    def test_photo_replacement_is_by_talk_or_by_purpose_in_cycles(self):
        first = self.photo()
        other = self.photo(show="Frame the top")
        self.photo()
        self.assertEqual(outbox.get("wisp", first["id"])["state"], "withdrawn")
        self.assertEqual(outbox.get("wisp", other["id"])["state"], "pending")
        self.b.counts.clear()
        cid = self.chat([])["id"]
        self.b.talk_id = "api-example"
        with mock.patch.object(self.b, "_own_thread", return_value=cid):
            talk = self.photo()
            self.assertEqual(self.cards[-1]["thread"], cid)
            self.photo(show="Frame the top")
        self.assertEqual(outbox.get("wisp", talk["id"])["state"], "withdrawn")
        self.assertEqual(outbox.get("wisp", other["id"])["state"], "pending")

    def test_a_photo_request_says_whether_it_answers_a_spoken_message(self):
        def running(voiced):
            return {"started": "2026-11-03T13:58:41", "voiced": voiced}

        self.chat([], talks=["api-example"], state="replying", reply=running(True))
        self.photo()                                        # a cycle, while a spoken reply is running
        self.assertFalse(self.item()["file_request"]["aloud"])
        for voiced in (True, False):
            with self.subTest(voiced=voiced):
                self.b.counts.clear()
                # The last message, refused meanwhile, is not the one the reply answers.
                late = {"role": "user", "content": "example", "ts": "2026-11-03T13:58:42",
                        **({} if voiced else {"via": "voice"})}
                self.chat([late], talks=["api-example"], state="replying")
                chat = web_chat.load(test_app_api.CID)
                web_chat.save({**chat, "reply": running(voiced)})
                self.b.talk_id = "api-example"
                self.assertIs(file_card.shown(self.photo())["aloud"], voiced)
        # The conversation's id reaches the web thread only with the reply's headers.
        self.b.counts.clear()
        cid = self.chat([], state="replying", reply=running(True))["id"]
        with mock.patch("supervisor.api.web_thread_of_talk", return_value=cid):
            self.assertTrue(file_card.shown(self.photo())["aloud"])

    def test_replay_does_not_save_or_show_the_card(self):
        b = broker.ReplayBroker("wisp", self.sup, {}, self.sup / "broker.log", state_root=self.root,
                                start_commit="0", as_of=datetime(2026, 12, 31, tzinfo=timezone.utc), cache={},
                                cache_lock=threading.Lock(), billed="wisp@trial:fixture",
                                tools_log=self.sup / "trial.log")
        self.assertTrue({"ask_marks", "ask_photo"} <= {spec["function"]["name"] for spec in b.tool_specs()})
        result = self.ask(b)
        self.check.assert_called_once_with(PDF, replay=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(list(b._sim_outbox.values())[0]["want"]["sha256"], DIGEST)
        self.assertTrue(self.ask_photo(b)["ok"])
        self.assertEqual(list(b._sim_outbox.values())[-1]["want"]["kind"], "photo")
        self.assertFalse(messages.OPERATOR_INBOX.exists())
        self.assertEqual(outbox._load("wisp"), [])
        self.assertEqual(self.cards, [])

    def test_mail_card_statuses_hide_digests_even_when_settled(self):
        self.propose()
        self.assertEqual(self.marked(signed="1").status, 200)
        marked = outbox.get("wisp", self.draft["id"])["marked"]["name"]
        self.photo(show="signature")          # a photo request has no PDF to compare, whatever its words
        msg = EmailMessage()
        msg.set_content("Example")
        for name, data in (("renamed.pdf", MARKED), (marked, b"changed"), (marked, PDF), ("example.pdf", b"unknown")):
            msg.add_attachment(data, maintype="application", subtype="pdf", filename=name)
        fields = mail.draft_fields(msg.as_bytes())
        self.assertTrue(all("sha256" in a for a in fields["attachments"]))
        fields["attachments"].append({"name": "contract.pdf", "size": len(PDF)})
        draft = outbox.new("wisp", "gmail", conversation="", label="example", text=fields["text"],
                           account="example", mail={**fields, "version": "example"})
        file = "mail-example.md"
        outbox.update("wisp", draft["id"], card=file)
        self.message(datetime.now().isoformat(), file, "Example", kind="question", read=False, talk=None,
                     choices=questions.validate_choices(mail_card.CHOICES))
        for state in ("pending", "sent"):
            outbox.update("wisp", draft["id"], state=state)
            item = next(i for i in self.get("/app/v1/chat/wisp")["items"] if i.get("file") == file)
            shown = item["mail_draft"]
            self.assertEqual([a["signed"] and a["signed"]["state"] for a in shown["attachments"]],
                             ["signed", "changed", "unsigned", None, None])
            self.assertNotIn("sha256", json.dumps(shown))
            html = web_views._mail_editor("wisp", file, shown) if state == "pending" else web_views._mail_settled(shown)
            for label in ("the copy you signed on", "not the copy you signed", "not signed"):
                self.assertIn(label, html)


class FileCheckTest(unittest.TestCase):
    def test_replay_does_not_install_a_worker(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "SUP_DIR", Path(tmp)):
            with self.assertRaisesRegex(pdfmarks.Unavailable, "must already be installed"):
                pdfmarks.check(PDF, replay=True)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_worker_checks_actual_pdfs(self):
        python = os.environ.get("SHAFT_TEST_PDF_PYTHON", sys.executable)
        if subprocess.run([python, "-I", "-c", "import pymupdf"], capture_output=True).returncode:
            self.skipTest("PyMuPDF is missing. Set SHAFT_TEST_PDF_PYTHON to the PDF worker venv's Python.")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([python, "-I", "-c", test_pdfmarks.BUILD_PDF], cwd=tmp, check=True, timeout=9)
            original = Path(tmp, "original.pdf").read_bytes()
            locked = Path(tmp, "locked.pdf").read_bytes()
        with mock.patch.object(pdfmarks, "_setup", return_value=Path(python)):
            self.assertEqual(pdfmarks.check(original), 6)
            for data, error in ((locked, "password"), (b"%PDF-not really", "could not be read")):
                with self.subTest(error=error), self.assertRaisesRegex(pdfmarks.Unreadable, error):
                    pdfmarks.check(data)
            with mock.patch.object(pdfmarks, "MAX_PAGES", 5), self.assertRaisesRegex(pdfmarks.Unreadable, "more than 5"):
                pdfmarks.check(original)

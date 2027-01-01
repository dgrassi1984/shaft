"""Talk results use real chat, message, receipt and notification records."""
import json
import os
import tempfile
import threading
import time
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import app_api, broker, channel, core, messages, presence, pushes, receipts, talk_results
from supervisor import telegram, web, web_alerts, web_chat, webpush

NAME, CID, OTHER, MAIN = "kiln", "web-aaa", "web-bbb", "web-ccc"


class TalkResultsTest(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup = self.project / ".supervisor"
        self.now = time.time()
        self.at = datetime.fromtimestamp(self.now)
        for module in (core, messages, web_chat):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(messages, "OPERATOR_INBOX", self.sup / "operator-inbox"))
        self.clock = self.enterContext(mock.patch.object(talk_results, "time"))
        self.clock.time.side_effect = lambda: self.now
        self.config = self.enterContext(mock.patch.object(core, "instance_config", return_value={"VOICE_MODE": "on"}))
        self.enterContext(mock.patch.object(app_api, "device", return_value="example"))
        self.enterContext(mock.patch.object(web, "devices", return_value={"example": {"platform": "ios"}}))
        self.enterContext(mock.patch.object(web, "_names", return_value=[NAME]))
        self.enterContext(mock.patch("supervisor.runner.open_conversations", return_value={}))
        self.enterContext(mock.patch.object(pushes, "PUSH_HOLD", 1))
        self.enterContext(mock.patch.object(pushes, "PUSH_BUDGET", 6))
        self.enterContext(mock.patch.object(pushes, "PUSH_TOPIC_HOURS", 0))
        self.enterContext(mock.patch.object(pushes, "QUIET_HOURS", None))
        self.enterContext(mock.patch.object(presence, "state", return_value={"at_mac": "no"}))
        self.enterContext(mock.patch.object(channel, "route", return_value=("web", "test")))
        self.available = self.enterContext(mock.patch.object(channel, "can_alert", return_value=""))
        self.enterContext(mock.patch.object(webpush, "can_wake", return_value=True))
        self.push = self.enterContext(mock.patch.object(webpush, "notify", return_value=["example"]))
        self.enterContext(mock.patch.object(web_chat, "watchers", return_value=set()))
        self.enterContext(mock.patch.object(telegram, "paired_id", return_value=123))
        self.tg_state = {"sent_offset": 0}
        self.enterContext(mock.patch.object(telegram, "load", return_value=self.tg_state))
        self.enterContext(mock.patch.object(telegram, "update", side_effect=lambda change: change(self.tg_state)))
        self.telegram_push = self.enterContext(mock.patch.object(telegram, "send", return_value=[456]))
        self.chat = {"id": CID, "instance": NAME, "created": self.at.isoformat(timespec="seconds"),
                     "state": "idle", "turns": [], "title": "Example"}
        web_chat.save(self.chat)
        web_chat.save(self.chat | {"id": OTHER})
        web_alerts._write_cursor(0)
        self.mark = self.sup / "talk-open" / NAME / f"{CID}.json"

    def request(self, **body):
        req = web.Request("POST", f"/app/v1/chat/{NAME}/voice/results", {}, json.dumps(body).encode())
        return app_api.route(req)

    def poll(self, cid=CID, **body):
        reply = self.request(**({"cid": cid, "session": "example"} | body))
        self.assertEqual(reply.status, 200, reply.body)
        return json.loads(reply.body)["results"]

    def row(self, file, *, cid=CID, sender=NAME, at=None, text=None, alert="web", **kwargs):
        inbox = self.sup / "operator-inbox"            # where it is until he reads it
        inbox.mkdir(exist_ok=True)
        (inbox / file).write_text("example")
        messages.record(self.sup, inbox / file, sender, "operator", "note", at or self.at,
                        file if text is None else text, alert=(alert, "test"), thread=cid, **kwargs)
        return {"file": file, "text": file if text is None else text}

    def forward(self):
        return web_alerts.forward_new() + telegram.forward_new({NAME: "example"})

    def test_only_cycle_text_routed_here_while_talking_oldest_first(self):
        self.row("before.md")
        self.assertEqual(self.poll(), [])
        other = self.row("other.md", cid=OTHER)
        reply = self.row("reply.md", talk="api-example")
        automatic = self.row("automatic.md", cid=None)
        self.row("different-instance.md", sender="example")
        a = {"name": "example.txt", "path": "attachments/example.txt", "bytes": 7}
        cancelled = self.row("cancelled.md")
        with (self.sup / messages.LOG_NAME).open("a") as log:
            log.write(json.dumps({"file": cancelled["file"], "from": NAME, "to": "operator", "cancelled": True}) + "\n")
        later = self.row("later.md", at=datetime.fromtimestamp(self.now + 1))
        first = self.row("result.md", text="Finished." + messages.attachment_lines([a], "path"), attachments=[a])
        self.assertEqual(self.poll(said=[other["file"], reply["file"], automatic["file"], "unknown.md"]),
                         [first | {"text": "Finished."}, later])
        for file in ("other.md", "reply.md", "automatic.md", "unknown.md"):
            self.assertFalse(receipts.person_saw(NAME, file))

    def test_a_file_alone_cannot_be_said_and_is_notified_at_once(self):
        self.poll()
        a = {"name": "example.txt", "path": "attachments/example.txt", "bytes": 7}
        self.row("file-only.md", text=messages.attachment_lines([a], "path"), attachments=[a])
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.forward(), 1)

    def test_notified_during_a_gap_it_is_not_said_when_the_app_is_back(self):
        """Review of #686: 30 seconds without network, and it was both notified and read aloud."""
        self.poll()
        row = self.row("result.md")
        self.now += talk_results.OPEN_S + 1
        self.assertEqual(self.forward(), 1)
        self.assertEqual(self.poll(), [])
        later = self.row("later.md")
        self.assertEqual((self.poll(), row["file"]), ([later], "result.md"))

    def test_talk_opened_again_at_once_says_what_the_last_one_did_not(self):
        """Review of #686: the new Talk held its notification and never said it."""
        self.poll()
        row = self.row("result.md", at=datetime.fromtimestamp(self.now - 30))
        self.poll(over=True)
        self.assertEqual(self.poll(session="next"), [row])
        self.assertEqual(self.forward(), 0)
        self.poll(session="next", said=["result.md"], over=True)
        self.assertEqual(self.forward(), 0)

    def test_with_two_devices_in_talk_one_says_it_and_the_other_if_that_one_goes(self):
        """Review of #686: each of them said it."""
        self.poll(session="phone")
        self.poll(session="mac")
        row = self.row("result.md")
        for _ in range(3):
            self.now += 3
            self.assertEqual(self.poll(session="phone"), [row])
            self.assertEqual(self.poll(session="mac"), [])
        self.poll(session="phone", over=True)           # closed without having said it
        self.assertEqual(self.poll(session="phone"), [])
        self.assertEqual(self.forward(), 0)
        self.assertEqual(self.poll(session="mac"), [row])
        self.poll(session="tablet")
        for _ in range(3):                              # the Mac vanishes
            self.now += 7
            last = self.poll(session="tablet")
        self.assertEqual(last, [row])
        self.assertEqual(self.poll(session="mac"), [])
        self.poll(session="tablet", said=["result.md"], over=True)
        self.poll(session="mac", over=True)
        self.assertEqual(self.forward(), 0)

    def test_read_or_said_before_a_clear_it_is_not_read_aloud(self):
        self.poll()
        self.row("read.md")
        before = self.row("before.md")
        self.assertEqual([r["file"] for r in self.poll()], ["before.md", "read.md"])
        (self.sup / "operator-inbox" / "read.md").unlink()
        self.assertEqual(self.poll(), [before])
        at = datetime.fromtimestamp(self.now + 5).isoformat(timespec="seconds")
        web_chat.save(self.chat | {"clears": [{"at": at, "turn": 0}]})
        self.assertEqual(self.poll(), [])

    def test_what_was_said_is_told_again_when_it_could_not_be_kept(self):
        self.poll()
        self.row("result.md")
        with mock.patch.object(receipts, "_append", side_effect=OSError("no space")):
            self.assertEqual(self.request(cid=CID, session="example", said=["result.md"]).status, 500)
        self.assertEqual(self.poll(said=["result.md"], over=True), [])
        self.assertEqual(self.forward(), 0)

    def test_the_choices_of_a_question_are_read_after_it(self):
        self.poll()
        self.row("ask.md", text="Which one?", choices={"options": [{"label": "Red", "detail": None},
                                                                   {"label": "Blue", "detail": None}], "multiple": False})
        self.assertEqual(self.poll(), [{"file": "ask.md", "text": "Which one?\n\nRed.\n\nBlue."}])

    def test_what_was_said_is_kept_though_the_chat_has_ended(self):
        self.poll()
        self.row("result.md")
        web_chat.save(self.chat | {"state": "ended"})
        self.assertEqual(self.poll(said=["result.md"], over=True), [])
        self.assertTrue(receipts.person_saw(NAME, "result.md"))
        self.assertFalse(talk_results.is_open(NAME, CID))
        self.assertEqual(self.forward(), 0)

    def test_one_with_no_notification_at_all_is_still_said(self):
        self.poll()
        self.row("other.md", cid=OTHER)                 # makes the inbox
        (self.sup / "operator-inbox" / "quiet.md").write_text("example")
        messages.record(self.sup, self.sup / "operator-inbox" / "quiet.md", NAME, "operator", "note", self.at, "Done.", thread=CID)
        self.assertEqual(self.poll(), [{"file": "quiet.md", "text": "Done."}])

    def test_at_most_twenty_and_a_receipt_makes_room_for_the_next(self):
        self.poll()
        rows = [self.row(f"result-{i:02}.md") for i in range(21)]
        self.assertEqual(self.poll(), rows[:20])
        self.assertEqual(self.poll(said=[rows[0]["file"]]), rows[1:])

    def test_said_stays_out_of_results_and_never_pushes(self):
        self.poll()
        row = self.row("result.md")
        self.assertEqual(self.poll(), [row])
        self.assertEqual(self.forward(), 0)
        self.assertEqual(self.poll(said=["result.md"]), [])
        self.assertEqual(receipts.read_marks(NAME)["message:result.md"]["source"], "iphone")
        receipt = json.loads((self.sup / "receipts.jsonl").read_text())
        self.assertEqual(receipt["how"], "voice")
        self.assertTrue(receipts.person_saw(NAME, "result.md"))
        self.assertEqual(self.poll(over=True), [])
        self.assertEqual(self.forward(), 0)
        self.assertEqual(self.forward(), 0)

    def test_unheard_close_releases_in_quiet_hours_once_across_channels(self):
        self.poll()
        self.row("result.md")
        hour = datetime.now().hour
        sending, finish = threading.Event(), threading.Event()
        sent = []

        def notify(*args):
            sending.set()
            return finish.wait(3)

        self.push.side_effect = notify
        with mock.patch.object(pushes, "QUIET_HOURS", (hour, (hour + 2) % 24)):
            self.assertEqual(self.forward(), 0)
            self.assertEqual(self.poll(over=True), [])
            worker = threading.Thread(target=lambda: sent.append(web_alerts.forward_new()))
            worker.start()
            try:
                self.assertTrue(sending.wait(3))
                self.available.side_effect = lambda name, target: "unavailable" if target == "web" else ""
                self.assertEqual(telegram.forward_new({NAME: "example"}), 0)
            finally:
                finish.set()
                worker.join(3)
            self.assertEqual(sent, [1])
            self.assertEqual(self.forward(), 0)
        self.push.assert_called_once()
        self.telegram_push.assert_not_called()

    def test_telegram_can_release_first_and_web_cannot_repeat_it(self):
        self.poll()
        self.row("result.md", alert="telegram")
        self.assertEqual(self.forward(), 0)
        self.poll(over=True)
        self.assertEqual(telegram.forward_new({NAME: "example"}), 1)
        self.available.side_effect = lambda name, target: "unavailable" if target == "telegram" else ""
        self.assertEqual(self.forward(), 0)
        self.telegram_push.assert_called_once()
        self.push.assert_not_called()

    def test_it_stays_open_while_asked_and_keeps_its_opening_across_a_gap(self):
        self.poll()
        since = json.loads(self.mark.read_text())["since"]
        self.row("result.md")
        self.now += talk_results.OPEN_S + 1
        self.assertFalse(talk_results.is_open(NAME, CID))
        self.assertEqual([r["file"] for r in self.poll()], ["result.md"])
        self.assertEqual(json.loads(self.mark.read_text())["since"], since)
        self.assertEqual(self.forward(), 0)
        self.now += talk_results.OPEN_S
        self.assertTrue(talk_results.is_open(NAME, CID))
        self.now += 1
        self.assertEqual(self.forward(), 1)
        self.assertEqual(self.forward(), 0)

    def test_the_device_that_asked_last_closes_only_itself(self):
        """Review of #686: it closed Talk for the other one too, which then said what had just been notified."""
        self.poll(session="phone")
        row = self.row("result.md")
        self.poll(session="mac")
        self.poll(session="mac", over=True)
        self.assertEqual(self.forward(), 0)
        self.assertEqual(self.poll(session="phone"), [row])
        self.now += talk_results.OPEN_S + 1             # and a device that only vanished does not keep it open
        self.assertEqual(self.forward(), 1)

    def test_a_notification_being_claimed_is_not_also_said(self):
        """Review of #686: Talk was found closed, then a poll returned the result before the claim was saved."""
        self.poll()
        self.row("result.md")
        self.now += talk_results.OPEN_S + 1
        polled, save, seen = [], pushes._save_claims, []

        def slow(path, files):
            if not seen:
                seen.append(threading.Thread(target=lambda: polled.append(self.poll())))
                seen[0].start()
                seen[0].join(0.3)
            save(path, files)

        with mock.patch.object(pushes, "_save_claims", slow):
            self.assertEqual(self.forward(), 1)
        seen[0].join(5)
        self.assertEqual(polled, [[]])

    def test_unheard_with_no_device_to_push_to_it_shows_on_this_mac(self):
        """Review of #686: in Talk the Mac's own notification was held, and then never came."""
        self.poll()
        self.row("result.md", text="Finished.")
        self.available.side_effect = lambda name, target: "unavailable"
        with mock.patch.object(webpush, "can_wake", return_value=False), mock.patch.object(broker, "notify") as desktop:
            self.assertEqual(self.forward(), 0)
            self.poll(over=True)
            self.assertEqual(self.forward(), 1)
            self.assertEqual(self.forward(), 0)
        desktop.assert_called_once()
        self.assertEqual(desktop.call_args.args[1], "Finished.")
        self.available.side_effect = None
        self.assertEqual(self.forward(), 0)

    def test_two_unheard_one_urgent_stay_time_sensitive(self):
        self.poll()
        self.row("a.md")
        self.row("b.md", urgent=True, urgent_alert="example")
        self.poll(over=True)
        self.assertEqual(self.forward(), 1)
        self.assertTrue(self.push.call_args.args[0]["time_sensitive"])

    def test_said_and_over_in_one_request(self):
        self.poll()
        self.row("result.md")
        self.assertEqual(self.poll(said=["result.md"], over=True), [])
        self.assertTrue(receipts.person_saw(NAME, "result.md"))
        self.assertEqual(self.forward(), 0)

    def test_late_poll_never_reopens_a_closed_session(self):
        self.poll()
        row = self.row("result.md")
        self.poll(over=True)
        self.assertEqual(self.poll(), [])
        self.assertFalse(talk_results.is_open(NAME, CID))
        self.now += 2
        self.assertEqual(self.poll(session="next"), [row])
        self.assertTrue(talk_results.is_open(NAME, CID))
        self.assertEqual(self.poll(), [])
        self.assertEqual(list(json.loads(self.mark.read_text())["sessions"]), ["next"])

    def test_an_unrouted_message_notifies_at_once_and_an_urgent_result_once(self):
        self.poll()
        urgent = self.row("urgent.md", urgent=True)
        self.row("automatic.md", cid=None)
        self.assertEqual(self.poll(), [urgent])
        self.assertEqual(self.forward(), 1)
        self.poll(over=True)
        self.assertEqual(self.forward(), 1)
        self.assertEqual(self.forward(), 0)

    def test_mac_wait_takes_precedence(self):
        self.poll()
        self.row("result.md", when_at_mac=True)
        row, = messages.logged_rows(self.sup / messages.LOG_NAME)
        self.assertIn("mac_wait", row)
        self.assertNotIn("talk_wait", row)
        self.poll(over=True)
        self.assertEqual(self.forward(), 0)

    def test_main_polls_by_alias_or_id_but_only_its_routed_messages(self):
        web_chat.save(self.chat | {"id": MAIN, "kind": "from"})
        self.assertEqual(self.poll("from"), [])
        self.assertTrue(talk_results.is_open(NAME, MAIN))
        main = self.row("main.md", cid=MAIN)
        self.row("automatic.md", cid=None)
        self.row("other.md")
        self.assertEqual(self.poll(MAIN), [main])
        self.assertEqual(self.poll("from", said=["main.md"], over=True), [])
        self.assertTrue(receipts.person_saw(NAME, "main.md"))

    def test_missing_and_ended_chats_leave_no_mark(self):
        reply = self.request(session="example")
        self.assertEqual((reply.status, json.loads(reply.body)), (200, {"results": []}))
        web_chat.save(self.chat | {"state": "ended"})
        self.assertEqual(self.poll(), [])
        self.assertFalse((self.sup / "talk-open").exists())

    def test_voice_gate_allows_cowork(self):
        self.config.return_value = {"VOICE_MODE": "off"}
        self.assertEqual(self.request(cid=CID, session="example").status, 409)
        self.assertFalse(self.mark.exists())
        web_chat.save(self.chat | {"cowork": True})
        self.assertEqual(self.poll(), [])
        self.assertTrue(self.mark.exists())

    def test_bad_input_and_path_components(self):
        for body in ({}, {"session": ""}, {"session": "x" * 65}, {"session": "é"}, {"session": "../example"},
                     {"session": "example", "cid": 42}, {"session": "example", "said": "result.md"},
                     {"session": "example", "said": [42]}, {"session": "example", "said": ["x"] * 51},
                     {"session": "example", "over": 1}):
            with self.subTest(body=body):
                reply = self.request(**body)
                self.assertEqual((reply.status, json.loads(reply.body)["error"]["code"]), (400, "bad_request"))
        self.assertFalse((self.sup / "talk-open").exists())
        self.assertFalse(talk_results.is_open("../example", CID))
        self.assertFalse(talk_results.is_open(NAME, "../example"))

    def test_broker_suppresses_desktop_and_tells_the_cycle_why(self):
        self.poll()
        b = object.__new__(broker.Broker)
        b.name, b.project, b.root, b.counts = NAME, self.project, self.project, Counter()
        b.talk_id = b.as_of = None
        b.thread_reads = {CID: web_chat.thread_mark(self.chat, [])}
        with mock.patch.object(broker, "_needs_desktop_notification", return_value=True), \
                mock.patch.object(broker, "notify") as desktop, \
                mock.patch.object(b, "_check_orders", return_value=(None, "")), \
                mock.patch.object(b, "_waited_share", return_value=""), mock.patch.object(b, "_answer_comments"):
            result = b._send_message("operator", "Finished.", conversation=CID)
        desktop.assert_not_called()
        self.assertIn("read aloud there", result)
        self.assertIn("only if they close Talk before hearing it", result)
        self.assertEqual(pushes.usage(NAME, self.sup)["today"], 0)

    def test_a_reply_knows_that_it_is_read_aloud_and_its_record_never_changes(self):
        """A message that reads otherwise once it was said costs the next reply its open model session."""
        self.poll()
        self.row("result.md")
        read = [web_chat._dialogue(self.chat, fresh=True, voiced=voiced)[0][2] for voiced in (False, True)]
        self.poll(said=["result.md"], over=True)
        read.append(web_chat._dialogue(self.chat, fresh=True)[0][2])
        self.assertIn("read aloud here", read[0])
        self.assertEqual(len(set(read)), 1)

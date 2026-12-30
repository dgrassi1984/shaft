"""Presence and Mac-wait dispatch use only synthetic pairing and message records."""
from collections import Counter
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from supervisor import broker, core, hostspool, messages, metrics, pushes, receipts, screen, telegram, web, web_alerts, webpush


class AtMacTest(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup = self.project / ".supervisor"
        self.sup.mkdir()
        for module in (core, messages, web):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        self.at = datetime(2026, 10, 28, 23)
        for module in (broker, pushes):
            self.enterContext(mock.patch.object(module, "datetime", wraps=datetime)).now.side_effect = lambda: self.at
        self.enterContext(mock.patch.object(pushes, "PUSH_HOLD", 1))
        self.enterContext(mock.patch.object(pushes, "PUSH_TOPIC_HOURS", 4))
        self.enterContext(mock.patch.object(pushes, "PUSH_BUDGET", 6))
        self.enterContext(mock.patch.object(pushes, "QUIET_HOURS", (22, 7)))
        self.enterContext(mock.patch.object(pushes, "DIGEST_AT", 435))
        self.enterContext(mock.patch("supervisor.runner.open_conversations", return_value={}))
        self.route = self.enterContext(mock.patch("supervisor.channel.route", return_value=("web", "test")))
        self.desktop = self.enterContext(mock.patch.object(broker, "notify"))
        self.fallback = self.enterContext(mock.patch.object(broker, "_needs_desktop_notification", return_value=False))
        self.wake = self.enterContext(mock.patch.object(webpush, "can_wake", return_value=True))
        self.notify = self.enterContext(mock.patch.object(webpush, "notify", return_value=["phone"]))
        self.watchers = self.enterContext(mock.patch("supervisor.web_chat.watchers", return_value=set()))
        self.enterContext(mock.patch("supervisor.web_chat.public_id", side_effect=lambda name, cid: cid))
        self.enterContext(mock.patch.object(broker.Broker, "_answer_comments"))
        self.enterContext(mock.patch.object(broker.Broker, "_check_orders", return_value=(None, "")))
        self.enterContext(mock.patch.object(broker.Broker, "_waited_share", return_value="not graded"))
        self.enterContext(mock.patch.object(broker, "OPERATOR_DAILY_LIMIT", 0))
        self.b = object.__new__(broker.Broker)
        self.b.name, self.b.project, self.b.root, self.b.counts = "example", self.project, self.project, Counter()
        self.b.talk_id = self.b.as_of = None
        self.tg_state = {"sent_offset": 0}
        self.enterContext(mock.patch.object(telegram, "paired_id", return_value=123))
        self.enterContext(mock.patch.object(telegram, "load", return_value=self.tg_state))
        self.enterContext(mock.patch.object(telegram, "update", side_effect=lambda change: change(self.tg_state)))
        self.tg_send = self.enterContext(mock.patch.object(telegram, "send", return_value=[456]))
        web_alerts._write_cursor(0)

    def send(self, body="Review the document", **options):
        result = self.b._send_message("operator", body, **options)
        self.at += timedelta(seconds=1)
        return result

    def rows(self):
        return pushes.records(self.sup)

    def row(self, file, channel="web", sender="example", **kwargs):
        messages.record(self.sup, self.sup / file, sender, "operator", "note", self.at,
                        file + "\nSecond line", alert=(channel, "test"), **kwargs)

    def test_default_and_explicit_false_keep_identical_rows_and_results(self):
        with mock.patch.object(pushes, "PUSH_BUDGET", 0):
            default = self.send()
            explicit = self.send(when_at_mac=False)
        first, second = self.rows()
        self.assertEqual(default.replace(first["file"], second["file"]), explicit)
        self.assertEqual(first | {"file": second["file"], "ts": second["ts"]}, second)
        self.assertEqual(first["push_held"], "quiet hours")
        self.assertNotIn("mac_wait", first)

    def test_unknown_stores_in_chat_and_waits_until_presence_even_at_night(self):
        from supervisor import presence
        result = self.send(when_at_mac=True)
        row, = self.rows()
        self.assertTrue((self.sup / "operator-inbox" / row["file"]).is_file())
        self.assertNotIn("push_due", row)
        self.assertEqual(row["mac_wait"], "2026-10-29T23:00:00")
        self.assertIn("2026-10-29 23:00", result)
        self.assertIn("At a Mac: unknown", result)
        self.assertEqual(web_alerts.forward_new(), 0)
        self.desktop.assert_not_called()
        self.notify.assert_not_called()
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes", "last_used": None, "quiet": 0}):
            self.assertEqual(web_alerts.forward_new(), 1)
            web_alerts._write_cursor(0)
            self.assertEqual(web_alerts.forward_new(), 0)
        self.notify.assert_called_once()

    def test_active_quiet_hours_urgent_and_desktop_fallback(self):
        from supervisor import presence
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes", "last_used": None, "quiet": 0}):
            self.assertIn("; its notification went out at once", self.send(when_at_mac=True))
        self.assertNotIn("push_due", self.rows()[0])
        self.assertNotIn("mac_wait", self.rows()[0])
        self.assertIn("because it is urgent", self.send(when_at_mac=True, urgent=True))
        self.assertEqual(web_alerts.forward_new(), 2)
        self.fallback.return_value = True
        self.at = self.at.replace(hour=12)
        self.send(when_at_mac=True)
        self.assertFalse(any("mac_wait" in row for row in self.rows()))
        self.desktop.assert_called_once()

    def test_waiting_push_is_outside_topic_history_and_budget(self):
        self.at = self.at.replace(hour=12)
        with mock.patch.object(pushes, "PUSH_BUDGET", 1):
            self.send(when_at_mac=True, topic="report")
            self.assertEqual(pushes.usage("example", self.sup, self.at)["today"], 0)
            self.send(topic="report")
        self.assertFalse(pushes.held(self.rows()[-1]))

    def test_expiry_respects_quiet_hours_and_send_failure_is_retried(self):
        self.send(when_at_mac=True)
        self.at += timedelta(days=1)
        self.assertEqual(web_alerts.forward_new(), 0)
        self.at = datetime(2026, 10, 30, 7)
        self.notify.return_value = []
        self.assertEqual(web_alerts.forward_new(), 0)
        self.notify.side_effect = OSError("send failed")
        with self.assertRaisesRegex(OSError, "send failed"):
            web_alerts.forward_new()
        self.notify.side_effect = None
        self.notify.return_value = ["phone"]
        self.assertEqual(web_alerts.forward_new(), 1)

    def test_channels_claim_only_their_own_waiting_rows(self):
        from supervisor import presence
        self.row("telegram.md", "telegram", when_at_mac=True)
        self.row("web.md", when_at_mac=True)
        self.row("digest.md")
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(telegram.forward_new({"other": "fake"}), 0)
            self.assertEqual(web_alerts.forward_new(), 1)
            self.assertEqual(telegram.forward_new({"example": "fake"}), 1)
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
            self.assertEqual(web_alerts.forward_new(), 0)
        self.tg_send.assert_called_once_with("fake", 123, "telegram.md\nSecond line")
        self.assertEqual(self.notify.call_args.args[0]["body"], "web.md")

    def test_a_chat_left_open_does_not_swallow_the_notification(self):
        """The chat on screen on the only device was taken as delivery: the notification never came."""
        from supervisor import presence
        self.send(when_at_mac=True)
        self.watchers.return_value = {"mac"}
        self.notify.side_effect = lambda event, skip=frozenset(): sorted({"mac"} - set(skip))
        self.wake.return_value = False
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(web_alerts.forward_new(), 0)
            self.notify.assert_not_called()
            self.wake.return_value = True
            self.assertEqual(web_alerts.forward_new(), 1)
            self.assertEqual(web_alerts.forward_new(), 0)

    def test_a_slow_telegram_upload_does_not_hold_the_web(self):
        """One lock for both channels held the web's alerts for as long as Telegram was sending."""
        from supervisor import presence
        self.row("telegram.md", "telegram", when_at_mac=True)
        self.row("web.md", when_at_mac=True)
        web_sent = []

        def slow(*args):
            thread = threading.Thread(target=lambda: web_sent.append(web_alerts.forward_new()), daemon=True)
            thread.start()
            thread.join(5)
            self.assertEqual(web_sent, [1])
            raise telegram.TelegramError("send failed")   # its rollback must leave the web's claim alone
        self.tg_send.side_effect = slow
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            with self.assertRaises(telegram.TelegramError):
                telegram.forward_new({"example": "fake"})
            self.assertEqual(web_alerts.forward_new(), 0)

    def test_telegram_waiting_question_retries_and_keeps_reply_mapping(self):
        from supervisor import presence
        self.route.return_value = ("telegram", "test")
        self.send("Review this?", kind="question", when_at_mac=True)
        row, = self.rows()
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.tg_send.side_effect = telegram.TelegramError("send failed")
            with self.assertRaises(telegram.TelegramError):
                telegram.forward_new({"example": "fake"})
            self.tg_send.side_effect = None
            self.assertEqual(telegram.forward_new({"example": "fake"}), 1)
        self.tg_send.assert_called_with("fake", 123, "❓ **Question**\n\nReview this?")
        for key in ("replies", "questions"):
            self.assertEqual(self.tg_state[key], {"example:456": row["file"]})

    def test_a_missing_attachment_never_sends_the_telegram_message_again(self):
        """The text went out before the attachment failed: trying again repeated it every five seconds."""
        from supervisor import presence
        self.row("report.md", "telegram", when_at_mac=True,
                 attachments=[{"name": "gone.pdf", "path": "gone.pdf", "bytes": 1}])
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(core, "PROJECT", self.project):
            self.assertEqual(telegram.forward_new({"example": "fake"}), 1)
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
        texts = [call.args[2] for call in self.tg_send.call_args_list]
        self.assertEqual(texts[0], "report.md\nSecond line")
        self.assertEqual(len(texts), 2)
        self.assertIn("could not send the attachment gone.pdf", texts[1])

    def test_telegram_summary_uses_first_sender_and_does_not_claim_removed_bot(self):
        from supervisor import presence
        self.row("first.md", "telegram", when_at_mac=True)
        self.row("removed.md", "telegram", sender="removed", when_at_mac=True)
        self.row("second.md", "telegram", sender="other", when_at_mac=True)
        tokens = {"other": "second", "example": "first"}
        loaded = tokens | {"removed": "stale"}
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(telegram, "tokens", return_value=tokens):
            self.assertEqual(telegram._forward_new(loaded, refresh_mac_tokens=True), 1)
            self.assertEqual(telegram._forward_new(loaded, refresh_mac_tokens=True), 0)
        self.tg_send.assert_called_once_with("first", 123,
                                             "SHAFT: 2 messages waited for you\n\nexample: first.md\nother: second.md")
        self.assertEqual(json.loads((self.sup / "push-mac-telegram.json").read_text()), ["first.md", "second.md"])

    def test_receipts_and_cancellation_leave_one_grouped_thread_summary(self):
        from supervisor import presence
        evidence = [("shown", "iphone"), ("shown", "watch"), ("read", "web"),
                    ("shown", "mac"), ("shown", "web"), ("shown", "android"), ("delivered", "iphone")]
        for i, (state, source) in enumerate(evidence):
            self.row(f"{i}.md", when_at_mac=True, topic="report", thread="web-example")
            receipts.note("example", {"file": f"{i}.md"}, source, "test", state=state)
        self.row("cancel.md", when_at_mac=True)
        with (self.sup / "messages.jsonl").open("a") as log:
            log.write(json.dumps({"cancelled": True, "file": "cancel.md", "from": "example", "to": "operator"}) + "\n")
        self.at += timedelta(days=2)
        self.at = self.at.replace(hour=12)
        digest = mock.Mock(return_value=True)
        self.assertEqual(pushes.digest(digest, self.at), 0)
        digest.assert_not_called()
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(web_alerts.forward_new(), 1)
        event = self.notify.call_args.args[0]
        self.assertEqual((event["title"], event["url"], event["cid"]),
                         ("example: 4 messages waited for you", "/i/example/chat?id=web-example", "web-example"))
        self.assertEqual(event["body"], "example [report]:\n- 3.md\n- 4.md\n- 5.md\n- 6.md")

    def test_record_and_replay_never_access_live_presence_in_replay(self):
        from supervisor import presence
        self.assertIn("no Mac is paired", self.b._record("presence"))
        replay = object.__new__(broker.ReplayBroker)
        replay.name, replay.project, replay.root, replay.counts = self.b.name, self.project, self.project, Counter()
        replay.as_of, replay.operator_sent, replay._tags = self.at, 0, threading.local()
        replay.sim_orders, replay.sim_checks, replay.operator_files = [], [], set()
        with mock.patch.object(presence, "state", side_effect=AssertionError("live presence")):
            self.assertIn("not known in a replay", replay._record("presence"))
            self.assertIn("2026-10-29 23:00", replay._send_message("operator", "Review", when_at_mac=True))
            self.assertIn("because it is urgent",
                          replay._send_message("operator", "Review", urgent=True, when_at_mac=True))
        self.assertEqual(self.rows(), [])
        self.desktop.assert_not_called()
        for kwargs in ({"when_at_mac": 1}, {"to": "other", "when_at_mac": True}):
            with self.assertRaisesRegex(ValueError, "when_at_mac"):
                self.b._send_message(**({"to": "operator", "text": "Test"} | kwargs))
        case = metrics._case({"tools": [{"tool": "send_message", "args": '{"when_at_mac": true}', "result": "waits"}]})
        self.assertIn("If send_message reports a Mac wait", case)
        self.assertNotIn("Mac wait", metrics._case({"tools": [{"tool": "send_message", "args": "{}", "result": "sent"}]}))


class PresenceTest(unittest.TestCase):
    def setUp(self):
        from supervisor import presence
        self.presence = presence
        self.sup = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module in (core, web):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        self.now = 2_000_000_000
        self.enterContext(mock.patch.object(presence.time, "time", side_effect=lambda: self.now))
        self.live_hosts = screen.live_hosts
        self.hosts = self.enterContext(mock.patch.object(screen, "live_hosts", return_value=set()))
        self.presence.started()
        self.now += 61

    def test_recent_use_needs_a_paired_live_host_and_survives_repair(self):
        self.assertEqual(self.presence.state()["at_mac"], "unknown")
        web._write("devices.json", {"one": {"platform": "macos"}, "two": {"platform": "macos"}})
        self.assertEqual(self.presence.state()["at_mac"], "no")
        for host, device in [("a", "one"), ("b", "two")]:
            idle_host, idle_device = ("b", "two") if host == "a" else ("a", "one")
            self.now += 400
            self.presence.note(host, device, self.now)
            self.presence.note(idle_host, idle_device, self.now - 3600)
            self.hosts.return_value = {host, idle_host}
            self.assertEqual(self.presence.state()["at_mac"], "yes")
            self.assertEqual(self.presence.state(self.now - 8)["at_mac"], "yes")   # reported while a message was checked
        self.now += 400
        self.assertEqual(self.presence.state()["at_mac"], "no")
        self.hosts.return_value = {"b"}
        self.assertIn("1 of his 2 Macs is not reporting", self.presence.text(self.presence.state(), self.now))
        self.presence.note("b", "two", self.now)
        web._write("devices.json", {"one": {"platform": "macos"}})
        self.assertEqual(self.presence.state()["at_mac"], "no")
        web._write("devices.json", {"one": {"platform": "macos"}, "replacement": {}})
        self.presence.note("b", "replacement", self.now)
        self.assertEqual(self.presence.state()["at_mac"], "yes")

    def test_startup_and_store_keeps_only_newest_time(self):
        web._write("devices.json", {"one": {"platform": "macos"}})
        self.presence.started()
        self.assertEqual(self.presence.state()["at_mac"], "unknown")
        self.hosts.return_value = {"a"}
        self.presence.note("a", "one", self.now)
        self.assertEqual(self.presence.state()["at_mac"], "yes")
        path = self.sup / "presence.json"
        inode = path.stat().st_ino
        for used in (self.now - 100, None):
            self.presence.note("a", "one", used)
        self.assertEqual(path.stat().st_ino, inode)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()),
                         {"since": self.now, "macs": {"a": {"device": "one", "used": self.now}}})
        web._store("devices.json").write_text("{bad")
        self.assertEqual(self.presence.state()["at_mac"], "unknown")
        self.presence.note("a", "one", self.now + 1)
        self.assertEqual(path.stat().st_ino, inode)
        web._write("devices.json", {"one": {"platform": "macos"}})
        path.write_text("{bad")
        self.assertEqual(self.presence.state()["at_mac"], "unknown")

    def test_link_idle_app_then_first_poll_after_sleep(self):
        self.hosts.side_effect = self.live_hosts
        web._write("devices.json", {"one": {"platform": "macos"}})
        host = "a" * 32
        self.now = int(os.stat(self.sup).st_mtime)
        self.presence.started()
        self.now += 61
        screen.link(host, "Mac", "1", True, paired_device="one")
        screen.work(host, 0, 3600, device="one")
        self.assertEqual(self.presence.state()["at_mac"], "no")
        at = datetime.fromtimestamp(self.now)
        messages.record(self.sup, self.sup / "review.md", "example", "operator", "note", at, "Review",
                        alert=("web", "test"), when_at_mac=True)
        one, many = mock.Mock(return_value=True), mock.Mock()
        self.assertEqual(pushes.release_at_mac("web", one, many, at), 0)
        one.assert_not_called()
        self.now += hostspool.KEEP_S + 1
        self.assertEqual(self.presence.state()["at_mac"], "no")
        with self.assertRaises(screen.Conflict):
            screen.work(host, 0, 1, device="one")
        self.assertEqual(self.presence.state()["at_mac"], "no")
        screen.link(host, "Mac", "1", True, paired_device="one")
        os.utime(self.sup / "screen" / f"host-{host}.json", (self.now, self.now))
        screen.work(host, 0, 1, device="one")
        self.assertEqual(self.presence.state()["at_mac"], "yes")
        self.assertEqual(pushes.release_at_mac("web", one, many, datetime.fromtimestamp(self.now)), 1)
        one.assert_called_once()
        many.assert_not_called()

"""Presence and Mac-wait dispatch use only synthetic pairing and message records."""
from collections import Counter
from datetime import datetime, timedelta
import http.client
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
        self.can_alert = self.enterContext(mock.patch("supervisor.channel.can_alert", return_value=""))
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
        self.real_send = telegram.send
        self.tg_send = self.enterContext(mock.patch.object(telegram, "send", return_value=[456]))
        web_alerts._write_cursor(0)

    def send(self, body="Review the document", **options):
        result = self.b._send_message("operator", body, **options)
        self.at += timedelta(seconds=1)
        return result

    def rows(self):
        return pushes.records(self.sup)

    def row(self, file, channel="web", sender="example", kind="note", **kwargs):
        messages.record(self.sup, self.sup / file, sender, "operator", kind, self.at,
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
        self.can_alert.assert_not_called()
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
            self.assertIn("; its notification does not wait", self.send(when_at_mac=True))
        self.assertNotIn("push_due", self.rows()[0])
        self.assertNotIn("mac_wait", self.rows()[0])
        self.assertIn("; its notification does not wait because it is urgent",
                      self.send(when_at_mac=True, urgent=True))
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
        self.assertEqual(web_alerts.forward_new(), 0)
        self.assertIn("send failed", (self.sup / "supervisor.log").read_text())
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
            self.can_alert.side_effect = lambda name, ch: "unreachable" if ch == "telegram" else ""
            thread = threading.Thread(target=lambda: web_sent.append(web_alerts.forward_new()), daemon=True)
            thread.start()
            thread.join(5)
            self.can_alert.side_effect = None
            raise telegram.TelegramError("send failed")
        self.tg_send.side_effect = slow
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
            self.assertEqual(web_sent, [1])
            self.assertEqual(web_alerts.forward_new(), 0)
        self.notify.assert_called_once()
        self.assertEqual(self.notify.call_args.args[0]["body"], "web.md")

    def test_telegram_waiting_question_retries_and_keeps_reply_mapping(self):
        from supervisor import presence
        self.route.return_value = ("telegram", "test")
        self.send("Review this?", kind="question", when_at_mac=True)
        row, = self.rows()
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.tg_send.side_effect = telegram.TelegramError("send failed")
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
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

    def test_an_upload_answer_cut_short_never_sends_the_text_again(self):
        """IncompleteRead is no OSError: it escaped the attachment's handler, and the text went out every five seconds."""
        from supervisor import presence
        (self.project / "report.pdf").write_bytes(b"made up")
        attached = [{"name": "report.pdf", "path": "report.pdf", "bytes": 7}]
        self.row("waited.md", "telegram", when_at_mac=True, attachments=attached)
        self.at = self.at.replace(hour=12)
        self.row("ordinary.md", "telegram", attachments=attached)
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"{")
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(core, "PROJECT", self.project), \
                mock.patch.object(telegram.urllib.request, "urlopen", return_value=answer):
            self.assertEqual(telegram.forward_new({"example": "fake"}), 2)
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
        texts = [call.args[2] for call in self.tg_send.call_args_list]
        self.assertEqual(len(texts), 4)
        self.assertEqual(sum("could not send the attachment report.pdf" in text for text in texts), 2)

    def test_a_long_text_that_fails_partway_is_not_sent_again_on_any_channel(self):
        """Part 1 had arrived when part 2 failed: the whole text went out again, on Telegram or on the web."""
        from supervisor import presence
        self.tg_send.side_effect = self.real_send
        blocked, busy, markup = (telegram.TelegramError(text) for text in ("blocked", "try later", "can't parse entities"))
        blocked.code, busy.code, markup.code = 403, 429, 400
        for i, failures in enumerate(([blocked], [busy], [markup, blocked], [http.client.IncompleteRead(b"{")])):
            with self.subTest(failures=failures):
                self.row(f"long-{i}.md", "telegram", kind="question", when_at_mac=True)
                self.can_alert.side_effect = None
                with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                        mock.patch.object(telegram, "split_markdown", return_value=["one", "two"]), \
                        mock.patch.object(telegram, "call", side_effect=[{"message_id": 100 + i}, *failures]) as call:
                    self.assertEqual(telegram.forward_new({"example": "fake"}), 1)
                    self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
                    self.can_alert.side_effect = lambda name, ch: "unreachable" if ch == "telegram" else ""
                    self.assertEqual(web_alerts.forward_new(), 0)
                self.assertEqual(call.call_count, 1 + len(failures))
                for key in ("replies", "questions"):
                    self.assertEqual(self.tg_state[key][f"example:{100 + i}"], f"long-{i}.md")
        self.notify.assert_not_called()

    def test_a_reply_link_that_cannot_be_saved_never_sends_the_message_again(self):
        from supervisor import presence
        self.tg_send.side_effect = self.real_send
        failed = telegram.TelegramError("part 2 failed")
        def update(change):
            if "sent_offset" not in change.__code__.co_consts:
                raise PermissionError("state")
            change(self.tg_state)
        for i, second in enumerate(({"message_id": 2}, failed)):
            self.row(f"{i}.md", "telegram", when_at_mac=True)
            self.assertIn("mac_wait", self.rows()[-1])
            with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                    mock.patch.object(telegram, "split_markdown", return_value=["one", "two"]), \
                    mock.patch.object(telegram, "call", side_effect=[{"message_id": 1}, second]) as call, \
                    mock.patch.object(telegram, "update", side_effect=update):
                self.assertEqual(telegram.forward_new({"example": "fake"}), 1)
                self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
            self.assertEqual(call.call_count, 2)

    def test_a_log_that_cannot_be_written_never_sends_the_message_again(self):
        """The text had arrived; only saying that something after it failed raised, and it all went out again."""
        from supervisor import presence
        busy = telegram.TelegramError("try later")
        busy.code = 429
        self.row("part.md", "telegram", when_at_mac=True)
        self.row("attached.md", "telegram", sender="other", when_at_mac=True,
                 attachments=[{"name": "gone.txt", "path": "gone.txt", "bytes": 1}])
        busy.sent = (1,)
        self.tg_send.side_effect = lambda token, *a: [2] if token == "second" else (_ for _ in ()).throw(busy)
        tokens = {"example": "first", "other": "second"}
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(telegram, "log", side_effect=OSError("too many open files")):
            self.assertEqual(telegram.forward_new(tokens), 2)
            self.assertEqual(telegram.forward_new(tokens), 0)

    def test_nothing_after_the_first_part_arrived_sends_it_again(self):
        """Each raised once a part was out, without saying so, and the whole text went out again."""
        from supervisor import presence
        self.tg_send.side_effect = self.real_send
        markup = telegram.TelegramError("can't parse entities")
        ok = {"message_id": 1}
        cases = {
            "the log of the plain-text fallback": (["one", "two"], [ok, markup, ok], {}, OSError("full")),
            "a text that cannot be formatted": (["one", "|---|\n|---|"], [ok, ok], {}, None),
            "damaged reply maps": (["one"], [ok], {"replies": None}, None)}
        for i, (name, (parts, answers, state, log)) in enumerate(cases.items()):
            with self.subTest(name):
                self.tg_state.update(state)
                self.row(f"{i}.md", "telegram", when_at_mac=True)
                with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                        mock.patch.object(telegram, "split_markdown", return_value=parts), \
                        mock.patch.object(telegram, "log", side_effect=log), \
                        mock.patch.object(telegram, "call", side_effect=answers) as call:
                    self.assertEqual(telegram.forward_new({"example": "fake"}), 1)
                    self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
                self.assertEqual(call.call_count, len(answers))

    def test_a_crash_while_a_refusal_is_recorded_leaves_the_message_waiting(self):
        """Refused but still claimed, neither channel would ever have sent it."""
        from supervisor import presence
        self.row("refused.md", "telegram", when_at_mac=True)
        refused = telegram.TelegramError("blocked")
        refused.code = 403
        self.tg_send.side_effect = refused
        save, calls = pushes._save_json, []

        def crash_on_third(path, files):
            calls.append(path.name)
            if len(calls) == 3:
                raise KeyboardInterrupt
            save(path, files)
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            with mock.patch.object(pushes, "_save_json", crash_on_third), self.assertRaises(KeyboardInterrupt):
                telegram.forward_new({"example": "fake"})
            self.tg_send.side_effect = None
            self.assertEqual(telegram.forward_new({"example": "fake"}), 1)

    def test_telegram_skips_removed_bot_when_tokens_refresh(self):
        from supervisor import presence
        self.row("removed.md", "telegram", sender="other", when_at_mac=True)
        self.row("kept.md", "telegram", when_at_mac=True)
        tokens = {"example": "first"}
        loaded = tokens | {"other": "stale"}
        self.can_alert.side_effect = lambda name, ch: "no bot" if (name, ch) == ("other", "telegram") else ""
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(telegram, "tokens", return_value=tokens):
            self.assertEqual(telegram._forward_new(loaded, refresh_mac_tokens=True), 1)
            self.assertEqual(telegram._forward_new(loaded, refresh_mac_tokens=True), 0)
            self.assertEqual(web_alerts.forward_new(), 1)
        self.tg_send.assert_called_once_with("first", 123, "kept.md\nSecond line")
        self.assertEqual(self.notify.call_args.args[0]["body"], "removed.md")

    def test_closed_question_is_claimed_and_a_missing_file_still_notifies(self):
        from supervisor import presence
        inbox = self.sup / "operator-inbox"
        inbox.mkdir()
        closed = inbox / "closed.md"
        closed.write_text("Closed question")
        self.row(closed.name, kind="question", when_at_mac=True)
        self.row("missing.md", when_at_mac=True)
        with mock.patch.object(messages, "OPERATOR_INBOX", inbox):
            messages._archive(closed, action="reply")
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(web_alerts.forward_new(), 1)
            self.assertEqual(web_alerts.forward_new(), 0)
        self.notify.assert_called_once()
        self.assertEqual(self.notify.call_args.args[0]["body"], "missing.md")
        self.assertEqual(json.loads((self.sup / "push-mac-web.json").read_text()), ["closed.md", "missing.md"])

    def test_wait_follows_available_channel_once_in_either_direction(self):
        from supervisor import presence
        forwards = {"telegram": lambda: telegram.forward_new({"example": "fake"}), "web": web_alerts.forward_new}
        with mock.patch.object(presence, "state") as state:
            for own, other in (("telegram", "web"), ("web", "telegram")):
                with self.subTest(own=own):
                    state.return_value = {"at_mac": "no"}
                    self.row(f"{own}.md", own, when_at_mac=True)
                    state.return_value = {"at_mac": "yes"}
                    self.can_alert.side_effect = lambda name, ch: "unreachable" if ch == own else ""
                    self.assertEqual(forwards[own](), 0)
                    self.assertEqual(forwards[other](), 1)
                    self.can_alert.side_effect = None
                    self.assertEqual(forwards[own](), 0)
                    self.assertEqual(forwards[other](), 0)
        self.notify.assert_called_once()
        self.tg_send.assert_called_once_with("fake", 123, "web.md\nSecond line")

    def test_neither_channel_available_keeps_waiting(self):
        from supervisor import presence
        self.row("waiting.md", when_at_mac=True)
        self.can_alert.return_value = "unreachable"
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(web_alerts.forward_new(), 0)
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
            self.notify.assert_not_called()
            self.tg_send.assert_not_called()
            self.can_alert.return_value = ""
            self.assertEqual(web_alerts.forward_new(), 1)

    def test_permanent_telegram_refusal_hands_group_to_web(self):
        from supervisor import presence
        self.row("first.md", "telegram", when_at_mac=True)
        self.row("second.md", "telegram", when_at_mac=True)
        self.row("other.md", "telegram", sender="other", when_at_mac=True)
        refused = telegram.TelegramError("bot blocked")
        refused.code = 403
        self.tg_send.side_effect = [refused, [456]]
        tokens = {"example": "first", "other": "second"}
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(telegram.forward_new(tokens), 1)
            self.assertEqual(telegram.forward_new(tokens), 0)
            self.assertEqual(web_alerts.forward_new(), 1)
            self.assertEqual(web_alerts.forward_new(), 0)
            self.assertEqual(telegram.forward_new(tokens), 0)
        self.assertEqual(self.tg_send.call_args_list, [
            mock.call("first", 123, "example: 2 messages waited for you\n\nexample: first.md\nexample: second.md"),
            mock.call("second", 123, "other.md\nSecond line"),
        ])
        self.assertEqual(json.loads((self.sup / "push-mac-refused.json").read_text()).keys(), {"first.md", "second.md"})
        self.assertEqual(self.notify.call_args.args[0]["body"], "example: first.md\nexample: second.md")

    def test_a_refused_message_is_asked_again_every_six_hours_for_a_week(self):
        """Refused once, a message never went back to Telegram: with no web alerts it waited for ever."""
        from supervisor import presence
        self.can_alert.side_effect = lambda name, ch: "" if ch == "telegram" else "no web alerts"
        blocked = telegram.TelegramError("bot blocked")
        blocked.code = 403
        for unblocked_after, sends in ((2, 3), (None, 29)):
            with self.subTest(unblocked_after=unblocked_after):
                file = f"refused-{sends}.md"
                self.row(file, "telegram", when_at_mac=True)
                self.tg_send.reset_mock()
                self.tg_send.side_effect = lambda *a: (
                    [456] if unblocked_after and self.tg_send.call_count > unblocked_after else (_ for _ in ()).throw(blocked))
                with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
                    for _ in range(9 * 24):
                        for _ in range(3):              # the loop's own pace: no second send within the six hours
                            telegram.forward_new({"example": "fake"})
                        self.at += timedelta(hours=1)
                self.assertEqual(self.tg_send.call_count, sends)
                self.assertIn(file, json.loads((self.sup / "push-mac-telegram.json").read_text()))

    def test_a_refusal_kept_by_the_version_before_is_asked_again(self):
        from supervisor import presence
        self.can_alert.side_effect = lambda name, ch: "" if ch == "telegram" else "no web alerts"
        self.row("old.md", "telegram", when_at_mac=True)
        (self.sup / "push-mac-refused.json").write_text('["old.md"]')
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(telegram.forward_new({"example": "fake"}), 1)

    def test_a_long_summary_that_fails_partway_still_notifies_the_rest_once(self):
        """The first part named some messages; those named only in the part that failed never notified."""
        from supervisor import presence
        files = [f"{i:02d}-{'x' * 180}.md" for i in range(40)]
        for file in files:
            self.row(file, "telegram", when_at_mac=True)
        self.tg_send.side_effect = self.real_send
        busy = telegram.TelegramError("try later")
        busy.code = 429
        texts, replies = [], iter([None, busy, None, None, None, None])

        def call(token, method, **params):
            if error := next(replies):
                raise error
            texts.append(params["text"])
            return {"message_id": len(texts)}
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(telegram, "call", side_effect=call):
            for _ in range(3):
                telegram.forward_new({"example": "fake"})
        self.assertGreater(len(texts), 2)
        for file in files:
            self.assertEqual(sum(file in text for text in texts), 1, file)

    def test_a_message_alone_in_the_last_part_of_a_summary_arrives_in_full_with_its_reply_link(self):
        from supervisor import presence
        files = [f"{i:02d}-{'x' * 180}.md" for i in range(15)]
        for file in [*files, "last.md"]:
            self.row(file, "telegram", when_at_mac=True)
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}), \
                mock.patch.object(telegram, "split_markdown",
                                  side_effect=lambda text: ["one"] if text.count("\n") <= 16 else ["one", "two"]):
            self.assertEqual(telegram.forward_new({"example": "fake"}), 2)
            self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
        summary, single = (call.args[2] for call in self.tg_send.call_args_list)
        self.assertIn("15 messages waited for you", summary)
        self.assertEqual(single, "last.md\nSecond line")
        self.assertEqual(self.tg_state["replies"], {"example:456": "last.md"})

    def test_transient_telegram_failure_retries_only_the_failed_sender(self):
        from supervisor import presence
        self.row("first.md", "telegram", when_at_mac=True)
        self.row("second.md", "telegram", sender="other", when_at_mac=True)
        self.tg_send.side_effect = [telegram.TelegramError("try again"), [456], [789]]
        tokens = {"example": "first", "other": "second"}
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(telegram.forward_new(tokens), 1)
            self.assertEqual(web_alerts.forward_new(), 0)
            self.assertEqual(telegram.forward_new(tokens), 1)
            self.assertEqual(telegram.forward_new(tokens), 0)
        self.assertEqual([call.args[0] for call in self.tg_send.call_args_list], ["first", "second", "first"])

    def test_web_questions_keep_buttons_and_notes_share_one_summary(self):
        from supervisor import presence
        choices = {"options": [{"label": "Yes", "detail": None}, {"label": "No", "detail": None}], "multiple": False}
        self.row("first.md", kind="question", choices=choices, thread="web-example", when_at_mac=True)
        self.row("second.md", kind="question", choices=choices, when_at_mac=True)
        self.row("note.md", when_at_mac=True)
        self.row("other.md", sender="other", when_at_mac=True)
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(web_alerts.forward_new(), 3)
            self.assertEqual(web_alerts.forward_new(), 0)
        first, second, summary = [call.args[0] for call in self.notify.call_args_list]
        self.assertEqual(first["question"], {"file": "first.md", "cid": "web-example", "choices": choices})
        self.assertEqual(second["question"], {"file": "second.md", "cid": "from", "choices": choices})
        self.assertEqual(summary["body"], "example: note.md\nother: other.md")

    def test_telegram_questions_keep_reply_mappings_and_notes_share_one_summary(self):
        from supervisor import presence
        self.row("first.md", "telegram", kind="question", when_at_mac=True)
        self.row("second.md", "telegram", sender="other", kind="question", when_at_mac=True)
        self.row("note.md", "telegram", sender="other", when_at_mac=True)
        self.row("another.md", "telegram", sender="other", when_at_mac=True)
        self.tg_send.side_effect = [[456], [789], [987]]
        tokens = {"example": "first", "other": "second"}
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            self.assertEqual(telegram.forward_new(tokens), 3)
            self.assertEqual(telegram.forward_new(tokens), 0)
        for key in ("replies", "questions"):
            self.assertEqual(self.tg_state[key], {"example:456": "first.md", "other:789": "second.md"})
        self.assertEqual(self.tg_send.call_args_list, [
            mock.call("first", 123, "❓ **Question**\n\nfirst.md\nSecond line"),
            mock.call("second", 123, "❓ **Question**\n\nsecond.md\nSecond line"),
            mock.call("second", 123, "other: 2 messages waited for you\n\nother: note.md\nother: another.md"),
        ])

    def test_both_channels_honor_old_claim_files(self):
        from supervisor import presence
        self.row("web.md", when_at_mac=True)
        self.row("telegram.md", "telegram", when_at_mac=True)
        (self.sup / "push-mac-web.json").write_text(json.dumps(["web.md"]))
        (self.sup / "push-mac-telegram.json").write_text(json.dumps(["telegram.md"]))
        with mock.patch.object(presence, "state", return_value={"at_mac": "yes"}):
            for unavailable in ("web", "telegram"):
                self.can_alert.side_effect = lambda name, ch: "unreachable" if ch == unavailable else ""
                self.assertEqual(web_alerts.forward_new(), 0)
                self.assertEqual(telegram.forward_new({"example": "fake"}), 0)
        self.notify.assert_not_called()
        self.tg_send.assert_not_called()
        self.can_alert.assert_not_called()

    def test_receipts_and_cancellation_leave_one_grouped_thread_summary(self):
        from supervisor import presence
        evidence = [("shown", "iphone"), ("shown", "watch"), ("read", "web"),
                    ("shown", "mac"), ("shown", "web"), ("shown", "android"), ("delivered", "iphone"),
                    ("read", "iphone"), ("read", "watch")]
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
                         ("example: 6 messages waited for you", "/i/example/chat?id=web-example", "web-example"))
        self.assertEqual(event["body"], "example [report]:\n- 0.md\n- 1.md\n- 3.md\n- 4.md\n- 5.md\n- 6.md")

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
        self.enterContext(mock.patch("supervisor.channel.can_alert", return_value=""))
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

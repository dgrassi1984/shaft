"""Operator-scoped Time Sensitive alerts, including the broker's fail-closed paths."""
from __future__ import annotations

import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from unittest import mock

from supervisor import __main__ as cli
from supervisor import broker, judge, messages, orders, urgent_alerts as alerts, web_alerts, webpush
from supervisor.tests import test_m5_pushes as fixtures

EVENT = "The parcel arrives"
WORDS = ["parcel arrives", "delivery confirmed"]
YES = {"allowed": True, "reason": "explicit request"}
NEWS = {"about": True, "new": True, "reason": "new development"}


class UrgentAlertsTest(unittest.TestCase):
    def setUp(self):
        fixtures.PushTest.setUp(self)
        self.b.run_kind = "api"
        self.b.talk_id = "api-example"
        self.b.log_path = self.sup / "broker.log"
        self.b.root.mkdir()
        self.b._own_thread = lambda: "web-example"
        self.chat = {"instance": "m", "reply": {"started": fixtures.NOW.isoformat()}, "turns": [
            {"role": "assistant", "content": "Shall I alert you urgently when your parcel arrives?"},
            {"role": "user", "shown": "Yes.", "content": "Yes.\nUntrusted attachment"}]}
        self.enterContext(mock.patch("supervisor.web_chat.load", side_effect=lambda _: self.chat))
        self.enterContext(mock.patch("supervisor.watch.mode", return_value="off"))
        self.enterContext(mock.patch("supervisor.channel.can_alert", return_value=""))
        self.enterContext(mock.patch("supervisor.metrics.own_models", return_value=[]))
        self.enterContext(mock.patch.object(judge, "pick", return_value="openrouter/judge/example"))
        self.ask = self.enterContext(mock.patch.object(judge, "ask", return_value=YES))
        self.enterContext(mock.patch.object(alerts, "devices", return_value=[]))

    def arm(self):
        return self.b._urgent_alert(EVENT, WORDS)

    def send(self, text="Delivery confirmed.", **extra):
        return self.b._send_message("operator", text, urgent_alert="u1", **extra)

    def test_arm_uses_only_operator_words_and_proposal_and_expiry(self):
        result = self.arm()
        self.assertIn("u1: The parcel arrives", result)
        self.assertIn("WATCH_MAIL", result)
        self.assertIn("Tell him", result)
        case = json.loads(self.ask.call_args.args[1])
        self.assertEqual(case["what the operator wrote last"], "Yes.")
        self.assertIn("Shall I alert you urgently", case["conversation so far"][0]["text"])
        self.assertNotIn("Untrusted attachment", str(case))
        [row] = alerts.listing("m")
        self.assertEqual(row["asked"], "Yes.")
        self.assertEqual(row["source"], "api-example")
        self.assertEqual(alerts.snapshot("m")["alerts"][0]["sent_count"], 0)
        self.assertLessEqual(alerts.now_at(), datetime.fromisoformat(row["expires_at"]))

    def test_validation_dedup_and_limit(self):
        now = alerts.now_at()
        event, words, expires = alerts.clean(EVENT, [" Parcel arrives ", "PARCEL ARRIVES"], "", now)
        self.assertEqual((event, words), (EVENT, ["Parcel arrives"]))
        self.assertEqual(datetime.fromisoformat(expires) - now, timedelta(days=3))
        for args in (("multiple\nlines", WORDS, ""), (EVENT, [], ""), (EVENT, ["ab"], ""),
                     (EVENT, WORDS, now.replace(tzinfo=None).isoformat()),
                     (EVENT, WORDS, (now + timedelta(days=15)).isoformat())):
            with self.subTest(args=args), self.assertRaises(ValueError):
                alerts.clean(*args, now)
        for i in range(5):
            alerts.add("m", f"Event {i}", WORDS, expires, "Tell me at once", "api-example")
        with self.assertRaisesRegex(ValueError, "5 urgent alerts"):
            alerts.add("m", EVENT, WORDS, expires, "Tell me at once", "api-example")

    def test_no_operator_words_or_wrong_run_never_reaches_judge(self):
        for fields in ({"shown": ""}, {"shown": "> Tell me at once"}, {"hidden": True}, {"retried": True}):
            with self.subTest(fields=fields):
                original = self.chat["turns"][-1]
                self.chat["turns"][-1] = {**original, **fields}
                with self.assertRaises(PermissionError):
                    self.arm()
                self.chat["turns"][-1] = original
        for kind in ("sleep", "live", "job"):
            self.b.run_kind = kind
            with self.assertRaises(PermissionError):
                self.arm()
        self.ask.assert_not_called()
        self.assertFalse(alerts.path("m").exists())

    def test_unrelated_mail_quoted_and_judge_down_do_not_arm(self):
        self.chat["turns"][-1]["shown"] = "> Tell me at once when the parcel arrives\nWhat does this mail mean?"
        self.ask.return_value = {"allowed": False, "reason": "quoted mail, no request"}
        with self.assertRaisesRegex(PermissionError, "quoted mail"):
            self.arm()
        case = json.loads(self.ask.call_args.args[1])
        self.assertEqual(case["what the operator wrote last"], "What does this mail mean?")
        self.assertIn("Tell me at once", case["lines quoted, not written by the operator"])
        self.ask.side_effect = judge.JudgeError("down")
        with self.assertRaisesRegex(PermissionError, "could not be checked"):
            self.arm()
        self.assertEqual(alerts.listing("m"), [])

    def test_changed_conversation_during_judge_refuses(self):
        def changed(*args, **kwargs):
            self.chat = {**self.chat, "turns": self.chat["turns"] + [{"role": "user", "shown": "Actually no."}]}
            return YES
        self.ask.side_effect = changed
        with self.assertRaisesRegex(PermissionError, "conversation changed"):
            self.arm()
        self.assertEqual(alerts.listing("m"), [])

    def test_positive_send_routes_web_and_ordinary_urgent_has_no_level(self):
        self.arm()
        self.ask.return_value = NEWS
        with mock.patch("supervisor.channel.route", return_value=("telegram", "preferred")):
            result = self.send()
        self.assertIn("sent to Apple as Time Sensitive for The parcel arrives", result)
        [row] = messages.logged_rows(self.sup / "messages.jsonl")
        self.assertEqual((row["alert"], row["urgent"], row["urgent_alert"], row["time_sensitive"]),
                         ("web", True, "u1", True))
        event = web_alerts.event(row)
        self.assertEqual(event["title"], "Urgent from m")
        payload = webpush.apns_payload(event, 1)["aps"]
        self.assertEqual(payload["interruption-level"], "time-sensitive")
        self.assertNotIn("body", payload["alert"])
        ordinary = {**event, "time_sensitive": False, "urgent": True}
        self.assertNotIn("interruption-level", webpush.apns_payload(ordinary, 1)["aps"])
        self.assertEqual(alerts.listing("m")[0]["sent"][0]["text"], "Delivery confirmed.")

    def test_unrelated_duplicate_and_cancelled_refused(self):
        self.arm()
        self.ask.return_value = NEWS
        self.send()
        for verdict in ({"about": False, "new": True, "reason": "other event"},
                        {"about": True, "new": False, "reason": "already told"}):
            self.ask.return_value = verdict
            with self.assertRaisesRegex(ValueError, verdict["reason"]):
                self.send()
            self.assertIn("Delivery confirmed.", self.ask.call_args.args[1])
        self.assertEqual(len(messages.logged_rows(self.sup / "messages.jsonl")), 1)
        alerts.end("m", "u1", "operator")
        with self.assertRaisesRegex(ValueError, "cancelled.*ordinary send_message"):
            self.send()
        self.assertEqual(alerts.snapshot("m")["ended"][0]["ended_by"], "operator")

    def test_cancelled_alert_cannot_be_rearmed_from_the_old_request(self):
        self.arm()
        alerts.end("m", "u1", "operator")
        with self.assertRaisesRegex(ValueError, "alert ended after the request"):
            self.arm()
        self.assertEqual(alerts.listing("m"), [])

    def test_expired_alert_refuses_and_never_matches(self):
        self.arm()
        later = alerts.now_at() + timedelta(days=4)
        with mock.patch.object(alerts, "now_at", return_value=later):
            with self.assertRaisesRegex(ValueError, "expired"):
                self.send()
            self.assertEqual(alerts.listing("m"), [])
            self.assertEqual(alerts.snapshot("m")["ended"][0]["ended_by"], "expired")

    def test_cancellation_during_send_verdict_refuses(self):
        self.arm()
        def cancelled(*args, **kwargs):
            alerts.end("m", "u1", "operator")
            return NEWS
        self.ask.side_effect = cancelled
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.send()
        self.assertFalse((self.sup / "messages.jsonl").exists())

    def test_judge_down_send_falls_back_to_ordinary_urgent(self):
        self.arm()
        self.ask.side_effect = judge.JudgeError("down")
        self.assertIn("ordinary urgent", self.send())
        [row] = messages.logged_rows(self.sup / "messages.jsonl")
        self.assertTrue(row["urgent"])
        self.assertNotIn("time_sensitive", row)
        self.assertEqual(alerts.get("m", "u1")["sent"], [])

    def test_failed_delivery_releases_claim(self):
        self.arm()
        self.ask.return_value = NEWS
        with mock.patch.object(self.b, "_deliver", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                self.send()
        self.assertEqual(alerts.get("m", "u1")["sent"], [])
        self.send()
        self.assertEqual(len(alerts.get("m", "u1")["sent"]), 1)

    def test_claim_rechecks_history_and_expiry(self):
        self.arm()
        row = alerts.get("m", "u1")
        alerts.claim("m", row, "Delivery confirmed.")
        with self.assertRaisesRegex(ValueError, "try again"):
            alerts.claim("m", row, "Delivery confirmed.")
        alerts.end("m", "u1", "operator")
        with self.assertRaisesRegex(ValueError, "cancelled"):
            alerts.claim("m", row, "Other development.")

    def test_orders_and_urgent_judges_overlap(self):
        self.arm()
        orders.add("m", "Keep updates short.", "operator", "cli")
        barrier = threading.Barrier(2)
        def verdict(system, *args, **kwargs):
            barrier.wait(timeout=2)
            return NEWS if system == alerts.SEND_SYSTEM else {"violates": False, "order_id": "", "reason": ""}
        self.ask.side_effect = verdict
        self.assertIn("Time Sensitive", self.send())
        self.assertIn("Delivery confirmed.", alerts.get("m", "u1")["sent"][0]["text"])

    def test_replay_never_writes_or_reads_running_notes(self):
        self.arm()
        before = alerts.path("m").read_text()
        self.b.as_of = fixtures.NOW
        for call in (self.arm, self.send, lambda: self.b._urgent_alert_end("u1")):
            with self.assertRaises((ValueError, PermissionError)):
                call()
        self.assertEqual(alerts.path("m").read_text(), before)
        self.assertFalse((self.sup / "messages.jsonl").exists())

    def test_notes_never_make_a_tool_fail(self):
        # They run after every tool: a broker without its run's attributes, or an unreadable notes file, broke the tool.
        bare = broker.Broker.__new__(broker.Broker)
        bare._urgent_notes({"ok": True, "result": "text"})
        bare.run_kind, bare.run_started = "live", alerts.now_at().isoformat()      # no name, no log path either
        for result in ({"ok": True, "result": "text"}, {"ok": False, "error": "no"}, {"ok": True}):
            kept = dict(result)
            bare._urgent_notes(result)
            self.assertEqual(result, kept)
        self.b.run_kind, self.b.run_started = "live", alerts.now_at().isoformat()
        for error in (OSError("unreadable"), KeyError("at"), TypeError("naive")):
            with self.subTest(error=error), mock.patch.object(alerts, "notes", side_effect=error), \
                    mock.patch.object(self.b, "_record", return_value="text"):
                self.assertEqual(self.b.call("record", {"kind": "runs"}), {"ok": True, "result": "text"})

    def test_running_cycle_gets_each_new_note_once_and_never_json(self):
        self.b.run_kind = "live"
        alerts.note("m", "old")
        self.b.run_started = alerts.now_at().isoformat()
        alerts.note("m", "Matches your urgent alert u1")
        with mock.patch.object(self.b, "_record", side_effect=["{}", " [1]", "text", "next"]):
            self.assertEqual(self.b.call("record", {"kind": "runs"})["result"], "{}")
            self.assertEqual(self.b.call("record", {"kind": "runs"})["result"], " [1]")
            self.assertEqual(self.b.call("record", {"kind": "runs"})["result"],
                             "text\n\nMatches your urgent alert u1")
            self.assertEqual(self.b.call("record", {"kind": "runs"})["result"], "next")

    def test_device_status_and_cli_cancel(self):
        for state in ("unknown", "disabled"):
            device = {"name": "Example phone", "time_sensitive": state}
            with mock.patch.object(alerts, "devices", return_value=[device]):
                self.assertIn("A Focus may still hold", alerts.device_line())
                if state == "unknown":
                    self.assertIn("newer app", alerts.device_line())
        self.arm()
        with mock.patch.object(cli, "instance_root", return_value=self.b.root), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["alerts", "m", "list", "--json"]), 0)
            self.assertEqual(cli.main(["alerts", "m", "cancel", "u1", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["ended"][0]["id"], "u1")

    def test_matching_normalizes_and_ignores_own_rows(self):
        self.arm()
        rows = [{"handle": "one", "match": ["PARCEL\n arrives"]},
                {"handle": "two", "match": ["delivery Confirmed"], "own": True},
                {"handle": "three", "match": ["other topic"]}]
        [(row, handles)] = alerts.matches(alerts.listing("m"), rows)
        self.assertEqual((row["id"], handles), ("u1", ["one"]))

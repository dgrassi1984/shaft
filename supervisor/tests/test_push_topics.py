"""#105: three or four pushes on one meeting within hours."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from supervisor import broker, core, messages, pushes, web_alerts, webpush


class PushTopicTest(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(TemporaryDirectory()))
        self.sup = project / ".supervisor"
        self.at = datetime(2026, 10, 28, 12)
        for module in (broker, pushes):
            clock = self.enterContext(mock.patch.object(module, "datetime", wraps=datetime))
            clock.now.side_effect = lambda: self.at
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(messages, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(broker, "OPERATOR_DAILY_LIMIT", 0))
        self.enterContext(mock.patch.object(broker, "notify"))
        self.enterContext(mock.patch.object(broker.Broker, "_check_orders", return_value=(None, "")))
        self.enterContext(mock.patch.object(broker.Broker, "_answer_comments"))
        self.enterContext(mock.patch("supervisor.channel.route", return_value=("web", "test")))
        self.enterContext(mock.patch("supervisor.runner.open_conversations", return_value={}))
        self.enterContext(mock.patch("supervisor.web_chat.watchers", return_value=set()))
        self.enterContext(mock.patch.object(webpush, "can_wake", return_value=True))
        self.notify = self.enterContext(mock.patch.object(webpush, "notify", return_value=["phone"]))
        for key, value in (("PUSH_HOLD", 1), ("PUSH_BUDGET", 6), ("QUIET_HOURS", (22, 7)),
                           ("DIGEST_AT", 7 * 60 + 15), ("PUSH_TOPIC_HOURS", 4)):
            self.enterContext(mock.patch.object(pushes, key, value))
        self.b = broker.Broker("example", project, {}, project / "broker.log", root=project)
        web_alerts._write_cursor(0)

    def send(self, text, topic, **kwargs):
        response = self.b.call("send_message", {"to": "operator", "text": text, "topic": topic, **kwargs})
        self.assertTrue(response["ok"], response)
        return response["result"]

    def test_three_messages_are_in_the_inbox_and_updates_share_a_digest_topic(self):
        self.send("Prep", "meeting")
        self.assertEqual(web_alerts.forward_new(), 1)
        self.at += timedelta(hours=1)
        result = self.send("New agenda", "meeting")
        self.assertIn("delivered to the operator's inbox; no notification: you notified on topic meeting at 12:00",
                      result)
        self.at += timedelta(hours=1)
        self.send("New room", "meeting")
        self.assertEqual(web_alerts.forward_new(), 0)
        self.assertEqual([call.args[0]["body"] for call in self.notify.call_args_list], ["Prep"])
        rows = pushes.records(self.sup)
        self.assertEqual([(r["topic"], r["text"]) for r in rows],
                         [("meeting", "Prep"), ("meeting", "New agenda"), ("meeting", "New room")])
        inbox = self.sup / "operator-inbox"
        self.assertEqual([(inbox / r["file"]).read_text().split("\n\n", 1)[1].strip() for r in rows],
                         ["Prep", "New agenda", "New room"])
        self.at = datetime(2026, 10, 29, 7, 15)
        self.assertEqual(web_alerts.forward_new(), 1)
        self.assertEqual(self.notify.call_args.args[0]["body"], "example [meeting]:\n- New agenda\n- New room")

    def test_other_topic_urgent_and_expired_window_push(self):
        self.send("Prep", "meeting")
        self.at += timedelta(minutes=1)
        self.send("Other topic", "task")
        self.at += timedelta(minutes=1)
        self.send("Starts now", "meeting", urgent=True)
        self.at += timedelta(hours=4, minutes=1)
        self.send("Follow-up", "meeting")
        self.assertEqual(web_alerts.forward_new(), 4)
        self.assertEqual([call.args[0]["body"] for call in self.notify.call_args_list],
                         ["Prep", "Other topic", "Starts now", "Follow-up"])

    def test_topic_holds_with_general_hold_off_and_is_scoped_to_sender(self):
        with mock.patch.object(pushes, "PUSH_HOLD", 0):
            self.send("Prep", "meeting")
            self.assertEqual(web_alerts.forward_new(), 1)
            self.at += timedelta(minutes=1)
            self.send("New room", "meeting")
            self.b.name = "other"
            self.send("Other sender", "meeting")
        self.assertEqual(web_alerts.forward_new(), 1)
        self.assertEqual([call.args[0]["body"] for call in self.notify.call_args_list], ["Prep", "Other sender"])

    def test_quiet_hours_hold_does_not_start_the_topic_window(self):
        self.at = datetime(2026, 10, 28, 6)
        self.send("Quiet update", "meeting")
        self.assertEqual(web_alerts.forward_new(), 0)
        self.at += timedelta(hours=1)
        self.send("Morning update", "meeting")
        self.assertEqual(web_alerts.forward_new(), 1)
        self.assertEqual(self.notify.call_args.args[0]["body"], "Morning update")

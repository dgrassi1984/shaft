"""Supervisor-created threads can close without a tailnet login."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from supervisor import core, event_threads, feedback, messages, reminder_threads, web_chat


NAME = "example"
NOW = datetime(2026, 12, 4, 9, tzinfo=timezone.utc)


class TailnetUserNoneTest(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module in (core, web_chat):
            self.enterContext(mock.patch.object(module, "SUP_DIR", state))
        self.enterContext(mock.patch.object(feedback, "FILE", state / "feedback.jsonl"))
        self.history = self.enterContext(mock.patch.object(messages, "shared", return_value=[]))
        self.post = self.enterContext(mock.patch.object(web_chat, "_post", return_value=(
            403, {"error": {"message": "tailnet user (none) is not allowed", "type": "permission_error"}}
        )))

    def open_event(self):
        entry = {"title": "Review", "start": NOW.isoformat(), "end": (NOW + timedelta(hours=1)).isoformat()}
        event_threads._open(NAME, entry, NOW)
        return entry

    def test_tailnet_user_none_can_end_an_event_thread(self):
        cid = self.open_event()["cid"]
        self.assertEqual(web_chat.load(cid)["login"], "")
        self.assertEqual(web_chat.end(cid), "archived")
        self.assertEqual(web_chat.load(cid)["state"], "ended")
        self.post.assert_not_called()

    def test_tailnet_user_none_event_thread_closes_after_keep_hours(self):
        entry = self.open_event()
        close_at = datetime.fromisoformat(entry["end"]) + timedelta(hours=event_threads.KEEP_H)
        event_threads._tidy(NAME, entry, close_at)
        self.assertTrue(entry["closed"])
        self.assertEqual(web_chat.load(entry["cid"])["state"], "ended")
        self.post.assert_not_called()

    def test_tailnet_user_none_reminder_thread_closes_after_keep_hours(self):
        entry = reminder_threads._open(NAME, {"id": "r-20261204-00000001", "title": "Review", "source": None}, NOW)
        row = {"status": "done", "completed_at": NOW.isoformat()}
        close_at = NOW + timedelta(hours=reminder_threads.KEEP_H)
        reminder_threads._tidy(NAME, entry, row, close_at)
        self.assertTrue(entry["closed"])
        self.assertEqual(web_chat.load(entry["cid"])["state"], "ended")
        self.post.assert_not_called()

    def test_tailnet_user_none_can_clear_a_thread_with_a_background_message(self):
        cid = self.open_event()["cid"]
        self.history.return_value = [{
            "from": "operator", "to": NAME, "thread": cid, "via": messages.BACKGROUND,
            "settled": True, "file": "notice.md", "ts": web_chat.load(cid)["created"], "text": "Review starts now.",
        }]
        web_chat.clear(NAME, cid)
        self.assertEqual([item["type"] for item in web_chat.feed(NAME, cid)["items"]], ["cleared"])
        self.assertEqual(web_chat.load(cid)["state"], "idle")
        self.post.assert_not_called()

    def test_tailnet_permission_error_is_preserved_when_a_thread_has_a_login(self):
        chat = web_chat.new_thread(NAME, "operator@example.com")
        with self.assertRaisesRegex(web_chat.Refused, r"tailnet user \(none\) is not allowed"):
            web_chat.end(chat["id"])
        self.post.assert_called_once_with(chat, "end", {"model": NAME})
        self.assertEqual(web_chat.load(chat["id"])["state"], "idle")

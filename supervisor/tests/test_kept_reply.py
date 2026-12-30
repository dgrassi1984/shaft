"""What a process kept between replies starts each one with (broker.Broker.new_reply)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import broker


class NewReplyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.broker = broker.Broker("wisp", root, {}, root / "broker.log", root=root, network=False)

    def test_the_handoffs_of_one_reply_do_not_use_up_the_next_ones(self):
        """Bug guarded: two coding handoffs in one reply left none for the rest of the conversation."""
        b = self.broker
        done = {"applied": True, "model": "m", "usd": 0.0, "files": [], "summary": "done"}
        with mock.patch("supervisor.coder.delegate", side_effect=lambda *a: dict(done)):
            for _ in range(broker.MAX_HANDOFFS_PER_RUN):
                b._delegate_coding("write the parser for the notes")
            with self.assertRaisesRegex(RuntimeError, "coding handoffs"):
                b._delegate_coding("write the parser for the notes")
            b.new_reply()
            b._delegate_coding("write the parser for the notes")
        self.assertEqual(len(b.handoffs), broker.MAX_HANDOFFS_PER_RUN + 1)   # each settle reads its own tail of it

    def test_nothing_an_earlier_reply_read_or_used_is_left(self):
        """Bugs guarded: a reply could write into a thread only an earlier one had read, and a long spoken conversation
        shared one reply's tool limits."""
        b = self.broker
        b.thread_reads["t1"] = (3, "mark")
        b.counts["mail_read"] = 30
        for opened in (b.mail_opened, b.drive_opened, b.gchat_opened, b.messenger_opened):
            opened.add("x")
        b.browser_reads["tab"] = {}
        b.google_accounts["home"] = object()
        b.google_tokens["KEY"] = ("token", 1.0)
        b.drive_members["home"], b.drive_domains["home"] = {"d"}, "example.com"
        b.calls = b.threads_opened = b._action_cards = 5
        b.mail_bytes = b.drive_bytes = b.gchat_bytes = b.messenger_bytes = 9
        turn = b.turn
        b.new_reply()
        self.assertFalse(any((b.thread_reads, b.browser_reads, b.counts, b.mail_opened, b.drive_opened, b.gchat_opened,
                              b.messenger_opened, b.google_accounts, b.google_tokens, b.drive_members, b.drive_domains,
                              b.calls, b.threads_opened, b._action_cards, b.mail_bytes, b.drive_bytes, b.gchat_bytes,
                              b.messenger_bytes)))
        self.assertNotEqual(b.turn, turn)

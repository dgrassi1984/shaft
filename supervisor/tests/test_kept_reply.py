"""What a process kept between replies starts each one with (broker.Broker.new_reply)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import broker, core, runner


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


class AccessTest(unittest.TestCase):
    """What a broker, and the sandbox made from it, keep of the operator's settings for as long as they live."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "work"
        self.folder.mkdir()
        self.secrets = {"EXAMPLE_KEY": "one"}
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.root / "sup"))
        self.enterContext(mock.patch.object(core, "check_shared_folder", side_effect=Path))
        self.enterContext(mock.patch.object(runner, "secrets_env", lambda: dict(self.secrets)))

    def started(self):
        return broker.Broker("wisp", self.root, dict(self.secrets), self.root / "broker.log", root=self.root,
                             share=True, network=False)

    def test_the_broker_says_what_it_really_started_with(self):
        """Bug guarded (review): the access was read before a launch that can wait minutes for the local model. Shared in
        that wait and taken back later, a folder was the broker's while the comparison saw no change."""
        shared = [{"label": "work", "path": str(self.folder)}]
        core._update_tool_settings("wisp", shared=shared, off=["trial"])
        b = self.started()
        self.assertEqual((b.disabled, list(b.shared)), ({"trial"}, ["work"]))
        self.assertEqual(b.access, runner._access("wisp"))
        for change in ({"shared": None}, {"off": None}):
            core._update_tool_settings("wisp", **change)
            self.assertNotEqual(b.access, runner._access("wisp"), change)
            core._update_tool_settings("wisp", shared=shared, off=["trial"])
        self.secrets.clear()
        self.assertNotEqual(b.access, runner._access("wisp"))

    def test_nothing_starts_on_settings_that_cannot_be_read(self):
        """Bug guarded: they read as empty, and the agent started with every tool switched on."""
        core._update_tool_settings("wisp", off=["trial"])
        path = core.SUP_DIR / "tools" / "wisp.json"
        for broken in ("{", "[]"):
            path.write_text(broken)
            with self.subTest(broken), self.assertRaisesRegex(ValueError, "tool settings"):
                self.started()
        with mock.patch.object(runner, "instance_config", return_value={}), \
                self.assertRaisesRegex(runner.RunRefused, "tool settings"):
            runner._launch("wisp", self.root, "api", [], None, {})
        path.unlink()
        self.assertEqual(self.started().disabled, set())

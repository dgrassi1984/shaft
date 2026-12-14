"""Labels chosen for the mail watch (core.mail_watch, `shaft mail <name> watch`): the instance may read the whole
mailbox and still be told only about new mail under the labels the operator chose. Choosing narrows the watch and
never the reads, and nothing widens it: a chosen label the grants no longer cover is not watched, and its account is
not watched under its grants instead. Against test_watch's leaky FakeGoogle, whose history ignores labelId."""
from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from supervisor import __main__ as cli, app_api, core, setup, web_config
from supervisor.tests.test_web_google_access import ACCESS
from supervisor.tests.test_watch import OTHER, TAG, WatchCase


class ChosenLabelsTest(WatchCase):
    def setUp(self):
        super().setUp()
        core.set_mail_grants("wisp", [{"account": "work", "label": "*"}])   # the whole mailbox
        self.config(WATCH_MAIL="inbox")

    def test_whole_mailbox_read_and_one_label_watched_mentions_only_that_label(self):
        """Guards the feature: with the whole mailbox granted and Other chosen, an INBOX-only thread is not news."""
        core.set_mail_watch("wisp", [{"account": "work", "label": "Other"}])
        self.run_pass(0)
        self.g.add("m1", "aaa111", ["INBOX"], "Eve <eve@example.com>", "Inbox only")
        self.g.add("m2", "bbb222", [OTHER, "INBOX"], "Bob <bob@example.com>", "Under Other")
        self.run_pass(1)
        [msg] = self.inbox()
        self.assertIn("work/bbb222", msg)
        self.assertNotIn("aaa111", msg)
        lids = {c.get("labelId") for c in self.g.calls("gmail", "history")}
        self.assertEqual(lids, {OTHER})                   # never the whole mailbox's unfiltered history

    def test_without_chosen_labels_the_whole_mailbox_is_watched_as_before(self):
        self.run_pass(0)
        self.g.add("m1", "aaa111", ["INBOX"], "Eve <eve@example.com>", "Inbox only")
        self.run_pass(1)
        [msg] = self.inbox()
        self.assertIn("work/aaa111", msg)

    def test_a_chosen_label_it_cannot_read_is_not_watched_and_nothing_widens(self):
        """Guards the no-widening rule: Other chosen, then the grant narrowed to AssistantAccess. Other is not watched
        and the account is not watched under AssistantAccess either: the operator chose Other alone."""
        core.set_mail_watch("wisp", [{"account": "work", "label": "Other"}])
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.run_pass(0)
        self.g.add("m1", "aaa111", [OTHER], "Bob <bob@example.com>", "Under Other")
        self.g.add("m2", "bbb222", [TAG], "Ann <ann@example.com>", "Under AssistantAccess")
        self.run_pass(1)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.g.calls("gmail", "history"), [])
        self.assertIn("chosen to watch but not readable", self.logged())

    def test_unwatching_the_account_watches_every_label_it_reads_again(self):
        core.set_mail_watch("wisp", [{"account": "work", "label": "Other"}])
        self.assertEqual(cli.cmd_mail("wisp", "unwatch", "work", None), 0)
        self.assertEqual(core.mail_watch("wisp"), [])


class WatchVerbTest(WatchCase):
    def cli(self, *args) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(core, "secrets_env", return_value={"GMAIL_WORK_CLIENT_ID": "cid",
                                                                     "GMAIL_WORK_CLIENT_SECRET": "csecret"}):
            code = cli.cmd_mail("wisp", *args)
        return code, out.getvalue() + err.getvalue()

    def test_watch_takes_only_a_label_it_reads(self):
        code, said = self.cli("watch", "work", "Other")          # granted: AssistantAccess only
        self.assertEqual(code, 1)
        self.assertIn("cannot read work/Other", said)
        self.assertEqual(core.mail_watch("wisp"), [])
        code, said = self.cli("watch", "work", "AssistantAccess")
        self.assertEqual(code, 0, said)
        self.assertEqual(core.mail_watch("wisp"), [{"account": "work", "label": "AssistantAccess"}])
        self.assertIn("mail watch, on those accounts: only work/AssistantAccess", said)

    def test_whole_mailbox_lets_any_existing_label_be_watched_but_not_star_or_a_missing_one(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": "*"}])
        self.assertEqual(self.cli("watch", "work", "*")[0], 2)
        code, said = self.cli("watch", "work", "Nope")
        self.assertEqual(code, 2)
        self.assertIn("not watched", said)
        self.assertEqual(self.cli("watch", "work", "Other")[0], 0)
        self.assertEqual(self.cli("unwatch", "work", "Other")[0], 0)
        self.assertEqual(core.mail_watch("wisp"), [])
        self.assertEqual(self.cli("unwatch", "work", "Other")[0], 1)

    def test_off_clears_the_chosen_labels_with_the_grants(self):
        core.set_mail_watch("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.assertEqual(self.cli("off", None, None)[0], 0)
        self.assertEqual((core.mail_grants("wisp"), core.mail_watch("wisp")), ([], []))

    def test_the_shaft_mail_command_line_reaches_watch_and_unwatch(self):
        """Guards the bug where `shaft mail <n> watch|unwatch` exited 2 at the dispatch's action list before reaching
        cmd_mail, so the app API and web (which run the CLI) answered 409 for every watch change."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch.object(core, "secrets_env", return_value={"GMAIL_WORK_CLIENT_ID": "cid",
                                                                     "GMAIL_WORK_CLIENT_SECRET": "csecret"}):
            self.assertEqual(cli.main(["mail", "wisp", "watch", "work", "AssistantAccess"]), 0, out.getvalue())
            self.assertEqual(core.mail_watch("wisp"), [{"account": "work", "label": "AssistantAccess"}])
            self.assertEqual(cli.main(["mail", "wisp", "unwatch", "work"]), 0, out.getvalue())
        self.assertEqual(core.mail_watch("wisp"), [])

    def test_a_watch_added_from_a_stale_read_keeps_the_other_devices_label(self):
        """Guards the lost update: the new row is added to the list read under the tools file's lock, not to the one
        read before it."""
        core.set_mail_grants("wisp", [{"account": "work", "label": "*"}])
        core.set_mail_watch("wisp", [{"account": "work", "label": "Other"}])   # another device, meanwhile
        with mock.patch.object(core, "mail_watch", return_value=[]):
            self.assertEqual(self.cli("watch", "work", "AssistantAccess")[0], 0)
        self.assertEqual(core.mail_watch("wisp"), [{"account": "work", "label": "Other"},
                                                   {"account": "work", "label": "AssistantAccess"}])

    def test_an_unknown_action_is_refused_not_read_as_a_revoke(self):
        code, said = self.cli("revok", "work", "AssistantAccess")
        self.assertEqual(code, 2)
        self.assertEqual(core.mail_grants("wisp"), [{"account": "work", "label": "AssistantAccess"}])


class AccessShapeTest(WatchCase):
    def test_app_api_maps_mail_watch_to_the_verb(self):
        args = app_api._access_args
        self.assertEqual(args("wisp", {"grant": "mail_watch", "action": "grant", "alias": "work", "what": "Other"}),
                         [["mail", "wisp", "watch", "work", "Other"]])
        self.assertEqual(args("wisp", {"grant": "mail_watch", "action": "revoke", "alias": "work", "what": "Other"}),
                         [["mail", "wisp", "unwatch", "work", "Other"]])
        self.assertEqual(args("wisp", {"grant": "mail_watch", "action": "revoke", "alias": "work"}),
                         [["mail", "wisp", "unwatch", "work"]])
        for bad in ({"grant": "mail_watch", "action": "grant", "alias": "work"},
                    {"grant": "mail_watch", "action": "grant", "alias": "work", "what": "*"},
                    {"grant": "mail_watch", "action": "grant", "alias": "work", "what": "X", "all": True}):
            with self.assertRaises(app_api.Refusal):
                args("wisp", bad)

    def test_the_instance_is_told_which_labels_its_watch_covers(self):
        core.set_mail_watch("wisp", [{"account": "work", "label": "AssistantAccess"}])
        a = {"folders": [], "browser": {"installed": None, "run": False}, "web_search": False,
             "mail": [{"account": "work", "label": "*", "all": True, "draft": False}],
             "mail_watch": core.mail_watch("wisp"), "calendar": [], "drive": [], "chat": [], "messengers": [],
             "browser_tabs": {"on": False}, "shortcuts": [], "telegram": False}
        lines = setup._granted(a)
        self.assertIn("the mail watch on work tells you only about new mail under AssistantAccess", "\n".join(lines))



class WebWatchTest(unittest.TestCase):
    def test_the_access_page_shows_the_watched_labels_under_mail_and_posts_the_verb(self):
        a = dict(ACCESS, mail=[{"account": "work", "label": "*"}], mail_watch=[{"account": "work", "label": "Clients"}])
        block = str(web_config.access_page("wisp", a)).split('id="access-mail-work"')[1].split('id="access-calendar')[0]
        self.assertIn("new mail under these labels only", block)
        self.assertIn("<li>Clients", block)
        self.assertIn('name="op" value="unwatch"', block)
        self.assertIn('name="op" value="watch"', block)
        self.assertIn("Watch every label", block)
        self.assertIn("It is the last one chosen", block)
        a = dict(ACCESS, mail=[{"account": "work", "label": "*"}], mail_watch=[])
        block = str(web_config.access_page("wisp", a)).split('id="access-mail-work"')[1].split('id="access-calendar')[0]
        self.assertIn("new mail under every label it reads", block)
        self.assertNotIn("Watch every label", block)
        with mock.patch.object(web_config, "_ran", return_value=(200, "ok")) as ran:
            web_config.run("mail", "wisp", {"op": "watch", "alias": "work", "what": "Clients"})
            web_config.run("mail", "wisp", {"op": "unwatch", "alias": "work", "what": ""})
        self.assertEqual([c.args[0] for c in ran.call_args_list],
                         [["mail", "wisp", "watch", "work", "Clients"], ["mail", "wisp", "unwatch", "work"]])
        for bad in ({"op": "watch", "alias": "work", "what": ""}, {"op": "watch", "alias": "work", "what": "*"}):
            with self.assertRaises(web_config.Refused):
                web_config.run("mail", "wisp", bad)

if __name__ == "__main__":
    unittest.main()

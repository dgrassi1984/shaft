"""The whole-mailbox mail grant (label "*", mail.ALL): the operator may let an instance read every thread of an account
instead of one label's. Drafts, trash and spam stay hidden; "*" is never sent to Gmail as a label, never put on a
draft, and a revoke holds from the next call — the same rules as a label grant, through the same per-thread check."""
from __future__ import annotations

import unittest
from unittest import mock

from supervisor import app_api, broker, core, mail, setup
from supervisor.tests import test_mail as tm, test_watch as tw   # modules, so their own tests are not run again here

TAG, msg = tm.TAG, tm.msg


class WholeMailboxReadTest(tm.MailCase):
    grant = False

    def setUp(self):
        super().setUp()
        core.set_mail_grants("wisp", [{"account": "work", "label": mail.ALL}])

    def test_search_has_no_label_filter_and_finds_untagged_threads(self):
        out = self.ok(self.broker(), "mail_search", {"query": "anything"})
        for tid in ("aaa111", "bbb222", "ccc333", "ddd444", "eee555"):
            self.assertIn(f"work/{tid}", out)
        self.assertTrue(self.gmail.lists())
        self.assertTrue(all("labelIds" not in p for p in self.gmail.lists()), self.gmail.lists())   # "*" never sent

    def test_read_untagged_thread_but_never_drafts_trash_or_spam(self):
        b = self.broker()
        out = self.ok(b, "mail_read", {"id": "work/bbb222"})
        self.assertIn("SECRET-UNTAGGED", out)
        self.assertIn("whole mailbox", out)
        out = self.ok(b, "mail_read", {"id": "work/ccc333"})
        for hidden in ("DRAFT-TEXT", "TRASH-TEXT", "SPAM-TEXT"):
            self.assertNotIn(hidden, out)
        out = self.ok(b, "mail_read", {"id": "work/ddd444"})
        self.assertIn("BINNED-REPLY", out)
        self.assertNotIn("TAG-ONLY-IN-TRASH", out)

    def test_a_thread_of_only_hidden_messages_is_not_visible(self):
        self.gmail.add("fff666", [msg("m20", "fff666", ["DRAFT"], 9, "me <operator@work.example>", "Draft only",
                                      text="ONLY-A-DRAFT")])
        b = self.broker()
        self.assertIn("not visible to you", self.refused(b, "mail_read", {"id": "work/fff666"}))
        self.assertNotIn("fff666", self.ok(b, "mail_search", {"query": "x"}))
        self.assertIsNone(mail.visible({"messages": []}, {mail.ALL}))

    def test_label_id_of_the_whole_mailbox_asks_gmail_nothing(self):
        before = len(self.gmail.requests)
        self.assertEqual(mail.label_id(object(), mail.ALL), mail.ALL)
        self.assertEqual(len(self.gmail.requests), before)

    def test_a_label_grant_beside_the_whole_mailbox_is_not_searched_twice(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"},
                                      {"account": "work", "label": mail.ALL}])
        out = self.ok(self.broker(), "mail_search", {"query": "notes"})
        self.assertIn("searched work/*", out)
        self.assertNotIn("work/AssistantAccess", out)
        self.assertEqual(len(self.gmail.lists()), 1)
        # Asked for the label grant by name, only that label is searched.
        out = self.ok(self.broker(), "mail_search", {"query": "notes", "account": "work/AssistantAccess"})
        self.assertIn("searched work/AssistantAccess", out)
        self.assertNotIn("bbb222", out)

    def test_revoke_holds_from_the_next_call(self):
        b = self.broker()
        self.ok(b, "mail_read", {"id": "work/bbb222"})
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.assertIn("not visible to you", self.refused(b, "mail_read", {"id": "work/bbb222"}))

    def test_the_tool_description_explains_the_star(self):
        spec = {s["function"]["name"]: s for s in self.broker().tool_specs()}["mail_search"]
        self.assertIn("work/*", spec["function"]["description"])
        self.assertIn("whole mailbox", spec["function"]["description"])

    def test_the_star_is_never_a_draft_label(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": mail.ALL, "draft": True},
                                      {"account": "work", "label": "AssistantAccess", "draft": True}])
        b = self.broker()
        self.assertEqual(b._draft_label_names("work"), ["AssistantAccess"])
        with self.assertRaises(PermissionError):
            b._draft_labels("work", [mail.ALL])

    def test_a_drafted_whole_mailbox_counts_every_visible_thread_as_drafted(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": mail.ALL, "draft": True}])
        alias, tid, labels, _ = self.broker()._mail_thread("work/bbb222")
        self.assertEqual((alias, tid, labels), ("work", "bbb222", [mail.ALL]))


class WholeMailboxHistoryTest(unittest.TestCase):
    def test_history_of_the_whole_mailbox_has_no_label_filter(self):
        calls = []

        def get(acct, path, **params):
            calls.append(params)
            return {"history": [], "historyId": "7"}

        with mock.patch.object(mail, "_get", get):
            mail.history(None, mail.ALL, "5")
            mail.history(None, TAG, "5")
        self.assertNotIn("labelId", calls[0])
        self.assertEqual(calls[0]["historyTypes"], ["messageAdded"])
        self.assertEqual(calls[1]["labelId"], TAG)
        self.assertEqual(calls[1]["historyTypes"], ["messageAdded", "labelAdded"])


class WholeMailboxWatchTest(tw.WatchCase):
    def test_new_mail_anywhere_is_news_but_not_the_operators_own_sent_mail(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": mail.ALL}])
        self.config(WATCH_MAIL="inbox")
        self.run_pass(0)
        self.g.add("m1", "aaa111", ["INBOX"], "Alice <alice@example.com>", "Untagged news")
        self.g.add("m2", "bbb222", ["SENT"], "the operator <operator@work.example>", "My own SENT-ONLY")
        self.g.add("m3", "ccc333", ["DRAFT"], "the operator <operator@work.example>", "A DRAFT-ONLY")
        self.run_pass(1)
        [note] = self.inbox()
        self.assertIn("work/aaa111", note)
        for absent in ("bbb222", "SENT-ONLY", "ccc333", "DRAFT-ONLY"):
            self.assertNotIn(absent, note)
        self.assertTrue(all("labelId" not in c for c in self.g.calls("gmail", "history")))


class WholeMailboxCliTest(tm.CliTest):
    def test_grant_draft_show_revoke_the_whole_mailbox(self):
        code, out = self.cli("wisp", "grant", "work", "*")
        self.assertEqual(code, 0, out)
        self.assertIn("work/* (whole mailbox)", out)
        self.assertEqual(core.mail_grants("wisp"), [{"account": "work", "label": "*"}])
        self.assertEqual(self.cli("wisp", "revoke", "work", "*")[0], 0)
        self.assertEqual(core.mail_grants("wisp"), [])


class WholeMailboxAccessTest(unittest.TestCase):
    def test_api_maps_all_to_the_star_label(self):
        args = app_api._access_args
        self.assertEqual(args("wisp", {"grant": "mail", "action": "grant", "alias": "work", "all": True}),
                         [["mail", "wisp", "grant", "work", "*"]])
        self.assertEqual(args("wisp", {"grant": "mail", "action": "grant", "alias": "work", "all": True,
                                       "writable": True}), [["mail", "wisp", "grant-draft", "work", "*"]])
        self.assertEqual(args("wisp", {"grant": "mail", "action": "revoke", "alias": "work", "all": True,
                                       "writable": True}), [["mail", "wisp", "revoke-draft", "work", "*"]])
        self.assertEqual(args("wisp", {"grant": "mail", "action": "revoke", "alias": "work", "all": True}),
                         [["mail", "wisp", "revoke", "work", "*"]])

    def test_api_refuses_both_neither_or_a_star_label(self):
        for bad in ({"grant": "mail", "action": "grant", "alias": "work"},
                    {"grant": "mail", "action": "grant", "alias": "work", "all": True, "what": "X"},
                    {"grant": "mail", "action": "grant", "alias": "work", "all": False},
                    {"grant": "mail", "action": "grant", "alias": "work", "what": "*"},
                    {"grant": "mail", "action": "grant", "alias": "work", "all": "yes"}):
            with self.subTest(bad=bad), self.assertRaises(app_api.Refusal) as e:
                app_api._access_args("wisp", bad)
            self.assertEqual(e.exception.response.status, 400)

    def test_access_and_the_opening_say_whole_mailbox(self):
        fake = {"shared": [], "tools_off": [], "mail": [{"account": "work", "label": "*", "draft": True},
                                                        {"account": "work", "label": "Assist"}],
                "mail_watch": [], "calendar": [], "gdrive": [], "docs": [], "gchat": [], "meetings": [], "claude_notes": False, "reminders": False,
                "event_threads": False, "event_threads_quiet": False, "location": False, "printing": False,
                "ask_first": {"on": False, "overreach": False}, "allowances": {"active": [], "log": []},
                "printers": [], "printers_problem": None, "remarkable": {"on": False, "paired": False},
                "apple_reminders": {"state": "ready", "all": False, "lists": []}, "messengers": [],
                "browser_tabs": {"on": False, "alone": False, "act": False, "never": [], "linked": []},
                "screen": {"on": False, "alone": False, "never": [], "linked": []},
                "shortcuts": [], "shortcuts_available": [], "shortcuts_problem": None, "google_accounts": {}}
        with mock.patch("supervisor.web_config.access", lambda n: fake), \
                mock.patch("supervisor.browser.version", lambda: None), \
                mock.patch.object(core, "secrets_env", lambda: {}):
            got = setup.access("wisp")
        self.assertEqual(got["mail"], [{"account": "work", "label": "*", "all": True, "draft": True},
                                       {"account": "work", "label": "Assist", "all": False, "draft": False}])
        lines = setup._granted(got)
        self.assertIn("their whole Gmail mailbox (work), where you may find, read, create and change drafts "
                      "for the operator to send", lines)
        self.assertIn("their Gmail label Assist (work)", lines)


if __name__ == "__main__":
    unittest.main()

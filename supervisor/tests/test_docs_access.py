"""Google Docs access through the CLI, app API, web picker and answer card."""
from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.parse
from contextlib import redirect_stdout
from html import escape
from unittest import mock

from supervisor import app_api, core, docs_card, gdoc_edit, google, outbox, questions, setup, web, web_config, web_google
from supervisor import __main__ as cli
from supervisor.tests.test_web_config import ACCESS
from supervisor.tests.test_web_local import LocalTest

ALIAS = "example"
ADDRESS = "example@example.com"
FILE = "example-document"
LINK = f"https://docs.google.com/document/d/{FILE}/edit"
GRANT = {"account": ALIAS, "file": FILE, "name": "Example <document>"}
PICK = f"/app/v1/google/{ALIAS}/documents"


class DocsAccessTest(LocalTest):
    def setUp(self):
        super().setUp()
        self.env = {"GMAIL_EXAMPLE_WEB_CLIENT_ID": "web-id", "GMAIL_EXAMPLE_WEB_CLIENT_SECRET": "web-secret"}
        self.saved = {"address": ADDRESS, "client": ALIAS, "scope": google.DRIVE_FILE, "refresh_token": "saved-token"}
        google._save_account(ALIAS, self.saved)
        self.enterContext(mock.patch.object(core, "secrets_env", return_value=self.env))
        self.enterContext(mock.patch.object(app_api, "_document_picks", {}))
        self.enterContext(mock.patch.object(web_google, "_pending", {}))
        self.enterContext(mock.patch.object(web, "url", return_value="https://shaft.test"))
        self.cookie = self.paired()

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["gdocs", *args, "--json"])
        return code, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_cli_grant_list_and_remove_without_login(self):
        with mock.patch.object(gdoc_edit, "check_file", return_value=GRANT["name"]) as check:
            self.assertEqual(self.cli("wisp", "grant", ALIAS, LINK),
                             (0, [{"ok": True, "granted": [GRANT], "refused": []}]))
        self.assertEqual(check.call_args.args[1], FILE)
        self.assertEqual(self.cli("wisp"), (0, [[GRANT]]))
        self.assertEqual(self.cli(), (0, [{"wisp": [GRANT]}]))
        core.change_gdocs_grants("wisp", lambda rows: rows + [{**GRANT, "file": "example-second"}])
        with mock.patch.object(core, "secrets_env", side_effect=AssertionError("removal needs no login")),                 mock.patch.object(google, "account", return_value=None):
            self.assertEqual(self.cli("wisp", "revoke", ALIAS, LINK), (0, [{"ok": True, "removed": [GRANT]}]))
            self.assertEqual(self.cli("wisp", "off")[0], 0)
        self.assertEqual(core.gdocs_grants("wisp"), [])
        log = (self.sup / "supervisor.log").read_text()
        self.assertIn(f"gdocs revoke {ALIAS}/{FILE}", log)
        self.assertNotIn(GRANT["name"], log)

    def test_cli_picker_emits_url_then_result(self):
        def pick(alias, env, *, open_url, announce):
            self.assertEqual((alias, env, announce), (ALIAS, self.env, False))
            open_url("https://example.com/picker")
            return [FILE, "example-refused"]

        def check(acct, file):
            if file != FILE:
                raise gdoc_edit.Refused("Example refusal")
            return GRANT["name"]

        with mock.patch.object(google, "pick_documents", side_effect=pick),                 mock.patch.object(gdoc_edit, "check_file", side_effect=check):
            self.assertEqual(self.cli("wisp", "pick", ALIAS), (0, [
                {"url": "https://example.com/picker"}, {"ok": True, "granted": [GRANT], "refused": ["Example refusal"]}]))
        with mock.patch.object(google, "pick_documents", side_effect=pick),                 mock.patch.object(gdoc_edit, "check_file", side_effect=gdoc_edit.Refused("Example refusal")):
            code, rows = self.cli("wisp", "pick", ALIAS)
        self.assertEqual(code, 1)
        self.assertEqual(set(rows[-1]), {"ok", "error"})
        self.assertFalse(rows[-1]["ok"])
        self.assertIn("Example refusal", rows[-1]["error"])

    def test_access_and_opening_text_include_docs(self):
        core.change_gdocs_grants("wisp", lambda _: [GRANT, {**GRANT, "file": "example-second"}])
        rows = core.gdocs_grants("wisp")
        self.assertEqual(web_config.access("wisp")["docs"], rows)
        self.assertEqual(self.get("/app/v1/access/wisp")["docs"], rows)
        self.assertIn("propose changes to 2 Google Docs, which the operator applies", setup.opening_text("wisp"))

    def test_app_picker_binds_pending_choice_to_instance(self):
        release = threading.Event()
        empty = {"state": "none", "granted": [], "refused": [], "error": None}

        def pick(alias, env, *, open_url, announce):
            self.assertEqual(alias, ALIAS)
            self.assertFalse(announce)
            open_url("https://example.com/picker")
            if not release.wait(2):
                raise AssertionError("picker was not released")
            return [FILE]

        def poll():
            return json.loads(self.local_api(PICK).body)

        self.error(self.api(PICK), 403, "local_only")
        self.assertEqual(poll(), empty)
        with mock.patch.object(google, "pick_documents", side_effect=pick) as picked,                 mock.patch.object(gdoc_edit, "check_file", return_value=GRANT["name"]),                 mock.patch.object(web, "_names", return_value=["wisp", "example"]):
            try:
                for _ in range(2):
                    response = self.local_api(PICK, "POST", data={"name": "wisp"})
                    self.assertEqual(response.status, 200, response.body)
                    self.assertEqual(json.loads(response.body), {"url": "https://example.com/picker"})
                self.assertEqual(poll(), {**empty, "state": "waiting"})
                self.error(self.local_api(PICK, "POST", data={"name": "example"}), 409, "refused")
                picked.assert_called_once()
            finally:
                release.set()
                thread = next((t for t in threading.enumerate() if t.name == f"google-documents-{ALIAS}"), None)
                if thread:
                    thread.join(2)
        self.assertEqual(poll(), {**empty, "state": "done", "granted": [GRANT]})
        self.assertEqual(core.gdocs_grants("wisp"), [GRANT])

    def test_app_picker_failure_before_url(self):
        with mock.patch.object(google, "pick_documents", side_effect=google.AccountError("Example refusal")):
            self.error(self.local_api(PICK, "POST", data={"name": "wisp"}), 409, "refused")
        self.assertEqual(json.loads(self.local_api(PICK).body),
                         {"state": "failed", "granted": [], "refused": [], "error": "Example refusal"})

    def test_web_picker_checks_browser_and_keeps_saved_account(self):
        path = f"/google/documents?alias={ALIAS}&name=wisp"
        self.assertEqual(self.req(path, cookie=self.cookie).status, 403)

        def start():
            response = self.req(path, cookie=self.cookie, headers={"sec-fetch-site": "same-origin"})
            self.assertEqual(response.status, 303, response.body)
            return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(response.headers["Location"]).query))

        def callback(state, cookie=None):
            path = "/google/callback?" + urllib.parse.urlencode({"state": state, "code": "example-code",
                                                               "picked_file_ids": FILE})
            return self.req(path, cookie=cookie or self.cookie)

        q = start()
        self.assertEqual(q["scope"], google.DRIVE_FILE)
        self.assertEqual(q["trigger_onepick"], "true")
        self.assertEqual(q["redirect_uri"], "https://shaft.test/google/callback")
        self.assertEqual(q["client_id"], "web-id")
        self.assertEqual(callback(q["state"], self.paired()).status, 403)
        self.assertEqual(callback(q["state"]).status, 403)

        q = start()
        with mock.patch.object(google, "_post_form", return_value={"access_token": "pick-token"}) as exchange,                 mock.patch.object(google, "_signed_in_as", return_value=ADDRESS) as signed,                 mock.patch.object(gdoc_edit, "check_file", return_value=GRANT["name"]):
            result = callback(q["state"])
        self.assertEqual(result.status, 303)
        self.assertIn("Granted+1+Google+Docs", result.headers["Location"])
        self.assertEqual(exchange.call_args.args[1]["redirect_uri"], q["redirect_uri"])
        signed.assert_called_once_with("pick-token", {google.DRIVE_FILE})
        self.assertEqual(google.account(ALIAS), self.saved)
        self.assertEqual(core.gdocs_grants("wisp"), [GRANT])
        self.assertEqual(callback(q["state"]).status, 403)

    def test_web_access_controls_and_remove_after_logout(self):
        a = dict(ACCESS, accounts=[ALIAS], google_accounts={ALIAS: self.saved}, docs=[GRANT])
        html = str(web_config.access_page("wisp", a))
        self.assertLess(html.index("access-gdrive-example"), html.index("access-docs-example"))
        self.assertIn('action="/google/documents"', html)
        self.assertIn(f'href="{LINK}"', html)
        self.assertIn("Example &lt;document&gt;", html)
        self.assertIn("1 Google Doc", web_config.account_summary(ALIAS, a))
        self.env.clear()
        html = str(web_config.access_page("wisp", a))
        self.assertIn("Create an OAuth client of type Web application", html)
        self.assertIn("shaft gdocs wisp pick example", html)
        missing = {**self.saved, "scope": google.DRIVE_READONLY}
        html = str(web_config.access_page("wisp", dict(a, google_accounts={ALIAS: missing})))
        self.assertIn(escape(google.missing_scope_message(ALIAS, missing, google.DRIVE_FILE)), html)
        html = str(web_config.access_page("wisp", dict(a, accounts=[], google_accounts={})))
        self.assertIn(">Remove</button>", html)
        self.assertNotIn(">Add document</button>", html)
        with mock.patch("supervisor.actions.run_now", return_value=(True, "removed")) as run:
            self.assertEqual(web_config.run("gdocs", "wisp", {"op": "revoke", "alias": ALIAS, "what": LINK}),
                             (200, "removed"))
        self.assertEqual(run.call_args.args[0], ["gdocs", "wisp", "revoke", ALIAS, FILE])

    def test_web_card_escapes_diff_and_shows_applied_outcome(self):
        changes = [{"tab": "<Tab>", "before": "The example is late.", "after": "The example is ready."},
                   {"tab": "", "before": "<first>", "after": "<second>"}]
        doc = {"file": FILE, "title": GRANT["name"], "note": "<note>", "changes": changes,
               "edits": [{"old": "late", "new": "ready"}]}
        core.change_gdocs_grants("wisp", lambda _: [GRANT])
        draft = outbox.new("wisp", "gdoc", conversation=f"{ALIAS}/{FILE}", label=doc["title"],
                           text="", account=ALIAS, doc=doc)
        file = "example-question.md"
        outbox.update("wisp", draft["id"], card=file)
        fallback = "Fallback Markdown only"
        self.message("2026-11-03T14:02:00", file, fallback, kind="question", read=False, talk=None,
                     choices=questions.validate_choices(docs_card.CHOICES))
        page = "/fragment/chat/wisp"
        before = self.req(page, cookie=self.cookie)
        self.assertEqual(before.status, 200, before.body)
        html = before.body.decode()
        for expected in (LINK, "&lt;document&gt;", "&lt;Tab&gt;", "&lt;note&gt;", "<del>late</del>", "<ins>ready</ins>",
                         "&lt;first&gt;", "&lt;second&gt;", "Apply", "Don&#x27;t apply"):
            self.assertIn(expected, html)
        self.assertNotIn("<del>first</del>", html)
        self.assertNotIn(fallback, html)
        self.assertNotIn('name="other"', html)
        with mock.patch.object(gdoc_edit, "apply", return_value="example-revision") as apply:
            response = self.req("/chat/wisp/answer", "POST", cookie=self.cookie,
                                body=urllib.parse.urlencode({"mid": "example-answer", "file": file,
                                                            "cid": "from", "picked": "0"}).encode(),
                                headers={"content-type": "application/x-www-form-urlencoded",
                                         "sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie)})
        self.assertEqual(response.status, 200, response.body)
        apply.assert_called_once()
        settled = outbox.get("wisp", draft["id"])
        self.assertEqual(settled["state"], "applied")
        html = self.req(page, cookie=self.cookie).body.decode()
        self.assertIn("The change is in the document.", html)
        self.assertIn(settled["applied"], html)
        self.assertNotIn('data-answer="1"', html)


class DocDiffTest(unittest.TestCase):
    def test_a_line_break_that_comes_shows_as_a_mark(self):
        """Bug: an added blank paragraph looked like no change at all."""
        from supervisor.web_views import _doc_diff
        self.assertEqual(_doc_diff("One.", "One.\n"), ("One.", "One.<ins>¶\n</ins>"))
        self.assertEqual(_doc_diff("One.\nTwo.", "One. Two."), ("One.<del>¶\n</del>Two.", "One.<ins> </ins>Two."))

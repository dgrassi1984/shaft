"""Log in again from a refusal's fix (§1.5): the Mac app on the Mac that runs SHAFT asks the server to start its own
Google login. The reported refusal ("Google account 'axyon' lacks drive.file …") had only a command to type."""
import json
import threading
from unittest import mock

from supervisor import app_api, google
from supervisor.tests.test_web_local import LocalTest

PATH = "/app/v1/google/work/login"
SAVED = {"address": "op@example.test", "client": "corp:web", "refresh_token": "x", "scope": google.GMAIL}
CONSENT = "https://accounts.google.com/o/oauth2/v2/auth?client_id=1"


class GoogleLoginRouteTest(LocalTest):
    def local_get(self, path, method="GET", **kw) -> dict:
        r = self.local_api(path, method, **kw)
        self.assertEqual(r.status, 200, r.body)
        return json.loads(r.body)

    def setUp(self):
        super().setUp()
        app_api._logins.clear()
        self.addCleanup(app_api._logins.clear)

    def test_tailnet_device_cannot_start_a_login(self):
        with mock.patch.object(google, "login") as login:
            self.error(self.api(PATH, "POST", data={}), 403, "local_only")
            self.error(self.api(PATH), 403, "local_only")
        login.assert_not_called()

    def test_unknown_account_is_404(self):
        with mock.patch.object(google, "account", return_value=None), mock.patch.object(google, "login") as login:
            self.error(self.local_api(PATH, "POST", data={}), 404, "not_found")
        login.assert_not_called()

    def test_login_answers_the_consent_page_then_its_outcome(self):
        release = threading.Event()

        def fake_login(alias, address, env, client="", open_url=None, announce=True):
            self.assertEqual((alias, address, client, announce), ("work", "op@example.test", "corp", False))
            open_url(CONSENT)
            release.wait(5)
            return {**SAVED, "scope": f"{google.GMAIL} {google.DRIVE_FILE}"}
        with mock.patch.object(google, "account", return_value=SAVED), \
                mock.patch.object(google, "login", side_effect=fake_login) as login:
            self.assertEqual(self.local_get(PATH, method="POST", data={}), {"url": CONSENT})
            self.assertEqual(self.local_get(PATH)["state"], "waiting")
            # a second press while the browser is open answers the same page, no second listener
            self.assertEqual(self.local_get(PATH, method="POST", data={}), {"url": CONSENT})
            release.set()
            for _ in range(100):
                state = self.local_get(PATH)
                if state["state"] != "waiting":
                    break
                threading.Event().wait(0.05)
        self.assertEqual(login.call_count, 1)
        self.assertEqual(state["state"], "done")
        self.assertIn("drive.file", state["granted"])
        self.assertNotIn("drive.file", state["missing"])
        self.assertNotIn("refresh_token", json.dumps(state))

    def test_a_failed_login_says_why(self):
        with mock.patch.object(google, "account", return_value=SAVED), \
                mock.patch.object(google, "login", side_effect=google.AccountError("consent refused")):
            err = self.error(self.local_api(PATH, "POST", data={}), 409, "refused")
        self.assertEqual(err["message"], "consent refused")
        self.assertEqual(self.local_get(PATH), {"state": "failed", "url": None, "error": "consent refused"})


class ConsoleUrlTest(LocalTest):
    def test_project_from_the_desktop_client_else_the_web_one_and_never_a_malformed_id(self):
        web = {"GMAIL_CORP_WEB_CLIENT_ID": "222-web.apps.googleusercontent.com"}
        self.assertEqual(google.console_url("corp:web", web), google.CONSOLE_SCOPES + "?project=222")
        self.assertEqual(google.console_url("corp", {"GMAIL_CORP_CLIENT_ID": "111-d.apps.googleusercontent.com", **web}),
                         google.CONSOLE_SCOPES + "?project=111")
        self.assertEqual(google.console_url("corp", {"GMAIL_CORP_CLIENT_ID": "123-malformed"}), google.CONSOLE_SCOPES)

"""Log in again from a refusal's fix (§1.5): the Mac app on the Mac that runs SHAFT asks the server to start its own
Google login. The reported refusal ("Google account 'axyon' lacks drive.file …") had only a command to type."""
import json
import threading
from unittest import mock

from supervisor import app_api, core, google
from supervisor.tests.test_web_local import LocalTest

CLIENTS = "/app/v1/google/clients"
PATH = "/app/v1/google/work/login"
SAVED = {"address": "op@example.test", "client": "corp:web", "refresh_token": "x", "scope": google.GMAIL}
SOURCE = json.dumps({"installed": {"client_id": "example-id", "client_secret": "fixture-secret"}})
CONSENT = "https://accounts.google.com/o/oauth2/v2/auth?client_id=1"


class GoogleLoginRouteTest(LocalTest):
    def local_get(self, path, method="GET", **kw) -> dict:
        r = self.local_api(path, method, **kw)
        self.assertEqual(r.status, 200, r.body)
        return json.loads(r.body)

    def setUp(self):
        super().setUp()
        self.env = {}
        self.enterContext(mock.patch.object(core, "secrets_env", side_effect=lambda: dict(self.env)))
        self.enterContext(mock.patch.object(core, "set_secret_env_many", side_effect=self.env.update))
        app_api._logins.clear()
        self.addCleanup(app_api._logins.clear)

    def test_tailnet_device_cannot_start_a_login(self):
        with mock.patch.object(google, "login") as login:
            self.error(self.api(PATH, "POST", data={}), 403, "local_only")
            self.error(self.api(PATH), 403, "local_only")
            self.error(self.api(PATH, "DELETE"), 403, "local_only")
        login.assert_not_called()

    def test_clients_are_loopback_only_and_list_names_without_credentials(self):
        self.env.update(GMAIL_WEB_ONLY_WEB_CLIENT_ID="web-id", GMAIL_WEB_ONLY_WEB_CLIENT_SECRET="web-secret",
                        GMAIL_PARTIAL_CLIENT_ID="partial-id")
        self.error(self.api(CLIENTS), 403, "local_only")
        self.error(self.api(CLIENTS, "POST", data={"client": "corp", "json": SOURCE}), 403, "local_only")
        app_api.log.reset_mock()
        result = self.local_get(CLIENTS, "POST", data={"client": "example-work", "json": SOURCE})
        self.assertEqual(result, {"said": "The Google client is saved."})
        self.assertEqual(self.local_get(CLIENTS), {"clients": ["example-work"]})
        self.assertEqual(self.env["GMAIL_EXAMPLE_WORK_CLIENT_SECRET"], "fixture-secret")
        for client in ("example-work", "partial"):
            self.error(self.local_api(CLIENTS, "POST", data={"client": client, "json": SOURCE}), 409, "refused")
        self.assertNotIn("GMAIL_PARTIAL_CLIENT_SECRET", self.env)
        refused = self.error(self.local_api(CLIENTS, "POST",
                                            data={"client": "new", "json": '{"fixture-secret": null}'}),
                             400, "bad_request")
        self.assertNotIn("fixture-secret", json.dumps(refused))
        self.error(self.local_api(CLIENTS, "POST", data={"client": "new", "json": "x" * (google.CLIENT_JSON_MAX + 1)}),
                   413, "too_large")
        app_api.log.assert_not_called()

    def test_new_login_validates_alias_address_and_client_and_refuses_existing_accounts(self):
        data = {"address": "example@example.com", "client": "corp"}
        with mock.patch.object(google, "consent") as consent:
            self.error(self.api(PATH, "POST", data=data), 403, "local_only")
            for alias in ("", "clients", "Invalid", "a" * 32):
                self.error(self.local_api(f"/app/v1/google/{alias}/login", "POST", data=data), 400, "bad_request")
            for fields in ({"address": "invalid"}, {"address": "a@@example.com"}, {"client": "corp:web"},
                           {"client": "corp-web"}, {"client": 3}):
                self.error(self.local_api(PATH, "POST", data={**data, **fields}), 400, "bad_request")
            self.error(self.local_api(PATH, "POST", data=data), 409, "refused")
            self.local_get(CLIENTS, "POST", data={"client": "corp", "json": SOURCE})
            google._save_account("home", SAVED)
            self.error(self.local_api(PATH, "POST", data={**data, "address": SAVED["address"].upper()}), 409, "refused")
            google._save_account("work", SAVED)
            self.error(self.local_api(PATH, "POST", data=data), 409, "refused")
        consent.assert_not_called()
        self.assertEqual(google.account("work"), SAVED)

    def test_new_login_saves_only_after_consent_and_rechecks_before_saving(self):
        self.local_get(CLIENTS, "POST", data={"client": "corp", "json": SOURCE})
        data = {"address": "example@example.com", "client": "corp"}
        release = threading.Event()

        def consent(address, client, wanted, env, open_url, announce, stop):
            self.assertEqual((address, client, wanted, announce), (data["address"], "corp", google.SCOPES, False))
            self.assertEqual(env["GMAIL_CORP_CLIENT_SECRET"], "fixture-secret")
            open_url(CONSENT)
            release.wait(3)
            return {**data, "refresh_token": "fixture-refresh", "scope": google.GMAIL}

        def outcome(path):
            for _ in range(100):
                row = self.local_get(path)
                if row["state"] != "waiting":
                    return row
                threading.Event().wait(0.01)
            self.fail("Login did not finish")

        other = "/app/v1/google/other/login"
        spare = "/app/v1/google/spare/login"
        with mock.patch.object(google, "consent", side_effect=consent) as fake:
            self.assertEqual(self.local_get(PATH, "POST", data=data), {"url": CONSENT})
            self.assertEqual(self.local_get(PATH)["state"], "waiting")
            self.assertIsNone(google.account("work"))
            self.assertEqual(self.local_get(PATH, "POST", data=data), {"url": CONSENT})
            self.error(self.local_api(PATH, "POST", data={**data, "address": "other@example.com"}), 409, "refused")
            self.assertEqual(self.local_get(other, "POST", data=data), {"url": CONSENT})
            self.assertEqual(self.local_get(spare, "POST", data=data), {"url": CONSENT})
            google._save_account("work", SAVED)
            release.set()
            conflict = outcome(PATH)
            success, duplicate = sorted((outcome(other), outcome(spare)), key=lambda row: row["state"])
        self.assertEqual(fake.call_count, 3)
        self.assertEqual(conflict["state"], "failed")
        self.assertIn("already in use", conflict["error"])
        self.assertEqual(google.account("work"), SAVED)
        self.assertEqual(success["state"], "done")
        self.assertIn("drive.file", success["missing"])
        self.assertEqual(duplicate["state"], "failed")
        self.assertIn("already signed in", duplicate["error"])
        self.assertEqual(sum(row["address"] == data["address"] for row in google.accounts().values()), 1)
        for secret in ("fixture-secret", "fixture-refresh"):
            self.assertNotIn(secret, json.dumps([conflict, success, duplicate]))
            self.assertNotIn(secret, str(app_api.log.mock_calls))

    def test_new_login_says_why_it_failed_and_never_repeats_an_unexpected_error(self):
        """Signing in with the wrong account said only that sign-in did not finish (2026-12-26)."""
        self.local_get(CLIENTS, "POST", data={"client": "corp", "json": SOURCE})
        data = {"address": "example@example.com", "client": "corp"}
        wrong = google.AccountError("signed in as other@example.com, not example@example.com: nothing saved")
        for problem, said in ((wrong, "signed in as other@example.com"), (ValueError("fixture-secret"), "try again")):
            with mock.patch.object(google, "consent", side_effect=problem):
                refused = self.error(self.local_api(PATH, "POST", data=data), 409, "refused")
            row = self.local_get(PATH)
            self.assertEqual(row["state"], "failed")
            self.assertIn(said, row["error"])
            self.assertNotIn("fixture-secret", json.dumps([refused, row]))
        for private in ("fixture-secret", "other@example.com"):
            self.assertNotIn(private, str(app_api.log.mock_calls))
        self.assertIsNone(google.account("work"))

    def test_cancelled_consent_cannot_save_or_change_the_next_login(self):
        self.local_get(CLIENTS, "POST", data={"client": "corp", "json": SOURCE})
        first = {"address": "first@example.com", "client": "corp"}
        second = {"address": "second@example.com", "client": "corp"}
        release = {account["address"]: threading.Event() for account in (first, second)}
        workers = {}

        def consent(address, client, wanted, env, open_url, announce, stop):
            workers[address] = (threading.current_thread(), stop)
            open_url(CONSENT)
            release[address].wait(2)
            return {"address": address, "client": client, "refresh_token": "fixture", "scope": google.GMAIL}

        with mock.patch.object(google, "consent", side_effect=consent):
            try:
                self.local_get(PATH, "POST", data=first)
                self.assertEqual(self.local_get(PATH, "DELETE"), {"state": "cancelled"})
                thread, stop = workers[first["address"]]
                self.assertTrue(stop.is_set())
                self.assertEqual(self.local_get(PATH)["state"], "none")
                self.assertEqual(self.local_get(PATH, "DELETE"), {"state": "none"})
                self.local_get(PATH, "POST", data=second)
                release[first["address"]].set()
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertIsNone(google.account("work"))
                self.assertEqual(self.local_get(PATH)["state"], "waiting")
            finally:
                for event in release.values():
                    event.set()
                for thread, _ in workers.values():
                    thread.join(1)
        done = self.local_get(PATH)
        self.assertEqual(done["state"], "done")
        self.assertEqual(self.local_get(PATH, "DELETE"), {key: done[key] for key in ("state", "granted", "missing")})
        self.assertEqual(google.account("work")["address"], second["address"])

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
            self.error(self.local_api(PATH, "DELETE"), 409, "refused")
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

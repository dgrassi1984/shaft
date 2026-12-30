"""Claude plan renewal through a fake terminal program and paired app routes."""
from contextlib import contextmanager
from datetime import date, timedelta
from email.message import Message
import io
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from supervisor import app_api, claudecli, claudelogin, core, planchannel, sandbox, web
from supervisor.tests.test_web_local import LocalTest

URL = "https://claude.ai/oauth/authorize?state=example-private-state&client_id=example"
CODE = "example-pasted-code"
TOKEN = "sk-ant-oat-example-new"
OLD_TOKEN = "sk-ant-oat-example-old"

FAKE = r'''
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tty

assert all(secret not in str(sys.argv) + str(dict(os.environ)) for secret in (URL, CODE, TOKEN, OLD_TOKEN))
assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ
config = Path(os.environ["CLAUDE_CONFIG_DIR"])
assert str(config) == os.environ["HOME"]
assert config.stat().st_mode & 0o777 == 0o700
if sys.argv[1:] == ["setup-token"]:
    assert "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR" not in os.environ
    assert os.get_terminal_size(0).columns == 1000
    if MODE == "unread_output":
        tty.setraw(0)
        os.write(1, b"x" * 4096)
        time.sleep(20)
        sys.exit(0)
    assert Path(os.environ["PATH"].split(":")[0]) / "open" == Path(os.environ["BROWSER"])
    profile = (config / "seatbelt.sb").read_text()
    assert "(deny process-exec)" in profile
    assert "(allow process-exec (literal " + json.dumps(sys.argv[0]) + "))" in profile
    # Exercise the stub itself. The production profile also blocks external execs.
    subprocess.run([os.environ["BROWSER"]], check=True)
    tty.setraw(0)
    os.write(1, b"\x1b[2J\x1b]8;;https://claude.ai/oauth/authorize?ignored=1\x1b\\")
    os.write(1, b"\x1b[33m" + URL[:50].encode())
    time.sleep(.025)
    os.write(1, URL[50:].encode() + b"\x1b[0m\x1b]8;;\x1b\\\r\n")
    os.write(1, b"\x1b[1APaste code here if prompted\r\n\x1b[2Kwrapped prompt\r\n")
    if MODE == "wait":
        time.sleep(20)
    if MODE != "callback":
        pasted = os.read(0, 4096)
        start = time.monotonic()
        while not pasted.endswith(b"\r"):
            pasted += os.read(0, 4096)
        assert pasted == CODE.encode() + b"\r"
        assert time.monotonic() - start >= .45
    if MODE == "refused":
        print(f"OAuth error: That code wasn't accepted. {CODE} {TOKEN} {URL}")
        print("Press Enter to retry", flush=True)
        time.sleep(20)
    elif MODE == "callback":
        os.write(1, TOKEN[:12].encode())
        time.sleep(.10)
        os.write(1, TOKEN[12:].encode())
        time.sleep(20)  # No whitespace or exit. The supervisor must wait for quiet.
    else:
        print(f"\x1b[32m{TOKEN}\x1b[0m\r\n\x1b[1A{TOKEN} ", flush=True)
else:
    assert sys.argv[1] == "-p"
    assert sys.argv[sys.argv.index("--model") + 1] == "claude-haiku-5-5"
    assert sys.argv[sys.argv.index("--tools") + 1] == ""
    assert sys.argv[sys.argv.index("--max-turns") + 1] == "1"
    assert json.loads(Path(sys.argv[sys.argv.index("--mcp-config") + 1]).read_text()) == {"mcpServers": {}}
    assert Path.cwd() == config and config.name == "check"
    fd = int(os.environ["CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"])
    if MODE != "check_ignores_token":
        with os.fdopen(fd) as credential:
            assert credential.read() == TOKEN
    assert sys.stdin.read() == "Reply OK.\n"
    if MODE == "check_wait":
        time.sleep(20)
    ok = MODE != "check_fails"
    print(json.dumps({"type": "result", "subtype": "success" if ok else "error_during_execution",
                      "is_error": not ok, "num_turns": 1, "result": TOKEN if not ok else "OK"}))
    print(f"{CODE} {TOKEN} {URL}", file=sys.stderr)
'''


class ClaudeFixture:
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.login = claudelogin.Login()
        self.saved = {}
        self.log = self.enterContext(mock.patch.object(core, "log"))
        self.notify = self.enterContext(mock.patch.object(claudelogin, "_notify"))
        self.enterContext(mock.patch.object(core, "secrets_env", return_value=self.saved))
        self.enterContext(mock.patch.object(core, "set_secret_env", side_effect=self.saved.__setitem__))
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.root))
        self.enterContext(mock.patch.object(planchannel, "SUP_DIR", self.root))
        self.enterContext(mock.patch.object(claudelogin, "POLL_S", .025))
        self.enterContext(mock.patch.object(claudelogin, "URL_WAIT_S", 3))
        self.enterContext(mock.patch.object(claudelogin, "login", self.login))
        self.binary = self.root / "fake-claude"
        self.enterContext(mock.patch.object(claudecli, "BIN", str(self.binary)))
        # Retain profile generation. Run the fake without applying the production sandbox.
        self.enterContext(mock.patch.object(sandbox, "wrap", side_effect=lambda profile, argv: argv))
        child = claudelogin._child
        self.children = []

        @contextmanager
        def watch_child(argv, **kwargs):
            with child(argv, **kwargs) as proc:
                self.children.append(proc)
                yield proc

        self.launches = self.enterContext(mock.patch.object(claudelogin, "_child", side_effect=watch_child))
        self.addCleanup(self.login.cancel)

    def fake(self, mode):
        constants = dict(MODE=mode, URL=URL, CODE=CODE, TOKEN=TOKEN, OLD_TOKEN=OLD_TOKEN)
        self.binary.write_text(f"#!{sys.executable}\n" + "\n".join(f"{key} = {value!r}" for key, value in
                                                                 constants.items()) + "\n" + FAKE)
        self.binary.chmod(0o700)

    def wait(self, state):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            status = self.login.status()
            if status["state"] == state:
                return status
            if status["state"] in ("done", "failed"):
                break
            time.sleep(.02)
        self.fail(f"Expected {state}, got {self.login.status()}")

    def assert_clean(self):
        for proc in self.children:
            self.assertIsNotNone(proc.poll())
            with self.assertRaises(ProcessLookupError):
                os.killpg(proc.pid, 0)
        for launch in self.launches.call_args_list:
            self.assertFalse(launch.kwargs["cwd"].exists())
            for secret in (URL, CODE, TOKEN, OLD_TOKEN):
                self.assertNotIn(secret, str(launch))
        for secret in (URL, CODE, TOKEN, OLD_TOKEN):
            self.assertNotIn(secret, str(self.log.call_args_list))
            self.assertNotIn(secret, str(self.notify.call_args_list))


class ClaudeLoginTest(ClaudeFixture, unittest.TestCase):
    def test_code_checks_and_saves_then_clears_the_outage(self):
        self.fake("code")
        planchannel.report_failure(planchannel.ChannelFailure("Claude login expired"), mock.Mock(), "claudecode")
        self.assertEqual(self.login.start(), URL)
        self.assertEqual(self.login.submit(CODE), "waiting")
        with self.assertRaisesRegex(claudelogin.Refused, "already been submitted"):
            self.login.submit(CODE)
        self.assertEqual(self.wait("done"), {"state": "done", "url": None, "error": None})
        self.assertEqual(self.saved[claudecli.OAUTH_TOKEN], TOKEN)
        self.assertIsNone(planchannel.outage("claudecode"))
        self.assert_clean()

    def test_callback_waits_for_the_complete_token(self):
        self.fake("callback")
        self.assertEqual(self.login.start(), URL)
        self.assertEqual(self.login.status()["state"], "waiting")
        self.wait("done")
        self.assertEqual(self.saved[claudecli.OAUTH_TOKEN], TOKEN)
        self.assert_clean()

    def test_setup_reaps_child_with_unread_terminal_output(self):
        """Bug guarded: the setup child was waited for with its terminal open and unread, and hung there (2026-12-30)."""
        self.fake("unread_output")

        def read_setup(row, master):
            proc, = self.children
            wait = proc.wait

            def wait_checked(timeout=None):
                with self.assertRaises(OSError):      # closed already: the order is what is checked, on any system
                    os.fstat(master)
                return wait(timeout=timeout)

            self.enterContext(mock.patch.object(proc, "wait", side_effect=wait_checked))
            self.assertTrue(select.select([master], [], [], 2)[0])
            self.assertEqual(os.read(master, 1), b"x")
            self.assertTrue(select.select([master], [], [], 0)[0])
            return TOKEN

        env = {"HOME": str(self.root), "CLAUDE_CONFIG_DIR": str(self.root)}
        try:
            with mock.patch.object(self.login, "_read_setup", side_effect=read_setup):
                self.assertEqual(self.login._setup(claudelogin._Attempt(), self.root, str(self.binary), env), TOKEN)
        finally:
            for proc in self.children:
                subprocess.Popen.wait(proc, timeout=1)

    def test_a_child_that_never_ends_is_not_waited_for_forever(self):
        """Bug guarded: a killed child stuck exiting in the kernel hung the sign-in, and the tests for 10 minutes."""
        limits = []

        def stuck(timeout=None):
            limits.append(timeout)
            raise subprocess.TimeoutExpired("claude", timeout)
        with mock.patch.object(claudelogin.core, "log") as log:
            with claudelogin._child([sys.executable, "-c", "import time; time.sleep(20)"]) as proc:
                self.enterContext(mock.patch.object(proc, "wait", side_effect=stuck))
        self.assertEqual(limits, [claudelogin.REAP_S])
        self.assertIn("has not ended", log.call_args[0][0])
        subprocess.Popen.wait(proc, timeout=5)

    def test_refused_code_and_failed_turn_keep_old_token(self):
        self.saved[claudecli.OAUTH_TOKEN] = OLD_TOKEN
        for mode, message in (
            ("refused", "Claude did not accept the code. Start again and use the new code."),
            ("check_fails", "Claude could not verify the new token. Try signing in again."),
            ("check_ignores_token", "Claude could not verify the new token. Try signing in again."),
        ):
            with self.subTest(mode=mode):
                self.fake(mode)
                self.assertEqual(self.login.start(), URL)
                self.login.submit(CODE)
                self.assertEqual(self.wait("failed"), {"state": "failed", "url": None, "error": message})
                self.assertEqual(self.saved[claudecli.OAUTH_TOKEN], OLD_TOKEN)
                self.assert_clean()

    def test_timeout_removes_the_child_and_temporary_directory(self):
        self.fake("wait")
        with mock.patch.object(claudelogin, "LIMIT_S", 1.5):
            self.assertEqual(self.login.start(), URL)
            self.assertEqual(self.wait("failed")["error"], "Claude sign-in timed out. Start again.")
        self.assertEqual(self.saved, {})
        self.assert_clean()

    def test_start_refuses_and_stops_an_attempt_when_the_worker_does_not_answer(self):
        row = claudelogin._Attempt()
        release = threading.Event()
        with mock.patch.object(claudelogin, "_Attempt", return_value=row), \
                mock.patch.object(row.ready, "wait", return_value=False) as wait, \
                mock.patch.object(self.login, "_setup", side_effect=lambda *_: release.wait(5) and TOKEN):
            try:
                message = "Claude sign-in did not open. Try again."
                with self.assertRaises(claudelogin.Refused) as refused:
                    self.login.start()
                self.assertEqual(str(refused.exception), message)
                wait.assert_called_once_with(claudelogin.URL_WAIT_S + 10)
                self.assertTrue(row.stop.is_set())
                self.assertEqual(self.login.status(), {"state": "failed", "url": None, "error": message})
                with self.assertRaisesRegex(claudelogin.Refused, "still stopping"):
                    self.login.start(restart=True)
            finally:
                release.set()
                self.login.cancel()
        self.assertEqual(self.saved, {})

    def test_service_stop_cancels_the_check(self):
        self.fake("check_wait")
        self.assertEqual(self.login.start(), URL)
        self.login.submit(CODE)
        self.wait("checking")
        deadline = time.monotonic() + 2
        while self.launches.call_count < 2 and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(self.launches.call_count, 2)
        self.login.cancel(stopping=True)
        self.assertEqual(self.login.status(), {"state": "none", "url": None, "error": None})
        with self.assertRaisesRegex(claudelogin.Refused, "service is stopping"):
            self.login.start(restart=True)
        self.assertEqual(self.saved, {})
        self.assert_clean()


class ClaudePlanRoutesTest(ClaudeFixture, LocalTest):
    plan = "/app/v1/plans/claude"
    attempt = plan + "/login"
    code = attempt + "/code"

    def test_plan_status_uses_saved_token_date_and_outage(self):
        with mock.patch.object(claudelogin, "_interactive_login", claudelogin._InteractiveLogin()), \
                mock.patch.object(claudecli, "login_status", return_value={"loggedIn": False}):
            self.assertEqual(self.get(self.plan), {
                "login": "missing", "long_lived": False, "expires": None,
                "problem": None,
            })
        claudecli.set_oauth_token(OLD_TOKEN)
        expiry = date.today() + timedelta(days=364)
        with mock.patch.object(claudecli, "token_expiry", return_value=expiry):
            self.assertEqual(self.get(self.plan), {
                "login": "ok", "long_lived": True, "expires": expiry.isoformat(), "problem": None,
            })
            planchannel.report_failure(planchannel.ChannelFailure("Claude login expired"), mock.Mock(), "claudecode")
            status = self.get(self.plan)
            self.assertEqual((status["login"], status["problem"]), ("expired", "Claude refused the stored sign-in."))
        planchannel.report_success(mock.Mock(), "claudecode")
        with mock.patch.object(claudecli, "token_expiry", return_value=date.today() - timedelta(days=1)):
            status = self.get(self.plan)
            self.assertEqual((status["login"], status["problem"]), ("expired", "The estimated expiry date has passed."))

    def test_stale_missing_outage_does_not_hide_a_saved_token(self):
        planchannel.report_failure(
            planchannel.ChannelFailure("Claude login missing; sign in again"), mock.Mock(), "claudecode")
        claudecli.set_oauth_token(OLD_TOKEN)
        expiry = date.today() + timedelta(days=364)
        with mock.patch.object(claudecli, "token_expiry", return_value=expiry):
            self.assertEqual(self.get(self.plan), {
                "login": "ok", "long_lived": True, "expires": expiry.isoformat(), "problem": None,
            })
        with mock.patch.object(claudecli, "token_expiry", return_value=date.today() - timedelta(days=1)):
            status = self.get(self.plan)
            self.assertEqual((status["login"], status["problem"]), ("expired", "The estimated expiry date has passed."))

    def test_interactive_plan_status_is_cached_and_yields_to_login_outages(self):
        with mock.patch.object(claudelogin, "_interactive_login", claudelogin._InteractiveLogin()), \
                mock.patch.object(claudecli, "login_status", return_value={"loggedIn": True}) as status:
            for _ in range(2):
                self.assertEqual(self.get(self.plan), {
                    "login": "ok", "long_lived": False, "expires": None, "problem": None,
                })
            for state, problem in (("missing", None), ("expired", "Claude refused the stored sign-in.")):
                planchannel.report_failure(
                    planchannel.ChannelFailure(f"Claude login {state}"), mock.Mock(), "claudecode")
                plan = self.get(self.plan)
                self.assertEqual((plan["login"], plan["problem"]), (state, problem))
            status.assert_called_once_with()

    def test_slow_interactive_status_can_finish_after_the_plan_response(self):
        release = threading.Event()
        probe = claudelogin._InteractiveLogin()

        def slow_status():
            return {"loggedIn": release.wait(5)}

        with mock.patch.object(claudelogin, "_interactive_login", probe), \
                mock.patch.object(claudecli, "login_status", side_effect=slow_status) as status:
            try:
                self.assertEqual(self.get(self.plan)["login"], "missing")
                pending = probe.pending
                self.assertIsNotNone(pending)
            finally:
                release.set()
            self.assertTrue(pending.wait(2))
            self.assertEqual(self.get(self.plan)["login"], "ok")
            status.assert_called_once_with()

    def test_tailnet_device_can_read_plan_but_cannot_access_login(self):
        claudecli.set_oauth_token(OLD_TOKEN)
        with mock.patch.object(claudecli, "token_expiry", return_value=date.today() + timedelta(days=364)):
            self.assertEqual(self.get(self.plan)["login"], "ok")
        for path, method, data in (
            (self.attempt, "POST", {"restart": True}),
            (self.attempt, "GET", None),
            (self.code, "POST", {"code": CODE}),
            (self.attempt, "DELETE", None),
        ):
            with self.subTest(path=path, method=method):
                self.error(self.api(path, method, data), 403, "local_only")
                self.assertIsNone(self.login._attempt)
        self.launches.assert_not_called()
        self.assertEqual(self.saved[claudecli.OAUTH_TOKEN], OLD_TOKEN)

    def test_two_loopback_clients_can_poll_restart_submit_and_cancel(self):
        self.fake("wait")
        self.error(self.local_api(self.attempt, bearer=False), 401, "unpaired")
        self.assertEqual(json.loads(self.local_api(self.attempt).body), {"state": "none", "url": None, "error": None})
        self.assertEqual(json.loads(self.local_api(self.attempt, "POST").body), {"url": URL})
        device, secret = self.pair_app("second-app", platform="macos")
        second = f"Bearer {device}.{secret}"
        response = self.local_api(self.attempt, bearer=second)
        self.assertEqual(json.loads(response.body), {"state": "waiting", "url": URL, "error": None})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        err = self.error(self.local_api(self.attempt, "POST", bearer=second), 409, "refused")
        self.assertIn("already in progress", err["message"])
        loopback = {"host": self.local, "login": None}
        self.assertEqual(self.get(self.attempt, method="POST", data={"restart": True}, bearer=second, **loopback),
                         {"url": URL})
        self.assertFalse(self.launches.call_args_list[0].kwargs["cwd"].exists())
        self.assertEqual(self.get(self.code, method="POST", data={"code": CODE}, bearer=second, **loopback),
                         {"state": "waiting"})
        self.assertEqual(json.loads(self.local_api(self.attempt, "DELETE").body), {"state": "none"})
        self.error(self.local_api(self.code, "POST", data={"code": CODE}), 409, "refused")
        self.assert_clean()

    def test_bad_code_bodies_do_not_echo_or_log_their_contents(self):
        for body in (f'{{"code": "{CODE}', f'{{"code": "{TOKEN}"}}', f'["{URL}"]'):
            response = self.local_api(self.code, "POST", body=body.encode())
            self.error(response, 400, "bad_request")
            for secret in (CODE, TOKEN, URL):
                self.assertNotIn(secret.encode(), response.body)
        self.error(self.local_api(self.code, "POST", body=b" " * 4097), 413, "too_large")
        app_api.log.assert_not_called()
        self.assert_clean()

    def test_http_handler_keeps_code_body_out_of_access_logs(self):
        body = b'{"code":"' + CODE.encode() + b'","invalid":"\xff"}'
        handler = web.Handler.__new__(web.Handler)
        handler.path, handler.requestline = self.code, f"POST {self.code} HTTP/1.1"
        handler.request_version, handler.client_address = "HTTP/1.1", ("127.0.0.1", 0)
        handler.headers = Message()
        handler.headers["Host"] = self.local
        handler.headers["Authorization"] = f"Bearer {self.dev}.{self.sec}"
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile, handler.wfile = io.BytesIO(body), io.BytesIO()
        with mock.patch.object(sys, "stderr", new_callable=io.StringIO) as stderr:
            handler.do_POST()
            self.assertEqual(stderr.getvalue(), "")
        self.assertIn(b"400 Bad Request", handler.wfile.getvalue())
        self.assertNotIn(CODE.encode(), handler.wfile.getvalue())
        app_api.log.assert_not_called()

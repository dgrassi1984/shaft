"""A login that takes a one-time code (supervisor/logins.py): the operator alone has it sent and types it. The bug it
answers: a service that wanted a second step after the password refused every sign-in, and nothing could give it one."""
from __future__ import annotations

import contextlib
import io
import json
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from supervisor import __main__ as cli
from supervisor import core, logins, redact
from supervisor.tests.test_logins import PASSWORD, USER, LoginCase, VerbTest

CODE = "482913"
CHALLENGE = "challenge-0123456789abcdef"


class CodeService:
    """Sends a code by e-mail, signs a random text before the sign-in, and answers refusals with HTTP 200."""

    def __init__(self):
        self.asked, self.session, self.send_says, self.down, self.n = [], None, 200, False, 0
        self.said = "invalid code"
        self.good = lambda sent: sent.get("code") == CODE
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self):
                parts = urllib.parse.urlsplit(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                sent = dict(urllib.parse.parse_qsl(parts.query)) | dict(urllib.parse.parse_qsl(raw))
                fake.asked.append((parts.path, sent, {k.lower(): v for k, v in self.headers.items()}))
                if fake.down == "silent":
                    return
                status, out = fake.answer(parts.path, sent, self.headers)
                body = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, path, sent, headers):
        if self.down:
            return 429, {"msg": "slow down"}
        if path == "/code/send":
            return 200, {"code": self.send_says, "msg": "too many codes" if self.send_says != 200 else "success",
                         "data": {"challenge": CHALLENGE}}
        if path == "/key/sign":
            return 200, {"code": 200, "data": {"k": "signed-" + sent.get("s", "")}}
        if path == "/agreement":
            return 200, {"code": 200, "data": {"majorVersion": 14, "country": "Exampleland"}}
        if path == "/login/code":
            good = (self.good(sent) and sent.get("email") == USER and sent.get("major") == "14"
                    and headers.get("x-k") == "signed-" + headers.get("x-ks", "?"))
            if not good:
                return 200, {"code": 2018, "msg": f"{self.said} {sent.get('code')}"}
            self.n += 1
            self.session = f"sess-{self.n}-abcdef0123456789"
            return 200, {"code": 200, "data": {"token": self.session, "echo": f"for-{sent.get('code')}"}}
        if path == "/forbidden":
            return 401, {"code": 1, "msg": "not for you"}
        if headers.get("X-Session") != self.session:
            return 200, {"code": 2010, "msg": "session over"}
        signed = next((h["x-k"] for p, _, h in reversed(self.asked) if p == "/login/code" and "x-k" in h), "")
        return 200, {"food": 1, "note": "Exampleland", "challenge": CHALLENGE, "signed": signed}

    def paths(self):
        return [p for p, _, _ in self.asked]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class CodeCase(LoginCase):
    def setUp(self):
        super().setUp()
        self.codes = CodeService()
        self.addCleanup(self.codes.close)

    def recipe(self, **more) -> dict:
        base = self.codes.base
        ok = {"path": "code", "values": [200]}
        return {"hosts": ["127.0.0.1"], "tokens": {"session": "data.token"}, "send": {"headers": {"X-Session": "{{session}}"}},
                "expired": {"path": "code", "values": [2010]}, "login": {
                    "url": base + "/login/code", "headers": {"x-ks": "{{nonce}}", "x-k": "{{k}}"},
                    "form": {"email": "{{username}}", "code": "{{code}}", "major": "{{major}}"},
                    "code": {"url": base + "/code/send", "form": {"email": "{{username}}", "type": "login"}, "ok": ok},
                    "before": [{"url": base + "/key/sign", "query": {"s": "{{nonce}}"}, "keep": {"k": "data.k"}, "ok": ok},
                               {"url": base + "/agreement", "method": "GET", "query": {"country": "EX"},
                                "keep": {"major": "data.majorVersion", "country": "data.country"}}]}, **more}

    def get(self, path="/state", **more) -> str:
        return self.ok("http_request", url=self.codes.base + path, auth="petshop", **more)

    def state(self) -> str:
        return logins.state(self.entry())

    def send(self):
        logins.send_code("wisp", self.root, "petshop")

    def enter(self, code=CODE):
        return logins.enter_code("wisp", self.root, "petshop", code)

    def later(self):
        core._change_secrets(self.root, lambda s: s["petshop"].update(code_at=time.time() - 61))


class OneTimeCodeTest(CodeCase):
    def test_sent_typed_and_used_with_what_the_preparing_requests_gave(self):
        self.ready()
        self.assertEqual(logins.shown(self.entry())["needs"], ["username"])
        self.assertEqual((self.state(), self.codes.asked), ("code", []))
        self.send()
        self.assertEqual(self.codes.paths(), ["/code/send"])
        self.assertEqual(self.codes.asked[0][1], {"email": USER, "type": "login"})
        self.assertEqual(logins.shown(self.entry())["code"], {"sends": True, "sent": True})
        self.enter(f" {CODE} ")
        self.assertEqual(self.codes.paths(), ["/code/send", "/key/sign", "/agreement", "/login/code"])
        self.assertEqual(self.state(), "ready")
        self.assertIn('"food": 1', self.get())
        stored = json.dumps(self.entry())
        self.assertNotIn(CODE, stored)
        self.assertNotIn("pending", stored)

    def test_an_instance_never_makes_the_service_send_a_code_or_sign_in(self):
        self.ready()
        for _ in range(3):
            out = self.call("http_request", url=self.codes.base + "/state", auth="petshop")
            self.assertFalse(out["ok"])
            self.assertIn("one-time code", out["error"])
        self.assertIn("one-time code", self.ok("secret_list"))
        self.assertEqual(self.codes.asked, [])

    def test_an_ended_session_waits_for_the_operator_and_the_old_one_stays_masked(self):
        self.ready()
        self.send()
        self.enter()
        old = self.codes.session
        self.codes.session = "taken by the phone"
        self.age(3000)
        out = self.call("http_request", url=self.codes.base + "/state", auth="petshop")
        self.assertIn("one-time code", out["error"])
        self.assertEqual((self.state(), self.codes.paths().count("/code/send")), ("code", 1))
        self.assertIn(old, logins.secrets_of(self.entry()))
        self.later()
        self.send()
        self.enter()
        self.assertIn('"food": 1', self.get())

    def test_what_a_preparing_request_gave_is_masked_in_every_later_answer(self):
        self.ready()
        self.send()
        self.enter()
        signed = next(h["x-k"] for p, _, h in self.codes.asked if p == "/login/code")
        self.assertGreater(len(signed), logins.KEPT_SECRET)
        said = self.get()
        self.assertIn("signed", said)            # the service did repeat it
        self.assertNotIn(signed, said)
        self.assertIn("Exampleland", said)       # a short one is no secret

    def test_a_code_repeated_in_the_answer_is_never_stored_as_a_session(self):
        self.ready(tokens={"session": "data.echo"})
        self.send()
        with self.assertRaises(logins.NotReady):
            self.enter()
        self.assertNotIn(CODE, json.dumps(self.entry()))
        self.assertIsNone(self.entry().get("session"))

    def test_a_code_is_masked_however_it_was_sent_or_is_repeated(self):
        rec = self.recipe()
        rec["login"]["form"]["code"] = "{{code|md5|base64}}"
        self.ready(login=rec["login"])
        self.send()
        with self.assertRaises(logins.NotReady):
            self.enter()
        sent = self.codes.asked[-1][1]["code"]
        self.assertIn(self.codes.said, self.entry()["problem"])
        self.assertNotIn(sent, json.dumps(self.entry()))
        probe = logins._probe(self.entry(), {"code": "00ab12"})
        self.assertNotRegex(logins.mask_text(probe, "00AB12 / ab12 / AB12"), "(?i)ab12")

    def test_a_code_repeated_as_it_was_sent_is_no_session_either(self):
        rec = self.recipe()
        rec["login"]["form"]["code"] = "{{code|md5|base64}}"
        self.ready(login=rec["login"], tokens={"session": "data.echo"})
        self.codes.good = lambda sent: True
        self.send()
        with self.assertRaises(logins.NotReady):
            self.enter()
        self.assertNotIn(self.codes.asked[-1][1]["code"], json.dumps(self.entry()))
        self.assertIsNone(self.entry().get("session"))

    def test_what_a_preparing_request_gave_stays_masked_when_the_next_one_has_no_answer(self):
        self.ready()
        self.send()
        exchange = logins._exchange

        def lost(name, key, entry, request, *a):
            if request["url"].endswith("/login/code"):
                raise logins.NoAnswer("lost")
            return exchange(name, key, entry, request, *a)
        with mock.patch.object(logins, "_exchange", lost), self.assertRaises(logins.NoAnswer):
            self.enter()
        signed = "signed-" + next(s["s"] for p, s, _ in self.codes.asked if p == "/key/sign")
        self.assertIn(signed, logins.secrets_of(self.entry()))
        self.enter()                             # nothing counted, and the code still works
        self.assertEqual(self.state(), "ready")

    def test_a_failed_code_request_keeps_what_it_gave_masked(self):
        self.codes.send_says = 9002
        rec = self.recipe()
        rec["login"]["code"]["keep"] = {"challenge": "data.challenge"}
        rec["login"]["form"]["challenge"] = "{{challenge}}"
        self.ready(login=rec["login"])
        with self.assertRaises(logins.NotReady):
            self.send()
        self.assertIn(CHALLENGE, logins.secrets_of({**self.entry(), "pending": None}))

    def test_a_minute_passes_between_codes_even_when_no_answer_came_or_the_login_was_saved_meanwhile(self):
        self.ready()
        self.codes.down = "silent"
        with self.assertRaises(logins.NoAnswer):
            self.send()
        self.codes.down = False
        with self.assertRaises(logins.TooSoon):
            self.send()
        self.assertEqual(self.codes.paths(), ["/code/send"])
        self.later()
        exchange = logins._exchange

        def saved_meanwhile(*a, **k):
            core._change_secrets(self.root, lambda s: s["petshop"].update(filled="another device"))
            return exchange(*a, **k)
        with mock.patch.object(logins, "_exchange", saved_meanwhile), self.assertRaises(logins.NotReady):
            self.send()
        with self.assertRaises(logins.TooSoon):
            self.send()
        self.assertEqual(self.codes.paths(), ["/code/send"] * 2)

    def test_a_lifetime_over_waits_for_the_operator(self):
        self.ready(lifetime=3600)
        self.send()
        self.enter()
        self.assertEqual(self.state(), "ready")
        core._change_secrets(self.root, lambda s: s["petshop"]["session"].update(until=time.time() - 1))
        self.assertEqual(self.state(), "code")

    def test_a_401_for_another_reason_does_not_cost_a_code_when_the_recipe_says_how_a_session_ends(self):
        self.ready()
        self.send()
        self.enter()
        self.age(3000)
        self.assertIn("HTTP 401", self.get("/forbidden"))
        self.assertEqual(self.state(), "ready")
        rec = {**self.entry()["recipe"], "expired": None}
        self.assertTrue(logins.ended(rec, 401, b"{}"))

    def test_a_wrong_code_is_said_without_it_and_the_right_one_still_works(self):
        self.ready()
        self.send()
        with self.assertRaises(logins.NotReady) as e:
            self.enter("000111")
        self.assertIn("2018", str(e.exception))
        self.assertNotIn("000111", str(e.exception) + json.dumps(self.entry()) + self.ok("secret_list"))
        self.assertEqual((self.state(), logins.shown(self.entry())["code"]["sent"]), ("code", True))
        self.enter()
        self.assertIsNone(logins.shown(self.entry())["problem"])

    def test_a_code_is_asked_for_at_most_once_a_minute_even_after_saving_again(self):
        self.ready()
        self.send()
        self.fill()                                  # the same values: the code already sent is still good
        self.assertRaises(logins.TooSoon, self.send)
        self.assertEqual(self.codes.paths(), ["/code/send"])
        self.enter()
        self.later()
        self.fill("other@example.com", "")
        self.assertRaises(logins.TooSoon, self.enter)    # another account: its code was never asked for
        self.send()
        self.assertEqual(self.codes.asked[-1][1]["email"], "other@example.com")

    def test_a_refused_request_for_a_code_is_a_problem_though_http_says_200(self):
        self.ready()
        self.codes.send_says = 9002
        with self.assertRaises(logins.NotReady) as e:
            self.send()
        self.assertIn("too many codes", str(e.exception))
        shown = logins.shown(self.entry())
        self.assertEqual((shown["state"], shown["code"]["sent"]), ("code", False))
        self.assertIn("9002", shown["problem"])
        self.codes.down = True
        self.later()
        self.assertRaises(logins.NotReady, self.send)
        self.later()
        self.assertRaises(logins.TooSoon, self.send)     # HTTP 429 is waited out

    def test_a_preparing_request_that_fails_is_named_and_nothing_goes_on(self):
        rec = self.recipe()
        rec["login"]["before"][0]["keep"] = {"k": "data.missing"}
        self.ok("secret_login", name="petshop", **rec)
        self.fill()
        self.send()
        with self.assertRaises(logins.NotReady) as e:
            self.enter()
        self.assertIn("/key/sign: HTTP 200", str(e.exception))
        self.assertIn("no value at data.missing", str(e.exception))
        self.assertEqual(self.codes.paths(), ["/code/send", "/key/sign"])

    def test_a_password_first_and_then_a_code_with_what_the_first_answer_gave(self):
        rec = self.recipe()
        rec["login"]["code"].update(form={"email": "{{username}}", "password": "{{password}}"},
                                    keep={"challenge": "data.challenge"})
        rec["login"]["form"]["challenge"] = "{{challenge}}"
        self.ok("secret_login", name="petshop", **rec)
        self.assertEqual(logins.shown(self.entry())["needs"], ["username", "password"])
        self.fill()
        self.send()
        self.assertEqual(self.codes.asked[0][1]["password"], PASSWORD)
        self.assertIn(CHALLENGE, redact.instance_values(self.root))
        self.enter()
        self.assertEqual(self.codes.asked[-1][1]["challenge"], CHALLENGE)
        out = self.get()
        self.assertNotIn(CHALLENGE, out)                 # masked after its use too
        self.assertIn("Exampleland", out)                # a short kept value is a word, not a secret

    def test_an_authenticator_app_needs_no_request(self):
        rec = self.recipe()
        del rec["login"]["code"]
        self.ok("secret_login", name="petshop", **rec)
        self.fill()
        self.assertEqual(logins.shown(self.entry())["code"], {"sends": False, "sent": False})
        self.assertRaises(ValueError, self.send)
        self.enter()
        self.assertEqual(self.state(), "ready")

    def test_the_operator_reads_every_place_and_a_change_of_any_request_waits(self):
        self.ready()
        uses = logins.shown(self.entry())["uses"]
        self.assertIn(f"user name, as typed, in the form field “email”, to {self.codes.base}/code/send", uses)
        self.assertIn("one-time code, as typed, in the form field “code”", uses)
        for change in (lambda r: r["login"]["code"].update(url=self.codes.base + "/elsewhere"),
                       lambda r: r["login"]["before"][0].update(url=self.codes.base + "/elsewhere")):
            rec = self.recipe()
            change(rec)
            self.assertIn("waits for the operator", self.ok("secret_login", name="petshop", **rec))
            self.assertEqual(self.state(), "changed")

    def test_recipes_that_do_not_hold_together_are_refused(self):
        def bad(why, change):
            rec = self.recipe()
            change(rec["login"])
            out = self.call("secret_login", name="bad", **rec)
            self.assertFalse(out["ok"], why)
            self.assertIn(why, out["error"])
        bad("not among hosts", lambda r: r["code"].update(url="https://elsewhere.example/send"))
        bad("not among hosts", lambda r: r["before"][0].update(url="https://elsewhere.example/send"))
        bad("never uses {{code}}", lambda r: r["form"].pop("code"))
        bad("login.code uses {{code}}", lambda r: r["code"]["form"].update(x="{{code}}"))
        bad("login.before[0] uses {{major}}", lambda r: r["before"][0]["query"].update(x="{{major}}"))
        bad("not a new name", lambda r: r["before"][1]["keep"].update(code="data.x"))
        bad("not a new name", lambda r: r["before"][1]["keep"].update(k="data.x"))
        bad("does not take before", lambda r: r["code"].update(before=[]))
        bad("is a GET", lambda r: r["before"][1].update(form={"a": "b"}))
        bad("at most 4", lambda r: r.update(before=r["before"] * 3))
        bad("login.code.ok is", lambda r: r["code"].update(ok={"path": "code"}))


class CodeVerbTest(CodeCase):
    verb = VerbTest.verb

    def row(self, *args, stdin="{}"):
        code, out, err = self.verb(*args, "--json", stdin=stdin)
        self.assertNotIn(CODE, out + err)
        said = json.loads(out.splitlines()[-1])
        return code, said, said["keys"][0]["login"] if said.get("keys") else None

    def test_saving_asks_for_the_code_and_the_code_signs_in(self):
        self.ok("secret_login", name="petshop", **self.recipe())
        digest = "--digest=" + self.row("list")[2]["digest"]
        code, said, login = self.row("login", "petshop", digest, stdin=json.dumps({"username": USER, "password": ""}))
        self.assertEqual((code, login["state"], login["code"], said.get("warning")), (0, "code", {"sends": True, "sent": True}, None))
        _, said, login = self.row("code", "petshop", stdin=json.dumps({"code": "111222"}))
        self.assertEqual((login["state"], said.get("warning")), ("code", None))
        self.assertIn("2018", login["problem"])
        _, said, login = self.row("code", "petshop")
        self.assertIn("less than a minute", said["warning"])     # said though an older problem is kept
        code, said, login = self.row("code", "petshop", stdin=json.dumps({"code": CODE}))
        self.assertEqual((code, login["state"], login["problem"]), (0, "ready", None))

    def test_on_a_terminal_no_password_is_asked_for_and_the_end_of_input_is_no_crash(self):
        self.ok("secret_login", name="petshop", **self.recipe())
        with mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", return_value=USER), \
                mock.patch.object(cli, "instance_root", lambda n: self.root), \
                mock.patch("getpass.getpass", side_effect=[EOFError, "", CODE]) as prompt, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            stdin.isatty.return_value = True
            self.assertEqual(cli.main(["secret", "wisp", "login", "petshop"]), 1)
            self.assertIn("the service has sent you a code", out.getvalue())
            self.assertIn("no code entered", err.getvalue())
            self.assertEqual([c.args[0][:4] for c in prompt.call_args_list], ["code"])
            self.later()
            self.assertEqual(cli.main(["secret", "wisp", "code", "petshop"]), 0)     # blank: a new one, then typed
        self.assertEqual((self.state(), self.codes.paths().count("/code/send")), ("ready", 2))

    def test_a_login_deleted_while_its_code_is_asked_for_is_said(self):
        self.ok("secret_login", name="petshop", **self.recipe())
        fill = logins.fill

        def then_deleted(root, *a):
            fill(root, *a)
            core.delete_secret(root, "petshop")
        with mock.patch.object(logins, "fill", then_deleted):
            code, said, _ = self.row("login", "petshop", stdin=json.dumps({"username": USER}))
        self.assertIn("no login named", said["warning"])
        self.assertEqual(self.codes.asked, [])

    def test_a_login_without_a_code_has_no_code_step(self):
        self.ok("secret_login", name="petshop", hosts=["127.0.0.1"], send={"headers": {"X-P": "{{password|md5}}"}})
        self.fill()
        self.assertNotIn("code", logins.shown(self.entry()))
        self.assertEqual(self.row("code", "petshop")[1]["code"], "not_found")
        self.assertEqual(self.row("code", "nothing")[1]["code"], "not_found")


del LoginCase, VerbTest                          # their own module runs them


if __name__ == "__main__":
    unittest.main()

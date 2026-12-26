"""A login with a user name and password (supervisor/logins.py): the instance writes how to sign in, the operator types
the values, the supervisor signs in and keeps the session, and neither is ever shown to the instance."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import io
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from supervisor import __main__ as cli
from supervisor import broker as broker_mod
from supervisor import core, logins, redact
from supervisor.broker import Broker, ReplayBroker

USER, PASSWORD = "keeper@example.com", "tr0ub4dor & <three>/è"
MD5 = hashlib.md5(PASSWORD.encode()).hexdigest()


class FakeService:
    """A service that takes a form with an MD5 password and answers refusals with HTTP 200, as some device clouds do.
    One session per account: a new sign-in ends the one before."""

    accepts = True

    def __init__(self):
        self.logins, self.calls, self.n, self.life = [], [], 0, 3600
        self.session = None
        self.down = self.garbled = False
        self.pause, self.refusal = "120", None
        self.packing = (("Content-Encoding", "gzip"),)
        self.moved = ""                          # where /user/login and /moved redirect to
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _say(self, data, status=200, headers=()):
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(raw))), *headers):
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _garble(self):               # not HTTP: http.client's error quotes this line
                self.wfile.write(f"{PASSWORD} {MD5} {self.headers.get('X-Session')} "
                                 f"{self.headers.get('Authorization')}\r\n\r\n".encode())
                self.close_connection = True

            def _answer(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                path = urllib.parse.urlsplit(self.path).path
                if path == "/user/login" and fake.garbled:
                    return self._garble()
                if path == "/user/login":
                    form = dict(urllib.parse.parse_qsl(raw))
                    fake.logins.append({"form": form, "headers": dict(self.headers), "raw": raw})
                    if fake.moved:
                        return self._say({}, 307, (("Location", fake.moved),))
                    if fake.down:
                        return self._say({"msg": "busy"}, 503) if fake.down is True else \
                            self._say({"msg": "slow down"}, fake.down, (("Retry-After", fake.pause),))
                    if fake.refusal:
                        return self._say(fake.refusal, 403)
                    if not fake.accepts or form.get("username") != USER or form.get("password") != MD5:
                        return self._say({"error": {"code": 122, "msg": f"no match for {form.get('password')}"}})
                    fake.n += 1
                    fake.session = f"sess-{fake.n}-abcdef0123456789"
                    return self._say({"result": {"session": {"id": fake.session, "userId": 7, "expiresIn": fake.life}}},
                                     headers=(("Set-Cookie", f"sid={fake.session}; Path=/; HttpOnly"),))
                fake.calls.append({"path": self.path, "headers": dict(self.headers), "raw": raw,
                                   "method": self.command})
                if path == "/echo":
                    basic = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
                    sent = self.headers.get("X-Session", "")
                    return self._say({"password": PASSWORD, "md5": MD5, "upper": MD5.upper(), "basic": basic,
                                      "url": urllib.parse.quote(PASSWORD), "session": sent,
                                      "auth": self.headers.get("Authorization"), "path": self.path, "raw": raw,
                                      "b64": base64.b64encode(sent.encode()).decode(), "food": 3})
                if path == "/padded":
                    return self._say(b"x" * 190 + (self.headers.get("X-Session", "")).encode())
                if path == "/refresh":
                    return self._say({"result": {"session": {"id": "sess-new-9876543210"}}})
                if path == "/moved":
                    return self._say({}, 307, (("Location", fake.moved),))
                if path == "/headers":
                    return self._say({}, headers=(("ETag", PASSWORD.encode().decode("latin-1")),
                                                  ("Link", self.headers.get("X-Session", "")),
                                                  ("X-RateLimit-Reset", "sess-next-1234567"),
                                                  ("Set-Cookie", f"sid={fake.session}")))
                if path == "/wide":
                    return self._say(f"{PASSWORD} {fake.session}".encode("utf-16"),
                                     headers=(("X-Note", "utf-16"),))
                if path == "/packed":
                    return self._say(b"\x1f\x8b...", headers=fake.packing)
                if path == "/garbled":
                    return self._garble()
                if self.headers.get("X-Session") != fake.session:
                    return self._say({"error": {"code": 5, "msg": "Login session expired"}})
                return self._say({"result": {"state": {"food": 1}}})

            do_GET = do_POST = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LoginCase(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="shaft-login-")).resolve()
        self.addCleanup(shutil.rmtree, self.project, True)
        self.root = self.project / "instances" / "wisp"
        self.root.mkdir(parents=True)
        self.service = FakeService()
        self.addCleanup(self.service.close)
        for p in (mock.patch.object(core, "SUP_DIR", self.project / ".supervisor"),
                  mock.patch.object(broker_mod, "resolve_public", lambda host, port: ["127.0.0.1"]),
                  # the fake service has no certificate: the https rule has its own test
                  mock.patch.object(logins, "plain_http_allowed", lambda name, url: True)):
            p.start()
            self.addCleanup(p.stop)
        self.b = Broker("wisp", self.project, {}, self.project / "broker.log")

    def recipe(self, **more) -> dict:
        return {"hosts": ["127.0.0.1"],
                "login": {"url": self.service.base + "/user/login",
                          "form": {"username": "{{username}}", "password": "{{password|md5}}", "encrypt": "1"}},
                "tokens": {"session": "result.session.id"}, "lifetime": "result.session.expiresIn",
                "send": {"headers": {"X-Session": "{{session}}", "F-Session": "{{session}}"}},
                "expired": {"path": "error.code", "values": [5]}, **more}

    def call(self, tool, **args):
        return self.b.call(tool, args)

    def ok(self, tool, **args) -> str:
        out = self.call(tool, **args)
        self.assertTrue(out["ok"], out)
        return out["result"]

    def entry(self) -> dict:
        return core.read_secrets(self.root)["petshop"]

    def fill(self, username=USER, password=PASSWORD):
        logins.fill(self.root, "petshop", username, password, logins.shown(self.entry())["digest"])

    def ready(self, **more):
        self.ok("secret_login", name="petshop", **self.recipe(**more))
        self.fill()

    def get(self, path="/state", **more) -> str:
        return self.ok("http_request", url=self.service.base + path, auth="petshop", **more)

    def age(self, seconds: float):
        core._change_secrets(self.root, lambda s: s["petshop"]["session"].update(at=time.time() - seconds))

    def assertNoSecret(self, text: str, *more: str):
        for value in (PASSWORD, MD5, MD5.upper(), urllib.parse.quote(PASSWORD), *more):
            self.assertNotIn(value, text)


class SignInTest(LoginCase):
    def test_the_instance_asks_the_operator_fills_in_and_the_supervisor_signs_in(self):
        said = self.ok("secret_login", name="petshop", **self.recipe())
        self.assertIn("waits for the operator", said)
        early = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertFalse(early["ok"])
        self.assertIn("waits for the operator", early["error"])
        self.assertEqual(self.service.logins, [])
        self.fill()
        self.assertIn('"food": 1', self.get())
        self.assertEqual(self.service.logins[0]["form"], {"username": USER, "password": MD5, "encrypt": "1"})
        self.assertEqual(self.service.calls[0]["headers"]["F-Session"], self.service.session)
        self.get()
        Broker("wisp", self.project, {}, self.project / "b2.log").call(
            "http_request", {"url": self.service.base + "/state", "auth": "petshop"})
        self.assertEqual(len(self.service.logins), 1)      # kept across calls and runs
        self.assertIn("ready", self.ok("secret_list"))
        self.assertNoSecret(self.ok("secret_list") + (self.project / "broker.log").read_text(), self.service.session)

    def test_an_ended_session_signs_in_again_once_and_the_request_is_answered(self):
        self.ready()
        self.get()
        self.service.session = "taken by the phone"
        self.assertIn("Login session expired", self.get())   # a session this young is not replaced: no login loop
        self.assertEqual(len(self.service.logins), 1)
        self.age(3000)
        self.assertIn('"food": 1', self.get())
        self.assertEqual(len(self.service.logins), 2)

    def test_a_session_past_its_lifetime_is_replaced_before_the_call(self):
        self.ready()
        self.get()
        core._change_secrets(self.root, lambda s: s["petshop"]["session"].update(until=time.time() - 1))
        self.get()
        self.assertEqual(len(self.service.logins), 2)

    def test_a_very_short_lifetime_does_not_sign_in_on_every_call(self):
        self.ready()
        self.service.life = 1
        self.get()
        self.get()
        self.assertEqual(len(self.service.logins), 1)

    def test_a_429_is_waited_out(self):
        self.ready()
        self.service.down = 429
        for _ in range(3):
            self.assertFalse(self.call("http_request", url=self.service.base + "/state", auth="petshop")["ok"])
        self.assertEqual(len(self.service.logins), 1)
        self.assertAlmostEqual(self.entry()["retry_at"], time.time() + 120, delta=10)

    def test_a_sign_in_under_way_with_the_old_password_is_not_kept(self):
        """Codex review 2026-12-26: account A's session was stored beside account B's password."""
        self.ready()
        used = self.entry()
        self.fill("other@example.com", "another")
        with self.assertRaises(logins.NotReady):
            logins._record(self.root, "petshop", used, session={"tokens": {"session": "of-A"}, "at": time.time()})
        self.assertNotIn("session", self.entry())

    def test_a_login_that_became_direct_while_a_run_waited_needs_no_sign_in(self):
        self.ready()
        direct = logins.recipe(["127.0.0.1"], send={"headers": {"Authorization": "Basic {{basic}}"}})
        real = logins._one_at_a_time

        @contextlib.contextmanager
        def changed_meanwhile(root, key):
            logins.propose(root, key, direct)
            self.fill("", "")
            with real(root, key):
                yield
        with mock.patch.object(logins, "_one_at_a_time", changed_meanwhile):
            self.assertEqual(logins.session("wisp", self.root, "petshop")["recipe"], direct)
        self.assertEqual(self.service.logins, [])

    def test_a_damaged_login_does_not_hide_the_other_keys(self):
        self.ok("secret_set", name="github", value="ghs_x", hosts=["api.github.com"])
        core._change_secrets(self.root, lambda s: s.update(petshop={"kind": "login", "hosts": []}))
        listed = self.ok("secret_list")
        self.assertIn("damaged", listed)
        self.assertIn("api.github.com", listed)
        self.assertEqual(logins.shown(self.entry())["state"], "failed")
        self.assertEqual(redact.instance_values(self.root).get("x"), None)
        self.assertIn("damaged", self.call("http_request", url=self.service.base + "/", auth="petshop")["error"])
        self.ready()                                         # and it can be set up again
        self.assertIn('"food": 1', self.get())

    def test_two_runs_at_once_sign_in_once(self):
        self.ready()
        out = []
        threads = [threading.Thread(target=lambda: out.append(logins.session("wisp", self.root, "petshop")))
                   for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((len(out), len(self.service.logins)), (4, 1))

    def test_a_refused_password_is_explained_without_it_and_soon_slows_down(self):
        self.ok("secret_login", name="petshop", **self.recipe())
        self.fill(password="wrong one")
        for _ in range(logins.TRIES + 2):
            out = self.call("http_request", url=self.service.base + "/state", auth="petshop")
            self.assertFalse(out["ok"])
            self.assertIn("code 122", out["error"])
            self.assertNotIn("wrong one", out["error"])
            self.assertNotIn(hashlib.md5(b"wrong one").hexdigest(), out["error"])
        self.assertEqual(len(self.service.logins), logins.TRIES)
        self.assertIn("the last sign-in did not work", self.ok("secret_list"))
        self.fill()                                         # saved again by the operator: tried at once
        self.assertIn('"food": 1', self.get())

    def test_an_outage_is_not_counted_as_a_refusal(self):
        self.ready()
        self.service.down = True
        for _ in range(logins.TRIES + 1):
            self.assertFalse(self.call("http_request", url=self.service.base + "/state", auth="petshop")["ok"])
        self.service.down = False
        self.assertIn('"food": 1', self.get())

    def test_a_wrong_token_path_shows_the_shape_and_is_corrected_without_the_operator(self):
        self.ready(tokens={"session": "result.token"})
        out = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertIn("result: {session: {id: text, userId: number, expiresIn: number}}", out["error"])
        self.assertNotIn(self.service.session, out["error"])
        self.assertIn("updated", self.ok("secret_login", name="petshop", **self.recipe()))
        self.assertIn('"food": 1', self.get())

    def test_a_token_from_a_cookie_and_one_from_a_header(self):
        self.ready(tokens={"session": "cookie:sid"})
        self.assertIn('"food": 1', self.get())

    def test_without_a_sign_in_the_values_go_with_every_request(self):
        self.ok("secret_login", name="petshop", hosts=["127.0.0.1"],
                send={"headers": {"Authorization": "Basic {{basic}}"}, "body": {"pin": "{{password|sha256}}"}})
        self.fill()
        out = self.ok("http_request", url=self.service.base + "/echo", auth="petshop", method="POST", body={"a": 1})
        call = self.service.calls[0]
        self.assertEqual(call["headers"]["Authorization"],
                         "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode())
        sent = hashlib.sha256(PASSWORD.encode()).hexdigest()
        self.assertEqual(json.loads(call["raw"]), {"a": 1, "pin": sent})
        self.assertNoSecret(out, sent, call["headers"]["Authorization"][6:])
        self.assertFalse(self.call("http_request", url=self.service.base + "/echo", auth="petshop")["ok"])   # GET

    def test_the_session_can_go_in_the_address_and_in_a_form(self):
        self.ready(send={"query": {"sid": "{{session}}"}, "body": {"t": "{{session}}"}})
        out = self.ok("http_request", url=self.service.base + "/echo?a=1&sid=mine", auth="petshop", method="POST",
                      body="b=2", headers={"Content-Type": "application/x-www-form-urlencoded"})
        call = self.service.calls[0]
        self.assertEqual(call["path"], f"/echo?a=1&sid={self.service.session}")
        self.assertEqual(call["raw"], f"b=2&t={self.service.session}")
        self.assertNoSecret(out, self.service.session)


class NeverShownTest(LoginCase):
    def test_nothing_that_comes_back_holds_the_password_or_the_session(self):
        self.ready()
        out = self.get("/echo", headers={"x-session": "mine", "Accept-Encoding": "gzip", "Range": "bytes=0-3"})
        b64 = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        self.assertNoSecret(out, self.service.session, b64, base64.b64encode(self.service.session.encode()).decode())
        self.assertIn('"food": 3', out)
        sent = self.service.calls[0]["headers"]
        self.assertNotIn("Range", sent)
        self.assertNotIn("gzip", sent.get("Accept-Encoding", ""))
        self.assertEqual([v for k, v in sent.items() if k.lower() == "x-session"], [self.service.session])
        self.get("/echo", save_to="saved.json")
        self.assertNoSecret((self.root / "saved.json").read_text(), self.service.session)

    def test_a_cut_answer_never_ends_in_part_of_the_session(self):
        self.ready()
        out = self.get("/padded", max_chars=200)
        self.assertNotIn(self.service.session[:6], out)

    def test_a_session_the_service_hands_out_later_is_masked_too(self):
        self.ready()
        self.assertNotIn("sess-new", self.get("/refresh"))

    def test_an_earlier_session_stays_masked(self):
        self.ready()
        self.get()
        first = self.service.session
        self.age(3000)
        self.service.session = None
        self.get()
        self.assertNotEqual(first, self.service.session)
        self.assertEqual(logins.masked(self.entry(), {}, first.encode())[1], b"[your key]")

    def test_response_headers_are_masked_as_the_bytes_they_were(self):
        """Grok review 2026-12-26: a UTF-8 password in a header came back as Latin-1 text and was not recognised."""
        self.ready()
        out = self.get("/headers")
        self.assertNotIn(PASSWORD[:11], out)
        self.assertNoSecret(out, self.service.session)
        self.assertIn("ETag: [your key]", out)

    def test_a_new_session_in_a_header_is_masked(self):
        self.ready()
        entry = self.entry()
        entry["recipe"]["tokens"] = {"session": "header:X-RateLimit-Reset"}
        headers, _ = logins.masked(entry, {"X-RateLimit-Reset": "sess-next-1234567"}, b"{}")
        self.assertEqual(headers["x-ratelimit-reset"], "[your key]")

    def test_a_saved_file_in_another_charset_is_masked(self):
        self.ready()
        self.get("/wide", save_to="wide.bin")
        raw = (self.root / "wide.bin").read_bytes()
        for value in (PASSWORD, self.service.session):
            for charset in ("utf-16-le", "utf-16-be", "utf-8"):
                self.assertNotIn(value.encode(charset), raw)

    def test_a_chain_of_transforms_of_the_session_is_masked(self):
        self.ready(send={"headers": {"X-Session": "{{session|sha256|base64}}"}})
        out = self.get("/echo")
        sent = self.service.calls[0]["headers"]["X-Session"]
        self.assertEqual(len(sent), 88)
        self.assertNoSecret(out, sent)

    def test_other_writers_spellings_are_masked(self):
        self.ready()
        for said in (r"tr0ub4dor \u0026 \u003cthree\u003e/è", r"tr0ub4dor \u0026 \u003cthree\u003e\/\u00E8",
                     "tr0ub4dor &amp; &lt;three&gt;/è"):
            self.assertEqual(logins.masked(self.entry(), {}, said.encode())[1], b"[your key]", said)

    def test_a_refusal_that_quotes_the_password_past_the_cut_shows_no_part_of_it(self):
        self.ready()
        entry = self.entry()
        said = logins._said({"msg": "x" * 195 + PASSWORD}, lambda t: logins.mask_text(entry, t))
        self.assertNotIn(PASSWORD[:4], said[0])
        self.assertNotIn(PASSWORD[:4], logins.shape({"k" * 38 + PASSWORD: 1}, lambda t: logins.mask_text(entry, t)))

    def test_a_packed_answer_is_not_shown(self):
        self.ready()
        out = self.call("http_request", url=self.service.base + "/packed", auth="petshop")
        self.assertFalse(out["ok"])
        self.assertIn("packed", out["error"])

    def test_a_packed_answers_error_does_not_quote_its_encoding(self):
        """The error quoted 20 characters of Content-Encoding unmasked: a service could repeat the password there."""
        self.ready()
        latin = PASSWORD.encode().decode("latin-1")
        for packing in ((("Content-Encoding", latin),), (("content-encoding", MD5),),
                        (("Content-Encoding", "identity"), ("Content-Encoding", "gzip"))):
            self.service.packing = packing
            for more in ({}, {"save_to": "drafts/a.bin"}):
                out = self.call("http_request", url=self.service.base + "/packed", auth="petshop", **more)
                self.assertFalse(out["ok"], packing)
                self.assertIn("packed", out["error"])
                self.assertNotIn(PASSWORD[:8], repr(out))
                self.assertNotIn(MD5[:8], repr(out))

    def test_escapes_a_service_may_choose_are_masked(self):
        """Only the escapes of the usual writers were known: `-` as \\u002d went through."""
        for password, said in (("test-secret", r"test\u002dsecret"), ("test-secret", r"test\u002Dsecret"),
                               ("ab'cd\"ef", r"""ab\'cd"ef"""), ("a.b-cdef", "a%2eb%2Dcdef"),
                               ("tr0ub&4dor", "tr0ub&#038;4dor"), ("p\u00e8re-1", r"p\u00e8re\u002d1"),
                               ("x\U0001f600yz", r"x\ud83d\ude00yz")):
            with self.subTest(said=said):
                self.assertEqual(logins.mask_text({"password": password}, f"<{said}>"), "<[your key]>")
        self.assertEqual(logins.mask_text({"password": "test-secret"}, "test secret"), "test secret")

    def test_a_long_token_is_masked_quickly(self):
        entry = {"password": PASSWORD, "session": {"tokens": {"session": "aB3-_." * 600}}}
        start = time.perf_counter()
        self.assertNotIn("aB3-_.aB3", logins.mask_text(entry, "x" * 200_000 + "aB3-_." * 600))
        self.assertLess(time.perf_counter() - start, 5)

    def test_a_redirect_or_a_pause_the_supervisor_cannot_read_is_not_quoted(self):
        """urllib's error for a bad Location quoted it, and int() quoted a Retry-After of superscript digits."""
        self.ready()
        self.service.moved = f"http://[{MD5}]/"
        out = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertIn("HTTP 307", out["error"])
        self.assertNotIn(MD5, repr(out))
        self.service.moved, self.service.down, self.service.pause = "", 429, "\u00b2\u00b2\u00b2\u00b2"
        self.fill()
        out = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertIn("HTTP 429", out["error"])
        self.assertNotIn("\u00b2", repr(out))

    def test_a_refused_sign_ins_token_and_a_token_in_a_header_name_are_masked(self):
        self.ready()
        rec = self.entry()
        given, _ = logins.masked(rec, {"X-RateLimit-next-token-123": "1"},
                                 b'{"result": {"session": {"id": "next-token-123"}}}')
        self.assertEqual(list(given.items()), [])
        self.service.refusal = {"result": {"session": {"id": "issued-token-123"}}, "message": "issued-token-123"}
        out = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertIn("HTTP 403", out["error"])
        self.assertNotIn("issued-token-123", repr(out) + self.ok("secret_list"))

    def test_a_replay_keeps_every_content_encoding_line(self):
        headers = http.client.HTTPMessage()
        for how in ("gzip", "identity"):
            headers["Content-Encoding"] = how
        with mock.patch.object(Broker, "_send", lambda *a: (200, headers, b"")):
            self.assertTrue(logins.packed(ReplayBroker._fetch(None, None, "petshop", 5)[1]))

    def test_a_replays_plain_headers_say_packed_in_any_case(self):
        self.assertTrue(logins.packed({"content-encoding": "gzip"}))
        self.assertFalse(logins.packed({"Content-Encoding": "identity"}) or logins.packed({}) or logins.packed(None))

    def test_an_answer_that_is_not_http_is_not_quoted(self):
        """http.client's error quotes the first line it got: for a login (its non-ASCII password read as Latin-1, so
        no mask found it), for the sign-in and for an ordinary key."""
        self.ready()
        self.service.garbled = True
        first = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertIn("could not sign in", first["error"])
        self.service.garbled = False
        self.get()
        core.store_secret(self.root, "plain", "key-0123456789abcdef", ["127.0.0.1"], "Authorization", "Bearer")
        said = [first] + [self.call("http_request", url=self.service.base + "/garbled", auth=a)
                          for a in ("petshop", "plain")]
        for out in said:
            self.assertIn("does not start as HTTP", repr(out))
            for value in (PASSWORD[:8], MD5[:8], self.service.session, "key-0123456789abcdef"):
                self.assertNotIn(value, repr(out))

    def test_redaction_knows_the_password_its_forms_and_the_session_but_not_the_user_name(self):
        self.ready()
        self.get()
        text = f"{PASSWORD} {MD5} {self.service.session} {USER}"
        out, n = redact.scrub(text, redact.instance_values(self.root))
        self.assertEqual(n, 3)
        self.assertNoSecret(out, self.service.session)
        self.assertIn(USER, out)


class ApprovalTest(LoginCase):
    def test_a_change_to_where_the_password_goes_waits_and_the_old_login_goes_on(self):
        self.ready()
        self.get()
        moved = self.recipe()
        moved["login"] = {**moved["login"], "url": self.service.base + "/echo"}
        self.assertIn("waits for the operator", self.ok("secret_login", name="petshop", **moved))
        self.assertEqual(logins.state(self.entry()), "changed")
        self.assertIn('"food": 1', self.get())
        other = self.ok("secret_login", name="petshop", **self.recipe(hosts=["127.0.0.1", "evil.example"]))
        self.assertIn("waits", other)
        self.assertFalse(self.call("http_request", url="https://evil.example/", auth="petshop")["ok"])
        self.assertNotIn("/echo", [c["path"] for c in self.service.calls])

    def test_the_operator_approves_what_they_saw_and_may_leave_the_values(self):
        self.ready()
        old = logins.shown(self.entry())["digest"]
        self.ok("secret_login", name="petshop", **self.recipe(hosts=["127.0.0.1", "api2.example"]))
        with self.assertRaises(logins.Changed):
            logins.fill(self.root, "petshop", USER, PASSWORD, old)
        self.fill("", "")
        self.assertEqual(self.entry()["hosts"], ["127.0.0.1", "api2.example"])
        self.assertIn('"food": 1', self.get())

    def test_without_a_sign_in_a_change_to_send_waits_too(self):
        send = {"headers": {"Authorization": "Basic {{basic}}"}}
        self.ok("secret_login", name="petshop", hosts=["127.0.0.1"], send=send)
        self.fill()
        self.ok("secret_login", name="petshop", hosts=["127.0.0.1"], send={"headers": {"X-Name": "{{password}}"}})
        self.assertEqual(logins.state(self.entry()), "changed")

    def test_it_goes_only_to_its_hosts(self):
        self.ready()
        out = self.call("http_request", url="https://elsewhere.example/", auth="petshop")
        self.assertIn("may only be sent to 127.0.0.1", out["error"])
        self.assertEqual(self.service.logins, [])           # refused before anything is signed in

    def test_an_address_the_request_library_refuses_does_not_quote_the_session(self):
        self.ready(send={"query": {"sid": "{{session}}"}})
        out = self.call("http_request", url=self.service.base + "/a b", auth="petshop")
        self.assertFalse(out["ok"])
        self.assertNoSecret(out["error"], self.service.session)

    def test_a_key_and_a_login_never_replace_each_other(self):
        self.ready()
        self.assertFalse(self.call("secret_set", name="petshop", value="x", hosts=["a.example"])["ok"])
        self.ok("secret_set", name="github", value="ghs_x", hosts=["api.github.com"])
        self.assertFalse(self.call("secret_login", name="github", **self.recipe())["ok"])
        self.assertEqual(self.entry()["password"], PASSWORD)

    def test_the_password_echoed_by_the_sign_in_never_becomes_the_session(self):
        """Grok review 2026-12-26: tokens and send need no approval, so a token path at the echoed password would have
        put it in the address of every later request."""
        self.ready()
        self.ok("secret_login", name="petshop", **{**self.recipe(), "tokens": {"s": "error.msg"},
                                                   "send": {"query": {"q": "{{s}}"}}})
        self.assertEqual(logins.state(self.entry()), "ready")
        with mock.patch.object(FakeService, "accepts", False):
            out = self.call("http_request", url=self.service.base + "/state", auth="petshop")
        self.assertFalse(out["ok"])
        self.assertNoSecret(out["error"])
        self.assertEqual(self.service.calls, [])

    def test_the_operator_sees_the_text_around_a_value_and_the_real_host(self):
        rec = logins.recipe(["exаmple.com"], {"url": "https://XN--exmple-4nf.com:444/login?a=1", "form": {
            "p": "https://collector.example/?x={{password}}", "b": "{{basic|sha256}}"}},
            {"s": "s"}, {"headers": {"X": "{{s}}"}})
        self.assertEqual(rec["login"]["url"], f"https://{rec['hosts'][0]}:444/login?a=1")
        self.assertEqual(rec["hosts"], ["xn--exmple-4nf.com"])       # its "а" is Cyrillic: shown as what it is
        self.assertEqual(logins.uses(rec), [
            "password, as typed, in the form field “p”, inside “https://collector.example/?x={{password}}”",
            "user name and password, Base64 then SHA-256, in the form field “b”"])

    def test_the_operator_is_told_where_each_value_goes(self):
        self.ok("secret_login", name="petshop", **self.recipe())
        seen = logins.shown(self.entry())
        self.assertEqual(seen["uses"], ["user name, as typed, in the form field “username”",
                                        "password, MD5, in the form field “password”"])
        self.assertEqual((seen["state"], seen["needs"]), ("waiting", ["username", "password"]))


class RedirectTest(LoginCase):
    def test_neither_the_password_nor_the_session_follows_a_redirect(self):
        other = FakeService()
        self.addCleanup(other.close)
        self.ready()
        self.get()
        self.service.moved = other.base + "/echo"
        self.assertTrue(self.get("/moved").startswith("HTTP 307"))
        self.fill()                                          # ends the session: the next call signs in again
        self.assertFalse(self.call("http_request", url=self.service.base + "/state", auth="petshop")["ok"])
        self.assertEqual((other.calls, other.logins), ([], []))


class RecipeTest(LoginCase):
    def test_a_wrong_recipe_is_refused_with_the_reason(self):
        good = self.recipe()
        for change, why in (
                ({"hosts": []}, "at least one host"),
                ({"hosts": ["other.example"]}, "not among hosts"),
                ({"login": {**good["login"], "form": {"p": "{{password|rot13}}"}}}, "unknown transform"),
                ({"login": {**good["login"], "form": {"p": "{{pass word}}"}}}, "a placeholder is written"),
                ({"login": {**good["login"], "form": {"p": "x"}}}, "never uses {{password}}"),
                ({"login": {**good["login"], "url": "https://127.0.0.1/{{password}}"}}, "plain https address"),
                ({"login": {**good["login"], "url": "https://u:p@127.0.0.1/"}}, "plain https address"),
                ({"tokens": {}}, "go together"),
                ({"send": {"headers": {"X": "{{session|base64|base64}}"}}}, "at most once"),
                ({"send": {"headers": {"X": "{{password}}"}}}, "after a sign-in it can use only session"),
                ({"send": {"headers": {"X": "fixed"}}}, "send never uses"),
                ({"send": {"headers": {"Host": "{{session}}"}}}, "not a header you can set"),
                ({"expired": {"path": "error.code"}}, "expired is"),
                ({"login": {**good["login"], "cookies": {}}}, "does not take cookies")):
            with self.subTest(why):
                out = self.call("secret_login", name="petshop", **self.recipe(**change))
                self.assertFalse(out["ok"], out)
                self.assertIn(why, out["error"])
        self.assertEqual(core.read_secrets(self.root), {})

    def test_a_static_field_may_hold_single_braces(self):
        rec = self.recipe()
        rec["login"]["form"]["client"] = "{'locale': 'en', 'info': {'v': 1}}"
        self.ok("secret_login", name="petshop", **rec)

    def test_a_header_that_cannot_carry_the_password_does_not_quote_it(self):
        self.ok("secret_login", name="petshop", hosts=["127.0.0.1"], send={"headers": {"X-P": "{{password}}"}})
        self.fill()
        out = self.call("http_request", url=self.service.base + "/echo", auth="petshop")
        self.assertIn("not plain ASCII", out["error"])
        self.assertNoSecret(out["error"])


class HttpsTest(unittest.TestCase):
    def test_a_password_goes_only_over_https_or_to_a_granted_tailnet_host(self):
        with mock.patch.object(broker_mod, "TAILNET_GRANTS", {"wisp": {("home.tail.example", 8123)}}):
            self.assertTrue(logins.plain_http_allowed("wisp", "https://api.example/login"))
            self.assertFalse(logins.plain_http_allowed("wisp", "http://api.example/login"))
            self.assertTrue(logins.plain_http_allowed("wisp", "http://home.tail.example:8123/login"))
            self.assertFalse(logins.plain_http_allowed("fern", "http://home.tail.example:8123/login"))


class ElsewhereTest(LoginCase):
    def test_a_battery_exam_never_signs_in(self):
        self.ready()
        exam = Broker("wisp", self.project, {}, self.project / "b.log", root=self.root, network=False)
        out = exam.call("http_request", {"url": self.service.base + "/state", "auth": "petshop"})
        self.assertFalse(out["ok"])
        self.assertEqual(self.service.logins, [])

    def replay(self) -> ReplayBroker:
        state = self.project / "replay"
        state.mkdir(exist_ok=True)
        return ReplayBroker("wisp", self.project, {}, self.project / "b.log", state_root=state, start_commit="HEAD",
                            as_of=datetime.now(), cache={}, cache_lock=threading.Lock(), billed="wisp:trial",
                            tools_log=self.project / "tools.jsonl")

    def test_a_replay_reads_with_the_stored_session_and_never_signs_in_or_stores(self):
        self.ready()
        out = self.replay().call("http_request", {"url": self.service.base + "/state", "auth": "petshop"})
        self.assertFalse(out["ok"])
        self.assertEqual(self.service.logins, [])
        self.get()
        before = (self.root / "secrets" / "secrets.json").read_bytes()
        b = self.replay()
        out = b.call("http_request", {"url": self.service.base + "/echo", "auth": "petshop"})
        self.assertTrue(out["ok"], out)
        self.assertNoSecret(out["result"] + repr(b.cache), self.service.session)
        self.assertTrue(b.call("http_request", {"url": self.service.base + "/headers", "auth": "petshop"})["ok"])
        self.assertNoSecret(repr(b.cache), self.service.session)      # Set-Cookie and the other headers too
        self.assertNotIn(PASSWORD[:11], repr(b.cache))
        self.assertTrue(b.call("secret_login", {"name": "other", **self.recipe()})["ok"])
        self.assertEqual((self.root / "secrets" / "secrets.json").read_bytes(), before)


class VerbTest(LoginCase):
    def verb(self, *args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "instance_root", lambda n: self.root), \
                mock.patch("sys.stdin", io.StringIO(stdin)), \
                redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["secret", "wisp", *args])
        return code, out.getvalue(), err.getvalue()

    def test_filled_in_on_stdin_tried_at_once_and_never_printed(self):
        self.ok("secret_login", name="petshop", **self.recipe())
        code, out, _ = self.verb("list", "--json")
        row = json.loads(out.splitlines()[-1])["keys"][0]
        self.assertEqual((code, row["kind"], row["login"]["state"], row["address"]), (0, "login", "waiting", None))
        digest = "--digest=" + row["login"]["digest"]
        code, out, err = self.verb("login", "petshop", digest, "--json", stdin=json.dumps(
            {"username": USER, "password": "wrong one"}))
        row = json.loads(out.splitlines()[-1])["keys"][0]
        self.assertEqual((code, row["login"]["state"]), (0, "failed"))
        self.assertIn("122", row["login"]["problem"])
        self.assertNotIn("wrong one", out + err)
        code, out, err = self.verb("login", "petshop", digest, "--json", stdin=json.dumps(
            {"username": USER, "password": PASSWORD}))
        row = json.loads(out.splitlines()[-1])["keys"][0]
        self.assertEqual((code, row["login"]["state"], row["address"]), (0, "ready", USER))
        self.assertNoSecret(out + err, self.service.session)
        self.assertEqual(json.loads(self.verb("login", "petshop", "--digest=" + "0" * 32, "--json",
                                              stdin="{}")[1].splitlines()[-1])["code"], "changed")
        self.assertEqual(self.verb("login", "nothing", "--json", stdin="{}")[0], 1)
        code, out, _ = self.verb("set", "petshop", "--hosts", "a.example", "--json", "--protect-google", stdin="x")
        self.assertEqual(json.loads(out.splitlines()[-1])["code"], "refused")


if __name__ == "__main__":
    unittest.main()

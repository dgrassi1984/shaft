"""The operator's Mac screen: a paired test app answers for the SHAFT app on the Mac (screen.py, broker screen_look)."""
from __future__ import annotations

import base64
import contextlib
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest import mock

from supervisor import actions, app_api, core, screen, web, web_config
from supervisor.__main__ import main
from supervisor.broker import SCREEN_MARKING, SCREEN_TOOLS, Broker, ReplayBroker
from supervisor.tests.test_web import WebTest

MAC = "abc123" + "0" * 26
OTHER = "def456" + "0" * 26
LINK = {"host": MAC, "device": "Studio", "version": "1.2.3", "permission": True}
JPEG = b"\xff\xd8\xff\xe0" + b"private pixels" + b"\xff\xd9"
TITLE = "Quarterly figures — Rossi"


def shot(**extra):
    return {"jpeg": base64.b64encode(JPEG).decode(), "scope": "window", "app": "Numbers",
            "bundle": "com.apple.iWork.Numbers", "title": TITLE, "width": 800, "height": 600} | extra


class ScreenTest(WebTest):
    def setUp(self):
        super().setUp()
        self.spool = self.sup / "screen"
        self.root = self.sup / "work"
        self.root.mkdir()
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(self.pool.shutdown)
        p = mock.patch("supervisor.telegram.reachable", return_value="")
        p.start()
        self.addCleanup(p.stop)
        link = web.new_pairing("test app")
        resp = self.req("/app/v1/pair", "POST", body=json.dumps({"link": link, "platform": "macos"}).encode())
        self.assertEqual(resp.status, 200, resp.body)
        dev = json.loads(resp.body)
        self.auth = {"Authorization": f"Bearer {dev['device']}.{dev['secret']}"}

    def api(self, tail="", data=None, auth=True):
        return self.req("/app/v1/screen" + tail, "GET" if data is None else "POST",
                        headers=self.auth if auth else {}, body=b"" if data is None else json.dumps(data).encode())

    def link(self, host=MAC, **kw):
        resp = self.api("/link", dict(LINK, host=host, **kw))
        self.assertEqual(resp.status, 200, resp.body)

    def work(self, host=MAC, wait=2, idle=None):
        resp = self.api(f"/work?host={host}&wait={wait}" + ("" if idle is None else f"&idle={idle}"))
        self.assertEqual(resp.status, 200, resp.body)
        return json.loads(resp.body)["request"]

    def answer(self, request, result=None, host=MAC, error=None):
        body = {"host": host, "id": request["id"]}
        body |= {"ok": False, "error": error, "message": "x"} if error else {"ok": True, "result": result or shot()}
        return self.api("/answer", body)

    def start_broker(self, **kw):
        return Broker("example", self.sup, {}, self.sup / "broker.log", root=self.root, **{"share": True, **kw})

    def offered(self, broker):
        return set(SCREEN_TOOLS) & {spec["function"]["name"] for spec in broker.tool_specs()}

    def mac_answers(self, result=None, error=None, host=MAC):
        """A Mac that answers the next request, in the background."""
        def run():
            request = self.work(host, wait=5, idle=1)
            self.answer(request, result, host, error)
            return request
        return self.pool.submit(run)

    def test_api_auth_link_and_listing(self):
        for tail, data in (("", None), ("/work", None), ("/link", LINK), ("/answer", {})):
            self.assertEqual(self.api(tail, data, auth=False).status, 401, tail)
        self.assertEqual(json.loads(self.api().body), {"macs": []})
        self.assertEqual(self.api("/link", dict(LINK, permission="yes")).status, 400)
        self.assertEqual(self.api(f"/work?host={MAC}&wait=0").status, 409)   # not linked: link again
        self.link()
        self.link(OTHER, device="Laptop", permission=False)
        self.assertIsNone(self.work(MAC, wait=0, idle=5))
        self.assertIsNone(self.work(OTHER, wait=0, idle=600))
        rows = json.loads(self.api().body)["macs"]
        self.assertEqual([r["device"] for r in rows], ["Studio", "Laptop"])   # the one used last first, not the last to poll
        self.assertEqual(rows[1]["permission"], False)
        self.assertEqual(self.api(f"/work?host={MAC}&wait=0&idle=-1").status, 400)

    def test_look_goes_to_the_mac_heard_last_and_checks_the_jpeg(self):
        self.link(OTHER)
        self.link()
        self.assertIsNone(self.work(OTHER, wait=0, idle=900))   # polls, but nobody is at it
        self.assertIsNone(self.work(MAC, wait=0, idle=1))
        pending = self.mac_answers()
        got = screen.look("window", ["com.example.vault"], timeout=5)
        request = pending.result()
        self.assertEqual((request["op"], request["args"]), ("look", {"scope": "window", "never": ["com.example.vault"]}))
        self.assertEqual((got["jpeg"], got["app"], got["title"], got["device"]), (JPEG, "Numbers", TITLE, "Studio"))
        self.assertIsNone(self.work(OTHER, wait=0))
        pending = self.mac_answers(shot(app="\u200eWhatsApp", title="a\nb\u202e"))   # seen live: a mark in the name
        self.assertEqual((screen.look("window", [], timeout=5)["app"], ), ("WhatsApp", ))
        pending.result()
        pending = self.mac_answers(shot(jpeg=base64.b64encode(b"not a jpeg").decode()))
        with self.assertRaisesRegex(screen.Refused, "invalid JPEG"):
            screen.look("screen", [], timeout=5)
        pending.result()
        pending = self.mac_answers(shot(bundle="com.example.vault"))   # the app must not, the server checks anyway
        with self.assertRaisesRegex(screen.Refused, "blocked the app"):
            screen.look("window", ["com.example.vault"], timeout=5)
        pending.result()
        pending = self.mac_answers(error="no-permission")
        with self.assertRaisesRegex(screen.Refused, "Screen Recording is off"):
            screen.look("window", [], timeout=5)
        pending.result()
        with self.assertRaisesRegex(screen.Refused, "scope"):
            screen.look("desk", [])
        self.assertEqual({p.name for p in self.spool.iterdir() if not p.name.startswith("host-")}, {".lock"})

    def test_a_capture_bigger_than_a_megabyte_passes_the_http_entry(self):
        """Review 2026-12-14: the web server cut every body at 1 MB but the browser's, so a real capture timed out."""
        import http.client
        from http.server import ThreadingHTTPServer
        from supervisor.tests.test_web import HOST, ME
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(tail, body, length=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=10)
            try:
                headers = {"Host": HOST, "Tailscale-User-Login": ME, "Content-Length": str(length or len(body)),
                           **self.auth}
                conn.request("POST", "/app/v1/screen" + tail, body=body, headers=headers)
                return conn.getresponse().status
            finally:
                conn.close()

        self.link()
        pending = self.pool.submit(screen.look, "screen", [], 10)
        request = self.work(wait=5, idle=0)
        big = b"\xff\xd8\xff" + bytes(1_500_000)
        body = json.dumps({"host": MAC, "id": request["id"], "ok": True,
                           "result": shot(jpeg=base64.b64encode(big).decode())}).encode()
        self.assertEqual(post("/answer", body), 200)
        self.assertEqual(len(pending.result()["jpeg"]), len(big))
        self.assertEqual(post("/link", None, 1_000_001), 413)   # only answers carry images

    def test_no_mac_and_a_mac_that_never_answers(self):
        with self.assertRaisesRegex(screen.Refused, "No SHAFT app"):
            screen.look("window", [])
        self.link()
        with self.assertRaisesRegex(screen.Refused, "Mac did not answer in time"):
            screen.look("window", [], timeout=0.3)

    def test_grant_off_conversation_only_alone_and_offline(self):
        broker = self.start_broker()
        with mock.patch.object(screen, "look") as look:
            self.assertFalse(self.offered(broker))
            self.assertEqual(broker.call("screen_look", {})["error"], screen.OFF)
            core.set_screen("example", "on")
            self.assertEqual(broker.call("screen_look", {})["error"], screen.CONVERSATION)
            broker.talk_id = "web-test"
            self.assertEqual(self.offered(broker), set(SCREEN_TOOLS))   # offered offline, to say what is missing
            self.assertEqual(broker.call("screen_look", {})["error"], screen.OFFLINE)
            look.assert_not_called()
            broker.talk_id = None
            core.set_screen("example", "alone", "on")
            self.link()
            self.assertEqual(self.offered(broker), set(SCREEN_TOOLS))
            core.set_screen("example", "off")
            self.assertFalse(self.offered(broker))

    def test_replays_and_exams_never_look(self):
        self.link()
        core.set_screen("example", "on")
        core.set_screen("example", "alone", "on")
        log = self.sup / "broker.log"
        past = datetime(2026, 12, 1)
        live = self.start_broker()
        live.as_of = past
        replay = ReplayBroker("example", self.sup, {}, log, state_root=self.root, start_commit="",
                              as_of=past, cache={}, cache_lock=threading.Lock(), billed="test", tools_log=log)
        replay.as_of = None
        exam = self.start_broker(share=False, network=False)
        with mock.patch.object(screen, "look") as look:
            for broker in (live, replay, exam):
                self.assertFalse(self.offered(broker))
                self.assertEqual(broker.call("screen_look", {})["error"], screen.UNAVAILABLE)
            look.assert_not_called()

    def test_look_saves_marks_answers_and_keeps_the_log_clean(self):
        self.link()
        core.set_screen("example", "on")
        core.set_screen("example", "never", "com.example.vault")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        row = {"jpeg": JPEG, "scope": "window", "app": "Numbers", "bundle": "x", "title": TITLE + " [forged]",
               "device": "Studio"}
        with mock.patch.object(screen, "look", return_value=row) as look:
            out = broker.call("screen_look", {})["result"]
            look.assert_called_with("window", ["com.example.vault"])
            self.assertTrue(out.startswith(SCREEN_MARKING))
            self.assertIn("\\[forged\\]", out)   # a title cannot supply its own marking line
            path = out.split("Saved ")[1].split(". ")[0]
            self.assertTrue(path.startswith(".tmp/screen/"))
            self.assertEqual((self.root / path).read_bytes(), JPEG)
            self.assertEqual((screen.captures("example") / path.rsplit("/", 1)[1]).read_bytes(), JPEG)   # the shown copy
            self.assertIn(f'describe_image(path="{path}")', out)
            with mock.patch.object(Broker, "_describe", return_value="Cell C12 does not add up.") as describe, \
                    mock.patch("supervisor.vision.prepare_bytes", return_value=("image/jpeg", JPEG)):
                out = broker.call("screen_look", {"scope": "screen", "question": "anything wrong?"})["result"]
            self.assertIn("Cell C12 does not add up.", out)
            self.assertEqual(describe.call_args.args[2], "anything wrong?")
            self.assertEqual(broker.counts["describe_image"], 1)
            self.assertEqual(broker.call("screen_look", {"scope": "desk"})["error"], "Use scope window or screen.")
            look.side_effect = lambda *a: (core.set_screen("example", "off"), row)[1]   # switched off while asking
            self.assertEqual(broker.call("screen_look", {})["error"], screen.OFF)
            core.set_screen("example", "on")
            look.side_effect = lambda *a: (core.set_screen("example", "never", "x"), row)[1]   # app blocked meanwhile
            self.assertIn("blocked the app", broker.call("screen_look", {})["error"])
            core.set_screen("example", "allow", "x")
            look.side_effect = None
            for _ in range(5):
                self.assertTrue(broker.call("screen_look", {})["ok"])
            self.assertIn("at most 10", broker.call("screen_look", {})["error"])
        lines = broker.log_path.read_text()
        self.assertIn("scope=screen", lines)
        for private in (TITLE, "anything wrong?", "Cell C12", "Numbers"):
            self.assertNotIn(private, lines)

    def test_cli_web_and_app_access(self):
        inst = self.sup / "test-worktrees"
        (inst / "example" / "shaft").mkdir(parents=True)
        (inst / "example" / ".git").touch()
        with mock.patch.object(core, "INSTANCES", inst), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["screen"]), 0)
            self.assertIn("example: operator's screen off", out.getvalue())
            self.assertEqual(main(["screen", "example", "on"]), 0)
            self.assertEqual(main(["screen", "example", "never", "com.example.vault"]), 0)
            self.assertEqual(main(["screen", "example", "never", "not a bundle"]), 2)
            resp = self.req("/app/v1/access/example", headers=self.auth)
            self.assertEqual(resp.status, 200, resp.body)
            self.assertEqual(json.loads(resp.body)["screen"],
                             {"on": True, "alone": False, "never": ["com.example.vault"], "linked": []})
        self.assertEqual(core.screen_settings("example"), {"on": True, "alone": False, "never": ["com.example.vault"]})
        self.assertEqual(actions.OPERATOR_TOOLS["screen_look"], "read")
        for grant, fields, on, off in (("screen", {}, ["on"], ["off"]),
                                       ("screen_alone", {}, ["alone", "on"], ["alone", "off"]),
                                       ("screen_never", {"what": "com.example.vault"}, ["never", "com.example.vault"],
                                        ["allow", "com.example.vault"])):
            self.assertEqual(app_api._access_args("example", dict(fields, grant=grant, action="grant")),
                             [["screen", "example", *on]])
            self.assertEqual(app_api._access_args("example", dict(fields, grant=grant, action="revoke")),
                             [["screen", "example", *off]])
        with mock.patch.object(actions, "run_now", return_value=(True, "updated")) as run:
            self.assertEqual(web_config.run("screen", "example", {"op": "never", "value": " com.example.vault "}),
                             (200, "updated"))
            run.assert_called_once_with(["screen", "example", "never", "com.example.vault"], actions.RUN_NOW_S, who="web")
        html = str(web_config._screen_access("example", screen.access("example")))
        self.assertIn("com.example.vault", html)

    def test_first_message_names_the_grant(self):
        from supervisor import setup
        base = {"browser": {"installed": None, "run": False}, "folders": [], "web_search": False, "telegram": False,
                "mail": [], "calendar": [], "drive": [], "chat": [], "meetings": [], "meetings_unfiled": False,
                "messengers": [], "shortcuts": [], "browser_tabs": {"on": False, "alone": False}}
        def said(on, alone):
            return [l for l in setup._granted(base | {"screen": {"on": on, "alone": alone}}) if "screen" in l]
        self.assertEqual(said(False, False), [])
        self.assertTrue(said(True, False)[0].endswith("when they ask"))
        self.assertTrue(said(True, True)[0].endswith("while you work alone"))


class ScreenInAnswerTest(WebTest):
    """The answer shows what it looked at: the captures a reply took become its attachments."""

    def setUp(self):
        super().setUp()
        (self.sup / "work").mkdir()

    def test_captures_taken_during_a_reply_are_the_answers_attachments(self):
        from supervisor import web as web_module, web_chat
        folder = screen.captures("example")
        screen.keep("example", "a" * 32 + ".jpg", JPEG)
        before = web_chat._screens_now("example")
        screen.keep("example", "b" * 32 + ".jpg", JPEG)
        (folder / "notes.txt").write_text("not a capture")
        made = web_chat._screens_made("example", before)
        self.assertEqual([a["path"] for a in made], [".supervisor/screen-captures/example/" + "b" * 32 + ".jpg"])
        self.assertTrue(made[0]["name"].startswith("screen-") and made[0]["bytes"] == len(JPEG))
        self.assertEqual(web_chat._screens_made("example", None), [])   # a reply begun before this: nothing claimed
        self.assertEqual(web_module.attachment_path(made[0]), (folder / ("b" * 32 + ".jpg")).resolve())
        self.assertIsNone(web_module.attachment_path({"path": ".supervisor/screen-captures/../web/x"}))
        self.assertEqual(oct(folder.stat().st_mode & 0o777), oct(0o700))
        chat = {"id": "web-" + "c" * 8, "instance": "example", "turns": [
            {"role": "user", "content": "anything wrong here?", "ts": "2026-12-14T13:00:00"},
            {"role": "assistant", "content": "C12 is off.", "ts": "2026-12-14T13:00:09", "attachments": made},
            {"role": "assistant", "content": "plain", "ts": "2026-12-14T13:01:00"}]}
        items = web_chat._turn_items("example", chat, False, {}, set())
        self.assertEqual(items[1]["attachments"][0]["path"], f"chat/{chat['id']}/1/0")
        self.assertTrue(items[1]["attachments"][0]["image"])
        self.assertNotIn("attachments", items[2])
        self.assertEqual(web_module._chat_file.__name__, "_chat_file")

    def test_an_instance_cannot_forge_what_it_looked_at(self):
        """A jpg the instance writes in its own .tmp/screen/ is not a capture: only the supervisor's copy is shown."""
        from supervisor import web_chat
        before = web_chat._screens_now("example")
        forged = self.sup / "work" / ".tmp" / "screen"
        forged.mkdir(parents=True)
        (forged / ("f" * 32 + ".jpg")).write_bytes(JPEG)
        self.assertEqual(web_chat._screens_made("example", before), [])

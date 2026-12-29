"""The operator's browser bridge, with a paired test app and synthetic tabs."""
from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import os
import stat
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

from supervisor import actions, app_api, core, hostspool, tabs, web, web_config
from supervisor.__main__ import main
from supervisor.broker import BROWSER_MARKING, BROWSER_TAB_TOOLS, Broker, ReplayBroker
from supervisor.tests.test_web import HOST, ME, WebTest

FIRST = "abc123" + "0" * 26
SECOND = "def456" + "0" * 26
HANDLE = "abc123/7"
URL = "https://private.example/path"
TITLE = "A page title from the browser"
LINK = {"host": FIRST, "browser": "Example Browser", "version": "0.1.0", "all_sites": True}


def tab(n=7, url=URL, **extra):
    return {"tab": n, "window": 1, "url": url, "title": TITLE, "focused": True, "active": True,
            "last_used": 20, "asleep": False} | extra


def page(url=URL, text="Private page text", selection="Selected text"):
    return {"url": url, "title": TITLE, "kind": "page", "text": text, "selection": selection, "truncated": False}


class BrowserCase(WebTest):
    def setUp(self):
        super().setUp()
        self.spool = self.sup / "browser"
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
        return self.req("/app/v1/browser" + tail, "GET" if data is None else "POST",
                        headers=self.auth if auth else {}, body=b"" if data is None else json.dumps(data).encode())

    def work(self, host=FIRST, wait=10):
        resp = self.api(f"/work?host={host}&wait={wait}")
        self.assertEqual(resp.status, 200, resp.body)
        return json.loads(resp.body)["request"]

    def answer(self, request, result, host=FIRST):
        return self.api("/answer", {"host": host, "id": request["id"], "ok": True, "result": result})

    def link(self, host=FIRST, browser=LINK["browser"], all_sites=True):
        response = self.api("/link", dict(LINK, host=host, browser=browser, all_sites=all_sites))
        self.assertEqual(response.status, 200, response.body)

    def start_call(self, op, args=None, timeout=30):
        return self.pool.submit(tabs.call, op, args or {}, timeout)

    def start_broker(self, **kw):
        return Broker("example", self.sup, {}, self.sup / "broker.log", root=self.root, **{"share": True, **kw})

    def offered(self, broker):
        return set(BROWSER_TAB_TOOLS) & {spec["function"]["name"] for spec in broker.tool_specs()}

    def assert_spool_empty(self):
        self.assertEqual({p.name for p in self.spool.iterdir() if not p.name.startswith("host-")}, {".lock"})


class TabsTest(BrowserCase):
    def test_api_auth_and_hosts(self):
        for tail, data in (("", None), ("/work", None), ("/link", LINK), ("/answer", {})):
            self.assertEqual(self.api(tail, data, auth=False).status, 401, tail)
        self.assertFalse(self.spool.exists())
        self.assertEqual(json.loads(self.api().body), {"browsers": []})
        self.link()
        self.link(SECOND, "Other Browser", all_sites=False)
        found = json.loads(self.api().body)["browsers"]
        self.assertEqual([{k: v for k, v in row.items() if k != "seen"} for row in found],
                         [{"browser": "Example Browser", "version": "0.1.0", "all_sites": True, "outdated": True, "can_act": False},
                          {"browser": "Other Browser", "version": "0.1.0", "all_sites": False, "outdated": True, "can_act": False}])
        self.assertTrue(all(time.time() - row["seen"] < 5 for row in found))
        self.assertEqual(stat.S_IMODE(self.spool.stat().st_mode), 0o700)
        self.assertTrue(all(stat.S_IMODE(file.stat().st_mode) == 0o600 for file in self.spool.iterdir()))
        self.assertEqual(self.api(f"/work?host={FIRST}&wait=26").status, 400)

    def test_two_hosts_once_foreign_duplicate_and_cleanup(self):
        self.link()
        self.link(SECOND, "Other Browser")
        pending = self.start_call("tabs")
        first, second = self.work(), self.work(SECOND)
        self.assertEqual((first["op"], first["args"], second["op"], second["args"]), ("tabs", {}, "tabs", {}))
        self.assertIsNone(self.work(wait=0))
        self.assertIsNone(self.work(SECOND, wait=0))
        self.assertEqual(self.answer(first, {"tabs": [tab()]}, SECOND).status, 409)
        self.assertEqual(self.answer(first, {"tabs": [tab()]}).status, 200)
        self.assertEqual(self.answer(first, {"tabs": [tab()]}).status, 409)
        self.assertEqual(self.answer(second, {"tabs": [tab(8)]}, SECOND).status, 200)
        self.assertEqual([(r["handle"], r["browser"]) for r in pending.result()["tabs"]],
                         [(HANDLE, "Example Browser"), ("def456/8", "Other Browser")])
        self.assert_spool_empty()

        pending = self.start_call("read", {"tab": "def456/8"})
        work = self.work(SECOND)
        self.assertIsNone(self.work(wait=0))
        self.assertEqual((work["op"], work["args"]), ("read", {"tab": 8}))
        self.assertEqual(self.answer(work, page(), SECOND).status, 200)
        self.assertEqual(pending.result(), page())
        self.assert_spool_empty()

    def test_gone_timeout_late_answer_and_sweep(self):
        self.link()
        self.link(SECOND)
        host = self.spool / f"host-{FIRST}.json"
        data = json.loads(host.read_text())
        host.write_text(json.dumps({**data, "seen": time.time() - tabs.LIVE_S - 1}))
        self.assertEqual(len(json.loads(self.api().body)["browsers"]), 1)
        with self.assertRaisesRegex(tabs.Refused, "no longer connected"):
            tabs.call("read", {"tab": HANDLE})
        self.assert_spool_empty()
        pending = self.start_call("read", {"tab": "def456/7"}, timeout=30)
        work = self.work(SECOND)
        clock = SimpleNamespace(time=time.time, monotonic=lambda: time.monotonic() + 60)
        with mock.patch.object(hostspool, "time", clock):
            wake = self.spool / "wake"
            wake.touch()
            wake.unlink()
            with self.assertRaisesRegex(tabs.Refused, "did not answer in time"):
                pending.result()
        self.assertEqual(self.answer(work, page(), SECOND).status, 409)
        self.assertEqual(self.answer({"id": "a" * 32}, page(), SECOND).status, 409)
        self.assert_spool_empty()
        old = self.spool / ("answer-" + "b" * 32 + ".json")
        old.write_text("{}")
        stamp = time.time() - tabs.KEEP_S - 1
        os.utime(old, (stamp, stamp))
        self.api()
        self.assert_spool_empty()

    def test_never_filters_subdomains_and_checks_final_url(self):
        self.link()
        never = [tabs.hostname(" Example.COM. ")]
        permitted = "https://notexample.com/"
        forbidden = ("https://example.com/", "https://deep.sub.example.com/")
        pending = self.start_call("tabs", {"never": never})
        work = self.work()
        self.answer(work, {"tabs": [tab(1, forbidden[0]), tab(2, forbidden[1]), tab(3, permitted), tab(4, "chrome://home")]})
        self.assertEqual([r["url"] for r in pending.result()["tabs"]], [permitted])

        pending = self.start_call("read", {"tab": HANDLE, "never": never})
        work = self.work()
        self.assertEqual(work["op"], "tabs")
        self.answer(work, {"tabs": [tab(7, forbidden[1])]})
        with self.assertRaisesRegex(tabs.Refused, "blocked this site"):
            pending.result()
        self.assertIsNone(self.work(wait=0))

        for op in ("read", "image"):
            pending = self.start_call(op, {"tab": HANDLE, "never": never})
            self.answer(self.work(), {"tabs": [tab(7, permitted)]})
            work = self.work()
            self.assertEqual(work["op"], op)
            self.answer(work, page(forbidden[0]))
            with self.assertRaisesRegex(tabs.Refused, "blocked this site"):
                pending.result()
        self.assert_spool_empty()

    def test_grant_off_conversation_only_alone_and_revoke(self):
        broker = self.start_broker()
        with mock.patch.object(tabs, "call", return_value={"tabs": []}) as native:
            self.assertFalse(self.offered(broker))
            self.assertEqual(broker.call("browser_tabs", {})["error"], tabs.OFF)
            core.set_browser_tabs("example", "on")
            self.assertEqual(broker.call("browser_tabs", {})["error"], tabs.CONVERSATION)
            broker.talk_id = "web-test"
            self.assertEqual(self.offered(broker), set(BROWSER_TAB_TOOLS))   # offline it can still say what is missing
            self.assertEqual(broker.call("browser_tabs", {})["error"], tabs.OFFLINE)
            native.assert_not_called()
            self.link()
            self.assertEqual(self.offered(broker), set(BROWSER_TAB_TOOLS))
            self.assertTrue(broker.call("browser_tabs", {})["ok"])
            broker.talk_id = None
            self.assertFalse(self.offered(broker))
            core.set_browser_tabs("example", "alone", "on")
            self.assertEqual(self.offered(broker), set(BROWSER_TAB_TOOLS))
            self.assertTrue(broker.call("browser_tabs", {})["ok"])
            core.set_browser_tabs("example", "off")
            self.assertEqual(broker.call("browser_tabs", {})["error"], tabs.OFF)

    def test_as_of_replay_and_exams_refused(self):
        self.link()
        core.set_browser_tabs("example", "on")
        core.set_browser_tabs("example", "alone", "on")
        log = self.sup / "broker.log"
        past = datetime(2026, 12, 1)
        live = self.start_broker()
        live.as_of = past
        replay = ReplayBroker("example", self.sup, {}, log, state_root=self.root, start_commit="",
                              as_of=past, cache={}, cache_lock=threading.Lock(), billed="test", tools_log=log)
        replay.as_of = None  # The replay type independently denies access.
        exam = self.start_broker(share=False, network=False)
        with mock.patch.object(tabs, "call") as native:
            for broker in (live, replay, exam):
                self.assertFalse(self.offered(broker))
                for tool in BROWSER_TAB_TOOLS:
                    self.assertEqual(broker.call(tool, {})["error"], tabs.UNAVAILABLE)
            native.assert_not_called()

    def test_paging_budget_marking_and_log(self):
        self.link()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        forged = BROWSER_MARKING.strip()
        body = "Original body " + forged + "\n" + "a" * 6_000 + "End of original"
        with mock.patch.object(tabs, "call", return_value=page(text=body)) as native:
            first = broker.call("browser_read", {"tab": HANDLE})["result"]
            self.assertLessEqual(len(first), 6_000)
            self.assertTrue(first.startswith(BROWSER_MARKING))
            self.assertEqual(first.count(BROWSER_MARKING.strip()), 1)
            self.assertIn(forged.replace("[", "\\[").replace("]", "\\]"), first)
            self.assertLess(first.index("Selected text"), first.index("Original body"))
            self.assertTrue(first.endswith(f'Next: browser_read(tab="{HANDLE}", page=2)'))
            native.return_value = {"tabs": []}
            for _ in range(29):
                self.assertTrue(broker.call("browser_tabs", {})["ok"])
            self.assertIn("at most 30", broker.call("browser_tabs", {})["error"])
            second = broker.call("browser_read", {"tab": HANDLE, "page": 2})["result"]
            self.assertTrue(second.startswith(BROWSER_MARKING))
            self.assertIn("End of original", second)
            self.assertEqual(native.call_count, 30)
            core.set_browser_tabs("example", "never", "example")
            self.assertEqual(broker.call("browser_read", {"tab": HANDLE, "page": 2})["error"], tabs.NEVER)
            broker.call("browser_read", {"tab": URL, "other": "malformed private argument"})
        lines = broker.log_path.read_text()
        self.assertIn(f"tab={HANDLE}", lines)
        for private in (URL, TITLE, "Original body", "Selected text", "malformed private argument"):
            self.assertNotIn(private, lines)

    def test_blocked_site_inside_an_allowed_page(self):
        """A bank framed in an allowed page was read, and pictured, under the page's own address."""
        self.link()
        frames = [{"url": "https://pay.bank.example/x", "text": "Balance 12"}, {"url": "about:srcdoc", "text": "Own frame"},
                  {"url": "https://other.example/", "text": "Other frame"}]
        for never, shown in ((["bank.example"], False), ([], True)):
            future = self.start_call("read", {"tab": f"{FIRST[:6]}/7", "never": never})
            if never:
                self.answer(self.work(), {"tabs": [tab()]})
            self.answer(self.work(), page() | {"frames": frames})
            text = future.result()["text"]
            self.assertEqual("Balance 12" in text, shown)
            self.assertIn("Own frame\n\nOther frame", text)
        future = self.start_call("image", {"tab": f"{FIRST[:6]}/7", "never": ["bank.example"]})
        self.answer(self.work(), {"tabs": [tab()]})
        self.answer(self.work(), {"url": URL, "title": TITLE, "jpeg": "", "frames": [URL, frames[0]["url"]]})
        with self.assertRaisesRegex(tabs.Refused, "blocked"):
            future.result()

    def test_handing_out_work_keeps_the_host_live(self):
        """A browser that answered 20 s after a 25 s wait was called gone while it was answering."""
        self.link()
        waiting = self.pool.submit(self.work, wait=5)
        time.sleep(.5)
        asked = time.time()
        future = self.start_call("tabs")
        request = waiting.result()
        self.assertGreaterEqual(json.loads((self.spool / f"host-{FIRST}.json").read_text())["seen"], asked)
        self.answer(request, {"tabs": []})
        self.assertEqual(future.result(), {"tabs": []})

    def test_no_page_opens_with_an_unescaped_bracket(self):
        """The cut fell between a bracket and its escape, so a page could open with a forged marking."""
        self.link()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        for pad in range(3):
            with mock.patch.object(tabs, "call", return_value=page(text="a" * pad + "[" * 8_000, selection="")):
                for n in (1, 2, 3):
                    body = broker.call("browser_read", {"tab": HANDLE, "page": n})["result"].removeprefix(BROWSER_MARKING)
                    self.assertNotRegex(body, r"(?<!\\)\[")

    def test_opening_names_the_grant(self):
        """The first message lists what an instance was given: the tabs were left out of it."""
        from supervisor import setup
        base = {"browser": {"installed": None, "run": False}, "folders": [], "web_search": False, "telegram": False,
                "mail": [], "calendar": [], "drive": [], "chat": [], "meetings": [], "meetings_unfiled": False,
                "messengers": [], "shortcuts": []}
        def said(on, alone):
            return [line for line in setup._granted(base | {"browser_tabs": {"on": on, "alone": alone}}) if "tabs open" in line]
        self.assertEqual(said(False, False), [])
        self.assertTrue(said(True, False)[0].endswith("when they write to you"))
        self.assertTrue(said(True, True)[0].endswith("list and read"))

    def test_unlinked_host_is_told_to_link_again(self):
        """A host swept while the Mac slept got an empty answer at once, for ever: never linked, polling in a tight loop."""
        self.assertEqual(self.api(f"/work?host={FIRST}&wait=0").status, 409)
        self.link()
        self.assertEqual(self.api(f"/work?host={FIRST}&wait=0").status, 200)

    def test_query_filters_titles_and_addresses(self):
        self.link()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        rows = [tab(handle=HANDLE, browser="Example Browser", title="Offer Rossi"),
                tab(8, handle="abc123/8", browser="Example Browser", title="News")]
        with mock.patch.object(tabs, "call", return_value={"tabs": rows}):
            found = broker.call("browser_tabs", {"query": "rossi offer"})["result"]
            self.assertIn(HANDLE, found)
            self.assertNotIn("abc123/8", found)
            self.assertIn("No open tab matches.", broker.call("browser_tabs", {"query": "nothing"})["result"])

    def test_list_sort_fresh_read_and_image(self):
        self.link()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        jpeg = b"\xff\xd8\xff\xd9"
        rows = [tab(handle=HANDLE, browser="Example Browser", focused=False, last_used=400.25),
                tab(8, handle="abc123/8", browser="Example Browser", asleep=True),
                tab(9, handle="abc123/9", browser="Other Browser", last_used=300)]
        replies = [{"tabs": rows}, page(text="Old page"), page(text="New page"),
                   {"url": URL, "title": TITLE, "jpeg": base64.b64encode(jpeg).decode()}]
        with mock.patch.object(tabs, "call", side_effect=replies):
            listing = broker.call("browser_tabs", {})["result"]
            self.assertLess(listing.index("abc123/9"), listing.index("abc123/8"))
            self.assertLess(listing.index("abc123/8"), listing.index(HANDLE))
            self.assertIn("Example Browser · in front · asleep", listing)
            self.assertIn("Old page", broker.call("browser_read", {"tab": HANDLE})["result"])
            self.assertIn("New page", broker.call("browser_read", {"tab": HANDLE})["result"])
            image = broker.call("browser_image", {"tab": HANDLE})["result"]
        path, = self.root.glob(".tmp/browser/*.jpg")
        self.assertEqual(path.read_bytes(), jpeg)
        self.assertIn(f'describe_image(path="{path.relative_to(self.root)}")', image)
        self.assertTrue(image.startswith(BROWSER_MARKING))
        self.assertTrue(all(actions.OPERATOR_TOOLS[tool] == "read" for tool in BROWSER_TAB_TOOLS))

    def test_answer_only_body_cap_at_http_entry(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(tail, length, body=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)
            try:
                headers = {"Host": HOST, "Tailscale-User-Login": ME, "Content-Length": str(length), **self.auth}
                conn.request("POST", "/app/v1/browser" + tail, body=body, headers=headers)
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        body = json.dumps({"host": FIRST, "id": "a" * 32, "ok": True, "result": {"text": "x" * 1_000_001}}).encode()
        self.assertEqual(post("/answer", len(body), body)[0], 409)
        self.assertEqual(post("/answer", 30_000_001), (413, {"error": {
            "code": "too_large", "message": "Too large: at most 30 MB can be sent at once."}}))
        self.assertEqual(post("/link", 1_000_001)[0], 413)
        self.assertEqual(post("/answer", -1)[0], 400)

    def test_cli_and_access_grant_arguments(self):
        inst = self.sup / "test-worktrees"
        (inst / "example" / "shaft").mkdir(parents=True)
        (inst / "example" / ".git").touch()
        with mock.patch.object(core, "INSTANCES", inst), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["tabs"]), 0)
            self.assertIn("example: operator's open tabs off", out.getvalue())
            self.link()
            for argv in (["on"], ["alone", "on"], ["never", "Blocked.Example."]):
                self.assertEqual(main(["tabs", "example", *argv]), 0)
            self.assertEqual(tabs.access("example"), {"on": True, "alone": True, "act": False, "never": ["blocked.example"],
                                                     "linked": json.loads(self.api().body)["browsers"]})
            for argv in (["allow", "blocked.example"], ["alone", "off"], ["off"]):
                self.assertEqual(main(["tabs", "example", *argv]), 0)
            self.assertEqual(main(["tabs", "example", "never", "https://example.com"]), 2)
        self.assertEqual(core.browser_tabs_settings("example"), {"on": False, "alone": False, "act": False, "never": []})
        for grant, fields, on, off in (("browser_tabs", {}, ["on"], ["off"]),
                                       ("browser_tabs_alone", {}, ["alone", "on"], ["alone", "off"]),
                                       ("browser_act", {}, ["act", "on"], ["act", "off"]),
                                       ("browser_never", {"what": "Blocked.Example"}, ["never", "blocked.example"],
                                        ["allow", "blocked.example"])):
            self.assertEqual(app_api._access_args("example", dict(fields, grant=grant, action="grant")),
                             [["tabs", "example", *on]])
            self.assertEqual(app_api._access_args("example", dict(fields, grant=grant, action="revoke")),
                             [["tabs", "example", *off]])
        with mock.patch.object(actions, "run_now", return_value=(True, "updated")) as run:
            self.assertEqual(web_config.run("tabs", "example", {"op": "never", "value": "Blocked.Example"}),
                             (200, "updated"))
            run.assert_called_once_with(["tabs", "example", "never", "blocked.example"], actions.RUN_NOW_S, who="web")


if __name__ == "__main__":
    unittest.main()


PUBLIC_IP = [(2, 1, 6, "", ("93.184.215.14", 0))]


def resolver(table):
    def lookup(host, *_args, **_kw):
        if host not in table:
            raise OSError("no such host")
        return [(2, 1, 6, "", (address, 0)) for address in table[host]]
    return lookup


class OpenTest(BrowserCase):
    """browser_open: a public page in a background tab of the operator's browser, never a local or blocked one."""

    def setUp(self):
        super().setUp()
        p = mock.patch("supervisor.tabs.socket.getaddrinfo", resolver({
            "news.example": ["93.184.215.14"], "other.example": ["93.184.215.15"],
            "rebind.example": ["93.184.215.16", "192.168.1.1"], "router.example": ["10.0.0.1"],
            "cgnat.example": ["100.101.102.103"]}))
        p.start()
        self.addCleanup(p.stop)

    def link2(self, host=FIRST, browser=LINK["browser"]):
        response = self.api("/link", dict(LINK, host=host, browser=browser, version="0.3.0"))
        self.assertEqual(response.status, 200, response.body)

    def test_openable_refuses_local_private_tailnet_and_blocked(self):
        self.assertEqual(tabs.openable(" https://news.example/a?b=1 ", []), "https://news.example/a?b=1")
        self.assertEqual(tabs.openable("http://93.184.215.14/", []), "http://93.184.215.14/")
        for url in ("http://localhost/", "http://127.0.0.1:8080/", "http://192.168.1.1/", "http://[::1]/",
                    "http://100.100.100.100/", "https://shaft.tail1234.ts.net/", "http://printer.local/",
                    "http://router.example/", "http://rebind.example/", "http://cgnat.example/", "http://intranet/",
                    "https://news.example:8443/", "http://169.254.169.254/latest"):
            with self.assertRaisesRegex(tabs.Refused, "public web sites", msg=url):
                tabs.openable(url, [])
        for url in ("file:///etc/passwd", "javascript:alert(1)", "chrome://settings", "ftp://news.example/",
                    "https://user:pw@news.example/", "", "news.example", "https://news.example/\nx"):
            with self.assertRaises(tabs.Refused, msg=url):
                tabs.openable(url, [])
        with self.assertRaisesRegex(tabs.Refused, "does not lead"):
            tabs.openable("https://missing.example/", [])
        with self.assertRaisesRegex(tabs.Refused, "blocked this site"):
            tabs.openable("https://www.news.example/", ["news.example"])

    def test_open_goes_to_the_extension_and_returns_a_handle(self):
        self.link2()
        pending = self.pool.submit(tabs.open_page, "https://news.example/a", [], 30)
        work = self.work()
        self.assertEqual((work["op"], work["args"]), ("open", {"url": "https://news.example/a"}))
        self.answer(work, {"tab": 12, "window": 1, "url": "https://other.example/b", "title": TITLE, "loading": False})
        self.assertEqual(pending.result(), {"tab": 12, "window": 1, "url": "https://other.example/b", "title": TITLE,
                                            "loading": False, "handle": "abc123/12", "browser": "Example Browser"})
        self.assert_spool_empty()

    def test_landing_on_a_local_or_blocked_site_closes_the_tab(self):
        self.link2()
        for landed, never in (("http://192.168.1.1/", []), ("https://other.example/", ["other.example"])):
            pending = self.pool.submit(tabs.open_page, "https://news.example/a", never, 30)
            self.answer(self.work(), {"tab": 12, "window": 1, "url": landed, "title": TITLE, "loading": False})
            close = self.work()
            self.assertEqual((close["op"], close["args"]), ("close", {"tab": 12}))
            self.answer(close, {"closed": True})
            with self.assertRaisesRegex(tabs.Refused, "tab was closed"):
                pending.result()
        pending = self.pool.submit(tabs.open_page, "https://news.example/a", [], 30)
        self.answer(self.work(), {"tab": 13, "window": 1, "url": "http://10.0.0.9/", "title": TITLE, "loading": False})
        close = self.work()
        self.api("/answer", {"host": FIRST, "id": close["id"], "ok": False, "error": "no-access", "message": "selected"})
        with self.assertRaisesRegex(tabs.Refused, "could not be closed"):
            pending.result()
        self.assert_spool_empty()

    def test_international_names_must_be_ascii(self):
        """Python's IDNA maps faß to fass, the browser to xn--fa-hia: the check would cover another host."""
        with self.assertRaisesRegex(tabs.Refused, "ASCII form"):
            tabs.openable("https://faß.example/", [])

    def test_page_moving_to_a_local_address_after_loading_is_never_shown(self):
        self.link2()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        opened = {"tab": 5, "url": "https://news.example/", "title": "", "handle": "abc123/5", "browser": "Example Browser"}
        with mock.patch.object(tabs, "open_page", return_value=opened), \
                mock.patch.object(tabs, "call", return_value=page("http://192.168.1.1/admin", "Router secrets")), \
                mock.patch.object(tabs, "close", return_value="Its tab was closed.") as close:
            outcome = broker.call("browser_open", {"url": "https://news.example/"})
        self.assertFalse(outcome["ok"])
        self.assertIn("Its tab was closed.", outcome["error"])
        self.assertNotIn("Router secrets", json.dumps(outcome))
        close.assert_called_once_with("abc123", 5)
        self.assertNotIn("abc123/5", broker.browser_reads)

    def test_refused_before_reaching_the_browser(self):
        with self.assertRaisesRegex(tabs.Refused, "No operator browser"):
            tabs.open_page("https://news.example/", [], 1)
        self.link()   # extension 0.1.0 cannot open pages
        with self.assertRaisesRegex(tabs.Refused, "too old"):
            tabs.open_page("https://news.example/", [], 1)
        self.link2()
        with self.assertRaisesRegex(tabs.Refused, "public web sites"):
            tabs.open_page("http://localhost:8000/", [], 1)
        self.assertIsNone(self.work(wait=0))

    def test_extension_0_2_0_is_too_old_and_a_failed_open_gives_its_reason(self):
        """0.2.0 refused every page (guard rule over the browser's 2 KB limit) and the instance was told only "The
        browser could not read this tab", which hid both that and a stale worker's "Unknown browser operation"."""
        self.api("/link", dict(LINK, version="0.2.0"))
        with self.assertRaisesRegex(tabs.Refused, "press Reload on SHAFT Browser Tabs"):
            tabs.open_page("https://news.example/", [], 1)
        self.assertIn("press Reload", str(web_config._browser_tabs_access("example", tabs.access("example"))))
        self.link2()
        self.assertFalse(tabs.browsers()[0]["outdated"])
        self.assertNotIn("press Reload", str(web_config._browser_tabs_access("example", tabs.access("example"))))
        pending = self.pool.submit(tabs.open_page, "https://news.example/a", [], 30)
        self.api("/answer", {"host": FIRST, "id": self.work()["id"], "ok": False, "error": "failed",
                             "message": "The browser could not guard the new tab."})
        with self.assertRaisesRegex(tabs.Refused, "not opened.*could not guard the new tab"):
            pending.result()

    def test_several_browsers_open_in_the_one_used_last(self):
        self.link2()
        self.link2(SECOND, "Other Browser")
        pending = self.pool.submit(tabs.open_page, "https://news.example/", [], 30)
        first, second = self.work(), self.work(SECOND)
        self.assertEqual((first["op"], second["op"]), ("tabs", "tabs"))
        self.answer(first, {"tabs": [tab(1, last_used=100), tab(5, focused=False, last_used=800)]})
        self.answer(second, {"tabs": [tab(2, focused=False, last_used=900)]}, SECOND)
        work = self.work(SECOND)
        self.assertEqual(work["op"], "open")
        self.assertIsNone(self.work(wait=0))
        self.answer(work, {"tab": 4, "window": 2, "url": "https://news.example/", "title": TITLE, "loading": True}, SECOND)
        self.assertEqual(pending.result()["handle"], "def456/4")

    def test_broker_opens_reads_caps_and_never_logs_the_address(self):
        self.link2()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        self.assertEqual(broker.call("browser_open", {"url": "https://news.example/"})["error"], tabs.CONVERSATION)
        broker.talk_id = "web-example"
        self.assertIn("browser_open", self.offered(broker))
        opened = {"tab": 12, "window": 1, "url": "https://news.example/secret-path", "title": TITLE, "loading": False,
                  "handle": "abc123/12", "browser": "Example Browser"}
        body = "Opened page body " + "b" * 7_000
        with mock.patch.object(tabs, "open_page", return_value=opened) as open_page, \
                mock.patch.object(tabs, "call", return_value=page("https://news.example/secret-path", body)) as native:
            result = broker.call("browser_open", {"url": "https://news.example/secret-path"})["result"]
            self.assertTrue(result.startswith(BROWSER_MARKING))
            self.assertEqual(result.count(BROWSER_MARKING.strip()), 1)
            self.assertIn("background tab of Example Browser (abc123/12)", result)
            self.assertIn("Opened page body", result)
            self.assertTrue(result.endswith('Next: browser_read(tab="abc123/12", page=2)'))
            self.assertEqual(native.call_args.args, ("read", {"tab": "abc123/12", "never": []}))
            self.assertTrue(broker.call("browser_read", {"tab": "abc123/12", "page": 2})["ok"])
            self.assertEqual(native.call_count, 1)   # the next page comes from the open's own read
            for _ in range(8):   # the refusal outside a conversation counted too
                outcome = broker.call("browser_open", {"url": "https://news.example/secret-path"})
                self.assertTrue(outcome["ok"], outcome)
            self.assertIn("at most 10 pages", broker.call("browser_open", {"url": "https://news.example/x"})["error"])
            self.assertEqual(open_page.call_count, 9)
        lines = broker.log_path.read_text()
        self.assertIn("browser_open", lines)
        for private in ("secret-path", "news.example", TITLE, "Opened page body"):
            self.assertNotIn(private, lines)

    def test_read_failure_after_open_still_gives_the_handle(self):
        self.link2()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        opened = {"tab": 5, "url": "https://news.example/", "title": "", "handle": "abc123/5", "browser": "Example Browser"}
        with mock.patch.object(tabs, "open_page", return_value=opened), \
                mock.patch.object(tabs, "call", side_effect=tabs.Refused("This tab is asleep.")):
            result = broker.call("browser_open", {"url": "https://news.example/"})["result"]
        self.assertTrue(result.startswith(BROWSER_MARKING))
        self.assertIn('Reading it failed: This tab is asleep. Try browser_read(tab="abc123/5")', result)

    def test_listing_marks_tabs_shaft_opened(self):
        self.link2()
        core.set_browser_tabs("example", "on")
        broker = self.start_broker()
        broker.talk_id = "web-example"
        rows = [tab(handle=HANDLE, browser="Example Browser", shaft=True),
                tab(8, handle="abc123/8", browser="Example Browser", shaft=False)]
        with mock.patch.object(tabs, "call", return_value={"tabs": rows}):
            listing = broker.call("browser_tabs", {})["result"]
        self.assertIn(f"{HANDLE} · ", listing)
        mine, = [line for line in listing.splitlines() if line.startswith(HANDLE)]
        theirs, = [line for line in listing.splitlines() if line.startswith("abc123/8")]
        self.assertTrue(mine.endswith("· opened by SHAFT"))
        self.assertNotIn("opened by SHAFT", theirs)


"""SHAFT.state (supervisor/artifacts.py STATE_JS, state, set_state; app API §10.8.1): what an artifact page keeps, kept
by the supervisor in the artifact's own folder for every device and the instance, never part of the page."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from supervisor import artifacts, web
from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node


class StateStoreTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="shaft-artstate-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.base / "wisp"
        self.dir = self.root / "notes" / "artifacts" / "wish"
        self.dir.mkdir(parents=True)
        (self.dir / "index.html").write_text("<!doctype html><title>Wishlist</title><input type=checkbox id=a>")
        (self.dir / "data.json").write_text('{"items": ["a", "b"]}')
        p = mock.patch.object(artifacts, "instance_root", lambda n: self.root)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(artifacts._cache.clear)

    def test_2026_12_21_a_ticked_box_survives_reopening_the_page(self):
        """An instance's wishlist: an unticked box came back on reopening, because the page could keep nothing."""
        self.assertEqual(artifacts.state("wisp", "wish"), "{}")
        artifacts.set_state("wisp", "wish", "wishlist", json.dumps(["first edition", "signed"]))
        artifacts.set_state("wisp", "wish", "filter", '"unread"')
        artifacts._cache.clear()                       # a new process, another device: read from the file
        self.assertEqual(json.loads(artifacts.state("wisp", "wish")),
                         {"wishlist": ["first edition", "signed"], "filter": "unread"})
        # the instance reads it as a plain file beside its page
        self.assertEqual(json.loads((self.dir / "state.json").read_text())["filter"], "unread")
        artifacts.set_state("wisp", "wish", "filter", None, remove=True)
        self.assertEqual(json.loads(artifacts.state("wisp", "wish")), {"wishlist": ["first edition", "signed"]})
        artifacts.set_state("wisp", "wish", "nothing-there", None, remove=True)      # removing a missing key is fine

    def test_the_state_is_not_part_of_the_page(self):
        before = artifacts.summary("wisp", "wish")
        page = artifacts.page("wisp", "wish")
        os.utime(self.dir / "index.html", (1_000_000, 1_000_000))
        os.utime(self.dir / "data.json", (1_000_000, 1_000_000))
        artifacts._cache.clear()
        before = artifacts.summary("wisp", "wish")
        artifacts.set_state("wisp", "wish", "k", "1")
        after = artifacts.summary("wisp", "wish")
        self.assertEqual((after["version"], after["mtime"]), (before["version"], before["mtime"]))
        self.assertEqual(artifacts.page("wisp", "wish")["html"], page["html"])
        self.assertNotIn('"k"', page["html"])

    def test_every_page_carries_the_bridge_before_its_own_scripts(self):
        (self.dir / "index.html").write_text("<!doctype html><title>W</title><script>SHAFT.state.get('k')</script>")
        artifacts._cache.clear()
        html = artifacts.page("wisp", "wish")["html"]
        self.assertIn(artifacts.STATE_JS, html)
        self.assertLess(html.index(artifacts.STATE_JS), html.index("SHAFT.state.get('k')"))
        self.assertLess(html.index('http-equiv="Content-Security-Policy"'), html.index(artifacts.STATE_JS))

    def test_bad_keys_values_and_sizes_are_refused_and_nothing_is_written(self):
        for key in ("", 7, None, "x" * 129, "a\nb"):
            with self.assertRaises(artifacts.Invalid, msg=repr(key)):
                artifacts.set_state("wisp", "wish", key, "1")
        for value in (None, 5, "NaN", "Infinity", "{bad", "x" * 10):
            with self.assertRaises(artifacts.Invalid, msg=repr(value)):
                artifacts.set_state("wisp", "wish", "k", value)
        with self.assertRaises(artifacts.Invalid):
            artifacts.set_state("wisp", "wish", "k", json.dumps("x" * artifacts.MAX_STATE))
        artifacts.set_state("wisp", "wish", "big", json.dumps("x" * (artifacts.MAX_STATE - 100)))
        with self.assertRaises(artifacts.Invalid):
            artifacts.set_state("wisp", "wish", "more", json.dumps("y" * 200))
        self.assertEqual(list(json.loads(artifacts.state("wisp", "wish"))), ["big"])
        (self.dir / "state.json").write_text(json.dumps({str(i): i for i in range(artifacts.MAX_STATE_KEYS)}))
        with self.assertRaises(artifacts.Invalid):
            artifacts.set_state("wisp", "wish", "one-more", "1")
        artifacts.set_state("wisp", "wish", "0", "9")          # replacing a key is not one more
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".")], [])   # no temp file left

    def test_deep_nesting_and_lone_surrogates_are_answered_not_crashed_on(self):
        with self.assertRaises(artifacts.Invalid):
            artifacts.set_state("wisp", "wish", "deep", "[" * 100_000 + "]" * 100_000)
        artifacts.set_state("wisp", "wish", "odd", '"\\ud800 ok"')
        text = artifacts.state("wisp", "wish")
        text.encode()                                       # UTF-8 all the way to the page
        self.assertEqual(json.loads(text), {"odd": "\ud800 ok"})
        (self.dir / "state.json").write_text("[" * 100_000)
        with self.assertRaises(artifacts.Refused):
            artifacts.state("wisp", "wish")
        with self.assertRaises(artifacts.Invalid):
            artifacts.set_state("wisp", "wish", "huge", "1e309")
        # what the instance can write and Python reads but JSON cannot say back: refused (409), never a 500
        for text in ('{"a": NaN}', '{"a": 1e309}', '{"a": Infinity}', "[" * 10_000 + "]" * 10_000):
            (self.dir / "state.json").write_text(text)
            for call in (lambda: artifacts.state("wisp", "wish"), lambda: artifacts.set_state("wisp", "wish", "k", "1")):
                with self.assertRaises(artifacts.Refused, msg=text[:20]) as e:
                    call()
                self.assertNotIsInstance(e.exception, artifacts.Invalid)
            self.assertEqual((self.dir / "state.json").read_text(), text)

    def test_a_state_the_instance_broke_is_refused_never_overwritten(self):
        for text in ("[1, 2]", "{nope", '"s"'):
            (self.dir / "state.json").write_text(text)
            with self.assertRaises(artifacts.Refused) as e:
                artifacts.state("wisp", "wish")
            self.assertNotIsInstance(e.exception, artifacts.Invalid)
            with self.assertRaises(artifacts.Refused):
                artifacts.set_state("wisp", "wish", "k", "1")
            self.assertEqual((self.dir / "state.json").read_text(), text)
        (self.dir / "state.json").write_text("")
        self.assertEqual(artifacts.state("wisp", "wish"), "{}")

    def test_a_link_is_never_followed_and_a_deck_or_missing_artifact_has_no_state(self):
        secret = self.base / "secret.json"
        secret.write_text('{"token": "s3cret"}')
        (self.dir / "state.json").symlink_to(secret)
        with self.assertRaises(artifacts.Refused) as e:
            artifacts.state("wisp", "wish")
        self.assertNotIn("s3cret", str(e.exception))
        with self.assertRaises(artifacts.Refused):
            artifacts.set_state("wisp", "wish", "token", '"x"')
        self.assertEqual(secret.read_text(), '{"token": "s3cret"}')
        with self.assertRaises(artifacts.Missing):
            artifacts.state("wisp", "nope")
        with self.assertRaises(artifacts.Refused):
            artifacts.state("wisp", "../wish")
        (self.root / "notes" / "artifacts" / "deck").mkdir()
        with mock.patch.object(artifacts, "_summary", return_value={"kind": "deck"}):
            with self.assertRaises(artifacts.Refused):
                artifacts.state("wisp", "deck")

    def test_two_devices_setting_different_keys_at_once_both_keep_theirs(self):
        errors = []

        def write(i):
            try:
                artifacts.set_state("wisp", "wish", f"k{i}", str(i))
            except Exception as e:      # noqa: BLE001
                errors.append(e)
        threads = [threading.Thread(target=write, args=(i,)) for i in range(24)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(artifacts.state("wisp", "wish")), {f"k{i}": i for i in range(24)})


@requires_node
class BridgeTest(unittest.TestCase):
    """STATE_JS itself, in Node with a stand-in window: what it sends its host and what it makes of the answers."""

    def run_js(self, host: str, body: str) -> list:
        script = f"""
const out = [];
const listeners = [];
const window = {{addEventListener: (t, f) => listeners.push(f)}};
globalThis.window = window;
{host}
{artifacts.STATE_JS}
const SHAFT = window.SHAFT;
(async () => {{ {body} }})().then(() => console.log(JSON.stringify(out)),
                                  e => console.log(JSON.stringify(["threw", String(e)])));
"""
        r = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    APP = """
let saved = {};
window.webkit = {messageHandlers: {shaftState: {postMessage: m => {
  out.push(["sent", m]);
  if (m.op === "set") saved[m.key] = JSON.parse(m.json);
  if (m.op === "remove") delete saved[m.key];
  if (m.key === "refuse") return Promise.reject(new Error("the value is not JSON"));
  return Promise.resolve({json: JSON.stringify(saved)});
}}}};
"""

    def test_in_the_apps_values_go_as_json_text_and_come_back_parsed(self):
        out = self.run_js(self.APP, """
await SHAFT.state.set("wishlist", ["a", {"b": true}]);
out.push(await SHAFT.state.get("wishlist"));
out.push(await SHAFT.state.get("missing"));
out.push(await SHAFT.state.get());
await SHAFT.state.remove("wishlist");
out.push(await SHAFT.state.get());
for (const bad of [() => SHAFT.state.set("k"), () => SHAFT.state.set("", 1), () => SHAFT.state.get(3),
                   () => SHAFT.state.set("refuse", 1)])
  try { await bad(); out.push("no error"); } catch (e) { out.push(e.message); }
out.push(Object.isFrozen(SHAFT.state));
await SHAFT.widget({items: [{text: "Milk"}]});
""")
        self.assertEqual(out[0], ["sent", {"shaft": "state", "op": "set", "key": "wishlist", "json": '["a",{"b":true}]'}])
        self.assertNotIn("slug", json.dumps(out))                 # the page never names its artifact
        values = [x for x in out if not (isinstance(x, list) and x and x[0] == "sent")]
        self.assertEqual(values[:4], [["a", {"b": True}], None, {"wishlist": ["a", {"b": True}]}, {}])
        self.assertEqual(values[4:8], ["SHAFT.state.set: give a value (remove deletes a key)",
                                       "SHAFT.state: a key is a non-empty string",
                                       "SHAFT.state: a key is a non-empty string", "the value is not JSON"])
        self.assertTrue(values[8])
        self.assertEqual(out[-1], ["sent", {"shaft": "state", "op": "set", "key": "shaft.widget",
                                          "json": '{"items":[{"text":"Milk"}]}'}])

    def test_in_the_web_ui_it_asks_the_frame_parent_and_takes_only_its_answers(self):
        out = self.run_js("""
const parent = {postMessage: (m, origin) => {
  out.push(["sent", m, origin]);
  const reply = m.op === "get" ? {shaft: "state-reply", id: m.id, json: '{"k":[1]}'}
                               : {shaft: "state-reply", id: m.id, error: "too much"};
  // an answer from anyone else (the page's own frames, another window) is ignored
  for (const f of listeners) f({source: {}, data: {shaft: "state-reply", id: m.id, json: '{"k":"forged"}'}});
  setTimeout(() => { for (const f of listeners) f({source: parent, data: reply}); }, 0);
}};
window.parent = parent;
""", """
out.push(await SHAFT.state.get("k"));
try { await SHAFT.state.set("k", 2); } catch (e) { out.push(e.message); }
""")
        self.assertEqual(out, [["sent", {"shaft": "state", "op": "get", "id": 1}, "*"], [1],
                               ["sent", {"shaft": "state", "op": "set", "key": "k", "json": "2", "id": 2}, "*"],
                               "too much"])

    def test_opened_on_its_own_it_says_it_needs_shaft(self):
        out = self.run_js("window.parent = window;", """
try { await SHAFT.state.get("k"); } catch (e) { out.push(e.message); }
""")
        self.assertEqual(out, ["SHAFT.state works only in a page SHAFT shows"])


from supervisor.tests import test_app_api      # noqa: E402


class StateRouteTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(artifacts._cache.clear)
        d = self.inst / "wisp" / "notes" / "artifacts" / "wish"
        d.mkdir(parents=True)
        (d / "index.html").write_text("<!doctype html><title>Wishlist</title>")
        self.dir = d

    def test_the_app_reads_and_keeps_a_pages_state(self):
        self.assertEqual(self.get("/app/v1/artifacts/wisp/state?slug=wish"), {"slug": "wish", "json": "{}", "rev": artifacts.state_digest("{}")})
        r = self.api("/app/v1/artifacts/wisp/state", "POST",
                     {"slug": "wish", "op": "set", "key": "ticked", "json": '["a"]'})
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body), {"slug": "wish", "json": '{"ticked":["a"]}',
                                              "rev": artifacts.state_digest('{"ticked":["a"]}')})
        self.assertEqual(json.loads((self.dir / "state.json").read_text()), {"ticked": ["a"]})
        r = self.api("/app/v1/artifacts/wisp/state", "POST", {"slug": "wish", "op": "remove", "key": "ticked"})
        self.assertEqual(json.loads(r.body)["json"], "{}")

    def test_listing_state_revision_changes_without_changing_page_version_or_seen(self):
        def row():
            return self.get("/app/v1/artifacts/wisp")["artifacts"][0]

        before = row()
        self.assertEqual(before["state_rev"], "")
        self.assertEqual(self.api("/app/v1/artifacts/wisp/seen", "POST",
                                  {"slug": "wish", "version": before["version"]}).status, 200)
        before = row()
        self.assertFalse(before["changed"])
        for value in ("1", "2"):
            answer = self.api("/app/v1/artifacts/wisp/state", "POST",
                              {"slug": "wish", "op": "set", "key": "ticked", "json": value})
            self.assertEqual(answer.status, 200, answer.body)
            after = row()
            self.assertTrue(after["state_rev"])
            self.assertNotEqual(after["state_rev"], before["state_rev"])
            self.assertEqual({k: v for k, v in after.items() if k != "state_rev"},
                             {k: v for k, v in before.items() if k != "state_rev"})
            self.assertEqual(row(), after)
            before = after
        (self.dir / "state.json").unlink()
        self.assertEqual(row()["state_rev"], "")
        self.assertEqual(row()["version"], before["version"])

    def test_refusals(self):
        self.error(self.api("/app/v1/artifacts/wisp/state?slug=../x"), 400, "bad_request")
        self.error(self.api("/app/v1/artifacts/wisp/state?slug=nope"), 404, "not_found")
        self.error(self.api("/app/v1/artifacts/wisp/state", "POST", {"slug": "wish", "op": "drop", "key": "k"}),
                   400, "bad_request")
        self.error(self.api("/app/v1/artifacts/wisp/state", "POST", {"slug": "wish", "op": "set", "key": "k",
                                                                      "json": "{x"}), 400, "bad_request")
        (self.dir / "state.json").write_text("[]")
        self.error(self.api("/app/v1/artifacts/wisp/state?slug=wish"), 409, "refused")
        self.assertEqual(self.api("/app/v1/artifacts/wisp/state?slug=wish", bearer=False).status in (401, 403), True)


class WebStateRouteTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(artifacts._cache.clear)
        d = self.inst / "wisp" / "notes" / "artifacts" / "wish"
        d.mkdir(parents=True)
        (d / "index.html").write_text("<!doctype html><title>Wishlist</title>")
        self.dir = d
        self.cookie = self.paired()

    def state_post(self, instance: str, data, *, cookie=..., csrf=..., origin: str | None = "same-origin",
                   headers: dict | None = None, action="state"):
        if cookie is ...:
            cookie = self.cookie
        if csrf is ...:
            csrf = self.csrf(cookie) if cookie else None
        hdrs = {"content-type": "application/json"}
        if origin is not None:
            hdrs["sec-fetch-site"] = origin
        if csrf is not None:
            hdrs["x-csrf-token"] = csrf
        if headers:
            hdrs.update(headers)
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        return self.req(f"/artifacts/{instance}/{action}", "POST", cookie=cookie, body=body, headers=hdrs)

    def test_web_message_route_requires_csrf_and_pairing(self):
        body = {"slug": "wish", "version": "v", "rev": "r", "text": "Check these", "mid": "page-1"}
        with mock.patch("supervisor.app_api.artifact_message") as send:
            self.assertEqual(self.state_post("wisp", body, action="message", csrf=None).status, 403)
            self.assertEqual(self.state_post("wisp", body, action="message", cookie=None).status, 403)
            send.assert_not_called()

    def test_web_message_route_returns_stale_or_the_conversation(self):
        version = artifacts.summary("wisp", "wish")["version"]
        body = {"slug": "wish", "version": version, "rev": "old", "text": "Check these", "mid": "page-1"}
        with mock.patch("supervisor.web_chat._send", return_value=({"id": "test-chat"}, "sent")) as send, \
                mock.patch("supervisor.web_chat.artifact_thread", return_value={"id": "test-chat"}), \
                mock.patch("supervisor.web_chat.public_id", return_value="thread-id"):
            stale = self.state_post("wisp", body, action="message")
            self.assertEqual(stale.status, 409)
            self.assertEqual(json.loads(stale.body), {"code": "stale", "error": "the page changed: press its button again"})
            send.assert_not_called()
            rev = json.loads(self.state_post("wisp", {"slug": "wish", "op": "get"}).body)["rev"]
            ok = self.state_post("wisp", {**body, "rev": rev, "surface": {"on": "mac"}}, action="message",
                                 headers={"user-agent": "Mobile browser"})
            self.assertEqual(ok.status, 200, ok.body)
            self.assertEqual(json.loads(ok.body)["chat"], "thread-id")
            self.assertEqual(send.call_args.kwargs["page"]["text"], body["text"])
            self.assertEqual(send.call_args.kwargs["surface"]["on"], "web_phone")

    def test_web_state_route_round_trip(self):
        r = self.state_post("wisp", {"slug": "wish", "op": "get"})
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body), {"slug": "wish", "json": "{}", "rev": artifacts.state_digest("{}")})
        r = self.state_post("wisp", {"slug": "wish", "op": "set", "key": "ticked", "json": '["a"]'})
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body), {"slug": "wish", "json": '{"ticked":["a"]}',
                                              "rev": artifacts.state_digest('{"ticked":["a"]}')})
        self.assertEqual(json.loads((self.dir / "state.json").read_text()), {"ticked": ["a"]})
        r = self.state_post("wisp", {"slug": "wish", "op": "get"})
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body), {"slug": "wish", "json": '{"ticked":["a"]}',
                                              "rev": artifacts.state_digest('{"ticked":["a"]}')})
        r = self.state_post("wisp", {"slug": "wish", "op": "remove", "key": "ticked"})
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body), {"slug": "wish", "json": "{}", "rev": artifacts.state_digest("{}")})

    def test_web_state_route_refuses_without_csrf_origin_or_paired_cookie(self):
        self.assertEqual(self.state_post("wisp", {"slug": "wish", "op": "get"}, csrf=None).status, 403)
        self.assertEqual(self.state_post("wisp", {"slug": "wish", "op": "get"}, csrf="wrong").status, 403)
        self.assertEqual(self.state_post("wisp", {"slug": "wish", "op": "get"}, origin=None).status, 403)
        self.assertEqual(self.state_post("wisp", {"slug": "wish", "op": "get"}, origin="cross-site").status, 403)
        self.assertEqual(self.state_post("wisp", {"slug": "wish", "op": "get"}, cookie=None).status, 403)
        # Never accepts an app bearer in place of a paired browser cookie.
        r = self.state_post("wisp", {"slug": "wish", "op": "get"}, cookie=None, csrf="any",
                            headers={"authorization": f"Bearer {self.device}.{self.secret}"})
        self.assertEqual(r.status, 403)

    def test_web_state_route_refuses_unknown_instance_deck_missing_and_bad_requests(self):
        r = self.state_post("ghost", {"slug": "wish", "op": "get"})
        self.assertEqual(r.status, 404)
        self.assertIn("ghost", json.loads(r.body)["error"])

        r = self.state_post("wisp", {"slug": "nope", "op": "get"})
        self.assertEqual(r.status, 404)
        self.assertIsInstance(json.loads(r.body)["error"], str)

        for bad in ({"slug": "../wish", "op": "get"}, {"op": "get"}, {"slug": "wish", "op": "drop", "key": "k"},
                    {"slug": "wish", "op": "set", "key": "k", "json": "{bad"}, b"not-json"):
            r = self.state_post("wisp", bad)
            self.assertEqual(r.status, 400, (bad, r.body))
            self.assertIsInstance(json.loads(r.body)["error"], str)

        deck = self.inst / "wisp" / "notes" / "artifacts" / "show"
        (deck / "slides").mkdir(parents=True)
        (deck / "deck.json").write_text(json.dumps({"v": 1, "title": "Show", "size": "16:9", "order": ["one"]}))
        (deck / "slides" / "one.html").write_text('<section id="one"><h2>One</h2></section>')
        r = self.state_post("wisp", {"slug": "show", "op": "get"})
        self.assertEqual(r.status, 409)
        self.assertIn("deck", json.loads(r.body)["error"].lower())

        (self.dir / "state.json").write_text("[]")
        r = self.state_post("wisp", {"slug": "wish", "op": "get"})
        self.assertEqual(r.status, 409)
        self.assertIsInstance(json.loads(r.body)["error"], str)

    def test_popout_hosts_artifact_frame_with_state_dataset_and_web_js(self):
        r = self.req("/i/wisp/artifacts?a=wish", cookie=self.cookie)
        self.assertEqual(r.status, 200, r.body)
        body = r.body.decode()
        self.assertIn('<meta name="csrf"', body)
        self.assertIn("/static/web.js", body)
        self.assertIn('class="artifact"', body)
        self.assertIn('data-art-instance="wisp"', body)
        self.assertIn('data-art-slug="wish"', body)
        self.assertNotIn('data-art-kind="deck"', body)
        version = artifacts.summary("wisp", "wish")["version"]
        self.assertIn(f'data-art-version="{version}"', body)

    @requires_node
    def test_web_js_state_handler_answers_only_its_own_artifact_frame_and_uses_frame_dataset(self):
        js = Path(web.__file__).parent / "web_static" / "web.js"
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const msgHandlers = [];
const pageReplies = [], deckReplies = [], otherReplies = [];
const pageWin = { postMessage(msg, target) { pageReplies.push([msg, target]); } };
const deckWin = { postMessage(msg, target) { deckReplies.push([msg, target]); } };
const otherWin = { postMessage(msg, target) { otherReplies.push([msg, target]); } };
const pageFrame = { contentWindow: pageWin, dataset: { artInstance: "wisp", artSlug: "wish" },
                    src: "/i/wisp/artifact?a=wish&v=1", getAttribute(n) { return n === "src" ? this.src : null; } };
const deckFrame = { contentWindow: deckWin, dataset: { artInstance: "wisp", artSlug: "show", artKind: "deck" },
                    getAttribute: () => "/i/wisp/artifact?a=show" };
const document = {
  readyState: "loading",
  addEventListener() {},
  querySelector: sel => sel === 'meta[name="csrf"]' ? { content: "csrf-tok" } : null,
  querySelectorAll: sel => sel === "iframe.artifact" ? [pageFrame, deckFrame] : [],
  getElementById: () => null,
};
const location = { href: "https://shaft.test/i/wisp/artifacts?a=wish", assign() {} };
const window = { addEventListener(type, fn) { if (type === "message") msgHandlers.push(fn); } };
const fetched = [];
let nextResponse = null;
async function fetch(url, opts) {
  fetched.push([url, opts]);
  return nextResponse;
}
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"),
                   { document, window, location, fetch, URL, setInterval() {}, setTimeout, clearTimeout });

async function dispatch(source, data) {
  for (const fn of msgHandlers) await fn({ source, data });
}

const plain = v => JSON.parse(JSON.stringify(v));

(async () => {
  // Forged slug/instance in the message are ignored; the frame's dataset wins, and json text passes untouched.
  nextResponse = { ok: true, status: 200, headers: { get: () => null },
                   json: async () => ({ slug: "wish", json: '{"k":[1, 2]}' }) };
  await dispatch(pageWin, { shaft: "state", id: 1, op: "set", key: "k", json: "[1, 2]",
                            slug: "other", instance: "evil" });
  assert.equal(fetched.length, 1);
  assert.equal(fetched[0][0], "/artifacts/wisp/state");
  assert.equal(fetched[0][1].method, "POST");
  assert.equal(fetched[0][1].credentials, "same-origin");
  assert.equal(fetched[0][1].headers["X-CSRF-Token"], "csrf-tok");
  assert.deepEqual(JSON.parse(fetched[0][1].body), { slug: "wish", op: "set", key: "k", json: "[1, 2]" });
  assert.deepEqual(plain(pageReplies.shift()), [{ shaft: "state-reply", id: 1, json: '{"k":[1, 2]}' }, "*"]);

  // get and remove
  nextResponse = { ok: true, status: 200, headers: { get: () => null },
                   json: async () => ({ slug: "wish", json: "{}" }) };
  await dispatch(pageWin, { shaft: "state", id: 2, op: "get", slug: "evil" });
  assert.deepEqual(JSON.parse(fetched[1][1].body), { slug: "wish", op: "get" });
  assert.deepEqual(plain(pageReplies.shift()), [{ shaft: "state-reply", id: 2, json: "{}" }, "*"]);

  // Server refusal forwards error message.
  nextResponse = { ok: false, status: 409, headers: { get: () => null },
                   json: async () => ({ error: "state.json is not valid JSON" }) };
  await dispatch(pageWin, { shaft: "state", id: 3, op: "remove", key: "k" });
  assert.deepEqual(JSON.parse(fetched[2][1].body), { slug: "wish", op: "remove", key: "k" });
  assert.deepEqual(plain(pageReplies.shift()), [{ shaft: "state-reply", id: 3, error: "state.json is not valid JSON" }, "*"]);

  // The frame loaded another page while the request was out: that page did not ask, so it gets no answer.
  nextResponse = { ok: true, status: 200, headers: { get: () => null },
                   json: async () => { pageFrame.src = "/i/wisp/artifact?a=other&v=1"; return { slug: "wish", json: "{}" }; } };
  await dispatch(pageWin, { shaft: "state", id: 1, op: "get" });
  assert.deepEqual(pageReplies, []);
  pageFrame.src = "/i/wisp/artifact?a=wish&v=1";

  // Messages from unknown sources, deck frames, or with invalid shapes are ignored without fetching.
  const countBefore = fetched.length;
  await dispatch(otherWin, { shaft: "state", id: 4, op: "get" });
  await dispatch(deckWin, { shaft: "state", id: 5, op: "get" });
  await dispatch(null, { shaft: "state", id: 6, op: "get" });
  for (const bad of [
    { shaft: "state", id: NaN, op: "get" },
    { shaft: "state", id: Infinity, op: "get" },
    { shaft: "state", id: "7", op: "get" },
    { shaft: "state", id: 8, op: "drop", key: "k" },
    { shaft: "state", id: 9, op: "set", key: 1, json: "1" },
    { shaft: "state", id: 10, op: "set", key: "k", json: 1 },
    { shaft: "state", id: 11, op: "remove" },
  ]) {
    await dispatch(pageWin, bad);
  }
  assert.equal(fetched.length, countBefore);
  assert.deepEqual(pageReplies, []);
  assert.deepEqual(deckReplies, []);
  assert.deepEqual(otherReplies, []);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        r = subprocess.run([NODE, "-e", script, str(js)], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()

"""Web UI page, POST routes, chat banner, message actions and rail menu for thread group context."""
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from supervisor import core, group_context, messages, thread_groups, web, web_chat
from supervisor.tests import test_web_chat, test_web_nav_js
from supervisor.tests.node_helpers import requires_node
from supervisor.tests.test_web_review_js import JS, node


def _multipart(files: list[tuple[str, str, bytes]], fields: dict | None = None, boundary: str = "shaft-ctx-b") -> tuple[str, bytes]:
    parts = []
    for k, v in (fields or {}).items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        )
    for field_name, filename, data in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f'Content-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class WebGroupContextTest(test_web_chat.ChatRoutesCase):
    def setUp(self):
        super().setUp()
        self.history = []
        p_msg = mock.patch.object(messages, "shared", side_effect=lambda: self.history)
        p_msg.start()
        self.addCleanup(p_msg.stop)
        self.root = self.inst / "wisp"
        for sub in (".git", "shaft", "notes/docs", "notes/artifacts"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.share_dir = Path(tempfile.mkdtemp(prefix="shaft-share-")).resolve()
        self.addCleanup(shutil.rmtree, self.share_dir, True)
        (self.share_dir / "budget.xlsx").write_bytes(b"sheet")

    def html(self, path):
        response = self.req(path, cookie=self.cookie)
        self.assertEqual(response.status, 200, response.body[:300])
        return response.body.decode()

    def post(self, path, fields=None, *, cookie=None, headers=None, body=None):
        c = self.cookie if cookie is None else cookie
        hdrs = {"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie),
                "content-type": "application/x-www-form-urlencoded"}
        if headers is not None:
            hdrs.update(headers)
        raw = body if body is not None else (urlencode(fields or {}).encode() if fields is not None else b"")
        return self.req(path, "POST", cookie=c, headers=hdrs, body=raw)

    def _add_doc(self, rel: str = "plan-v3.md", text: str = "# Plan v3\nDetails."):
        path = self.root / "notes" / "docs" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def _add_artifact(self, slug: str = "q4-model", title: str = "Q4 Model"):
        art = self.root / "notes" / "artifacts" / slug
        art.mkdir(parents=True, exist_ok=True)
        (art / "index.html").write_text(f"<!doctype html><title>{title}</title><h1>{title}</h1>")

    def test_group_page_renders_three_sections_unavailable_source_and_thread_links(self):
        self._add_doc("plan-v3.md", "# Plan v3\nBody")
        self._add_artifact("q4-model", "Q4 Model")
        g = thread_groups.create("wisp", 'Business <plan> & "co"')
        c_live = self.chat_with([])
        c_live["title"] = "Live <thread>"
        web_chat.save(c_live)
        c_gone = self.chat_with([])
        c_gone["title"] = "Deleted <thread>"
        web_chat.save(c_gone)
        thread_groups.assign("wisp", c_live["id"], g["id"])
        thread_groups.assign("wisp", c_gone["id"], g["id"])

        group_context.set_instructions("wisp", g["id"], "Use <v3> numbers.\nSecond line.", 0)
        group_context.add_source("wisp", g["id"], "document", "plan-v3.md")
        group_context.add_source("wisp", g["id"], "link", "https://example.com/spec", "Spec <1>")
        with mock.patch.object(core, "shared_folders", return_value={"finance": self.share_dir}):
            group_context.add_source("wisp", g["id"], "shared", "shared/finance/budget.xlsx", "Budget")
        group_context.add_decision("wisp", g["id"], "Ship <v3> by Friday.", cid=c_live["id"])
        group_context.add_decision("wisp", g["id"], "Freeze scope.", cid=c_gone["id"])
        # Remove the second thread file so it no longer exists; revoke the shared folder so the source is unavailable.
        (web_chat._dir() / f"{c_gone['id']}.json").unlink()

        with mock.patch.object(core, "shared_folders", return_value={}):
            page = self.html(f"/i/wisp/group/{g['id']}")

        # Shell, heading, explanatory line, escaping
        self.assertIn('<div class="shell">', page)
        self.assertIn('<h1>Business &lt;plan&gt; &amp; &quot;co&quot;</h1>', page)
        self.assertIn("Used in every thread of this group, from its next reply. Only what you write or confirm here.", page)

        # Three sections
        self.assertIn("<h2>Instructions</h2>", page)
        self.assertIn("<h2>Sources</h2>", page)
        self.assertIn("<h2>Confirmed decisions</h2>", page)

        # Instructions form with hidden rev and escaped text
        ctx_now = group_context.get("wisp", g["id"])
        self.assertIn(f'data-post="/chat/wisp/groups/{g["id"]}/context/instructions"', page)
        self.assertIn(f'<input type="hidden" name="rev" value="{ctx_now["rev"]}">', page)
        self.assertIn("Use &lt;v3&gt; numbers.\nSecond line.", page)
        self.assertIn("data-refusal", page)

        # Sources rows, unavailable mark, and all five add forms
        self.assertIn("notes/docs/plan-v3.md", page)
        self.assertIn("Spec &lt;1&gt;", page)
        self.assertIn("https://example.com/spec", page)
        self.assertIn("shared/finance/budget.xlsx", page)
        self.assertIn("Not accessible: the folder is no longer shared", page)
        self.assertIn('value="plan-v3.md"', page)
        self.assertIn('value="q4-model"', page)
        self.assertIn('placeholder="shared/&lt;label&gt;/…"', page)
        self.assertIn(f'data-post="/chat/wisp/groups/{g["id"]}/context/file" data-multipart="1"', page)
        self.assertIn(f'data-post="/chat/wisp/groups/{g["id"]}/context/source-remove"', page)

        # Confirmed decisions: live thread is linked, deleted thread is plain text, edit & confirm-remove forms
        self.assertIn("Ship &lt;v3&gt; by Friday.", page)
        self.assertIn(f'href="/i/wisp/chat?id={c_live["id"]}">Live &lt;thread&gt;</a>', page)
        self.assertIn('<span class="dim groupctx-from">Deleted &lt;thread&gt;</span>', page)
        self.assertNotIn(f'href="/i/wisp/chat?id={c_gone["id"]}"', page)
        self.assertIn(f'data-post="/chat/wisp/groups/{g["id"]}/context/decision-edit"', page)
        self.assertIn(f'data-post="/chat/wisp/groups/{g["id"]}/context/decision-remove" data-confirm=', page)
        self.assertIn(f'data-post="/chat/wisp/groups/{g["id"]}/context/decision"', page)

    def test_unknown_group_or_instance_returns_404(self):
        r1 = self.req("/i/wisp/group/grp-missing", cookie=self.cookie)
        self.assertEqual(r1.status, 404)
        self.assertIn(b"Not found", r1.body)
        r2 = self.req("/i/nope/group/grp-missing", cookie=self.cookie)
        self.assertEqual(r2.status, 404)

    def test_post_routes_require_paired_browser_same_origin_and_csrf(self):
        g = thread_groups.create("wisp", "Alpha")
        path = f"/chat/wisp/groups/{g['id']}/context/instructions"
        # Unpaired
        r = self.req(path, "POST", headers={"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie)},
                     body=b"text=hi&rev=0")
        self.assertEqual(r.status, 403)
        # Cross-site
        r = self.post(path, {"text": "hi", "rev": "0"}, headers={"sec-fetch-site": "cross-site"})
        self.assertEqual(r.status, 403)
        # Missing/wrong CSRF
        r = self.post(path, {"text": "hi", "rev": "0"}, headers={"x-csrf-token": "wrong"})
        self.assertEqual(r.status, 403)
        self.assertEqual(group_context.get("wisp", g["id"])["instructions"], "")

    def test_post_all_ops_success_and_stale_instructions(self):
        self._add_doc("plan.md", "# Plan")
        self._add_artifact("dash", "Dashboard")
        g = thread_groups.create("wisp", "Business plan")
        c = self.chat_with([])
        thread_groups.assign("wisp", c["id"], g["id"])
        base = f"/chat/wisp/groups/{g['id']}/context"

        # instructions save + updated rev header
        r = self.post(f"{base}/instructions", {"text": "Keep it brief.", "rev": "0"})
        self.assertEqual(r.status, 200, r.body)
        rev1 = r.headers["X-Group-Context-Rev"]
        self.assertEqual(int(rev1), 1)
        self.assertEqual(group_context.get("wisp", g["id"])["instructions"], "Keep it brief.")

        # stale instructions save -> 409, says changed on another device, does not overwrite
        r = self.post(f"{base}/instructions", {"text": "Stale edit", "rev": "0"})
        self.assertEqual(r.status, 409)
        self.assertIn(b"changed on another device", r.body)
        self.assertEqual(group_context.get("wisp", g["id"])["instructions"], "Keep it brief.")

        # add sources: document, artifact, shared, link
        self.assertEqual(self.post(f"{base}/source", {"kind": "document", "ref": "plan.md"}).status, 200)
        self.assertEqual(self.post(f"{base}/source", {"kind": "artifact", "ref": "dash"}).status, 200)
        with mock.patch.object(core, "shared_folders", return_value={"finance": self.share_dir}):
            self.assertEqual(
                self.post(f"{base}/source", {"kind": "shared", "ref": "shared/finance/budget.xlsx", "title": "Budget"}).status,
                200,
            )
        self.assertEqual(
            self.post(f"{base}/source", {"kind": "link", "ref": "https://example.com/a", "title": "Ref A"}).status,
            200,
        )

        # file upload via multipart
        ctype, raw = _multipart([("file", "brief.txt", b"hello world")])
        r = self.post(f"{base}/file", headers={"content-type": ctype}, body=raw)
        self.assertEqual(r.status, 200, r.body)
        sources = group_context.get("wisp", g["id"])["sources"]
        self.assertEqual([s["kind"] for s in sources], ["document", "artifact", "shared", "link", "file"])

        # source-remove
        sid = sources[3]["id"]
        self.assertEqual(self.post(f"{base}/source-remove", {"id": sid}).status, 200)
        self.assertNotIn(sid, [s["id"] for s in group_context.get("wisp", g["id"])["sources"]])

        # decision add (with cid and without cid), edit, remove
        self.assertEqual(self.post(f"{base}/decision", {"text": "Use v3.", "cid": c["id"]}).status, 200)
        self.assertEqual(self.post(f"{base}/decision", {"text": "No discounts."}).status, 200)
        decs = group_context.get("wisp", g["id"])["decisions"]
        self.assertEqual(len(decs), 2)
        self.assertEqual(decs[0]["from"]["cid"], c["id"])
        self.assertIsNone(decs[1]["from"])

        self.assertEqual(self.post(f"{base}/decision-edit", {"id": decs[0]["id"], "text": "Use v4."}).status, 200)
        self.assertEqual(group_context.get("wisp", g["id"])["decisions"][0]["text"], "Use v4.")

        self.assertEqual(self.post(f"{base}/decision-remove", {"id": decs[1]["id"]}).status, 200)
        self.assertEqual(len(group_context.get("wisp", g["id"])["decisions"]), 1)

    def test_post_errors_400_404_409(self):
        g = thread_groups.create("wisp", "Focus")
        c_other = self.chat_with([])
        base = f"/chat/wisp/groups/{g['id']}/context"

        # 400 malformed
        for path, fields in [
            (f"{base}/instructions", {"text": "only text"}),
            (f"{base}/instructions", {"rev": "0"}),
            (f"{base}/instructions", {"text": "bad rev", "rev": "abc"}),
            (f"{base}/instructions", {"text": "neg rev", "rev": "-1"}),
            (f"{base}/source", {"kind": "link"}),
            (f"{base}/source", {"ref": "https://example.com"}),
            (f"{base}/source-remove", {}),
            (f"{base}/decision", {}),
            (f"{base}/decision-edit", {"id": "dec-1"}),
            (f"{base}/decision-edit", {"text": "x"}),
            (f"{base}/decision-remove", {}),
        ]:
            r = self.post(path, fields)
            self.assertEqual(r.status, 400, (path, fields, r.body))

        # 400 malformed multipart for /file (wrong content-type, 0 files, 2 files)
        self.assertEqual(self.post(f"{base}/file", {"file": "nope"}).status, 400)
        ctype0, raw0 = _multipart([])
        self.assertEqual(self.post(f"{base}/file", headers={"content-type": ctype0}, body=raw0).status, 400)
        ctype2, raw2 = _multipart([("file", "a.txt", b"a"), ("file", "b.txt", b"b")])
        self.assertEqual(self.post(f"{base}/file", headers={"content-type": ctype2}, body=raw2).status, 400)

        # 404 Missing: unknown instance, unknown op, unknown group, unknown item, unknown cid
        self.assertEqual(self.post(f"/chat/nope/groups/{g['id']}/context/instructions", {"text": "x", "rev": "0"}).status, 404)
        self.assertEqual(self.post(f"{base}/unknown", {"text": "x"}).status, 404)
        self.assertEqual(self.post("/chat/wisp/groups/grp-gone/context/instructions", {"text": "x", "rev": "0"}).status, 404)
        self.assertEqual(self.post(f"{base}/source-remove", {"id": "src-missing"}).status, 404)
        self.assertEqual(self.post(f"{base}/decision-edit", {"id": "dec-missing", "text": "x"}).status, 404)
        self.assertEqual(self.post(f"{base}/decision-remove", {"id": "dec-missing"}).status, 404)
        self.assertEqual(self.post(f"{base}/decision", {"text": "ok", "cid": "web-missing"}).status, 404)

        # 409 Refused: invalid link, duplicate source, missing doc, empty decision, thread not in group
        self.assertEqual(self.post(f"{base}/source", {"kind": "link", "ref": "ftp://example.com"}).status, 409)
        self.assertEqual(self.post(f"{base}/source", {"kind": "document", "ref": "missing.md"}).status, 409)
        self.assertEqual(self.post(f"{base}/source", {"kind": "link", "ref": "https://example.com/1"}).status, 200)
        self.assertEqual(self.post(f"{base}/source", {"kind": "link", "ref": "https://example.com/1"}).status, 409)
        self.assertEqual(self.post(f"{base}/decision", {"text": "   "}).status, 409)
        self.assertEqual(self.post(f"{base}/decision", {"text": "Valid", "cid": c_other["id"]}).status, 409)

    def test_chat_context_line_follows_group_and_polling_refresh(self):
        c = self.chat_with([
            {"role": "user", "content": "Hello", "ts": "2026-12-18T10:00:00"},
            {"role": "assistant", "content": "Hi there", "ts": "2026-12-18T10:00:05"},
        ])
        g = thread_groups.create("wisp", "Business plan")

        # Ungrouped thread: no context line, no confirm-decision button
        page = self.html(f"/i/wisp/chat?id={c['id']}")
        self.assertNotIn("context-strip", page)
        self.assertNotIn("data-confirm-decision", page)

        # Main never shows context line or confirm-decision button
        main_page = self.html("/i/wisp/chat")
        self.assertNotIn("context-strip", main_page)
        self.assertNotIn("data-confirm-decision", main_page)

        # Grouped thread with EMPTY context: still no context line, but HAS confirm-decision button on messages
        thread_groups.assign("wisp", c["id"], g["id"])
        header_empty = self.html(f"/fragment/chat/wisp/header?id={c['id']}")
        self.assertNotIn("context-strip", header_empty)
        feed_grouped = self.html(f"/fragment/chat/wisp?id={c['id']}")
        self.assertIn(f'data-confirm-decision data-name="wisp" data-cid="{c["id"]}" data-group-id="{g["id"]}"', feed_grouped)

        # Add instructions -> context line appears in page and header fragment
        group_context.set_instructions("wisp", g["id"], "Always use EUR.", 0)
        r_head1 = self.req(f"/fragment/chat/wisp/header?id={c['id']}", cookie=self.cookie)
        self.assertEqual(r_head1.status, 200)
        head1 = r_head1.body.decode()
        self.assertIn(f'<p class="context-strip"><a href="/i/wisp/group/{g["id"]}">Context: Business plan</a></p>', head1)
        self.assertNotIn("not accessible", head1)

        # Add an unavailable source -> "· 1 source not accessible" appears
        with mock.patch.object(core, "shared_folders", return_value={"finance": self.share_dir}):
            group_context.add_source("wisp", g["id"], "shared", "shared/finance/budget.xlsx")
        with mock.patch.object(core, "shared_folders", return_value={}):
            head_unavail = self.html(f"/fragment/chat/wisp/header?id={c['id']}")
            self.assertIn("Context: Business plan", head_unavail)
            self.assertIn("· 1 source not accessible", head_unavail)

        # Moving thread out of group removes the context line on next header poll (and changes ETag)
        thread_groups.assign("wisp", c["id"], None)
        r_head2 = self.req(f"/fragment/chat/wisp/header?id={c['id']}", cookie=self.cookie,
                           headers={"if-none-match": r_head1.headers["ETag"]})
        self.assertEqual(r_head2.status, 200)
        self.assertNotIn("context-strip", r_head2.body.decode())
        feed_ungrouped = self.html(f"/fragment/chat/wisp?id={c['id']}")
        self.assertNotIn("data-confirm-decision", feed_ungrouped)

    def test_rail_group_carries_context_menu_data(self):
        g = thread_groups.create("wisp", "Business plan")
        rail = self.html("/fragment/rail?c=i:wisp&t=from")
        self.assertIn(f'data-group-id="{g["id"]}"', rail)
        self.assertIn(f'data-context-url="/i/wisp/group/{g["id"]}"', rail)
        self.assertIn("data-group-menu", rail)


@requires_node
class WebGroupContextJSTest(unittest.TestCase):
    def test_group_rail_menu_has_context_first_and_navigates(self):
        node(r'''
const assert = require('node:assert/strict');
let railMenu = null, railMenuOpener = null;
const closeRailMenu = () => {};
const location = { href: '' };
const buttons = [];
const menu = {
  className: '', style: {}, offsetWidth: 120, offsetHeight: 160,
  setAttribute() {},
  appendChild(el) { if (el.role === 'menuitem') buttons.push(el); },
  querySelector: () => buttons[0],
};
const document = {
  createElement(tag) {
    if (tag === 'div') return menu;
    return { tag, role: '', textContent: '', disabled: false,
      setAttribute(k, v) { if (k === 'role') this.role = v; },
      addEventListener(t, fn) { if (t === 'click') this._click = fn; },
      focus() {} };
  },
  body: { appendChild() {} },
};
const window = { innerWidth: 800, innerHeight: 600 };
const row = {
  classList: { contains: c => c === 'railgroup' },
  dataset: { name: 'wisp', groupId: 'grp-1', groupName: 'Business plan', contextUrl: '/i/wisp/group/grp-1' },
  parentElement: { querySelectorAll: () => [row] },
  closest: () => ({ appendChild() {} }),
};
const opener = { getBoundingClientRect: () => ({ left: 10, bottom: 20 }) };
''' + test_web_nav_js.function('openRailMenu') + r'''
openRailMenu(row, opener);
assert.equal(buttons[0].textContent, 'Context…');
buttons[0]._click();
assert.equal(location.href, '/i/wisp/group/grp-1');
''')

    def test_stale_instructions_save_keeps_typed_text_and_shows_message(self):
        start = JS.index('  document.addEventListener("submit", async (ev) => {')
        source = JS[start:JS.index("  // The thread this page is on", start)]
        node(r'''
const assert = require('node:assert/strict');
let submitHandler, status = 409, responseHeaders = {}, responseBody = '<p>The instructions changed on another device.</p>';
const toasts = [], refusalChildren = [];
const document = {
  addEventListener(t, fn) { if (t === 'submit') submitHandler = fn; },
  dispatchEvent() {},
};
class Event { constructor(t) { this.type = t; } }
class AbortController { constructor() { this.signal = {}; } abort() {} }
class FormData { constructor() {} entries() { return [['text', box.value], ['rev', rev.value]][Symbol.iterator](); } }
const box = { value: 'My unsaved draft', defaultValue: 'Old text' };
const rev = { value: '1' };
const btn = { disabled: false };
const refusal = { replaceChildren(...nodes) { refusalChildren.splice(0, refusalChildren.length, ...nodes); } };
const form = {
  dataset: { post: '/chat/wisp/groups/grp-1/context/instructions', after: 'context-instructions', guard: '' },
  querySelector(sel) {
    return ({ 'textarea[name=text]': box, 'input[name=rev]': rev, '[data-refusal]': refusal })[sel] || null;
  },
  querySelectorAll(sel) { return sel === 'button[type=submit]' ? [btn] : []; },
  closest: () => null,
};
const chatSend = () => false, pageCid = () => '', filesRefused = () => '', addDeckLooking = () => {}, savePasted = () => {};
const waitMsFor = () => 10000, csrf = () => 'tok', pairAgain = () => false, textOf = s => s.replace(/<[^>]+>/g, '');
const toast = (msg, bad) => toasts.push([msg, bad]);
const refusalNodes = (r, body) => [textOf(body)];
const markSaved = () => {};
const fetch = async () => ({
  ok: status === 200, status,
  headers: { get: k => responseHeaders[k] ?? null },
  text: async () => responseBody,
});
''' + source + r'''
(async () => {
  await submitHandler({ target: { closest: () => form }, preventDefault() {} });
  assert.equal(box.value, 'My unsaved draft');
  assert.equal(rev.value, '1');
  assert.match(refusalChildren[0], /changed on another device/);
  assert.equal(toasts[0][1], true);

  status = 200; responseHeaders = { 'X-Group-Context-Rev': '2' }; responseBody = '<p>Instructions saved.</p>';
  await submitHandler({ target: { closest: () => form }, preventDefault() {} });
  assert.equal(box.value, 'My unsaved draft');
  assert.equal(rev.value, '2');
  assert.deepEqual(refusalChildren, []);
})().catch(e => { console.error(e); process.exitCode = 1; });
''')

    def test_message_menu_and_confirm_decision_selection_and_fallback(self):
        node(r'''
const assert = require('node:assert/strict');
const prompts = [], posts = [], toasts = [];
let refreshed = 0, selText = '';
const turn = {
  dataset: { raw: 'A'.repeat(1200) },
  contains: () => true,
  classList: { add() {} },
  querySelectorAll: () => [
    { dataset: { copy: '' }, innerHTML: 'c', getAttribute: () => 'false', click() {} },
    { dataset: { confirmDecision: '' }, innerHTML: 'd', getAttribute: () => 'false', click() {} },
  ],
};
const menuButtons = [];
const menu = { style: {}, offsetWidth: 100, offsetHeight: 100, appendChild: b => menuButtons.push(b) };
const document = {
  createElement: () => ({ setAttribute() {}, append(t) { this.label = t; }, addEventListener() {} }),
  createTextNode: t => t,
  dispatchEvent: () => { refreshed++; },
};
class Event { constructor(t) { this.type = t; } }
const msgMenuBox = () => menu, closeMsgMenu = () => {}, touchOnly = () => false;
const csrf = () => 'tok', pairAgain = () => false, textOf = s => s, toast = (m, b) => toasts.push([m, b]);
const window = {
  innerWidth: 800, innerHeight: 600,
  getSelection: () => selText ? {
    isCollapsed: false, rangeCount: 1,
    getRangeAt: () => ({ commonAncestorContainer: { nodeType: 1 } }),
    toString: () => selText,
  } : { isCollapsed: true, rangeCount: 0 },
  prompt(msg, def) { prompts.push(def); return def; },
};
const fetch = async (url, opts) => {
  posts.push([url, opts.body.get('text'), opts.body.get('cid')]);
  return { ok: true, text: async () => 'Decision confirmed.' };
};
''' + test_web_nav_js.function('openMsgMenu') + test_web_nav_js.function('selectedInTurn') + test_web_nav_js.function('confirmDecision') + r'''
openMsgMenu(turn, 10, 10, false);
assert.deepEqual(menuButtons.map(b => b.label), ['Copy', 'Confirm as decision…']);
const btn = { dataset: { name: 'wisp', cid: 'web-abc', groupId: 'grp-1' }, closest: () => turn };
(async () => {
  // Without selection: first 1000 chars
  await confirmDecision(btn);
  assert.equal(prompts[0].length, 1000);
  assert.equal(posts[0][0], '/chat/wisp/groups/grp-1/context/decision');
  assert.equal(posts[0][1].length, 1000);
  assert.equal(posts[0][2], 'web-abc');

  // With selection inside the message: selected text
  selText = '  Use plan v3  ';
  await confirmDecision(btn);
  assert.equal(prompts[1], 'Use plan v3');
  assert.equal(posts[1][1], 'Use plan v3');
  assert.equal(posts[1][2], 'web-abc');
  assert.equal(refreshed, 2);
})().catch(e => { console.error(e); process.exitCode = 1; });
''')


if __name__ == "__main__":
    unittest.main()

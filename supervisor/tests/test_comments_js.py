"""Exercise the shipped comment matcher in Node, without a browser DOM."""
import json
from pathlib import Path
import subprocess
import unittest

from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node


COMMENTS_JS = Path(__file__).resolve().parents[1] / "web_static" / "comments.js"


@requires_node
class CommentsJsTest(unittest.TestCase):
    def run_composer(self, checks):
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const storage = new Map(), requests = [], toasts = [];
let fail = false, message = "sent to wisp";
function page(opts = {}) {
  const handlers = {}, elements = {}, frames = [];
  let selection = { removeAllRanges() {} };
  function node() {
    return { dataset: {}, style: {}, attrs: {}, value: "", checked: true, textContent: "", isConnected: true,
      offsetWidth: 0, offsetHeight: 0,
      handlers: {}, addEventListener(k, fn) { this.handlers[k] = fn; },
      setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k]; },
      click() { this.clicked = (this.clicked || 0) + 1; this.handlers.click?.(); },
      focus() {}, remove() { this.isConnected = false; delete elements[this.id]; },
      querySelector(q) { return this.children?.[q] || null; },
      set innerHTML(html) {
        this.children = {};
        for (const q of ["textarea", ".comment-quote", ".comment-result", "button[type=submit]",
                         "[data-comment-cancel]", "[data-comment-discard]"]) {
          if (q === "[data-comment-discard]" && !html.includes("data-comment-discard")) continue;
          this.children[q] = node();
        }
        this.children["button[type=submit]"].textContent = html.match(/type="submit">([^<]*)/)[1];
        this.children[".comment-send"] = node();
        this.children[".comment-send"].children = { legend: node() };
        const radios = ["now", "cycle", "keep"].map(v => Object.assign(node(), { value: v, checked: v === "now" }));
        this.children[".comment-send"].radios = radios;
        this.children[".comment-send"].querySelectorAll = () => radios;
      } };
  }
  const panel = { dataset: { poll: "/fragment/docs/wisp?doc=plan.md" } };
  const view = { dataset: { doc: "plan.md", sha: "sha" },
    querySelectorAll: () => [{ dataset: { pid: "p-0000000000000009", text: "old note" } }] };
  const document = { readyState: "loading", activeElement: null,
    body: { appendChild(n) { elements[n.id] = n; } }, createElement: node,
    getElementById: id => id === "docs" ? panel : elements[id],
    addEventListener(k, fn) { (handlers[k] ||= []).push(fn); } };
  const win = { innerWidth: opts.innerWidth ?? 800, innerHeight: opts.innerHeight ?? 600,
    addEventListener() {}, getSelection: () => selection,
    shaftWeb: { csrf: () => "token", textOf: s => s.replace(/<[^>]*>/g, ""),
      toast: s => toasts.push(s), refreshDocs() {},
      refreshDictation: opts.onRefreshDictation ? () => opts.onRefreshDictation(elements["comment-box"], node) : undefined,
      pairAgain: () => false } };
  if (opts.speech) win[opts.speech] = class {};
  const context = { document, URL, URLSearchParams, Uint8Array, AbortController, setTimeout, clearTimeout,
    crypto: require("node:crypto").webcrypto, location: { href: "https://shaft.test/i/wisp/chat" },
    localStorage: { getItem: k => storage.get(k) || null, setItem: (k,v) => storage.set(k,v),
      removeItem: k => storage.delete(k) },
    MutationObserver: class { observe() {} },
    requestAnimationFrame(fn) { frames.push(fn); },
    window: win,
    async fetch(url, options) {
      requests.push({ url, body: options.body });
      if (fail) throw Error("lost response");
      return { ok: true, status: 200, headers: { get: () => null }, text: async () => `<p>${message}</p>` };
    } };
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
  function setSelection(start, rect = { left: 100, top: 200, bottom: 220 }) {
    if (start === null) {
      selection = { isCollapsed: true, rangeCount: 0, removeAllRanges() {} };
      return;
    }
    const leaf = { nodeType: 3, data: "quote and quote", length: 15 };
    const md = { nodeType: 1, tagName: "DIV", childNodes: [leaf], contains: () => true,
      closest: () => view };
    leaf.parentNode = md;
    leaf.parentElement = { closest: () => md };
    selection = { isCollapsed: false, rangeCount: 1,
      removeAllRanges() { selection = { isCollapsed: true, rangeCount: 0, removeAllRanges() {} }; },
      getRangeAt: () => ({ startContainer: leaf, endContainer: leaf, startOffset: start, endOffset: start + 5,
        getBoundingClientRect: () => rect }) };
  }
  return { view, panel, elements, node, comments: context.window.shaftComments, setSelection,
    flushFrames() { while (frames.length) frames.shift()(); },
    fireSelectionChange() { for (const fn of handlers.selectionchange || []) fn(); },
    select(start, id = "comment-sel", type = "click") {
      setSelection(start);
      const ev = { preventDefault() { this.defaultPrevented = true; } };
      elements[id].handlers[type](ev);
      return elements["comment-box"];
    },
    open(kind = "doc", id = "c1") {
      const selector = kind === "reply" ? "[data-reply-thread]" : kind === "edit" ? "[data-edit-post]" : "[data-comment-doc]";
      const target = { dataset: { replyThread: id, editPost: "p-0000000000000009" },
        matches: q => q === selector, closest: q => q === ".docview" ? view : target };
      for (const fn of handlers.click) fn({ target, preventDefault() {} });
      return elements["comment-box"];
    }, escape() {
      for (const fn of handlers.keydown) fn({ key: "Escape", preventDefault() {}, stopImmediatePropagation() {} });
    }, box: () => elements["comment-box"] };
}
const text = f => f.querySelector("textarea"), radios = f => f.querySelector(".comment-send").radios;
const when = f => radios(f).find(r => r.checked).value;
const choose = (f, v) => { radios(f).forEach(r => { r.checked = r.value === v; }); radios(f).find(r => r.value === v).handlers.change?.(); };
const label = f => f.querySelector("button[type=submit]").textContent;
const type = (f, value) => { text(f).value = value; text(f).handlers.input?.({ target: text(f) }); };
const toggle = (f, checked) => choose(f, checked ? "now" : "keep");
const click = (f, action) => f.querySelector(`[data-comment-${action}]`).handlers.click();
const submit = f => f.handlers.submit({ preventDefault() {} });
(async () => {
""" + checks + r"""
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(COMMENTS_JS)], text=True,
                                capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_selection_dictate_button_presence_placement_and_activation(self):
        """#comment-dictate appears only with SpeechRecognition, sits between #comment-sel and #quote-reply without
        overlap, and opens a new comment box on the selection then activates its dictation mic."""
        self.run_composer(r"""
// Absent without SpeechRecognition.
const plain = page();
assert.equal(plain.elements["comment-dictate"], undefined);

for (const speech of ["SpeechRecognition", "webkitSpeechRecognition"]) {
  let refreshes = 0;
  const p = page({ speech, innerWidth: 320, innerHeight: 500, onRefreshDictation(form, makeNode) {
    refreshes++;
    if (form && !form.children["button.dictate"]) {
      const mic = makeNode();
      mic.hidden = false;
      form.children["button.dictate"] = mic;
    }
  } });
  const sel = p.elements["comment-sel"], dic = p.elements["comment-dictate"];
  assert.ok(dic, speech);
  assert.equal(dic.textContent, "🎙");
  assert.equal(dic.attrs["aria-label"], "Dictate a comment");
  assert.equal(dic.title, "Comment on the selection by dictating");
  assert.equal(dic.hidden, true);

  // Side-by-side placement with #quote-reply and right-edge clamping (no overlap).
  sel.offsetWidth = 90; sel.offsetHeight = 30;
  dic.offsetWidth = 34; dic.offsetHeight = 30;
  const reply = Object.assign(p.node(), { id: "quote-reply", hidden: false, offsetWidth: 70, offsetHeight: 30 });
  p.elements["quote-reply"] = reply;
  p.setSelection(0, { left: 260, top: 200, bottom: 220 });
  p.fireSelectionChange(); p.flushFrames();
  assert.equal(sel.hidden, false);
  assert.equal(dic.hidden, false);
  // Total width = 90 + 6 + 34 + 6 + 70 = 206; clamped left = 320 - 206 - 8 = 106.
  assert.equal(sel.style.left, "106px");
  assert.equal(dic.style.left, "202px");
  assert.equal(reply.style.left, "242px");
  assert.equal(sel.style.top, "226px");
  assert.equal(dic.style.top, "226px");
  assert.equal(reply.style.top, "226px");

  // Collapsing the selection hides both buttons.
  p.setSelection(null);
  p.fireSelectionChange(); p.flushFrames();
  assert.equal(sel.hidden, true);
  assert.equal(dic.hidden, true);

  // Clicking #comment-dictate (via mousedown/touchend/click) opens #comment-box and clicks its mic once.
  for (const evType of ["mousedown", "touchend", "click"]) {
    const f = p.select(0, "comment-dictate", evType);
    assert.ok(f, evType);
    assert.equal(f.querySelector(".comment-quote").textContent, "quote");
    assert.equal(sel.hidden, true);
    assert.equal(dic.hidden, true);
    assert.equal(f.querySelector("button.dictate").clicked, 1, evType);
    // Plain Comment click must NOT trigger dictation.
    const plainBox = p.select(0, "comment-sel", "click");
    assert.equal(plainBox.querySelector("button.dictate"), null);
  }
  assert.ok(refreshes >= 3);
}

// Async fallback: if button.dictate arrives before the next animation frame without refreshDictation, it still starts.
const asyncPage = page({ speech: "SpeechRecognition" });
const f = asyncPage.select(0, "comment-dictate", "mousedown");
const mic = asyncPage.node(); mic.hidden = false;
f.children["button.dictate"] = mic;
assert.equal(mic.clicked, undefined);
asyncPage.flushFrames();
assert.equal(mic.clicked, 1);

// If the box is closed before the frame fires, the fallback does not click the removed box's mic.
const closedPage = page({ speech: "SpeechRecognition" });
const f2 = closedPage.select(0, "comment-dictate", "click");
const mic2 = closedPage.node(); mic2.hidden = false;
f2.children["button.dictate"] = mic2;
closedPage.escape();
closedPage.flushFrames();
assert.equal(mic2.clicked, undefined);
""")

    def test_issue_15_archive_selection_cannot_comment(self):
        """Reverting #15 lets selecting archive document text open a live comment composer."""
        self.run_composer(r"""
const p = page();
p.view.dataset.readOnly = "1";
assert.equal(p.select(0), undefined);
delete p.view.dataset.readOnly;
assert.ok(p.select(0));
""")

    def test_deck_comment_displays_quote_and_posts_anchor_and_visible_version(self):
        self.run_composer(r"""
const p = page(), anchor = { slide: "costs", el: "2/0", kind: "table", exact: "Power €30" };
p.view.dataset.doc = "notes/artifacts/board/";
p.view.hasAttribute = attr => attr === "data-art-comment";
p.comments.openDeck(p.view, anchor, "Slide 3 · Costs · table\nPower €30", "shown-version");
const f = p.box();
assert.equal(f.querySelector(".comment-quote").textContent, "Slide 3 · Costs · table\nPower €30");
type(f, "Check the subtotal");
await submit(f);
const {url, body} = requests.at(-1);
assert.equal(url, "/docs/wisp/comment");
assert.equal(body.get("doc"), "notes/artifacts/board/");
assert.equal(body.get("sha"), "shown-version");
assert.deepEqual(JSON.parse(body.get("anchor")), anchor);
""")

    def test_issue_7_action_labels_and_feedback(self):
        """Reverting #7 hides the send/private outcome behind the same Save label."""
        self.run_composer(r"""
const p = page();
for (const kind of ["doc", "reply"]) {
  let f = p.open(kind);
  assert.equal(label(f), "Send comment");
  toggle(f, false); assert.equal(label(f), "Save without sending");   // not private: its instance reads it
  toggle(f, true); assert.equal(label(f), "Send comment");
  type(f, "Question"); await submit(f);
  assert.equal(toasts.at(-1), "sent to wisp");
  assert.equal(requests.at(-1).body.get("send"), "1");
  f = p.open(kind); toggle(f, false); type(f, "Private note");
  message = "saved, not sent: wisp sees it in notes/comments/"; await submit(f);
  assert.equal(requests.at(-1).body.has("send"), false);
  assert.equal(toasts.at(-1), message); message = "sent to wisp";
}
const f = p.open("edit"); assert.equal(label(f), "Save note");
type(f, "edited"); await submit(f); assert.equal(requests.at(-1).body.has("send"), false);
message = "saved, but not sent: busy";
const failed = p.open(); type(failed, "Question"); await submit(failed);
assert.equal(toasts.at(-1), message); assert.equal(p.box(), undefined);
""")

    def test_issue_13_drafts_survive_dismissal_reload_and_retry(self):
        """Reverting #13 loses dismissed drafts, their send choice, and retry post identity."""
        self.run_composer(r"""
let p = page(), f = p.open();
type(f, "whole draft"); toggle(f, false); p.escape();
f = p.open(); assert.equal(text(f).value, "whole draft"); assert.equal(when(f), "keep");
click(f, "cancel"); f = p.open("reply", "c1"); type(f, "reply one"); toggle(f, false);
f = p.open("reply", "c2"); assert.equal(text(f).value, ""); type(f, "reply two");
p = page(); f = p.open("reply", "c1"); assert.equal(text(f).value, "reply one"); assert.equal(when(f), "keep");
f = p.open(); assert.equal(text(f).value, "whole draft"); assert.equal(when(f), "keep");
p.view.dataset.doc = "other.md"; f = p.open(); assert.equal(text(f).value, "");
p.view.dataset.doc = "plan.md"; p.panel.dataset.poll = "/fragment/docs/robin";
f = p.open(); assert.equal(text(f).value, "");
p.panel.dataset.poll = "/fragment/docs/wisp";
f = p.open(); click(f, "discard"); f = p.open(); assert.equal(text(f).value, "");
assert.equal(requests.length, 0);
type(f, "retry me"); fail = true; await submit(f);
const pid = requests.at(-1).body.get("pid");
p = page(); f = p.open(); assert.equal(text(f).value, "retry me");
fail = false; message = "saved, but not sent: busy"; await submit(f);
assert.equal(requests.at(-1).body.get("pid"), pid);
f = p.open(); assert.equal(text(f).value, "");
f = p.open("edit"); type(f, "edited draft"); p.escape();
f = p.open("edit"); assert.equal(text(f).value, "edited draft");
await submit(f); f = p.open("edit"); assert.equal(text(f).value, "old note");
f = p.select(0); type(f, "first quote"); toggle(f, false);
f = p.select(10); assert.equal(text(f).value, ""); type(f, "second quote");
p = page(); f = p.select(0); assert.equal(text(f).value, "first quote");
assert.equal(when(f), "keep");
f = p.select(10); assert.equal(text(f).value, "second quote");
""")

    def test_next_cycle_choice_sends_cycle_and_survives_reload(self):
        """"in its next cycle" posts send=cycle (not 1), says so on its button, and a draft
        keeps the choice; a draft kept before the choice existed (send: false) still opens as kept."""
        self.run_composer(r"""
let p = page(), f = p.open();
assert.equal(f.querySelector(".comment-send").querySelector("legend").textContent, "Send to wisp");
choose(f, "cycle"); assert.equal(label(f), "Send for its next cycle");
type(f, "look at this later"); p.escape();
p = page(); f = p.open(); assert.equal(when(f), "cycle"); assert.equal(text(f).value, "look at this later");
message = "for wisp's next cycle (≈14:20)"; await submit(f);
assert.equal(requests.at(-1).body.get("send"), "cycle");
assert.equal(toasts.at(-1), message);
f = p.open("reply", "c3"); choose(f, "now"); type(f, "now please"); await submit(f);
assert.equal(requests.at(-1).body.get("send"), "1");
storage.set(`shaft.draft.comment.${JSON.stringify(["wisp", "plan.md", "reply", "c4"])}`,
            JSON.stringify({ text: "old draft", send: false, pid: "p-00000000000000aa" }));
f = p.open("reply", "c4"); assert.equal(text(f).value, "old draft"); assert.equal(when(f), "keep");
""")

    def test_locate(self):
        cases = [
            ("single hit with changed neighbours", "new quote after",
             {"exact": "quote", "prefix": "old ", "suffix": " before", "start": 100},
             {"start": 4, "end": 9}),
            ("zero hits", "new text", {"exact": "gone", "start": 0},
             {"detached": True}),
            ("suffix beats proximity", "quote a quote b",
             {"exact": "quote", "prefix": "", "suffix": " b", "start": 0},
             {"start": 8, "end": 13}),
            ("nearest start", "quote a quote b",
             {"exact": "quote", "prefix": "changed", "suffix": "changed", "start": 7},
             {"start": 8, "end": 13}),
            ("equal distance", "quote a quote b",
             {"exact": "quote", "start": 4}, {"ambiguous": True}),
            ("cross block newline", "\nfirst\nsecond",
             {"exact": "first\nsecond", "start": 1}, {"start": 1, "end": 13}),
            ("both neighbours", "a quote b a quote c",
             {"exact": "quote", "prefix": "a ", "suffix": " c", "start": 2},
             {"start": 12, "end": 17}),
            ("overlapping occurrences", "banana",
             {"exact": "ana", "start": 3}, {"start": 3, "end": 6}),
            ("UTF-16 offsets", "😀 quote",
             {"exact": "quote", "start": 0}, {"start": 3, "end": 8}),
            ("empty quote", "text", {"exact": "", "start": 0}, {"detached": True}),
            ("duplicates without a start", "x x", {"exact": "x"}, {"ambiguous": True}),
        ]
        script = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const context = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map(([text, anchor]) =>
  context.window.shaftComments.locate(text, anchor))));
"""
        result = subprocess.run(
            [NODE, "-e", script, str(COMMENTS_JS)],
            input=json.dumps([[text, anchor] for _, text, anchor, _ in cases]),
            text=True, capture_output=True, timeout=NODE_TIMEOUT_S, check=True,
        )
        actual = json.loads(result.stdout)
        self.assertEqual(len(actual), len(cases))
        for (name, _, _, expected), match in zip(cases, actual):
            with self.subTest(name=name):
                self.assertEqual(match, expected)

    def test_walk_leaves_out_the_pages_buttons(self):
        """The copy button's SVG is not document text, even if an accessible title is added later."""
        script = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const context = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const text = (data) => ({ nodeType: 3, data, length: data.length });
const el = (tagName, ...childNodes) => {
  const node = { nodeType: 1, tagName, childNodes };
  childNodes.forEach(c => { c.parentNode = node; });
  return node;
};
const pre = el("PRE", el("SPAN", text("x = 1")), el("BUTTON", el("SVG", el("TITLE", text("Copy")))));
const root = el("DIV", pre, el("P", text("after")));
process.stdout.write(JSON.stringify(context.window.shaftComments.walk(root).text));
"""
        result = subprocess.run([NODE, "-e", script, str(COMMENTS_JS)], text=True, capture_output=True, timeout=NODE_TIMEOUT_S,
                                check=True)
        self.assertEqual(json.loads(result.stdout), "\nx = 1\nafter")


    def test_walk_keeps_footnote_text_without_navigation(self):
        script = """
const fs = require("node:fs"), vm = require("node:vm");
const context = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const text = data => ({ nodeType: 3, data, length: data.length });
const el = (tagName, ...childNodes) => {
  const node = { nodeType: 1, tagName, childNodes };
  childNodes.forEach(c => { c.parentNode = node; });
  return node;
};
const ref = Object.assign(el("SUP", el("A", text("1"))), { classList: new Set(["fnref"]) });
const back = Object.assign(el("A", text("↩")), { classList: new Set(["fnback"]) });
ref.classList.contains = ref.classList.has;
back.classList.contains = back.classList.has;
const root = el("DIV", el("P", text("Rome fell"), ref, text(" in 476")),
                el("SECTION", el("HR"), el("OL", el("LI", el("P", text("The note"), back)))));
const { text: shown } = context.window.shaftComments.walk(root);
process.stdout.write(JSON.stringify(shown));
"""
        result = subprocess.run([NODE, "-e", script, str(COMMENTS_JS)], text=True, capture_output=True,
                                timeout=NODE_TIMEOUT_S, check=True)
        self.assertEqual(json.loads(result.stdout), "\nRome fell in 476\n\nThe note")


if __name__ == "__main__":
    unittest.main()

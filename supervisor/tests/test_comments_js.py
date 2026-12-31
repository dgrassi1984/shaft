"""Exercise the shipped comment matcher in Node, without a browser DOM."""
import json
from pathlib import Path
import subprocess
import unittest

from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node


COMMENTS_JS = Path(__file__).resolve().parents[1] / "web_static" / "comments.js"
PLACE_CASES = COMMENTS_JS.parents[2] / "apps" / "shaft" / "Editor" / "cases" / "comment-place.json"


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

    def test_locate_thread(self):
        """locateThread follows the place contract: absent/undecodable, null, every how, whitespace, longest line."""
        cases = [
            ("absent place locates anchor",
             "alpha beta gamma",
             {"anchor": {"exact": "beta", "prefix": "alpha ", "suffix": " gamma", "start": 6}},
             {"start": 6, "end": 10, "loose": False}),
            ("absent place retains an ambiguous distance tie",
             "copy    copy", {"anchor": {"exact": "copy", "start": 4}}, {"ambiguous": True}),
            ("undecodable place locates anchor",
             "alpha beta gamma",
             {"anchor": {"exact": "beta", "prefix": "alpha ", "suffix": " gamma", "start": 6}, "place": "bad"},
             {"start": 6, "end": 10, "loose": False}),
            ("null place does not locate anchor even if anchor is present",
             "alpha beta gamma",
             {"anchor": {"exact": "beta", "prefix": "alpha ", "suffix": " gamma", "start": 6}, "place": None},
             {"detached": True}),
            ("same picks the right equal passage via place instead of anchor",
             "one\ntarget\nfirst\n\ntwo\ntarget\nsecond",
             {"anchor": {"exact": "target", "prefix": "old\n", "suffix": "\nold", "start": 0},
              "place": {"how": "same", "exact": "target", "prefix": "two\n", "suffix": "\nsecond", "start": 22}},
             {"start": 22, "end": 28, "loose": False, "how": "same", "sure": "one"}),
            ("same without matching context is near",
             "new quote after", {"anchor": {"exact": "quote", "start": 4},
              "place": {"how": "same", "exact": "quote", "prefix": "old ", "suffix": " before", "start": 4}},
             {"start": 4, "end": 9, "loose": True, "how": "near", "sure": None}),
            ("rewritten locates new text as non-loose",
             "before rewritten text after",
             {"anchor": {"exact": "original text", "prefix": "before ", "suffix": " after", "start": 7},
              "place": {"how": "rewritten", "exact": "rewritten text", "prefix": "before ", "suffix": " after", "start": 7}},
             {"start": 7, "end": 21, "loose": False, "how": "rewritten", "sure": "one"}),
            ("removed is loose",
             "kept paragraph here",
             {"anchor": {"exact": "deleted words", "start": 0},
              "place": {"how": "removed", "exact": "kept paragraph", "prefix": "", "suffix": " here", "start": 0}},
             {"start": 0, "end": 14, "loose": True, "how": "removed", "sure": "one"}),
            ("near is loose",
             "nearby context sentence",
             {"anchor": {"exact": "gone words", "start": 0},
              "place": {"how": "near", "exact": "nearby context", "prefix": "", "suffix": "", "start": 0}},
             {"start": 0, "end": 14, "loose": True, "how": "near", "sure": "one"}),
            ("unknown how is treated as near (loose)",
             "nearby context sentence",
             {"anchor": {"exact": "gone words", "start": 0},
              "place": {"how": "future-how", "exact": "nearby context", "prefix": "", "suffix": "", "start": 0}},
             {"start": 0, "end": 14, "loose": True, "how": "near", "sure": "one"}),
            ("whitespace tolerance across block breaks and regex metacharacters",
             "\nCost ($5.00 + [tax]*)\nSecond  line",
             {"anchor": {"exact": "old", "start": 0},
              "place": {"how": "rewritten", "exact": "Cost ($5.00 + [tax]*)\n\nSecond line", "prefix": "", "suffix": "", "start": 0}},
             {"start": 1, "end": 35, "loose": False, "how": "rewritten", "sure": "one"}),
            ("whitespace-tolerant prefix and suffix disambiguate equal passages",
             "\nFirst block\nfoo  bar\nEnd one\nSecond block\nfoo  bar\nEnd two",
             {"anchor": {"exact": "old", "start": 0},
              "place": {"how": "same", "exact": "foo bar", "prefix": "Second block\n\n", "suffix": "\n\nEnd two", "start": 0}},
             {"start": 43, "end": 51, "loose": False, "how": "same", "sure": "one"}),
            ("longest line fallback when whole exact does not match",
             "\nIntro\nThis middle sentence is the longest line here.\nOutro",
             {"anchor": {"exact": "old", "start": 0},
              "place": {"how": "near", "exact": "Short changed head\nThis middle sentence is the longest line here.\nChanged tail",
                        "prefix": "", "suffix": "", "start": 0}},
             {"start": 7, "end": 53, "loose": True, "how": "near", "sure": None}),
            ("fallback failure returns detached",
             "\nCompletely different document",
             {"anchor": {"exact": "old", "start": 0},
              "place": {"how": "rewritten", "exact": "missing line one\nmissing longer line two", "prefix": "", "suffix": "", "start": 0}},
             {"detached": True}),
        ]
        script = r"""
const fs = require("node:fs"), vm = require("node:vm");
const context = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map(([text, thread]) =>
  context.window.shaftComments.locateThread(text, thread))));
"""
        result = subprocess.run(
            [NODE, "-e", script, str(COMMENTS_JS)],
            input=json.dumps([[text, thread] for _, text, thread, _ in cases]),
            text=True, capture_output=True, timeout=NODE_TIMEOUT_S, check=True,
        )
        actual = json.loads(result.stdout)
        self.assertEqual(len(actual), len(cases))
        for (name, _, _, expected), match in zip(cases, actual):
            with self.subTest(name=name):
                self.assertEqual(match, expected)

    def test_shared_comment_places(self):
        cases = json.loads(PLACE_CASES.read_text(encoding="utf-8"))
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const context = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
for (const { name, text, place, want, sure } of JSON.parse(fs.readFileSync(0, "utf8"))) {
  const anchor = { exact: "old quote", prefix: "", suffix: "", start: 0 };
  const match = context.window.shaftComments.locateThread(text, { anchor, place });
  assert.deepEqual(match.detached ? null : [match.start, match.end], want, name);
  assert.equal(match.sure ?? null, sure, name);
  if (!match.detached) assert.equal(match.loose, sure === null || !["same", "rewritten"].includes(place.how), name);
}
"""
        result = subprocess.run(
            [NODE, "-e", script, str(COMMENTS_JS)], input=json.dumps(cases),
            text=True, capture_output=True, timeout=NODE_TIMEOUT_S,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_highlights_loose_page_click_and_quote_buttons(self):
        """Removed/near go only in comment-loose (never comment-open or comment-active), page click activates them,
        quote buttons scroll and activate for located open/resolved threads, and unlocated threads keep plain quotes."""
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: c => set.add(c),
    remove: c => set.delete(c),
    contains: c => set.has(c),
    toggle: (c, force) => {
      const on = force === undefined ? !set.has(c) : !!force;
      if (on) set.add(c); else set.delete(c);
      return on;
    },
  };
}

function makeEl(tagName, opts = {}) {
  const el = {
    nodeType: 1, tagName, parentNode: null, parentElement: null, childNodes: [],
    dataset: { ...(opts.dataset || {}) }, className: opts.className || "",
    classList: makeClassList((opts.className || "").split(/\s+/).filter(Boolean)),
    attrs: { ...(opts.attrs || {}) }, textContent: opts.textContent || "",
    hidden: !!opts.hidden, style: {}, scrolled: [],
    addEventListener() {},
    setAttribute(k, v) {
      this.attrs[k] = v;
      if (k === "data-quote-go") this.dataset.quoteGo = v;
    },
    getAttribute(k) { return this.attrs[k]; },
    scrollIntoView(arg) { this.scrolled.push(arg); },
    appendChild(child) {
      if (child.parentNode) {
        const i = child.parentNode.childNodes.indexOf(child);
        if (i >= 0) child.parentNode.childNodes.splice(i, 1);
      }
      child.parentNode = this;
      child.parentElement = this;
      this.childNodes.push(child);
      return child;
    },
    insertBefore(child, ref) {
      if (child.parentNode) {
        const i = child.parentNode.childNodes.indexOf(child);
        if (i >= 0) child.parentNode.childNodes.splice(i, 1);
      }
      const idx = ref ? this.childNodes.indexOf(ref) : -1;
      child.parentNode = this;
      child.parentElement = this;
      if (idx >= 0) this.childNodes.splice(idx, 0, child);
      else this.childNodes.push(child);
      return child;
    },
    remove() {
      if (!this.parentNode) return;
      const i = this.parentNode.childNodes.indexOf(this);
      if (i >= 0) this.parentNode.childNodes.splice(i, 1);
      this.parentNode = null;
      this.parentElement = null;
    },
    contains(other) {
      for (let cur = other; cur; cur = cur.parentNode) if (cur === this) return true;
      return false;
    },
    matches(sel) {
      return sel.split(",").map(s => s.trim()).some(part => {
        if (part === "q") return this.tagName === "Q";
        if (part === "button") return this.tagName === "BUTTON";
        if (part === ".post") return this.classList.contains("post");
        if (part === ".docview") return this.classList.contains("docview");
        if (part === ".docview[data-threads]") return this.classList.contains("docview") && this.dataset.threads !== undefined;
        if (part === ".docmd") return this.classList.contains("docmd");
        if (part === "#docs") return this.id === "docs";
        if (part === "article[data-thread]") return this.tagName === "ARTICLE" && this.dataset.thread !== undefined;
        if (part === "article[data-thread].active") return this.tagName === "ARTICLE" && this.dataset.thread !== undefined && this.classList.contains("active");
        if (part === "button[data-quote-go]") return this.tagName === "BUTTON" && this.dataset.quoteGo !== undefined;
        if (part === "[data-quote-go]") return this.dataset.quoteGo !== undefined;
        if (part === "p[data-near]") return this.tagName === "P" && this.dataset.near !== undefined;
        if (part === "p[data-detached-note]") return this.tagName === "P" && this.dataset.detachedNote !== undefined;
        return false;
      });
    },
    closest(sel) {
      for (let cur = this; cur; cur = cur.parentNode) if (cur.nodeType === 1 && cur.matches(sel)) return cur;
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      (function walkNodes(n) {
        for (const c of n.childNodes || []) {
          if (c.nodeType === 1) {
            if (c.matches(sel)) out.push(c);
            walkNodes(c);
          }
        }
      })(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  if (opts.id) el.id = opts.id;
  for (const child of opts.children || []) el.appendChild(child);
  return el;
}
function makeText(data) {
  return { nodeType: 3, data, length: data.length, parentNode: null, parentElement: null };
}

// Build document paragraphs (with two equal "repeat me" passages to test place disambiguation).
const tFirstRepeat = makeText("repeat me first");
const p1 = makeEl("P", { children: [tFirstRepeat] });
const tSecondRepeat = makeText("repeat me second");
const p2 = makeEl("P", { children: [tSecondRepeat] });
const tRew = makeText("freshly rewritten words");
const p3 = makeEl("P", { children: [tRew] });
const tRem = makeText("paragraph after deletion");
const p4 = makeEl("P", { children: [tRem] });
const tNear = makeText("nearby neighbourhood text");
const p5 = makeEl("P", { children: [tNear] });
const tNullAnchor = makeText("still literally here");
const p6 = makeEl("P", { children: [tNullAnchor] });
const tResolved = makeText("resolved passage text");
const p7 = makeEl("P", { children: [tResolved] });
const md = makeEl("DIV", { className: "docmd", children: [p1, p2, p3, p4, p5, p6, p7] });

const nearLabel = "This text or the text around it changed. Approximate place:";
const rewrittenLabel = "This text changed. In its place there is now:";
function makeArticle(id, { secondQuote = null, noteText = null, canBeNear = false, legacyDetached = false } = {}) {
  const children = [makeEl("Q", { textContent: "orig " + id })];
  if (noteText || canBeNear) children.push(makeEl("P", {
    className: "dim place-note", textContent: noteText, hidden: !noteText,
    dataset: canBeNear ? { near: nearLabel } : {},
  }));
  if (secondQuote) children.push(makeEl("Q", { className: "place-quote", textContent: secondQuote }));
  if (legacyDetached) children.push(makeEl("P", { className: "dim detached", hidden: true, dataset: { detachedNote: "" } }));
  return makeEl("ARTICLE", { className: "thread", dataset: { thread: id }, children });
}

const aSame = makeArticle("c1", { canBeNear: true });
const aRew = makeArticle("c2", { noteText: rewrittenLabel, canBeNear: true, secondQuote: "freshly rewritten words" });
const aRem = makeArticle("c3", { noteText: "This text was removed. It was next to:", secondQuote: "paragraph after deletion" });
const aNear = makeArticle("c4", { noteText: "This text is gone. Approximate place:", secondQuote: "nearby neighbourhood text" });
const aUnk = makeArticle("c5", { noteText: "This text is gone. Approximate place:", secondQuote: "nearby neighbourhood text" });
const aNull = makeArticle("c6");
const aMiss = makeArticle("c7", { noteText: rewrittenLabel, canBeNear: true, secondQuote: "not in doc" });
const aLegacy = makeArticle("c8", { legacyDetached: true });
const aResolved = makeArticle("c9");
const detailsOpen = makeEl("DETAILS", { children: [aSame, aRew, aRem, aNear, aUnk, aNull, aMiss, aLegacy] });
const detailsRes = makeEl("DETAILS", { children: [aResolved] });

const threads = [
  { id: "c1", state: "open",
    anchor: { exact: "repeat me", prefix: "", suffix: " first", start: 1 },
    place: { how: "same", exact: "repeat me", prefix: "\n", suffix: " second", start: 18 } },
  { id: "c2", state: "open",
    anchor: { exact: "old words", start: 0 },
    place: { how: "rewritten", exact: "freshly  rewritten\nwords", prefix: "", suffix: "", start: 0 } },
  { id: "c3", state: "open",
    anchor: { exact: "gone words", start: 0 },
    place: { how: "removed", exact: "paragraph after deletion", prefix: "", suffix: "", start: 0 } },
  { id: "c4", state: "open",
    anchor: { exact: "gone words", start: 0 },
    place: { how: "near", exact: "nearby neighbourhood text", prefix: "", suffix: "", start: 0 } },
  { id: "c5", state: "open",
    anchor: { exact: "gone words", start: 0 },
    place: { how: "mystery", exact: "nearby neighbourhood text", prefix: "", suffix: "", start: 0 } },
  { id: "c6", state: "open",
    anchor: { exact: "still literally here", prefix: "", suffix: "", start: 0 },
    place: null },
  { id: "c7", state: "open",
    anchor: { exact: "old", start: 0 },
    place: { how: "rewritten", exact: "cannot find this anywhere", prefix: "", suffix: "", start: 0 } },
  { id: "c8", state: "open",
    anchor: { exact: "missing legacy quote", prefix: "", suffix: "", start: 0 } },
  { id: "c9", state: "resolved",
    anchor: { exact: "resolved passage text", prefix: "", suffix: "", start: 0 },
    place: { how: "same", exact: "resolved passage text", prefix: "", suffix: "", start: 0 } },
];

const view = makeEl("DIV", {
  className: "docview",
  dataset: { doc: "plan.md", sha: "abc", threads: JSON.stringify(threads) },
  children: [detailsOpen, detailsRes, md],
});
const panel = makeEl("ASIDE", { id: "docs", dataset: { poll: "/fragment/docs/ada?doc=plan.md" }, children: [view] });

const highlights = new Map();
class FakeHighlight {
  constructor() { this.ranges = []; }
  add(r) { this.ranges.push(r); }
}
const handlers = {};
let caretTarget = null;
const document = {
  readyState: "complete", activeElement: null,
  body: { appendChild() {} },
  createElement: tag => makeEl(tag.toUpperCase()),
  createRange: () => ({
    startContainer: null, startOffset: 0, endContainer: null, endOffset: 0,
    setStart(n, o) { this.startContainer = n; this.startOffset = o; },
    setEnd(n, o) { this.endContainer = n; this.endOffset = o; },
  }),
  getElementById: id => id === "docs" ? panel : null,
  caretPositionFromPoint: () => caretTarget,
  addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
};
const win = {
  CSS: { highlights }, Highlight: FakeHighlight,
  addEventListener() {},
  getSelection: () => ({ isCollapsed: true, removeAllRanges() {} }),
};
const context = {
  document, window: win, URL, URLSearchParams, Uint8Array, AbortController, setTimeout, clearTimeout,
  location: { href: "https://shaft.test/i/ada/chat", search: "" },
  MutationObserver: class { observe() {} },
  requestAnimationFrame(fn) { fn(); },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);

const openNodes = highlights.get("comment-open").ranges.map(r => r.startContainer);
const looseNodes = highlights.get("comment-loose").ranges.map(r => r.startContainer);

// c1 picked the 2nd repeat (tSecondRepeat, NOT tFirstRepeat); c2 is in comment-open; none of removed/near/null/resolved are.
assert.deepEqual(openNodes, [tSecondRepeat, tRew]);
// c3 (removed), c4 (near), c5 (unknown how -> near) go only into comment-loose.
assert.deepEqual(looseNodes, [tRem, tNear, tNear]);

// Legacy absent-key detached thread still sets its detached note; null and fallback-failed do not get buttons.
assert.equal(aLegacy.classList.contains("detached"), true);
assert.equal(aLegacy.querySelector("p[data-detached-note]").hidden, false);
assert.equal(aNull.querySelectorAll("button[data-quote-go]").length, 0);
assert.equal(aMiss.querySelectorAll("button[data-quote-go]").length, 0);
assert.equal(aMiss.querySelectorAll("q").length, 2);
assert.equal(aMiss.querySelector("p[data-near]").textContent, rewrittenLabel);
assert.equal(aLegacy.querySelectorAll("button[data-quote-go]").length, 0);

// Located threads (open normal, open loose, AND resolved) have button-wrapped quotes.
assert.equal(aSame.querySelectorAll("button[data-quote-go]").length, 1);
assert.equal(aRew.querySelectorAll("button[data-quote-go]").length, 2);
assert.equal(aRem.querySelectorAll("button[data-quote-go]").length, 2);
assert.equal(aResolved.querySelectorAll("button[data-quote-go]").length, 1);

// Clicking the removed passage in the document activates c3 and NEVER adds it to comment-active.
caretTarget = { offsetNode: tRem, offset: 2 };
for (const fn of handlers.click) fn({ target: p4, clientX: 10, clientY: 10, preventDefault() {} });
assert.equal(aRem.classList.contains("active"), true);
assert.equal(detailsOpen.open, true);
assert.equal(highlights.get("comment-active").ranges.length, 0);
assert.deepEqual(highlights.get("comment-loose-active").ranges.map(r => r.startContainer), [tRem]);

// Clicking EITHER quote button of c2 (rewritten) activates c2, scrolls p3, and paints comment-active.
const rewBtns = aRew.querySelectorAll("button[data-quote-go]");
for (const btn of rewBtns) {
  p3.scrolled.length = 0;
  aRew.scrolled.length = 0;
  for (const fn of handlers.click) fn({ target: btn.querySelector("q"), preventDefault() {} });
  assert.equal(aRew.classList.contains("active"), true);
  assert.deepEqual(p3.scrolled.map(s => s.block), ["center"]);
  assert.equal(aRew.scrolled.length, 0);
  assert.deepEqual(highlights.get("comment-active").ranges.map(r => r.startContainer), [tRew]);
}

// Clicking the quote button of c3 (removed) scrolls p4 and keeps comment-active empty.
p4.scrolled.length = 0;
const remBtn = aRem.querySelectorAll("button[data-quote-go]")[1];
for (const fn of handlers.click) fn({ target: remBtn, preventDefault() {} });
assert.equal(aRem.classList.contains("active"), true);
assert.deepEqual(p4.scrolled.map(s => s.block), ["center"]);
assert.equal(highlights.get("comment-active").ranges.length, 0);
assert.deepEqual(highlights.get("comment-loose-active").ranges.map(r => r.startContainer), [tRem]);

// Clicking the quote button of c9 (resolved) scrolls p7 and marks c9 active, without highlighting it anywhere.
p7.scrolled.length = 0;
const resBtn = aResolved.querySelector("button[data-quote-go]");
for (const fn of handlers.click) fn({ target: resBtn, preventDefault() {} });
assert.equal(aResolved.classList.contains("active"), true);
assert.deepEqual(p7.scrolled.map(s => s.block), ["center"]);
assert.equal(highlights.get("comment-active").ranges.length, 0);
assert.equal(highlights.get("comment-loose-active").ranges.length, 0);

const sameNote = aSame.querySelector("p[data-near]"), rewrittenNote = aRew.querySelector("p[data-near]");
assert.equal(sameNote.hidden, true);
assert.equal(rewrittenNote.textContent, rewrittenLabel);
function rebuild() {
  view.dataset.threads = JSON.stringify(threads);
  for (const fn of handlers["shaft:swapped"] || []) fn({ target: panel });
}
threads[0].place.suffix = " third";
threads[1].place.suffix = " tomorrow";
rebuild();
assert.equal(sameNote.hidden, false);
assert.equal(sameNote.textContent, nearLabel);
assert.equal(rewrittenNote.textContent, nearLabel);
assert.deepEqual(highlights.get("comment-open").ranges, []);
assert.deepEqual(highlights.get("comment-loose").ranges.map(r => r.startContainer),
                 [tSecondRepeat, tRew, tRem, tNear, tNear]);

threads[0].place.suffix = " second";
threads[1].place.suffix = "";
rebuild();
assert.equal(sameNote.hidden, true);
assert.equal(rewrittenNote.textContent, rewrittenLabel);
assert.equal(rewrittenNote.hidden, false);
assert.equal(aRew.querySelectorAll("button[data-quote-go]").length, 2);
assert.equal(aResolved.querySelectorAll("button[data-quote-go]").length, 1);
assert.equal(aNull.querySelectorAll("button[data-quote-go]").length, 0);
"""
        result = subprocess.run([NODE, "-e", script, str(COMMENTS_JS)], text=True, capture_output=True,
                                timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

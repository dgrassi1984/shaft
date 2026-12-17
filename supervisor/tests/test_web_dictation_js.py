"""Run the shipped dictation and composer handlers with a stub browser in Node."""
from pathlib import Path
import subprocess
import unittest

from supervisor.tests.node_helpers import NODE, requires_node

JS = Path(__file__).resolve().parents[1] / "web_static" / "web.js"
COMMENTS_JS = Path(__file__).resolve().parents[1] / "web_static" / "comments.js"

PAGE = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const storage = new Map(), langKey = "shaft.dictation-lang";
function page(api = "SpeechRecognition", language = "en-GB") {
  const handlers = {}, capture = {}, windowHandlers = {}, elements = {}, runs = [];
  let observer, now = 0, sent;
  function emit(list, type, event) {
    for (const fn of list[type] || []) {
      fn(event);
      if (event.stopped) break;
    }
  }
  function event(target, extra) {
    return { target, preventDefault() { this.defaultPrevented = true; },
      stopImmediatePropagation() { this.stopped = true; }, ...extra };
  }
  function makeField(main = true, dialog = null) {
    const attrs = {}, buttonHandlers = {}, classes = new Set();
    const button = { hidden: true, attrs, classes, matches: q => main && q === ".composer .cbox > button.dictate",
      classList: { toggle: (k, on) => on ? classes.add(k) : classes.delete(k) },
      setAttribute: (k, v) => { attrs[k] = v; },
      addEventListener: (k, fn) => { (buttonHandlers[k] ||= []).push(fn); },
      fire(type) { const ev = event(this); emit(buttonHandlers, type, ev); return ev; } };
    const box = { name: "text", tagName: "TEXTAREA", value: "", maxLength: 20000, style: {}, scrollHeight: 120,
      selectionStart: 0, selectionEnd: 0,
      matches: q => q === "textarea, input[type=text]",
      closest: q => main && ["form[data-draft]", "form[data-files]"].includes(q) ? form : null,
      setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
      dispatchEvent(ev) { dispatch(ev.type, Object.assign(ev, { target: this })); } };
    const mid = { value: "" }, files = { files: [] };
    const form = { dataset: { post: "/chat/example/send", draft: "example", multipart: "1" },
      isConnected: true,
      closest: q => q === "dialog, [role=dialog]" ? dialog : main && q === "form[data-post]" ? form : null,
      querySelector: q => ({ "textarea[name=text]": box, "input[name=mid]": mid, "input[type=file]": files })[q] || null,
      querySelectorAll: () => [] };
    Object.assign(button, { form, previousElementSibling: box });
    return { form, box, button };
  }
  let composer = makeField();
  const extraFields = [];
  const menu = { open: false };
  const document = { readyState: "loading", visibilityState: "visible", hidden: false,
    body: { appendChild() {} },
    addEventListener(k, fn, useCapture) { ((useCapture ? capture : handlers)[k] ||= []).push(fn); },
    querySelector: q => ["form[data-draft]", "form[data-files]"].includes(q) ? composer.form : null,
    querySelectorAll(q) {
      if (q === "button.dictate") return [composer.button, ...extraFields.map(f => f.button)];
      if (q === "details.menu[open]" && menu.open) return [menu];
      return [];
    },
    getElementById: id => elements[id] || null,
    createElement() { return { set id(id) { elements[id] = this; }, setAttribute() {} }; } };
  class Recognition {
    start() { runs.push(this); }
    abort() { this.aborted = true; }
    result(...parts) {
      this.onresult({ results: parts.map(([transcript, isFinal]) => Object.assign([{ transcript }], { isFinal })) });
    }
    error(error) { this.onerror({ error }); }
    end() { this.onend(); }
  }
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {
    document, navigator: { language }, URL, AbortController,
    Date: { now: () => now }, Event: class { constructor(type) { this.type = type; } },
    window: { [api]: api ? Recognition : undefined, innerHeight: 900, matchMedia: () => ({ matches: false }),
      addEventListener: (k, fn) => { (windowHandlers[k] ||= []).push(fn); } },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v),
      removeItem: k => storage.delete(k) },
    MutationObserver: class { constructor(fn) { observer = fn; } observe() {} },
    FormData: class { constructor(form) { this.text = form.querySelector("textarea[name=text]").value; } },
    crypto: { randomUUID: () => "message-id" },
    location: { href: "https://shaft.test/i/example/chat" },
    fetch(url, { body }) { sent = { text: body.text, stopped: runs.at(-1).aborted }; return new Promise(() => {}); },
    setTimeout() {}, clearTimeout() {}, setInterval() {}
  });
  function dispatch(type, ev, targetHandler) {
    emit(capture, type, ev);
    if (!ev.stopped) targetHandler?.(ev);
    if (!ev.stopped) emit(handlers, type, ev);
    return ev;
  }
  const fire = (type, target, extra, targetHandler) => dispatch(type, event(target, extra), targetHandler);
  fire("DOMContentLoaded", document);
  return { ...composer, menu, runs, fire, sent: () => sent, toast: () => elements.toast.textContent,
    tick: ms => { now += ms; },
    hide: () => { document.hidden = true; document.visibilityState = "hidden"; fire("visibilitychange", document); },
    leave: () => emit(windowHandlers, "pagehide", event()),
    replace: () => { composer.form.isConnected = false; composer = makeField(); observer(); return composer; },
    dialog(kind) {
      const field = makeField(false, { tagName: kind });
      extraFields.push(field);
      observer();
      return field;
    },
    feed: () => { fire("shaft:swapped", { dataset: { follow: "1" }, closest: () => null,
      querySelector: () => null, querySelectorAll: () => [] }); observer(); } };
}
"""


@requires_node
class DictationJsTest(unittest.TestCase):
    def run_page(self, scenario):
        result = subprocess.run([NODE, "-e", PAGE + scenario, str(JS)], text=True, capture_output=True, timeout=9)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_feature_detection_and_default_language(self):
        self.run_page(r"""
assert.equal(page(null).button.hidden, true);
for (const [api, locale, lang] of [
  ["SpeechRecognition", "en-GB", "en-US"], ["webkitSpeechRecognition", "it-CH", "it-IT"]
]) {
  const p = page(api, locale);
  assert.equal(p.button.hidden, false);
  assert.equal(p.button.attrs["aria-pressed"], "false");
  p.button.fire("click");
  assert.equal(p.runs[0].lang, lang);
  assert.equal(p.runs[0].continuous, true);
  assert.equal(p.runs[0].interimResults, true);
  assert.equal(p.button.attrs["aria-pressed"], "true");
  assert.equal(p.button.attrs["aria-label"], "Stop dictation");
  assert.equal(p.button.title, "Stop dictation");
  assert.ok(p.button.classes.has("listening"));
}
""")

    def test_interim_and_final_update_the_caret_draft_and_height(self):
        self.run_page(r"""
for (const [before, inserted] of [["Dear", " "], ["Dear ", ""], ["", ""]]) {
  const p = page(), after = "\nRegards";
  p.box.value = before + after;
  p.box.setSelectionRange(before.length, before.length);
  p.button.fire("click");
  const run = p.runs[0];
  run.result(["fra", false]);
  assert.equal(p.box.value, before + inserted + "fra" + after);
  run.result(["friend", true], [" how", false]);
  assert.equal(p.box.value, before + inserted + "friend how" + after);
  run.result(["friend", true], [" how are you?", true]);
  const prefix = before + inserted + "friend how are you?";
  assert.equal(p.box.value, prefix + after);
  assert.equal(p.box.selectionStart, prefix.length);
  assert.equal(p.box.selectionEnd, prefix.length);
  assert.equal(storage.get("shaft.draft.example"), prefix + after);
  assert.equal(p.box.style.height, "122px");
}
""")

    def test_results_without_leading_spaces_are_not_glued(self):
        # Safari's later results carry no leading space (Chrome's do): joined raw they read "hellohow are you".
        self.run_page(r"""
const p = page();
p.button.fire("click");
p.runs[0].result(["hello", true], ["how are you", false]);
assert.equal(p.box.value, "hello how are you");
p.runs[0].result(["hello", true], ["how are you", true], ["  ", false]);
assert.equal(p.box.value, "hello how are you");
""")

    def test_unchanged_result_preserves_restored_retry(self):
        self.run_page(r"""
const text = "unsent draft", pendingKey = "shaft.pending.example";
const attempt = JSON.stringify({ text, mid: "retry-id", cid: "retry-thread" });
storage.set("shaft.draft.example", text);
storage.set(pendingKey, attempt);
const p = page(), mid = p.form.querySelector("input[name=mid]");
assert.equal(p.box.value, text);
assert.equal(mid.value, "retry-id");
assert.equal(p.form._pendingCid, "retry-thread");
let writes = 0;
Object.defineProperty(p.box, "value", { get: () => text, set: () => { writes++; } });
p.button.fire("click");
p.runs[0].result(["  ", false]);
assert.equal(mid.value, "retry-id");
assert.equal(p.form._pendingCid, "retry-thread");
assert.equal(storage.get(pendingKey), attempt);
assert.equal(writes, 0);
""")

    def test_insertion_before_a_word_adds_a_space(self):
        self.run_page(r"""
const p = page();
p.box.value = "Hello world";
p.box.setSelectionRange(6, 6);
p.button.fire("click");
p.runs[0].result(["new", true]);
assert.equal(p.box.value, "Hello new world");
""")

    def test_maxlength_truncates_only_dictated_insertion(self):
        self.run_page(r"""
const p = page(), before = "a".repeat(19990) + " ", after = "world";
p.box.value = before + after;
p.box.setSelectionRange(before.length, before.length);
p.button.fire("click");
p.runs[0].result(["newer", false]);
assert.equal(p.box.value.length, 20000);
assert.ok(p.box.value.startsWith(before));
assert.equal(p.box.value.slice(before.length), "new " + after);
""")

    def test_click_and_escape_stop_and_keep_interim(self):
        self.run_page(r"""
for (const stop of ["click", "Escape"]) {
  storage.clear();
  const p = page();
  assert.equal(p.fire("keydown", p.box, { key: "Escape" }).defaultPrevented, undefined);
  p.button.fire("click");
  const run = p.runs[0];
  run.result(["interim", false]);
  if (stop === "click") p.button.fire("click");
  else p.fire("keydown", p.box, { key: "Escape" });
  assert.equal(run.aborted, true);
  assert.equal(p.button.attrs["aria-pressed"], "false");
  assert.equal(p.button.attrs["aria-label"], "Dictate");
  assert.ok(!p.button.classes.has("listening"));
  run.result(["late", true]);
  run.end();
  assert.equal(p.runs.length, 1);
  assert.equal(p.box.value, "interim");
}
""")

    def test_escape_from_textarea_or_mic_also_closes_menu(self):
        self.run_page(r"""
for (const focus of ["box", "button"]) {
  const p = page();
  p.button.fire("click");
  p.menu.open = true;
  const ev = p.fire("keydown", p[focus], { key: "Escape" });
  assert.equal(p.runs[0].aborted, true, focus);
  assert.equal(p.menu.open, false, focus);
  assert.equal(ev.stopped, undefined, focus);
  assert.equal(ev.defaultPrevented, undefined, focus);
}
""")

    def test_submit_stops_before_reading_the_payload(self):
        self.run_page(r"""
const p = page();
p.button.fire("click");
p.runs[0].result(["send this", false]);
p.fire("submit", p.form);
assert.deepEqual(p.sent(), { text: "send this", stopped: true });
""")

    def test_dialog_escape_and_submit_are_handled_before_local_listeners(self):
        self.run_page(r"""
for (const kind of ["DIALOG", "FORM"]) {
  const p = page(), { box, button, form } = p.dialog(kind);
  button.fire("click");
  p.runs[0].result(["keep this", false]);
  const esc = () => p.fire("keydown", box, { key: "Escape" }, () => { closed = true; });
  let closed = false;
  assert.equal(esc().defaultPrevented, true);
  assert.equal(closed, false);
  assert.equal(p.runs[0].aborted, true);
  assert.equal(box.value, "keep this");
  assert.equal(esc().defaultPrevented, undefined);
  assert.equal(closed, true);
  button.fire("click");
  p.runs[1].result(["and this", false]);
  p.fire("submit", form, {}, ev => {
    assert.equal(p.runs[1].aborted, true);
    assert.equal(box.value, "keep this and this");
    ev.stopped = true;
  });
}
""")

    def test_typing_or_pasting_stops_without_overwriting_the_edit(self):
        self.run_page(r"""
for (const type of ["input", "paste"]) {
  storage.clear();
  const p = page();
  p.button.fire("click");
  const run = p.runs[0];
  run.result(["words", false]);
  if (type === "paste") {
    p.fire("paste", p.box, { clipboardData: { files: [], getData: () => " pasted" } });
    assert.equal(run.aborted, true);
  }
  p.box.value += " edit";
  p.fire("input", p.box);
  assert.equal(run.aborted, true);
  run.result(["late", true]);
  assert.equal(p.box.value, "words edit");
  assert.equal(storage.get("shaft.draft.example"), "words edit");
}
""")

    def test_an_end_restarts_and_keeps_interim_at_the_original_insertion_point(self):
        self.run_page(r"""
const p = page();
p.box.value = "Text.\nEnd";
p.box.setSelectionRange(5, 5);
p.button.fire("click");
const first = p.runs[0];
first.result(["first", false]);
first.error("no-speech");
first.end();
assert.equal(p.runs.length, 2);
assert.equal(p.toast(), undefined);
first.result(["late", true]);
const next = p.runs[1];
next.result(["next", true]);
assert.equal(p.box.value, "Text. first next\nEnd");
assert.equal(p.box.selectionStart, "Text. first next".length);
""")

    def test_restart_cap_resets_after_a_result_or_when_old_restarts_expire(self):
        self.run_page(r"""
for (const reset of ["result", "time", null]) {
  const p = page();
  p.button.fire("click");
  for (let i = 0; i < 3; i++) p.runs.at(-1).end();
  assert.equal(p.runs.length, 4);
  if (reset === "result") p.runs.at(-1).result(["heard", true]);
  if (reset === "time") p.tick(10001);
  p.runs.at(-1).end();
  assert.equal(p.runs.length, reset ? 5 : 4);
  assert.equal(p.button.attrs["aria-pressed"], reset ? "true" : "false");
}
""")

    def test_errors_use_the_page_toast_and_stop(self):
        self.run_page(r"""
for (const code of ["not-allowed", "service-not-allowed", "network", "language-not-supported", "audio-capture"]) {
  storage.clear();
  const p = page();
  p.button.fire("click");
  const run = p.runs[0];
  run.result(["keep this", false]);
  run.error(code);
  assert.equal(p.button.attrs["aria-pressed"], "false");
  assert.equal(p.box.value, "keep this");
  assert.ok(p.toast().includes(code.endsWith("not-allowed") ? "blocked for this site" : code));
  run.end();
  assert.equal(p.runs.length, 1);
}
""")

    def test_contextmenu_switches_language_and_restarts_a_live_run(self):
        self.run_page(r"""
const p = page();
assert.equal(p.button.title, "Dictate (English) · right-click for Italiano");
assert.equal(p.button.fire("contextmenu").defaultPrevented, true);
assert.equal(p.button.title, "Dictate (Italiano) · right-click for English");
assert.equal(storage.get(langKey), "it-IT");
const q = page();
q.button.fire("click");
const first = q.runs[0];
assert.equal(first.lang, "it-IT");
first.result(["ciao", false]);
q.button.fire("contextmenu");
assert.equal(first.aborted, true);
first.error("aborted");
first.end();
assert.equal(q.runs[1].lang, "en-US");
assert.equal(q.button.attrs["aria-pressed"], "true");
assert.equal(storage.get(langKey), "en-US");
q.runs[1].result(["hello", true]);
assert.equal(q.box.value, "ciao hello");
""")

    def test_selection_dictate_button_opens_comment_box_and_starts_dictation(self):
        """End-to-end with web.js + comments.js: #comment-dictate opens #comment-box on the selection, reuses
        web.js's dictation without duplicating mics, and is absent without SpeechRecognition."""
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
function run(api) {
  const storage = new Map(), docHandlers = {}, docCapture = {}, winHandlers = {}, elements = {}, runs = [];
  let observer, selection = { isCollapsed: true, rangeCount: 0, removeAllRanges() {} };
  function emit(map, type, ev) {
    for (const fn of map[type] || []) { fn(ev); if (ev.stopped) break; }
  }
  function makeEvent(target, extra) {
    return { target, preventDefault() { this.defaultPrevented = true; },
      stopImmediatePropagation() { this.stopped = true; }, ...extra };
  }
  function makeMic() {
    const attrs = {}, classes = new Set(), handlers = {};
    return { _isMic: true, hidden: true, attrs, classes,
      matches: () => false,
      classList: { toggle: (k, on) => on ? classes.add(k) : classes.delete(k) },
      setAttribute(k, v) { attrs[k] = v; }, getAttribute(k) { return attrs[k]; },
      addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
      click() { emit(handlers, "click", makeEvent(this)); } };
  }
  function makeNode(tag) {
    const attrs = {}, handlers = {};
    const n = { tagName: (tag || "DIV").toUpperCase(), dataset: {}, style: {}, attrs, value: "",
      checked: true, textContent: "", isConnected: true, maxLength: 20000, selectionStart: 0, selectionEnd: 0,
      handlers,
      setAttribute(k, v) { attrs[k] = v; }, getAttribute(k) { return attrs[k]; },
      addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
      focus() {},
      remove() { this.isConnected = false; delete elements[this.id]; },
      matches(q) { return this.tagName === "TEXTAREA" && q === "textarea, input[type=text]"; },
      closest(q) { return this.id === "comment-box" && q === "dialog, [role=dialog]" ? this : null; },
      setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
      dispatchEvent(ev) {
        const e = Object.assign(ev, { target: this });
        emit(docCapture, ev.type, e);
        if (!e.stopped) emit(handlers, ev.type, e);
        if (!e.stopped) emit(docHandlers, ev.type, e);
      },
      querySelector(q) {
        if (q === "button.dictate") return this._dictField?.children.find(c => c._isMic) || null;
        return this.children?.[q] || null;
      },
      set innerHTML(html) {
        this.children = {};
        const textarea = makeNode("textarea");
        this.children.textarea = textarea;
        const owner = this;
        this._dictField = { children: [textarea],
          get lastElementChild() { return this.children.at(-1); },
          append(child) {
            child.form = owner;
            child.previousElementSibling = this.children.at(-1);
            this.children.push(child);
          } };
        for (const q of [".comment-quote", ".comment-result", "button[type=submit]",
                         "[data-comment-cancel]", "[data-comment-discard]"]) this.children[q] = makeNode();
        this.children["button[type=submit]"].textContent = html.match(/type="submit">([^<]*)/)[1];
        this.children[".comment-send"] = makeNode();
        this.children[".comment-send"].children = { legend: makeNode() };
        const radios = ["now", "cycle", "keep"].map(v => Object.assign(makeNode("input"), { value: v, checked: v === "now" }));
        this.children[".comment-send"].querySelectorAll = () => radios;
      } };
    return n;
  }
  const panel = { dataset: { poll: "/fragment/docs/wisp?doc=plan.md" } };
  const view = { dataset: { doc: "plan.md", sha: "sha" }, querySelectorAll: () => [] };
  const template = { content: { firstElementChild: { cloneNode: () => makeMic() } } };
  const document = { readyState: "loading", visibilityState: "visible", hidden: false, activeElement: null,
    body: { appendChild(el) { elements[el.id] = el; } },
    createElement: tag => makeNode(tag),
    getElementById: id => id === "docs" ? panel : id === "dictate-template" ? template : elements[id] || null,
    querySelector: () => null,
    querySelectorAll(q) {
      const form = elements["comment-box"];
      if (!form || !form.isConnected) return [];
      if (q === ".dictation-field") return [form._dictField];
      if (q === "button.dictate") return form._dictField.children.filter(c => c._isMic);
      return [];
    },
    addEventListener(k, fn, useCapture) { ((useCapture ? docCapture : docHandlers)[k] ||= []).push(fn); } };
  class Recognition {
    start() { runs.push(this); }
    abort() { this.aborted = true; }
    result(...parts) {
      this.onresult({ results: parts.map(([transcript, isFinal]) => Object.assign([{ transcript }], { isFinal })) });
    }
    end() { this.onend(); }
  }
  const win = { innerWidth: 800, innerHeight: 900,
    [api]: api ? Recognition : undefined,
    matchMedia: () => ({ matches: false }),
    getSelection: () => selection,
    addEventListener(k, fn) { (winHandlers[k] ||= []).push(fn); } };
  const ctx = { document, window: win, navigator: { language: "en-US" }, URL, URLSearchParams, Uint8Array,
    AbortController, Date: { now: () => 0 }, Event: class { constructor(type) { this.type = type; } },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v),
      removeItem: k => storage.delete(k) },
    MutationObserver: class { constructor(fn) { if (!observer) observer = fn; } observe() {} },
    crypto: require("node:crypto").webcrypto,
    location: { href: "https://shaft.test/i/wisp/chat" },
    requestAnimationFrame() {}, setTimeout() {}, clearTimeout() {}, setInterval() {} };
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
  emit(docHandlers, "DOMContentLoaded", makeEvent(document));
  vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
  function selectText() {
    const leaf = { nodeType: 3, data: "quote and quote", length: 15 };
    const md = { nodeType: 1, tagName: "DIV", childNodes: [leaf], contains: () => true, closest: () => view };
    leaf.parentNode = md;
    leaf.parentElement = { closest: () => md };
    selection = { isCollapsed: false, rangeCount: 1,
      removeAllRanges() { selection = { isCollapsed: true, rangeCount: 0, removeAllRanges() {} }; },
      getRangeAt: () => ({ startContainer: leaf, endContainer: leaf, startOffset: 0, endOffset: 5 }) };
  }
  return { elements, runs, storage, observer: () => observer?.(), selectText,
    escape(target) {
      const ev = makeEvent(target, { key: "Escape" });
      emit(docCapture, "keydown", ev);
      if (!ev.stopped) emit(docHandlers, "keydown", ev);
      return ev;
    } };
}

// Absent without SpeechRecognition.
assert.equal(run(null).elements["comment-dictate"], undefined);

// With SpeechRecognition (and webkitSpeechRecognition): opens #comment-box, appends one mic, starts dictation.
for (const api of ["SpeechRecognition", "webkitSpeechRecognition"]) {
  const p = run(api);
  const dic = p.elements["comment-dictate"];
  assert.ok(dic, api);
  p.selectText();
  const ev = { preventDefault() { this.defaultPrevented = true; } };
  for (const fn of dic.handlers.mousedown) fn(ev);
  assert.equal(ev.defaultPrevented, true);
  const form = p.elements["comment-box"];
  assert.ok(form, api);
  assert.equal(form.querySelector(".comment-quote").textContent, "quote");
  assert.equal(p.elements["comment-sel"].hidden, true);
  assert.equal(dic.hidden, true);
  assert.equal(form._dictField.children.filter(c => c._isMic).length, 1);
  // A subsequent MutationObserver tick must neither duplicate the mic nor stop the active run.
  p.observer();
  assert.equal(form._dictField.children.filter(c => c._isMic).length, 1);
  assert.equal(p.runs.length, 1);
  assert.equal(p.runs[0].aborted, undefined);
  const mic = form.querySelector("button.dictate");
  assert.equal(mic.attrs["aria-pressed"], "true");
  assert.ok(mic.classes.has("listening"));
  p.runs[0].result(["needs a citation", true]);
  assert.equal(form.querySelector("textarea").value, "needs a citation");
  // First Escape stops dictation without closing the comment box; second Escape closes it.
  p.escape(form.querySelector("textarea"));
  assert.equal(p.runs[0].aborted, true);
  assert.equal(form.isConnected, true);
  p.escape(form.querySelector("textarea"));
  assert.equal(form.isConnected, false);
}
"""
        result = subprocess.run([NODE, "-e", script, str(JS), str(COMMENTS_JS)], text=True,
                                capture_output=True, timeout=9)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_feed_swaps_keep_listening_and_leaving_or_replacing_stops(self):
        self.run_page(r"""
for (const stop of ["hide", "leave", "replace"]) {
  storage.clear();
  const p = page();
  p.button.fire("click");
  p.runs[0].result(["draft", false]);
  p.feed();
  assert.equal(p.runs[0].aborted, undefined);
  const replacement = p[stop]();
  assert.equal(p.runs[0].aborted, true);
  assert.equal(p.button.attrs["aria-pressed"], "false");
  assert.equal(storage.get("shaft.draft.example"), "draft");
  if (replacement) {
    assert.equal(replacement.button.hidden, false);
    assert.equal(replacement.box.value, "draft");
  }
}
""")


class DictationMarkupTest(unittest.TestCase):
    def test_cycle_feedback_renders_a_hidden_mic_after_its_textarea(self):
        from supervisor.web_views import _cycle_feedback_form

        markup = str(_cycle_feedback_form("example", "About your cycle"))
        self.assertRegex(
            markup,
            r'</textarea><button type="button" class="dictate iconbtn" hidden aria-pressed="false" '
            r'title="Dictate" aria-label="Dictate"><svg[^>]*aria-hidden="true"[^>]*>.*?</svg></button>',
        )

    def test_composer_renders_the_hidden_mic_between_the_textarea_and_send_group(self):
        from supervisor.web_views import _composer

        markup = str(_composer("example", cid="", draft="example", replying=False, mids=[], later=""))
        self.assertRegex(
            markup,
            r'</textarea><button type="button" class="dictate iconbtn" hidden aria-pressed="false" '
            r'title="Dictate" aria-label="Dictate"><svg[^>]*aria-hidden="true"[^>]*>.*?</svg>'
            r'</button><div class="sendgroup">',
        )

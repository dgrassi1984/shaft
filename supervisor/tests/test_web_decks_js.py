"""Drive the web host's deck messages and artifact poll in Node."""

from pathlib import Path
import shutil
import subprocess
import unittest
from unittest import mock

from supervisor import deck, deck_history, web


NODE = shutil.which("node")
WEB_JS = Path(__file__).resolve().parents[1] / "web_static" / "web.js"
HARNESS = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8").replace(/\}\)\(\);\s*$/,
  "window.test = { poll, swapArtifactFrame, addDeckLooking, morph, leaveDeck }; })();");
const clone = value => JSON.parse(JSON.stringify(value));
const classList = () => ({ add() {}, toggle() {}, remove() {}, contains: () => false });
const bus = [], broadcasts = [];
class Channel {
  constructor(name) { this.name = name; bus.push(this); }
  postMessage(data) {
    broadcasts.push({name: this.name, data: clone(data)});
    for (const other of bus.filter(c => c !== this && !c.closed && c.name === this.name))
      queueMicrotask(() => other.onmessage({data}));
  }
  close() { this.closed = true; }
}
function page(path = "/i/example/chat?art=board", drawer = true, accounts = [], archived = false, overrides = {}) {
  const receive = {}, events = {}, posted = [], requests = [], opens = [], comments = [], revealed = [], seen = [];
  const status = { hidden: true }, notesStatus = { hidden: true }, storage = new Map(), confirmations = [];
  const printStatus = { hidden: true }, pdfStatus = { hidden: true }, printPosted = [];
  const dialogs = [], downloads = [], previews = [], blobs = [], regions = new Map(), timers = new Map();
  const replaced = [], navigated = [];
  function node(tag) {
    const listeners = {};
    return {
      tag, children: [], attributes: {}, dataset: {}, isConnected: true,
      setAttribute(key, value) { this.attributes[key] = value; },
      append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; },
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      fire(type) { for (const fn of listeners[type] || []) fn(); },
      focus() {},
      querySelectorAll(tag) { return this.children.filter(n => n.tag === tag); },
      click() {
        if (this.disabled) return;
        if (tag === "a" && this.download) downloads.push([this.href, this.download]);
        for (const fn of listeners.click || []) fn();
      },
      remove() { this.isConnected = false; },
      showModal() { this.open = true; dialogs.push(this); },
      close() { this.open = false; for (const fn of listeners.close || []) fn(); },
    };
  }
  const toast = node("div"), chip = node("div"), chipLabel = node("span");
  regions.set("toast", toast);
  chip.querySelector = () => chipLabel;
  const url = "https://shaft.test" + path;
  const selector = 'iframe.artifact[data-art-kind="deck"]';
  const view = { dataset: { doc: "notes/artifacts/board/", deckThreads: "[]" },
    closest: q => q === "#docs" ? panel : null };
  const grid = {classList: classList()};
  const panel = { id: "docs", dataset: {poll: "/fragment/docs/example?art=board"}, closest: () => grid, querySelector: q => q === "[data-deck-threads]" ? view : q === selector ? frame : null,
    querySelectorAll: q => q === selector ? [frame] : [] };
  const stage = { ...node("div"), classList: classList(),
    querySelector: q => ({ [selector]: frame, "iframe.artifact:not([hidden])": frame,
      "[data-deck-status]": status, "[data-deck-notes-status]": notesStatus,
      "[data-print-status]": printStatus, "[data-pdf-status]": pdfStatus })[q] || null };
  const src = "/i/example/artifact?a=board" + (overrides.plain ? "&v=v1" : "&kind=deck");
  const frame = {
    ...node("iframe"), title: "Quarterly review", _artifactLoaded: true,
    getClientRects() { return this.hidden ? [] : [{}]; }, scrollIntoView() {},
    dataset: { artKind: overrides.plain ? undefined : "deck", artInstance: "example", artSlug: "board", artVersion: "v1" },
    getAttribute: () => src, closest: q => q === ".artstage" ? stage : q === "[data-art-frame]" ? part : q === "#docs" && drawer ? panel
      : q === "[data-chat-archived]" && archived ? {} : null,
    contentWindow: { postMessage: (data, origin) => { assert.equal(origin, "*"); posted.push(clone(data)); } },
    cloneNode() {
      const received = [], preview = { ...frame, dataset: {...frame.dataset}, received, hidden: false,
        contentWindow: { postMessage: data => received.push(clone(data)) } };
      previews.push(preview);
      return preview;
    },
  };
  const part = {
    isConnected: true, dataset: { poll: "/fragment/artifacts/example?a=board&part=frame" }, classList: classList(),
    hasAttribute: q => q === "data-art-frame",
    querySelector: q => q === selector || q === "iframe.artifact" ? frame : null, querySelectorAll: () => [],
    closest: () => null, dispatchEvent() {}, childNodes: [frame], replaceChildren(content) { replaced.push(content.querySelector("iframe.artifact")); },
    insertBefore(content, retained) { assert.equal(retained, frame); },
  };
  const document = {
    activeElement: null, documentElement: { classList: classList() }, readyState: "loading", visibilityState: "visible",
    body: node("body"), title: "Artifacts",
    querySelector: q => q === selector + ":not([data-deck-preview])" ? frame : q === "[data-looking]" ? chip : q === 'meta[name="csrf"]' ? { content: "token" } : null,
    getElementById: id => id === "docs" && drawer ? panel : id === "artstage" ? stage : regions.get(id),
    querySelectorAll: q => [selector, "iframe.artifact", "iframe.artifact[data-art-instance]"].includes(q)
      ? [frame, ...previews.filter(f => f.isConnected)] : [],
    importNode: overrides.importNode,
    createElement(tag) {
      if (tag === "iframe") return { ...node(tag), contentWindow: { postMessage(data, origin) {
        assert.equal(origin, "*");
        printPosted.push(clone(data));
      } } };
      if (tag !== "template") return node(tag);
      return { set innerHTML(version) {
        const incoming = { title: "Costs", getAttribute: () => version === "plain" ? "/i/example/artifact?a=board&v=v2" : src, dataset: { artVersion: version }, remove() {} };
        this.content = { querySelector: q => q === "iframe.artifact" ? incoming : null };
      } };
    },
    addEventListener(type, fn) { (events[type] ||= []).push(fn); },
  };
  const window = {
    getSelection: () => null,
    addEventListener(type, fn) { (receive[type] ||= []).push(fn); },
    shaftComments: { openDeck(...args) { comments.push(args); }, revealDeck(...args) { revealed.push(args); } },
    open(...args) { opens.push(args); return { focus() {} }; },
    confirm(text) { confirmations.push(text); return true; },
  };
  let firstAccountList = true, holdFragment = false;
  const fetch = (url, options) => {
    if (url === "/artifacts/example/seen") {
      assert.equal(options.headers["X-CSRF-Token"], "token");
      seen.push(JSON.parse(options.body));
      if (seen.length <= (overrides.seenFailures || 0)) return Promise.reject(new Error("offline"));
      const status = overrides.seenStatuses?.[seen.length - 1] || 200;
      if (status !== 200) return Promise.resolve({ok: false, status});
      return Promise.resolve({ok: true, status: 200, json: async () => ({seen: overrides.seenAnswer ?? true})});
    }
    if (url.startsWith("/i/example/deck/google?") && firstAccountList) {
      firstAccountList = false;
      return Promise.resolve({ ok: true, status: 200, json: async () => ({accounts}) });
    }
    if (url.startsWith("/fragment/") && !holdFragment)
      return Promise.resolve({ status: 304, headers: { get: () => null } });
    holdFragment = false;
    return new Promise((resolve, reject) => requests.push({
      url, options, reject,
      respond(data, status = 200) {
        resolve({ ok: status === 200, status, headers: { get: () => null },
          json: async () => data, text: async () => data });
      },
    }));
  };
  vm.runInNewContext(source, {
    document, window, fetch, navigator: {onLine: true, userActivation: overrides.userActivation},
    CustomEvent: class {}, history: {replaceState() {}}, DOMParser: overrides.DOMParser, location: {href: url, assign: value => navigated.push(value.href)}, URL: class extends URL {
      static createObjectURL(blob) { blobs.push(blob); return "blob:test"; }
    }, URLSearchParams, BroadcastChannel: Channel, AbortController, atob, Blob,
    setInterval() {}, setTimeout(fn, delay) {
      const key = Symbol();
      timers.set(key, {fn, delay});
      return key;
    }, clearTimeout(key) { timers.delete(key); },
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
  });
  window.test.poll(part);
  return {
    frame, view, status, notesStatus, posted, requests, opens, comments, revealed, confirmations, storage, seen, window,
    dialogs, previews, downloads, blobs, toast, chip, chipLabel, stage, replaced, navigated,
    document, printStatus, pdfStatus, printPosted,
    printClick() { this.drawerClick("[data-print-artifact]", { closest: () => stage }); },
    pdfClick() { this.drawerClick("[data-pdf-artifact]", { closest: () => stage }); },
    printKey(fields = {metaKey: true}) {
      const ev = {key: "p", metaKey: false, ctrlKey: false, target: {closest: () => null},
        preventDefault() { this.defaultPrevented = true; }, ...fields};
      for (const fn of events.keydown) fn(ev);
      return ev.defaultPrevented;
    },
    printMessage(data, source = frame.contentWindow) {
      for (const fn of receive.message) fn({ data, source });
    },
    printTimeout() { [...timers.values()].find(timer => timer.delay === 5000).fn(); },
    leave(next) { window.test.leaveDeck(next); },
    drawerClick(selector, target) {
      for (const fn of events.click) fn({target: {closest: q => q.split(", ").includes(selector) ? target : null},
        preventDefault() {}});
    },
    panel,
    kindChanged(from = frame.contentWindow) {
      for (const fn of receive.message) fn({ data: { shaft: "artifact-kind-changed" }, source: from });
    },
    finishLeaveWait() {
      const entry = [...timers.values()].find(timer => timer.delay === 1200);
      assert.ok(entry, "a save must get time to finish");
      entry.fn();
    },
    unload() {
      const ev = {preventDefault() { this.prevented = true; }};
      for (const fn of receive.beforeunload) fn(ev);
      return ev.prevented;
    },
    navigate(href) {
      const link = {href}, ev = {button: 0, target: {closest: q => q === 'a[href]:not([download])' ? link : null},
        preventDefault() { this.defaultPrevented = true; }};
      for (const fn of events.click) fn(ev);
      return ev.defaultPrevented;
    },
    looking(fields = {}) {
      const payload = new FormData();
      for (const [name, value] of Object.entries(fields)) payload.set(name, value);
      window.test.addDeckLooking({dataset: { post: "/chat/example/send" }}, payload);
      return Object.fromEntries(payload);
    },
    removeLooking() {
      for (const fn of events.click) fn({ target: { closest(q) { return q === "[data-remove-looking]" ? {} : null; } } });
    },
    send(type, fields = {}, from = frame.contentWindow) {
      for (const fn of receive.message) fn({ data: { shaft: "deck", type, ...fields }, source: from });
    },
    show(slide, index, mode = "edit") {
      this.send("view", { slide, index, mode, count: 3, title: "Quarterly Review", slideTitle: "Costs", selected: [] });
    },
    swap(version) { window.test.swapArtifactFrame(part, version); assert.equal(part.childNodes[0], frame); },
    poll: () => part._tick(),
    holdFragment() { holdFragment = true; return part._tick(); },
    swapped() { for (const fn of events["shaft:swapped"]) fn({ target: panel }); },
    fullscreen(on) {
      document.fullscreenElement = on ? stage : null;
      for (const fn of events.fullscreenchange) fn();
    },
    escape() {
      for (const fn of events.keydown) fn({ key: "Escape", target: { closest: () => null }, preventDefault() {} });
    },
  };
}
const turn = () => new Promise(resolve => setImmediate(resolve));
"""


class DeckHistoryFrameTest(unittest.TestCase):
    def test_artifact_version_assembles_the_snapshot_only_in_a_frame(self):
        state = {"slug": "board", "title": "Earlier deck", "version": "a" * 16}
        query = {"a": state["slug"], "version": state["version"], "kind": "deck"}
        with mock.patch.object(deck_history, "version", return_value=state) as snapshot, mock.patch.object(
            deck, "_runtime", return_value=("", "", web.ARTIFACT_CSP),
        ):
            self.assertEqual(web._artifact("example", query, "document").status, 403)
            snapshot.assert_not_called()
            response = web._artifact("example", query, "iframe")
            self.assertEqual(response.headers["Content-Security-Policy"], deck.header_policy())
        self.assertEqual(response.status, 200)
        snapshot.assert_called_once_with("example", state["slug"], state["version"])
        self.assertIn(b'<title>Earlier deck</title>', response.body)
        self.assertIn(b'"version":"aaaaaaaaaaaaaaaa"', response.body)


@unittest.skipUnless(NODE, "node is not installed")
class WebDecksJsTest(unittest.TestCase):
    def run_host(self, checks):
        script = HARNESS + "\n(async () => {\n" + checks + "\n})().catch(error => { console.error(error); process.exitCode = 1; });"
        result = subprocess.run([NODE, "-e", script, str(WEB_JS)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_artifact_print_uses_only_the_requested_snapshot_and_print_shell(self):
        self.run_host(r"""
const p = page(undefined, true, [], false, {plain: true});
const snapshot = {shaft: "print", html: "<html><body>Board</body></html>"};
p.printMessage(snapshot);
assert.equal(p.document.body.children.length, 0);
p.printClick();
p.printClick();
assert.deepEqual(p.posted, [{shaft: "print"}]);
const [shell] = p.document.body.children;
assert.equal(shell.className, "printframe");
assert.equal(shell.attributes.sandbox, "allow-scripts allow-modals");
assert.equal(shell.src, "https://shaft.test/i/example/artifact?print=1");
p.printMessage(snapshot, {});
p.printMessage({shaft: "print", html: 7});
shell.fire("load");
assert.deepEqual(p.printPosted, []);
p.printMessage(snapshot);
p.printMessage(snapshot);
assert.deepEqual(p.printPosted, [{...snapshot, title: "Quarterly review"}]);
assert.equal(p.document.title, "Quarterly review");
p.printMessage({shaft: "printed"});
assert.equal(shell.isConnected, true);
p.printMessage({shaft: "printed"}, shell.contentWindow);
assert.equal(shell.isConnected, false);
assert.equal(p.document.title, "Artifacts");
p.pdfClick();
p.printTimeout();
assert.equal(p.document.body.children.at(-1).isConnected, false);
assert.equal(p.pdfStatus.hidden, true);
assert.equal(p.printStatus.hidden, false);
assert.equal(p.printStatus.textContent, "Could not print this artifact. Reload the page and try again.");
assert.equal(p.printKey(), undefined);
""")

    def test_page_download_pdf_uses_print_shell_with_hint_and_artifact_title(self):
        self.run_host(r"""
const p = page(undefined, true, [], false, {plain: true});
p.pdfClick();
assert.deepEqual(p.posted, [{shaft: "print"}]);
assert.equal(p.pdfStatus.hidden, false);
assert.equal(p.pdfStatus.textContent, "In the print window, choose Save as PDF.");
const [shell] = p.document.body.children;
assert.equal(shell.src, "https://shaft.test/i/example/artifact?print=1");
const snapshot = {shaft: "print", html: "<html><body>Board</body></html>"};
shell.fire("load");
p.printMessage(snapshot);
assert.deepEqual(p.printPosted, [{...snapshot, title: "Quarterly review"}]);
assert.equal(p.document.title, "Quarterly review");
p.printMessage({shaft: "printed"}, shell.contentWindow);
assert.equal(p.document.title, "Artifacts");
p.printClick();
assert.equal(p.pdfStatus.hidden, true);
""")

    def test_print_key_message_requires_a_shown_page_frame_and_user_activation(self):
        self.run_host(r"""
const key = {shaft: "print-key"};
const userActivation = {isActive: true};
const drawer = page(undefined, true, [], false, {plain: true, userActivation});
drawer.printMessage(key, {});
userActivation.isActive = false;
drawer.printMessage(key);
userActivation.isActive = true;
drawer.frame.hidden = true;
drawer.printMessage(key);
assert.deepEqual(drawer.posted, []);
assert.equal(drawer.document.body.children.length, 0);

drawer.frame.hidden = false;
drawer.printMessage(key);
const tab = page("/i/example/artifacts?a=board", false, [], false, {plain: true});
tab.printMessage(key);
for (const host of [drawer, tab]) {
  assert.deepEqual(host.posted, [{shaft: "print"}]);
  assert.equal(host.document.body.children[0].className, "printframe");
}

const deck = page();
deck.printMessage(key);
assert.deepEqual(deck.posted, []);
""")

    def test_print_button_and_artifacts_shortcut_use_deck_pdf_export(self):
        self.run_host(r"""
const drawer = page();
drawer.printClick();
const pdf = {shaft: "deck", type: "export", kind: "pdf", to: "save"};
assert.deepEqual(drawer.posted, [pdf]);
assert.equal(drawer.printKey(), undefined);
const tab = page("/i/example/artifacts?a=board", false);
assert.equal(tab.printKey({metaKey: true, ctrlKey: true}), undefined);
assert.equal(tab.printKey({metaKey: true, shiftKey: true}), undefined);
assert.equal(tab.printKey(), true);
assert.equal(tab.printKey({ctrlKey: true}), true);
assert.deepEqual(tab.posted, [pdf, pdf]);
assert.equal(tab.document.body.children.length, 0);
""")

    def test_deck_download_pdf_uses_deck_export_with_hint(self):
        self.run_host(r"""
const drawer = page();
drawer.pdfClick();
const pdf = {shaft: "deck", type: "export", kind: "pdf", to: "save"};
assert.deepEqual(drawer.posted, [pdf]);
assert.equal(drawer.document.body.children.length, 0);
assert.equal(drawer.pdfStatus.hidden, false);
assert.equal(drawer.pdfStatus.textContent, "In the print window, choose Save as PDF.");
drawer.printClick();
assert.deepEqual(drawer.posted, [pdf, pdf]);
assert.equal(drawer.pdfStatus.hidden, true);
""")

    def test_morph_does_not_move_a_kept_stage_after_replacing_its_predecessor(self):
        self.run_host(r"""
const nodes = [], inserted = [];
function item(key, source) {
  return {dataset: {k: key}, _src: source, outerHTML: source, classList: classList(),
    hasAttribute: attr => attr === "data-art-stage" && key === "stage",
    querySelector: () => null, querySelectorAll: () => [],
    get nextElementSibling() { return nodes[nodes.indexOf(this) + 1] ?? null; },
    remove() { if (nodes.includes(this)) nodes.splice(nodes.indexOf(this), 1); }};
}
const prior = item("tabs", "old"), stage = item("stage", "frame");
const incoming = [item("tabs", "new"), item("stage", "frame")];
nodes.push(prior, stage);
const el = {children: nodes, get firstElementChild() { return nodes[0]; },
  insertBefore(node, cursor) {
    inserted.push(node);
    node.remove();
    nodes.splice(cursor ? nodes.indexOf(cursor) : nodes.length, 0, node);
  }};
const p = page(undefined, true, [], false, {
  DOMParser: class { parseFromString() { return {body: {children: incoming}}; } },
  importNode: node => node,
});
assert.equal(p.window.test.morph(el, ""), true);
assert.deepEqual(nodes, [incoming[0], stage]);
assert.deepEqual(inserted, [incoming[0]]);
""")

    def test_marks_only_visible_pages_and_retries_failed_posts(self):
        self.run_host(r"""
const p = page(undefined, true, [], false, {seenFailures: 1});
p.document.visibilityState = "hidden";
p.swapped();
assert.equal(p.seen.length, 0);
p.document.visibilityState = "visible";
p.frame.hidden = true;
p.swapped();
assert.equal(p.seen.length, 0);
p.frame.hidden = false;
p.swapped();
await turn();
assert.deepEqual(p.seen, [{slug: "board", version: "v1"}]);
await p.poll();
await turn();
assert.equal(p.seen.length, 2);
await p.poll();
assert.equal(p.seen.length, 2);

// A stale poll can restore the same dot after the POST has settled.
const query = p.document.querySelectorAll;
const dot = {dataset: {newKind: "artifacts", newInstance: "example", newId: "board", newVersion: "v1"},
  remove() { this.removed = true; }};
const other = {...dot, dataset: {...dot.dataset, newVersion: "v2"}};
const option = {value: "board", dataset: {artNew: "1", artTitle: "Board", artVersion: "v1"},
  textContent: "● Board", removeAttribute() {}};
const picker = {dataset: {artPicker: "example"}, querySelectorAll: () => option.dataset.artNew ? [option] : []};
const catalog = {dataset: {artInstance: "example", artCatalog: JSON.stringify({board: "v1", other: "v2"})}};
p.document.querySelectorAll = q => ({
  "[data-new-instance]": [dot, other].filter(d => !d.removed),
  "[data-art-picker]": [picker], "[data-art-catalog]": [catalog]
})[q] || query(q);
p.swapped();
p.swapped();
await turn();
assert.equal(p.seen.length, 3);
assert.equal(dot.removed, true);
assert.equal(other.removed, undefined);
assert.equal(option.dataset.artNew, undefined);
assert.equal(option.textContent, "Board");
assert.deepEqual(JSON.parse(catalog.dataset.artCatalog), {other: "v2"});
await p.poll();
assert.equal(p.seen.length, 3);

// Each type of dot is sufficient on its own.
dot.removed = false;
await p.poll();
await turn();
assert.equal(p.seen.length, 4);
assert.equal(dot.removed, true);
option.dataset.artNew = "1";
await p.poll();
await turn();
assert.equal(p.seen.length, 5);
assert.equal(option.dataset.artNew, undefined);
catalog.dataset.artCatalog = JSON.stringify({board: "v1"});
await p.poll();
await turn();
assert.equal(p.seen.length, 6);
assert.equal(catalog.hidden, true);

// Client errors settle the attempt; server errors and missing network answers retry.
for (const status of [400, 503]) {
  const q = page(undefined, true, [], false, {seenStatuses: [status]});
  q.swapped();
  await turn();
  assert.equal(q.seen.length, 1);
  await q.poll();
  await turn();
  assert.equal(q.seen.length, status === 400 ? 1 : 2);
}
const stale = page(undefined, true, [], false, {seenAnswer: false});
stale.swapped();
await turn();
await stale.poll();
assert.equal(stale.seen.length, 1);
const missing = page(undefined, true, [], false, {plain: true});
delete missing.frame.dataset.artVersion;
missing.swapped();
await turn();
assert.equal(missing.seen.length, 0);
""")

    def test_saves_win_over_a_poll_already_reading_state(self):
        self.run_host(r"""
const p = page();
p.send("ready");
p.swap("v2");
await p.poll();
const edit = {base: {deck: "a"}, title: "Costs"};
p.send("edit", {id: "1", edit});
const save = p.requests[1];
assert.equal(save.url, "/i/example/deck");
assert.equal(save.options.method, "POST");
assert.equal(save.options.headers["X-CSRF-Token"], "token");
assert.deepEqual(JSON.parse(save.options.body), {...edit, slug: "board"});
const state = {slug: "board", version: "v3"};
save.respond(state);
await turn();
p.requests[0].respond({slug: "board", version: "v2"});
await turn();
assert.deepEqual(p.posted.filter(m => ["saved", "state"].includes(m.type)),
  [{shaft: "deck", type: "saved", id: "1", state}]);
assert.equal(p.frame.dataset.artVersion, "v3");
assert.equal(p.seen.at(-1).version, "v3");
await p.poll();
assert.equal(p.requests.length, 2);
""")

    def test_saves_win_over_a_poll_already_reading_the_frame_fragment(self):
        self.run_host(r"""
const p = page();
p.send("ready");
const pending = p.holdFragment();
p.send("edit", {id: "1", edit: {base: {}, title: "Costs"}});
p.requests[1].respond({slug: "board", version: "v3"});
await turn();
p.requests[0].respond("v2");
await pending;
assert.equal(p.frame.dataset.artVersion, "v3");
await p.poll();
assert.equal(p.requests.length, 2);
""")

    def test_refused_edit_passes_conflicting_state_and_omits_state_on_network_failure(self):
        self.run_host(r"""
const p = page();
p.send("ready");
const edit = {base: {}, title: "Costs"};
const state = {slug: "board", version: "v2"};
p.send("edit", {id: "1", edit});
p.requests[0].respond({error: {code: "changed", message: "The deck changed.", state}}, 409);
await turn();
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "refused", id: "1", reason: "The deck changed.", state});
assert.equal(p.frame.dataset.artVersion, "v2");
assert.equal(p.seen.at(-1).version, "v2");
p.send("edit", {id: "2", edit});
p.requests[1].reject(new Error("Network down"));
await turn();
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "refused", id: "2", reason: "Network down"});
const archived = page("/i/example/chat?art=board", true, [], true);
archived.send("ready");
assert.equal(archived.posted.find(m => m.type === "can").edit, false);
archived.send("edit", {id: "1", edit});
await turn();
assert.equal(archived.requests.length, 0);
assert.equal(archived.posted.at(-1).type, "refused");
""")

    def test_looking_in_composer_payload_and_removal_until_selection_changes(self):
        self.run_host(r"""
const p = page();
p.send("ready");
const selected = [{el: "2/0", kind: "table", label: "Q1"}];
const view = {slide: "costs", index: 3, mode: "edit", count: 3, title: "Quarterly review", slideTitle: "Costs", selected};
p.send("view", view);
assert.equal(p.chip.hidden, false);
assert.equal(p.chipLabel.textContent, "Slide 3 · Costs · 1 object");
const looking = JSON.stringify({slug: "board", slide: "costs", selected});
for (const fields of [{text: "Update costs"}, {queue: "1"}, {background: "1"}])
  assert.deepEqual(p.looking(fields), {...fields, looking});
p.removeLooking();
p.send("view", {...view, mode: "grid"});
assert.equal(p.chip.hidden, true);
assert.deepEqual(p.looking({text: "Update costs"}), {text: "Update costs"});
p.send("view", {...view, selected: []});
assert.equal(p.chip.hidden, false);
assert.equal(p.chipLabel.textContent, "Slide 3 · Costs");
assert.deepEqual(JSON.parse(p.looking().looking), {slug: "board", slide: "costs", selected: []});
p.frame.hidden = true;
assert.deepEqual(p.looking(), {});
""")

    def test_history_previews_a_read_only_version_and_restores_a_slide(self):
        self.run_host(r"""
const p = page();
p.send("ready");
p.show("costs", 3);
p.send("history");
assert.equal(p.requests[0].url, "/i/example/deck/versions?slug=board");
const [current, version] = ["bbbbbbbbbbbbbbbb", "aaaaaaaaaaaaaaaa"];
const at = "2026-01-02T10:00:00+00:00";
p.requests[0].respond({versions: [
  {version: current, at, by: "operator", slides: ["cover"]},
  {version, at, by: "example", slides: ["costs"]},
]});
await turn();
const list = p.dialogs[0].children[2].children[0];
assert.deepEqual(list.children.map(row => row.children[1].textContent), [" · operator · cover", " · example · costs"]);
list.children[1].children[0].click();
const [preview] = p.previews;
assert.equal(preview.src, "https://shaft.test/i/example/artifact?a=board&kind=deck&version=" + version);
assert.equal(p.frame.hidden, true);
p.send("ready", {}, preview.contentWindow);
assert.deepEqual(preview.received, [
  {shaft: "deck", type: "can", edit: false, history: false, google: false},
  {shaft: "deck", type: "go", slide: "costs"},
]);
assert.equal(p.dialogs[0].open, false);
const bar = p.stage.children.find(n => n.className === "deck-version-bar");
assert.match(bar.children[0].textContent, /You are looking at the version of/);
assert.equal(bar.children[1].disabled, true);
p.send("view", {mode: "edit", slide: "costs", index: 1, count: 1, title: "Quarterly review",
  slideTitle: "Earlier costs", selected: []}, preview.contentWindow);
bar.children[1].click();
assert.match(p.confirmations[0], /Restore this slide/);
assert.equal(p.requests[1].url, "/i/example/deck/restore");
assert.deepEqual(JSON.parse(p.requests[1].options.body), {slug: "board", version, live: "v1", slide: "costs"});
const state = {slug: "board", version: "cccccccccccccccc"};
p.requests[1].respond(state);
await turn();
assert.equal(p.frame.hidden, false);
assert.equal(preview.isConnected, false);
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "state", state});
assert.equal(p.frame.dataset.artVersion, state.version);

p.send("history");
p.requests[2].respond({versions: [{version, at, by: "operator", slides: ["costs"]}]});
await turn();
p.dialogs[1].children[2].children[0].children[0].children[0].click();
const whole = p.previews[1];
p.send("ready", {}, whole.contentWindow);
const wholeBar = p.stage.children.filter(n => n.isConnected).find(n => n.className === "deck-version-bar");
wholeBar.children[2].click();
assert.match(p.confirmations.at(-1), /Restore the whole deck/);
assert.deepEqual(JSON.parse(p.requests[3].options.body), {slug: "board", version, live: state.version});
p.requests[3].respond({slug: "board", version});
await turn();
assert.equal(p.frame.hidden, false);
assert.equal(whole.isConnected, false);
""")

    def test_download_accepts_supported_files_and_rejects_bad_type_name_data_or_size(self):
        self.run_host(r"""
const p = page();
p.send("ready");
const file = {name: "Costs.png", mime: "image/png", data: "aGk=", to: "save"};
for (const fields of [{mime: "image/svg+xml"}, {name: "../Costs.png"}, {data: "ab=c"},
                      {data: "a".repeat(133333336)}])
  p.send("file", {...file, ...fields});
assert.deepEqual(p.downloads, []);
assert.match(p.toast.textContent, /Invalid or oversized/);
p.send("file", file);
assert.deepEqual(p.downloads, [["blob:test", "Costs.png"]]);
assert.equal(p.blobs[0].type, file.mime);
assert.equal(await p.blobs[0].text(), "hi");
p.send("failed", {what: "png", reason: "An image could not be decoded."});
assert.equal(p.toast.textContent, "An image could not be decoded.");
""")

    def test_google_choice_progress_link_and_server_error(self):
        self.run_host(r"""
const accounts = [{alias: "one", email: "one@example.test"}, {alias: "two", email: "two@example.test"}];
const p = page(undefined, true, accounts);
const file = {name: "Costs.pptx", mime: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  data: "UEsDBA==", to: "google"};
p.send("ready");
await turn();
assert.deepEqual(p.posted.filter(m => m.type === "can").at(-1),
  {shaft: "deck", type: "can", edit: true, history: true, google: true});
p.send("file", file);
assert.equal(p.requests.length, 1);
p.requests[0].respond({accounts});
await turn();
const dialog = p.dialogs[0], status = dialog.children[1], content = dialog.children[2];
assert.equal(status.textContent, "Choose an account to upload this deck.");
assert.deepEqual(content.children.map(n => n.textContent), ["one · one@example.test", "two · two@example.test"]);
content.children[1].click();
assert.match(status.textContent, /Creating/);
assert.equal(p.requests[1].url, "/i/example/deck/google");
assert.deepEqual(JSON.parse(p.requests[1].options.body), {slug: "board", account: "two", title: "Costs", data: file.data});
const url = "https://docs.google.com/presentation/d/example/edit";
p.requests[1].respond({url});
await turn();
const [link] = content.children;
assert.deepEqual([link.href, link.target, link.rel], [url, "_blank", "noopener"]);
dialog.close();
p.send("file", file);
p.requests[2].respond({accounts: [accounts[0]]});
await turn();
assert.equal(p.requests.length, 3, "a sole account still requires confirmation");
const choose = p.dialogs[1].children[2].children[0];
assert.equal(choose.textContent, "one · one@example.test");
choose.click();
const message = "Google account one is not logged in. Log in on Access.";
p.requests[3].respond({error: {code: "refused", message}}, 409);
await turn();
assert.equal(p.dialogs[1].children[1].textContent, message);
""")

    def test_retains_frame_and_retries_only_the_latest_state(self):
        self.run_host(r"""
const p = page();
p.send("ready");
p.swap("v2");
await p.poll();
assert.equal(p.frame.dataset.artVersion, "v2");
assert.deepEqual(p.requests.map(r => r.url), ["/i/example/deck?slug=board"]);
p.swap("v3");
await p.poll();
assert.equal(p.requests.length, 1);
p.requests[0].respond({slug: "board", version: "v2"});
await turn();
assert.equal(p.requests.length, 2);
assert.equal(p.posted.some(m => m.type === "state"), false);
p.requests[1].respond(null, 500);
await turn();
assert.equal(p.status.hidden, false);
assert.match(p.status.textContent, /Retrying/);
assert.equal(p.requests.length, 2);
await p.poll();
const state = {slug: "board", version: "v3"};
p.requests[2].respond(state);
await turn();
assert.equal(p.status.hidden, true);
assert.deepEqual(p.posted.filter(m => m.type === "state"), [{shaft: "deck", type: "state", state}]);
assert.equal(p.seen.at(-1).version, "v3");
await p.poll();
assert.equal(p.requests.length, 3);
""")

    def test_checks_sender_and_messages_and_fetches_images_in_order(self):
        self.run_host(r"""
const p = page(), paths = ["images/first.png", "images/second.svg"];
p.send("ready", {}, {});
assert.deepEqual(p.posted, []);
p.send("ready");
p.send("need", {paths}, {});
p.send("need", {paths: ["images/../bad.png"]});
p.send("need", {paths, extra: true});
assert.equal(p.requests.length, 0);
p.send("need", {paths});
p.send("need", {paths});
const data = "data:image/png;base64,eA==", sha = "a".repeat(64);
for (const [index, path] of paths.entries()) {
  assert.equal(p.requests.length, index + 1);
  assert.equal(new URL(p.requests[index].url, "https://shaft.test").searchParams.get("path"), path);
  p.requests[index].respond({path, sha, data});
  await turn();
}
assert.deepEqual(p.posted.filter(m => m.type === "image"),
  paths.map(path => ({shaft: "deck", type: "image", path, sha, data})));
const href = "https://example.test/agenda";
p.send("link", {href}, {});
p.send("link", {href: "javascript:alert(0)"});
p.send("link", {href});
assert.deepEqual(p.confirmations, ["Open this address?\n\n" + href]);
assert.deepEqual(p.opens, [[href, "_blank", "noopener"]]);
""")

    def test_kind_change_response_refreshes_and_replaces_the_frame(self):
        self.run_host(r"""
const p = page();
p.kindChanged({});
assert.equal(p.replaced.length, 0);
const inflight = p.holdFragment();
p.kindChanged();
p.requests[0].respond("plain");
await inflight;
assert.equal(p.replaced.length, 0);
// The kind change invalidated the overlapping fragment; the next poll redraws from the listing.
const next = p.holdFragment();
p.requests[1].respond("plain");
await next;
assert.equal(p.replaced.length, 1);
assert.match(p.replaced[0].getAttribute("src"), /[?&]v=v2$/);
""")

    def test_refused_or_pending_edits_guard_departure_and_unload(self):
        self.run_host(r"""
const p = page();
p.send("ready");
p.send("dirty", {on: true});
assert.equal(p.unload(), true);
assert.equal(p.posted.at(-1).type, "flush");
assert.equal(p.navigate("https://shaft.test/i/example/chat?id=another"), true);
assert.deepEqual(p.navigated, []);
p.send("edit", {id: "1", edit: {base: {}, title: "Changes"}});
p.requests[0].respond({slug: "board", version: "v2"});
await turn();
assert.deepEqual(p.navigated, [], "wait for the runtime to acknowledge the save");
p.send("dirty", {on: false});
assert.deepEqual(p.navigated, ["https://shaft.test/i/example/chat?id=another"]);
assert.equal(p.unload(), undefined);

p.send("dirty", {on: true});
let departed = false;
p.leave(() => { departed = true; });
assert.equal(p.posted.at(-1).type, "flush");
p.send("edit", {id: "2", edit: {base: {}, title: "Refused edit"}});
p.requests[1].respond({error: {message: "The deck changed."}}, 409);
await turn();
p.finishLeaveWait();
assert.equal(departed, false);
assert.equal(p.dialogs[0].children[1].textContent, "The deck changed.");
const [stay] = p.dialogs[0].children[2].children;
stay.click();
assert.equal(departed, false);
assert.equal(p.unload(), true);
p.leave(() => { departed = true; });
const [, discard] = p.dialogs[1].children[2].children;
discard.click();
assert.equal(departed, true);
assert.equal(p.unload(), undefined);
""")

    def test_drawer_artifact_document_and_close_handlers_flush_before_leaving(self):
        self.run_host(r"""
for (const [selector, target, expected] of [
  ["[data-open-artifact]", {dataset: {openArtifact: "next"}, getAttribute: () => "false",
    hasAttribute: () => false}, "art=next"],
  ["[data-open-doc]", {dataset: {openDoc: "notes/docs/example.md"}}, "doc=notes%2Fdocs%2Fexample.md"],
  ["[data-close-docs]", {matches: q => q === "[data-close-docs]"}, "art=board"],
]) {
  const p = page();
  p.send("ready");
  p.send("dirty", {on: true});
  p.drawerClick(selector, target);
  assert.match(p.panel.dataset.poll, /art=board$/);
  assert.equal(p.posted.at(-1).type, "flush");
  p.send("dirty", {on: false});
  assert.ok(p.panel.dataset.poll.endsWith(expected), p.panel.dataset.poll);
}
""")

    def test_a_failed_image_receives_a_failure_and_can_be_requested_again(self):
        self.run_host(r"""
const p = page(), path = "images/figure.png";
p.send("ready");
p.send("need", {paths: [path]});
p.requests[0].reject(new Error("network"));
await turn();
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "image", path, failed: true});
p.send("need", {paths: [path]});
assert.equal(p.requests.length, 2);
""")

    def test_drawer_comment_threads_and_slide_navigation(self):
        self.run_host(r"""
const p = page();
const anchor = { slide: "costs", el: "2/0", kind: "table", exact: "Power €30" };
const thread = { id: "c12", state: "open", anchor, n: 12 };
p.view.dataset.deckThreads = JSON.stringify([thread]);
p.send("ready");
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "threads", threads: [thread]});
p.show("costs", 3);
p.send("comment", {anchor: {...anchor, exact: "a".repeat(2001)}});
p.send("comment", {anchor}, {});
assert.deepEqual(p.comments, []);
p.send("comment", {anchor});
assert.deepEqual(p.comments, [[p.view, anchor, "Slide 3 · Costs · table\nPower €30", "v1"]]);
p.send("thread", {id: "c12"});
assert.deepEqual(p.revealed, [[p.view, "c12"]]);
p.window.shaftWeb.goDeck(p.view, {slide: "costs", el: "2/0"});
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "go", slide: "costs", el: "2/0"});
thread.state = "resolved";
p.view.dataset.deckThreads = JSON.stringify([thread]);
p.swapped();
assert.deepEqual(p.posted.at(-1), {shaft: "deck", type: "threads", threads: [thread]});
""")

    def test_presenter_joins_current_slide_and_moves_both_ways_without_echo(self):
        self.run_host(r"""
const main = page();
main.send("ready");
main.show("costs", 2);
main.send("present", { on: true, notes: true });
assert.deepEqual(main.opens[0], ["/i/example/artifacts?a=board&presenter=1", "shaft-deck-notes-example/board", "popup,width=1000,height=760"]);
assert.deepEqual(main.posted.at(-1), {shaft: "deck", type: "mode", mode: "present"});
const notes = page("/i/example/artifacts?a=board&presenter=1", false);
notes.send("ready");
assert.deepEqual(notes.posted.at(-1), {shaft: "deck", type: "mode", mode: "presenter"});
assert.equal(notes.posted.find(m => m.type === "can").edit, false);
notes.show("cover", 1, "presenter");
await turn();
assert.deepEqual(notes.posted.at(-1), {shaft: "deck", type: "go", slide: "costs"});
notes.show("costs", 2, "presenter");
main.show("last", 3, "present");
await turn();
assert.deepEqual(notes.posted.at(-1), {shaft: "deck", type: "go", slide: "last"});
notes.show("last", 3, "presenter");
notes.show("costs", 2, "presenter");
await turn();
assert.deepEqual(main.posted.at(-1), {shaft: "deck", type: "go", slide: "costs"});
main.show("costs", 2, "present");
await turn();
assert.deepEqual(broadcasts, ["ready", {slide: "costs"}, {slide: "last"}, {slide: "costs"}]
  .map(data => ({name: "shaft-deck:example/board", data})));
main.escape();
assert.deepEqual(main.posted.at(-1), {shaft: "deck", type: "mode", mode: "edit"});
""")

    def test_blocked_presenter_popup_is_reported_above_the_frame(self):
        self.run_host(r"""
const p = page();
p.window.open = () => null;
p.send("ready");
p.send("present", { on: true, notes: true });
assert.equal(p.notesStatus.hidden, false);
assert.match(p.notesStatus.textContent, /window was blocked/);
assert.equal(p.posted.at(-1).mode, "present");
p.fullscreen(true);
p.fullscreen(false);
assert.equal(p.posted.at(-1).mode, "edit");
p.send("present", { on: true, notes: false });
p.send("present", { on: false, notes: false });
assert.equal(p.posted.at(-1).mode, "edit");
""")

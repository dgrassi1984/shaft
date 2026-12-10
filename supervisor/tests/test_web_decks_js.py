"""Drive the web host's deck messages and artifact poll in Node."""

from pathlib import Path
import shutil
import subprocess
import unittest


NODE = shutil.which("node")
WEB_JS = Path(__file__).resolve().parents[1] / "web_static" / "web.js"
HARNESS = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const source = fs.readFileSync(process.argv[1], "utf8").replace(/\}\)\(\);\s*$/,
  "window.test = { poll, swapArtifactFrame }; })();");
const clone = value => JSON.parse(JSON.stringify(value));
const classList = () => ({ toggle() {}, remove() {}, contains: () => false });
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
function page(path = "/i/example/chat?art=board", drawer = true) {
  const receive = {}, events = {}, posted = [], requests = [], opens = [], comments = [], revealed = [];
  const status = { hidden: true }, notesStatus = { hidden: true }, storage = new Map(), confirmations = [];
  const url = "https://shaft.test" + path;
  const selector = 'iframe.artifact[data-art-kind="deck"]';
  const view = { dataset: { doc: "notes/artifacts/board/", deckThreads: "[]" },
    closest: q => q === "#docs" ? panel : null };
  const panel = { id: "docs", dataset: {}, querySelector: q => q === "[data-deck-threads]" ? view : q === selector ? frame : null,
    querySelectorAll: q => q === selector ? [frame] : [] };
  const stage = { isConnected: true, classList: classList(),
    querySelector: q => ({ [selector]: frame, "[data-deck-status]": status, "[data-deck-notes-status]": notesStatus })[q] || null };
  const src = "/i/example/artifact?a=board";
  const frame = {
    title: "Quarterly review", isConnected: true, _artifactLoaded: true, getClientRects: () => [{}], scrollIntoView() {},
    dataset: { artKind: "deck", artInstance: "example", artSlug: "board", artVersion: "v1" },
    getAttribute: () => src, closest: q => q === ".artstage" ? stage : q === "#docs" && drawer ? panel : null,
    contentWindow: { postMessage: (data, origin) => { assert.equal(origin, "*"); posted.push(clone(data)); } },
  };
  const part = {
    isConnected: true, dataset: { poll: "/fragment/artifacts/example?a=board&part=frame" }, classList: classList(),
    hasAttribute: q => q === "data-art-frame",
    querySelector: q => q === selector || q === "iframe.artifact" ? frame : null, querySelectorAll: () => [],
    childNodes: [frame], replaceChildren() { assert.fail("the live iframe was replaced"); },
    insertBefore(content, retained) { assert.equal(retained, frame); },
  };
  const document = {
    activeElement: null, documentElement: { classList: classList() }, readyState: "loading", visibilityState: "visible",
    querySelector: () => null, getElementById: id => id === "docs" && drawer ? panel : null,
    querySelectorAll: q => [selector, "iframe.artifact", "iframe.artifact[data-art-instance]"].includes(q) ? [frame] : [],
    createElement(tag) {
      assert.equal(tag, "template");
      return { set innerHTML(version) {
        const incoming = { title: "Costs", getAttribute: () => src, dataset: { artVersion: version }, remove() {} };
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
  const fetch = url => {
    if (url.startsWith("/fragment/"))
      return Promise.resolve({ status: 304, headers: { get: () => null } });
    return new Promise(resolve => requests.push({
      url, respond(data, status = 200) { resolve({ ok: status === 200, status, json: async () => data }); },
    }));
  };
  vm.runInNewContext(source, {
    document, window, fetch, location: {href: url}, URL, URLSearchParams, BroadcastChannel: Channel, AbortController,
    setInterval() {}, setTimeout() {}, clearTimeout() {},
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
  });
  window.test.poll(part);
  return {
    frame, view, status, notesStatus, posted, requests, opens, comments, revealed, confirmations, storage, window,
    send(type, fields = {}, from = frame.contentWindow) {
      for (const fn of receive.message) fn({ data: { shaft: "deck", type, ...fields }, source: from });
    },
    show(slide, index, mode = "edit") { this.send("view", { slide, index, mode, count: 3, title: "Costs", selected: [] }); },
    swap(version) { window.test.swapArtifactFrame(part, version); assert.equal(part.childNodes[0], frame); },
    poll: () => part._tick(),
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


@unittest.skipUnless(NODE, "node is not installed")
class WebDecksJsTest(unittest.TestCase):
    def run_host(self, checks):
        script = HARNESS + "\n(async () => {\n" + checks + "\n})().catch(error => { console.error(error); process.exitCode = 1; });"
        result = subprocess.run([NODE, "-e", script, str(WEB_JS)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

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
assert.equal(JSON.parse(p.storage.get("shaft.artifacts.seen.example")).board, "v3");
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

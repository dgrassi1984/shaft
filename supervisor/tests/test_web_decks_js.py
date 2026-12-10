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
  "window.test = { poll, swapArtifactFrame, addDeckLooking }; })();");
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
function page(path = "/i/example/chat?art=board", drawer = true, accounts = [], archived = false) {
  const receive = {}, events = {}, posted = [], requests = [], opens = [], comments = [], revealed = [];
  const status = { hidden: true }, notesStatus = { hidden: true }, storage = new Map(), confirmations = [];
  const dialogs = [], downloads = [], previews = [], blobs = [], regions = new Map();
  function node(tag) {
    const listeners = {};
    return {
      tag, children: [], attributes: {}, dataset: {}, isConnected: true,
      setAttribute(key, value) { this.attributes[key] = value; },
      append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; },
      addEventListener(type, fn) { listeners[type] = fn; },
      focus() {},
      querySelectorAll(tag) { return this.children.filter(n => n.tag === tag); },
      click() {
        if (this.disabled) return;
        if (tag === "a" && this.download) downloads.push([this.href, this.download]);
        listeners.click?.();
      },
      remove() { this.isConnected = false; },
      showModal() { this.open = true; dialogs.push(this); },
      close() { this.open = false; listeners.close?.(); },
    };
  }
  const toast = node("div"), chip = node("div"), chipLabel = node("span");
  regions.set("toast", toast);
  chip.querySelector = () => chipLabel;
  const url = "https://shaft.test" + path;
  const selector = 'iframe.artifact[data-art-kind="deck"]';
  const view = { dataset: { doc: "notes/artifacts/board/", deckThreads: "[]" },
    closest: q => q === "#docs" ? panel : null };
  const panel = { id: "docs", dataset: {}, querySelector: q => q === "[data-deck-threads]" ? view : q === selector ? frame : null,
    querySelectorAll: q => q === selector ? [frame] : [] };
  const stage = { ...node("div"), classList: classList(),
    querySelector: q => ({ [selector]: frame, "[data-deck-status]": status, "[data-deck-notes-status]": notesStatus })[q] || null };
  const src = "/i/example/artifact?a=board";
  const frame = {
    ...node("iframe"), title: "Quarterly review", _artifactLoaded: true,
    getClientRects() { return this.hidden ? [] : [{}]; }, scrollIntoView() {},
    dataset: { artKind: "deck", artInstance: "example", artSlug: "board", artVersion: "v1" },
    getAttribute: () => src, closest: q => q === ".artstage" ? stage : q === "#docs" && drawer ? panel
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
    childNodes: [frame], replaceChildren() { assert.fail("the live iframe was replaced"); },
    insertBefore(content, retained) { assert.equal(retained, frame); },
  };
  const document = {
    activeElement: null, documentElement: { classList: classList() }, readyState: "loading", visibilityState: "visible",
    body: node("body"),
    querySelector: q => q === "[data-looking]" ? chip : q === 'meta[name="csrf"]' ? { content: "token" } : null,
    getElementById: id => id === "docs" && drawer ? panel : regions.get(id),
    querySelectorAll: q => [selector, "iframe.artifact", "iframe.artifact[data-art-instance]"].includes(q)
      ? [frame, ...previews.filter(f => f.isConnected)] : [],
    createElement(tag) {
      if (tag !== "template") return node(tag);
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
  let firstAccountList = true, holdFragment = false;
  const fetch = (url, options) => {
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
    document, window, fetch, location: {href: url}, URL: class extends URL {
      static createObjectURL(blob) { blobs.push(blob); return "blob:test"; }
    }, URLSearchParams, BroadcastChannel: Channel, AbortController, atob, Blob,
    setInterval() {}, setTimeout() {}, clearTimeout() {},
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
  });
  window.test.poll(part);
  return {
    frame, view, status, notesStatus, posted, requests, opens, comments, revealed, confirmations, storage, window,
    dialogs, previews, downloads, blobs, toast, chip, chipLabel, stage,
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
        query = {"a": state["slug"], "version": state["version"]}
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
assert.equal(JSON.parse(p.storage.get("shaft.artifacts.seen.example")).board, "v3");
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
assert.equal(JSON.parse(p.storage.get("shaft.artifacts.seen.example")).board, "v2");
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
assert.equal(preview.src, "https://shaft.test/i/example/artifact?a=board&version=" + version);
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
assert.deepEqual(JSON.parse(p.requests[1].options.body), {slug: "board", version, slide: "costs"});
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
assert.deepEqual(JSON.parse(p.requests[3].options.body), {slug: "board", version});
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
assert.equal(status.textContent, "Choose a Google account.");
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

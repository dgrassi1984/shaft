"""Browser-independent checks for the deck viewer's pure helpers."""

import json
from pathlib import Path
import shutil
import subprocess
import unittest


RUNTIME = Path(__file__).resolve().parents[1] / "web_static" / "deck.js"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js is required to exercise the deck runtime helpers")
class DeckRuntimeTests(unittest.TestCase):
    def run_js(self, body):
        result = subprocess.run(
            [NODE, "-"],
            input=f"""const assert = require("node:assert/strict");
require({json.dumps(str(RUNTIME))});
const {{chartTicks, elementPath, childPath, atPath, findElement, resolveAnchor, diffState,
  filterInline, hasInlineText, headingText, chartLayout, projectedState, mergeEdits, pushUndo,
  conflictDecision, snapAxis, slideSelector}} = globalThis.__shaftDeckTest;
{body}
""",
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_runtime(self, body):
        result = subprocess.run(
            [NODE, "-", str(RUNTIME)],
            input=r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const posted = [];
const source = fs.readFileSync(process.argv[2], "utf8").replace(/\}\)\(\);\s*$/, `
  // Leave layout out of the harness. Run the viewer's actual edit, message and export code.
  applyState = state => { model.state = state; };
  for (const key of ["undo", "redo", "status", "saveLine", "retry", "conflicts"])
    ui[key] = {classList: {toggle() {}}, replaceChildren() {}};
  window.test = {saving, model, receive, undo, queueEdit, requestImages, reportDirty, exportDeck,
    editor: value => { editor = value; }, shell: value => { htmlShell = value; }};
})();
`);
const window = {parent: {postMessage: value => posted.push(JSON.parse(JSON.stringify(value)))}};
vm.runInNewContext(source, {
  window, CSSStyleSheet: class {}, TextEncoder, btoa,
  document: {readyState: "loading", addEventListener() {}}, setTimeout() {}, clearTimeout() {},
});
const {saving, model, receive, undo, queueEdit, requestImages, reportDirty, exportDeck} = window.test;
const message = (type, fields) => receive({shaft: "deck", type, ...fields});
const one = (sha, html) => ({id: "one", sha, html});
const state = (slide, fields = {}) => ({slug: "show", title: "Show", version: slide.sha, sha: "manifest",
  css: "", size: "16:9", order: ["one"], skipped: [], slides: [slide], problems: [], images: {}, ...fields});
""" + body,
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_undo_to_original_after_a_host_change_drops_stale_redo(self):
        self.run_runtime(r"""
model.can.edit = true;
message("state", {state: state(one("a", "Original"))});
queueEdit({slides: {one: "Operator draft"}});
message("state", {state: state(one("b", "Instance edit"))});
undo();
assert.equal(model.state.slides[0].html, "Instance edit");
undo(true);
message("flush");
assert.equal(model.state.slides[0].html, "Instance edit");
assert.equal(posted.some(m => m.type === "edit"), false);
""")

    def test_dirty_and_flush_cover_active_input_debounce_and_refusal(self):
        self.run_runtime(r"""
model.can.edit = true;
const initial = state(one("a", "Original"));
message("state", {state: initial});
window.test.editor({el: {value: "Typed"}, key: "title", before: "Show", base: initial});
reportDirty();
assert.equal(posted.at(-1).on, true);
message("flush");
const edit = posted.at(-1);
assert.equal(edit.type, "edit");
assert.equal(edit.edit.title, "Typed");
message("refused", {id: edit.id, reason: "network"});
assert.equal(posted.at(-1), edit, "a refused edit is still dirty");
queueEdit({slides: {}, title: "Show"});
assert.deepEqual(posted.at(-1), {shaft: "deck", type: "dirty", on: false});
""")

    def test_images_retry_twice_and_stop_after_the_third_failure(self):
        self.run_runtime(r"""
const path = "images/chart.png";
model.images.set(path, {sha: "a"});
requestImages();
for (let i = 0; i < 3; i++) message("image", {path, failed: true});
requestImages();
assert.deepEqual(posted, Array.from({length: 3}, () => ({shaft: "deck", type: "need", paths: [path]})));
assert.equal(model.requested.has(path), false);
""")

    def test_html_export_omits_skipped_slide_from_the_embedded_deck(self):
        self.run_runtime(r"""
(async () => {
  const hidden = {id: "hidden", sha: "b", html: "<section>Hidden words</section>"};
  model.state = state(one("a", "<section>Shown words</section>"),
    {order: ["one", "hidden"], skipped: ["hidden"], slides: [one("a", "<section>Shown words</section>"), hidden]});
  model.order = model.state.order;
  model.skipped = new Set(model.state.skipped);
  const payload = {};
  window.test.shell({cloneNode: () => ({querySelector: () => payload,
    get outerHTML() { return '<script id="shaft-deck">' + payload.textContent + '</script>'; }})});
  await exportDeck("html", "save");
  assert.equal(posted.at(-1).type, "file");
  const document = Buffer.from(posted.at(-1).data, "base64").toString("utf8");
  const embedded = JSON.parse(document.match(/<script[^>]*>(.*)<\/script>/)[1]);
  assert.deepEqual(embedded.order, ["one"]);
  assert.deepEqual(embedded.skipped, []);
  assert.deepEqual(embedded.slides.map(s => s.id), ["one"]);
  assert.match(document, /Shown words/);
  assert.doesNotMatch(document, /Hidden words/);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")

    def test_deck_css_type_selector_reaches_the_slide_root(self):
        self.run_js(r"""
assert.equal(slideSelector("section"), "section, :where(:scope):is(section)");
assert.equal(slideSelector(".a, section > p"),
  ".a, :where(:scope):is(.a), section > p, :where(:scope):is(section > p)");
assert.equal(slideSelector("section::before"), "section::before, :where(:scope):is(section)::before");
assert.equal(slideSelector("section::highlight(mark)"),
  "section::highlight(mark), :where(:scope):is(section)::highlight(mark)");
assert.equal(slideSelector("section:after"), "section:after, :where(:scope):is(section):after");
assert.equal(slideSelector(":root"), ":scope");
assert.equal(slideSelector("html > body"), ":scope");
assert.equal(slideSelector(':is(a, b), [data-x="a,b"]'),
  ':is(a, b), :where(:scope):is(:is(a, b)), [data-x="a,b"], :where(:scope):is([data-x="a,b"])');
assert.equal(slideSelector(String.raw`.a\,b, [data-x=":scope"], :scope > p`),
  String.raw`.a\,b, :where(:scope):is(.a\,b), [data-x=":scope"], :where(:scope):is([data-x=":scope"]), :scope > p`);
""")

    def test_chart_ticks_include_zero_and_round_outward(self):
        self.run_js("""
assert.deepEqual(chartTicks(0, 17), [0, 5, 10, 15, 20]);
assert.deepEqual(chartTicks(-3, 5), [-4, -2, 0, 2, 4, 6]);
assert.deepEqual(chartTicks(0, 0.23), [0, 0.05, 0.1, 0.15, 0.2, 0.25]);
assert.deepEqual(chartTicks(0, 0), [0, 0.2, 0.4, 0.6, 0.8, 1]);
""")

    def test_chart_layout_reserves_space_for_legend_by_aspect_ratio(self):
        self.run_js("""
const wide = chartLayout(1200, 400, true, 6, true);
assert.equal(wide.font, 24);
assert.equal(wide.plotHeight, 400);
assert.equal(wide.plotWidth, 894);
assert.equal(wide.columns, 1);
assert.equal(wide.legendX, 894);
assert.equal(wide.legendY, 110);
const tall = chartLayout(400, 900, true, 6, true);
assert.equal(tall.font, 24);
assert.equal(tall.plotWidth, 400);
assert.equal(tall.plotHeight, 792);
assert.equal(tall.columns, 2);
assert.equal(tall.legendY, 810);
const small = chartLayout(180, 120, false, 1, false);
assert.deepEqual([small.font, small.plotWidth, small.plotHeight, small.rows], [12, 180, 120, 0]);
""")

    def test_slide_title_uses_first_heading_outside_notes(self):
        self.run_js("""
const heading = (textContent, notes = false) => ({textContent, closest: () => notes ? {} : null});
const root = (...headings) => ({querySelectorAll: selector => {
  assert.equal(selector, "h1, h2, h3, h4");
  return headings;
}});
assert.equal(headingText(root(heading("Notes heading", true), heading("  First\x20  heading  "), heading("Later"))),
  "First heading");
assert.equal(headingText(root(heading("Notes heading", true))), "");
""")

    def test_host_state_preserves_the_slide_and_layout_of_the_active_editor(self):
        self.run_js("""
const slide = (id, html, sha) => ({id, html, sha});
const visible = {title: "Old", css: "old CSS", size: "16:9", order: ["a", "b"],
  slides: [slide("a", "seen draft", "v1"), slide("b", "before", "v1")]};
const host = {title: "New", css: "new CSS", size: "4:3", order: ["b"], slides: [slide("b", "after", "v2")]};
const editor = {key: "slide:a", slide: "a", path: "0", visible};
const whileEditing = projectedState(host, {slides: {a: "rebased draft"}}, editor);
assert.deepEqual(whileEditing, {...host, css: "old CSS", size: "16:9", order: ["a", "b"],
  slides: [slide("b", "after", "v2"), slide("a", "seen draft", "v1")]});
assert.deepEqual(projectedState(host, {slides: {}}), host);
""")

    def test_object_paths_and_moved_comments(self):
        self.run_js("""
function element(localName, textContent, id = "", children = []) {
  const node = {localName, textContent, id, children, getAttribute: () => null,
    querySelectorAll: selector => children.flatMap(child => [
      ...(selector === "*" || child.id ? [child] : []), ...child.querySelectorAll(selector)]),
    contains: target => target === node || children.some(child => child.contains(target))};
  for (const child of children) child.parentElement = node;
  return node;
}
const old = element("p", "Start here");
const named = element("img", "", "map");
const group = element("div", "Start here", "", [old, named]);
const notes = element("aside", "Start here");
let root = element("section", "", "cover", [notes, group]);
assert.equal(elementPath(root, old), "0/0");
assert.equal(elementPath(root, named), "map");
assert.equal(childPath(root, named), "0/1");
assert.equal(atPath(root, "0/1"), named);
assert.equal(childPath(root, notes), null);
assert.equal(elementPath(root, notes), null);
assert.equal(findElement(root, "0/0"), old);
assert.equal(findElement(root, "map"), named);
assert.equal(findElement(root, "0/9"), null);
const anchor = {el: "0/0", kind: "text", exact: "Start here"};
assert.equal(resolveAnchor(root, anchor), old);
root = element("section", "", "cover", [element("p", "New introduction"), group, notes]);
assert.equal(resolveAnchor(root, anchor), old);
root = element("section", "", "cover", [element("p", "Start here"), group, notes]);
assert.equal(resolveAnchor(root, anchor), null);
""")

    def test_text_commit_filters_marks_and_splits_list_items(self):
        self.run_js("""
const t = nodeValue => ({nodeType: 3, nodeValue});
const e = (localName, childNodes, attributes = {}) => ({localName, childNodes, attributes, nodeType: 1,
  hasAttribute: key => Object.hasOwn(attributes, key)});
const originalSpan = e("span", [t("text")], {style: "color: red"});
const item = e("li", [
  e("b", [originalSpan, e("br", [], {"data-deck-item": ""}), t("next")]),
  e("div", [e("a", [t("link")], {href: "#intro", onclick: "ignored"})]),
  e("a", [t("unsafe link")], {href: "javascript:ignored"}),
  e("span", [t("new")], {style: "color: blue"}),
  e("script", [t("discard")]), e("br", []),
]);
assert.deepEqual(filterInline(item, n => n.attributes.href,
  n => n === originalSpan ? n.attributes.style : undefined), [
  [{tag: "b", attrs: {}, children: [{tag: "span", attrs: {style: "color: red"}, children: ["text"]}]}],
  [{tag: "b", attrs: {}, children: ["next"]},
    {tag: "a", attrs: {href: "#intro"}, children: ["link"]},
    {tag: "a", attrs: {}, children: ["unsafe link"]},
    {tag: "span", attrs: {}, children: ["new"]}, {tag: "br", attrs: {}, children: []}],
]);
assert.equal(hasInlineText(filterInline(e("p", [e("br", []), e("b", [t("\xa0")])]), () => {}, () => {})[0]), false);
assert.equal(hasInlineText(filterInline(e("p", [e("b", [t("text")])]), () => {}, () => {})[0]), true);
""")

    def test_snap_picks_nearest_alignment_within_tolerance(self):
        self.run_js("""
assert.deepEqual(snapAxis([100, 150, 200], [96, 155, 201], 6), {delta: 1, guide: 201});
assert.deepEqual(snapAxis([100, 150], [107, 146], 4), {delta: -4, guide: 146});
assert.equal(snapAxis([100], [101], 0), null);
assert.deepEqual(snapAxis([100], [100], 0), {delta: 0, guide: 100});
assert.equal(snapAxis([], [100], 4), null);
""")

    def test_edit_merge_keeps_newest_values_and_explicit_deletions(self):
        self.run_js("""
const old = {slides: {a: "old", b: "held"}, skipped: ["b"], title: "Title"};
assert.deepEqual(mergeEdits(old, {slides: {a: "new", b: null, c: "new slide"}, skipped: []}),
  {slides: {a: "new", b: null, c: "new slide"}, skipped: [], title: "Title"});
assert.equal(old.slides.a, "old");
assert.equal(mergeEdits(old, {slides: {["__proto__"]: "section"}}).slides["__proto__"], "section");
""")

    def test_undo_coalesces_only_same_recent_operation_and_keeps_a_hundred(self):
        self.run_js("""
const stack = [];
const entry = (before, after, key, time) => ({before: {slides: before}, after: {slides: after}, key, time});
pushUndo(stack, entry({a: "zero"}, {a: "one"}, "a/nudge", 0));
pushUndo(stack, entry({a: "one"}, {a: "two"}, "a/nudge", 650));
assert.deepEqual(stack, [entry({a: "zero"}, {a: "two"}, "a/nudge", 650)]);
pushUndo(stack, entry({a: "two"}, {a: "three"}, "a/nudge", 1451));
pushUndo(stack, entry({a: "three"}, {a: "four"}, "a/typing", 1452));
assert.equal(stack.length, 3);
for (let i = 0; i < 100; i++) pushUndo(stack, entry({a: i}, {a: i + 1}, null, 1500 + i));
assert.equal(stack.length, 100);
assert.deepEqual(stack[0].before.slides, {a: 0});
""")

    def test_conflict_requires_choice_only_for_divergent_versions(self):
        self.run_js("""
assert.equal(conflictDecision("base", "base", "my text", "old"), "retry");
assert.equal(conflictDecision("base", "changed", "my text", "my text"), "use-other");
assert.equal(conflictDecision("base", "changed", "my text", "their text"), "choose");
assert.equal(conflictDecision("base", "none", "my text", null), "choose");
assert.equal(conflictDecision("none", "added", null, "their slide"), "choose");
assert.equal(conflictDecision(["a", "b"], ["a", "b"], ["b", "a"], ["a", "b"]), "retry");
""")

    def test_state_diff_uses_sha_and_css_independently_of_order(self):
        self.run_js("""
const before = {css: "a", slides: [{id: "a", sha: "1"}, {id: "b", sha: "2"}, {id: "c", sha: "3"}]};
const after = {css: "a", slides: [{id: "c", sha: "3"}, {id: "a", sha: "4"}, {id: "d", sha: "5"}]};
assert.deepEqual(diffState(before, after), {changed: ["a", "d"], removed: ["b"], css: false});
assert.deepEqual(diffState(after, {css: "b", slides: [...after.slides].reverse()}),
  {changed: [], removed: [], css: true});
""")

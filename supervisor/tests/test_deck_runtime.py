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
const {{chartTicks, elementPath, findElement, resolveAnchor, diffState}} = globalThis.__shaftDeckTest;
{body}
""",
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_chart_ticks_include_zero_and_round_outward(self):
        self.run_js("""
assert.deepEqual(chartTicks(0, 17), [0, 5, 10, 15, 20]);
assert.deepEqual(chartTicks(-3, 5), [-4, -2, 0, 2, 4, 6]);
assert.deepEqual(chartTicks(0, 0.23), [0, 0.05, 0.1, 0.15, 0.2, 0.25]);
assert.deepEqual(chartTicks(0, 0), [0, 0.2, 0.4, 0.6, 0.8, 1]);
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

    def test_state_diff_uses_sha_and_css_independently_of_order(self):
        self.run_js("""
const before = {css: "a", slides: [{id: "a", sha: "1"}, {id: "b", sha: "2"}, {id: "c", sha: "3"}]};
const after = {css: "a", slides: [{id: "c", sha: "3"}, {id: "a", sha: "4"}, {id: "d", sha: "5"}]};
assert.deepEqual(diffState(before, after), {changed: ["a", "d"], removed: ["b"], css: false});
assert.deepEqual(diffState(after, {css: "b", slides: [...after.slides].reverse()}),
  {changed: [], removed: [], css: true});
""")

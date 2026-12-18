"""Drive the shipped delegated controls in Node; no browser or production instance is needed."""
import json
from pathlib import Path
import re
import subprocess
import unittest

from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node


JS = Path(__file__).resolve().parents[1] / "web_static" / "web.js"


class DocumentEditorCssTest(unittest.TestCase):
    def test_table_cells_preserve_word_width_and_wide_tables_scroll(self):
        """Table cells inherited overflow-wrap:anywhere; short columns broke letter by letter."""
        source = JS.parents[2] / "apps" / "shaft" / "Editor" / "src" / "editor.css"
        bundle = JS.parent / "editor" / "doc-editor.css"
        for path in (source, bundle):
            with self.subTest(path=path.name):
                css = path.read_text()
                self.assertIsNotNone(re.search(r"\.shaft-editor \.ProseMirror :is\(th,\s*td\)\s*\{[^{}]*"
                                               r"\boverflow-wrap\s*:\s*break-word\s*[;}]", css),
                                     "Expected overflow-wrap: break-word on editor table cells")
                self.assertRegex(css, r"\.shaft-editor \.ProseMirror table\s*\{[^{}]*"
                                      r"\bwidth\s*:\s*auto\s*;[^{}]*max-width\s*:\s*100%")
                # A table scrolls sideways in its own box (tables.js wraps it, the resize handles scroll with it).
                self.assertIsNotNone(re.search(r"\.shaft-editor \.ProseMirror \.shaft-table\s*\{[^{}]*"
                                               r"\boverflow-x\s*:\s*auto\s*[;}]", css),
                                     "Expected overflow-x: auto on the editor's table box")


@requires_node
class DocumentControlsJsTest(unittest.TestCase):
    def test_popout_text_zoom_survives_reload_and_polling(self):
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const storage = new Map();
function boot(popout = true) {
  const handlers = {}, style = new Map();
  const panel = { id: "docs", isConnected: true, dataset: { poll: "/fragment/docs/wisp?doc=p.md" },
    style: { setProperty: (k, v) => style.set(k, String(v)) },
    classList: { contains: () => false, remove() {} }, closest: () => null, removeAttribute() {},
    querySelector: () => null, querySelectorAll: q => q === "[data-doc-zoom]" ? buttons : [],
    dispatchEvent(ev) { for (const fn of handlers[ev.type]) fn({ ...ev, target: this }); },
    set innerHTML(html) { assert.equal(html, "refreshed"); buttons = makeButtons(); } };
  if (popout) panel.dataset.docPopout = "from";
  const makeButtons = () => popout ? ["-1", "0", "1"].map(step => ({ dataset: { docZoom: step },
    closest: q => q === "[data-doc-popout]" ? panel : null, disabled: false,
    textContent: step === "0" ? "100%" : "" })) : [];
  let buttons = makeButtons();
  const document = { readyState: "loading", visibilityState: "visible", body: { appendChild() {}, scrollHeight: 100 },
    addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
    querySelector: () => null, querySelectorAll: q => q === "[data-poll]" ? [panel] : [],
    getElementById: id => id === "docs" ? panel : null, createElement: () => ({ setAttribute() {} }) };
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {
    document, navigator: { onLine: true }, window: { addEventListener() {}, innerHeight: 800, scrollY: 0 },
    location: { href: "https://shaft.test/i/wisp/" + (popout ? "doc?path=p.md" : "chat?doc=p.md") }, URL,
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v) },
    setInterval() {}, setTimeout() {}, clearTimeout() {}, AbortController,
    CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
    fetch: async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => "refreshed" })
  });
  for (const fn of handlers.DOMContentLoaded) fn();
  return {
    async click(step) {
      const button = buttons.find(b => b.dataset.docZoom === String(step));
      for (const fn of handlers.click)
        await fn({ target: { closest: q => q === "[data-doc-zoom]" ? button : null }, preventDefault() {} });
    },
    key(key, modifier) {
      const event = { key, [modifier]: true, target: { tagName: "TEXTAREA", closest: () => null },
        preventDefault() { this.defaultPrevented = true; } };
      for (const fn of handlers.keydown) fn(event);
      return !!event.defaultPrevented;
    },
    check(percent) {
      assert.equal(style.get("--doc-zoom"), String(percent / 100));
      assert.equal(buttons[1].textContent, `${percent}%`);
      assert.equal(buttons[0].disabled, percent === 75);
      assert.equal(buttons[2].disabled, percent === 200);
    },
    async refresh() {
      const old = buttons;
      await panel._tick();
      assert.notEqual(buttons, old);
    }
  };
}
(async () => {
  const page = boot();
  page.check(100);
  for (const percent of [115, 130, 150, 175, 200]) { await page.click(1); page.check(percent); }
  assert.equal(page.key("+", "metaKey"), true);
  page.check(200);
  for (const percent of [175, 150, 130, 115, 100, 85, 75]) { await page.click(-1); page.check(percent); }
  assert.equal(page.key("-", "ctrlKey"), true);
  page.check(75);
  assert.equal(storage.get("shaft.docZoom"), "75");

  await page.refresh();
  page.check(75);
  const reloaded = boot();
  reloaded.check(75);
  assert.equal(reloaded.key("=", "ctrlKey"), true);
  reloaded.check(85);
  assert.equal(reloaded.key("+", "metaKey"), true);
  reloaded.check(100);
  assert.equal(reloaded.key("-", "ctrlKey"), true);
  reloaded.check(85);
  assert.equal(reloaded.key("0", "metaKey"), true);
  reloaded.check(100);
  await reloaded.click(1);
  await reloaded.click(0);
  reloaded.check(100);
  assert.equal(storage.get("shaft.docZoom"), "100");
  assert.equal(boot(false).key("=", "ctrlKey"), false);
  assert.equal(storage.get("shaft.docZoom"), "100");
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], text=True,
                                capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_issue_15_archive_cards_use_normal_navigation(self):
        """Reverting #15 intercepts archive cards and opens a live document inside the archive."""
        from supervisor.web_views import chat_feed
        chat = {"id": "web-a", "state": "ended", "ended": "2026-09-25T12:00:00",
                "turns": [{"role": "assistant", "content": "Done", "ts": "2026-09-25T12:00:00",
                           "docs": [{"path": "a b.md"}]}]}
        markup = str(chat_feed("wisp", chat, [], archived=True))
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const handlers = {}, markup = JSON.parse(process.argv[2]);
const card = markup.match(/<a class="doccard"[^>]*>/)[0];
let prevented = false, replaced = false;
const panel = { dataset: { poll: "/fragment/docs/wisp?id=web-a" } };
const document = { readyState: "loading", addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
  querySelector: () => null, querySelectorAll: () => [], getElementById: id => id === "docs" ? panel : null };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), { document, URL, setInterval() {},
  location: { href: "https://shaft.test/i/wisp/chat?id=web-a" }, navigator: {},
  history: { replaceState() { replaced = true; } }, window: { addEventListener() {} } });
const target = { closest: q => q === "[data-open-doc]" && card.includes("data-open-doc=")
  ? { dataset: { openDoc: "a b.md" } } : null };
(async () => {
  for (const fn of handlers.click) await fn({ target, preventDefault() { prevented = true; } });
  assert.equal(prevented, false);
  assert.equal(replaced, false);
  assert.ok(card.includes('href="/i/wisp/chat?doc=a%20b.md"'));
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(JS), json.dumps(markup)], text=True,
                                capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reply_copy_and_back(self):
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const handlers = {}, elements = {}, queries = {}, timers = new Map();
let nextTimer = 0, copied = "", asked = "", allow = false, ticks = 0, replaced = "";
const quoteForm = { dataset: { draft: "wisp" }, insertBefore(n) { this.chip = n; },
  querySelectorAll: () => [quoteForm.chip.children[0].children[2]],
  querySelector: q => q === ".quotechips" ? quoteForm.chip || null : q === "input[name=mid]" ? { value: "" } : q === "textarea[name=text]" ? box : null };
const box = { value: "beforeAFTER", selectionStart: 6, selectionEnd: 6, closest: () => quoteForm,
  focus() { this.focused = true; }, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
  dispatchEvent(ev) { assert.equal(ev.type, "input"); this.input = true; } };
queries["form.composer textarea[name=text]"] = box;
const document = { readyState: "loading", addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
  querySelector: q => queries[q] || null, querySelectorAll: () => [], getElementById: id => elements[id] || null,
  createElement: () => ({ replaceChildren(...n) { this.children = n; }, append(...n) { this.children = n; },
    style: {}, dataset: {}, querySelectorAll: () => [], focus() { this.focused = true; },
    addEventListener() {}, setAttribute() {} }) };
const context = { document, navigator: { clipboard: { async writeText(t) { copied = t; } } }, URL, Event,
  location: { href: "https://shaft.test/i/wisp/chat?doc=sub%2Fp.md&thread=c1&id=archive" },
  history: { replaceState(a, b, u) { replaced = String(u); } },
  window: { addEventListener() {}, matchMedia: () => ({matches: false}), getSelection: () => ({ removeAllRanges() {} }),
    confirm(t) { asked = t; return allow; } },
  setInterval() {}, setTimeout(fn) { timers.set(++nextTimer, fn); return nextTimer; },
  clearTimeout(id) { timers.delete(id); } };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), context);
const click = async (selector, button) => {
  const target = { closest: q => q === selector ? button : null };
  for (const fn of handlers.click) await fn({ target, preventDefault() {} });
};
(async () => {
  const message = { dataset: { raw: "**hello**\nsecond line" } };
  await click("[data-reply-message]", { closest: () => message });
  // I17: the quote waits as a chip above the field; what is typed stays as it is
  assert.equal(box.value, "beforeAFTER");
  assert.deepEqual(JSON.parse(JSON.stringify(quoteForm._quotes)), [{q: "> **hello**\n> second line", a: ""}]);
  assert.ok(quoteForm.chip.children[0].children[2].focused);
  const copy = { closest: q => q === "pre" || q === ".prewrap" ? null : message };   // a message's, not a code block's
  await click("[data-copy]", copy);
  assert.equal(copied, "**hello**\nsecond line");
  assert.match(copy.innerHTML, /m5 12 4 4L19 6/);
  await click("[data-copy]", copy);
  assert.equal(timers.size, 1);                     // repeated copies must still restore the clipboard
  [...timers.values()][0]();
  assert.match(copy.innerHTML, /<rect/);
  assert.doesNotMatch(copy.innerHTML, /Copied/);
  const edit = { value: "unsaved" }, raw = { value: "saved" }, md = {}, form = {dataset: {}};
  const view = { querySelector: q => ({ "form.docedit textarea": edit, "textarea.raw": raw,
      ".docmd": md, "form.docedit": form })[q], classList: { toggle(k, on) { assert.equal(on, false); } } };
  const copyIcon = {}, popout = { querySelector: q => q === "textarea.raw" ? { value: "\n**saved**" } : null };
  await click("[data-copy-doc]", { closest: () => popout, querySelector: () => copyIcon });
  assert.equal(copied, "\n**saved**");
  assert.match(copyIcon.innerHTML, /m5 12 4 4L19 6/);
  const panel = { dataset: { poll: "/fragment/docs/wisp?doc=sub%2Fp.md&thread=c1&id=archive", etag: "old" },
    querySelector: () => view, _tick() { ticks++; } };
  elements.docs = panel;
  queries["#docs .docview.editing"] = view;
  await click("[data-back-docs]", { dataset: {} });
  assert.equal(asked, "Drop your changes?");
  assert.equal(ticks, 0);
  assert.equal(replaced, "");
  allow = true;
  await click("[data-back-docs]", { dataset: {} });
  assert.equal(ticks, 1);
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?id=archive&list=1");   // not bounced back to it
  assert.equal(replaced, "https://shaft.test/i/wisp/chat?id=archive");
  assert.equal(panel.dataset.etag, undefined);
  assert.equal(form.hidden, true);
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], text=True, capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_folders_open_go_up_and_a_document_goes_back_to_its_folder(self):
        """Subfolder navigation: a folder (or a step of its path) lists it, ?dir= keeps the place on reload, ← goes to
        the folder above or the open document's own folder, and opening a document drops ?dir= (its path says it)."""
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const handlers = {};
let replaced = "", prevented = 0, ticks = 0;
const panel = { dataset: { poll: "/fragment/docs/wisp?list=1" }, querySelector: () => null, _tick() { ticks++; } };
const document = { readyState: "loading", addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
  querySelector: () => null, querySelectorAll: () => [], getElementById: id => id === "docs" ? panel : null };
const location = { href: "https://shaft.test/i/wisp/chat" };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), { document, URL, setInterval() {}, setTimeout() {},
  location, navigator: {}, history: { replaceState(a, b, u) { replaced = location.href = String(u); } },
  window: { addEventListener() {}, confirm: () => true } });
const click = async (selector, el, extra = {}) => {
  const target = { closest: q => q === selector ? el : null };
  for (const fn of handlers.click) await fn({ target, preventDefault() { prevented++; }, ...extra });
};
(async () => {
  await click("[data-open-dir]", { dataset: { openDir: "ucg/sub" } });
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?list=1&dir=ucg%2Fsub");
  assert.equal(replaced, "https://shaft.test/i/wisp/chat?dir=ucg%2Fsub");
  assert.equal(prevented, 1);
  await click("[data-back-docs]", { dataset: { dir: "ucg" } });               // ← up one level
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?list=1&dir=ucg");
  assert.equal(replaced, "https://shaft.test/i/wisp/chat?dir=ucg");
  await click("[data-open-doc]", { dataset: { openDoc: "ucg/a.md" } });
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?doc=ucg%2Fa.md");
  assert.equal(replaced, "https://shaft.test/i/wisp/chat?doc=ucg%2Fa.md");     // no stale ?dir=
  await click("[data-back-docs]", { dataset: { dir: "ucg" } });               // ← from the document: its folder
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?list=1&dir=ucg");
  await click("[data-open-dir]", { dataset: { openDir: "" } });               // Documents: the top, no ?dir=
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?list=1");
  assert.equal(replaced, "https://shaft.test/i/wisp/chat");
  const before = prevented;
  await click("[data-open-dir]", { dataset: { openDir: "ucg" } }, { metaKey: true });   // ⌘-click: a new tab
  assert.equal(prevented, before);
  assert.equal(panel.dataset.poll, "/fragment/docs/wisp?list=1");
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], text=True, capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_editor(self, scenario):
        script = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const handlers = {}, unloadHandlers = [], storageHandlers = [], storage = new Map();
let view, form, box, raw, sha, note, choice, resolve, submitted, submittedUrl, submittedHeaders, pending, toast;
let url = 'https://shaft.test/i/wisp/chat?doc=p.md', ticks = 0;
const classes = () => { const s = new Set(); return {contains: k => s.has(k),
  toggle(k, on) { on ? s.add(k) : s.delete(k); }, add:k=>s.add(k), remove:k=>s.delete(k)}; };
const element = () => ({dataset:{}, children:[], setAttribute(){}, focus(){},
  addEventListener(k, fn){this[k]=fn;}, appendChild(n){this.children.push(n);this.lastElementChild=n;},
  replaceChildren(...n){this.children=n;},
  remove(){choice=null;}});
const panel = {id:'docs',dataset:{poll:'/fragment/docs/wisp?doc=p.md'},
  querySelector:()=>view, querySelectorAll:q=>q==='.docview'?[view]:[], _tick(){ticks++;}};
const document = {readyState:'loading', addEventListener(k, fn){(handlers[k] ||= []).push(fn);},
  querySelector(q){if(q === '#docs .docview.editing') return view.classList.contains('editing') ? view : null;return null;},
  querySelectorAll:()=>[], getElementById:id=>id==='docs'?panel:id==='toast'?toast:element(),
  createElement:element, dispatchEvent(){}};
const context = {document, URL, URLSearchParams, AbortController, Event, navigator:{},
  location:{href:url}, history:{replaceState(a,b,u){url=String(u);}},
  window:{addEventListener(k,fn){if(k==='beforeunload') unloadHandlers.push(fn);if(k==='storage') storageHandlers.push(fn);}, innerHeight:800, confirm:()=>true},
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  setTimeout(){}, clearTimeout(){}, setInterval(){},
  FormData:class {constructor(f){return new URLSearchParams(f._fields || {text:box.value,sha:sha.value,path:'p.md'});}},
  DOMParser:class {parseFromString(t){return {body:{textContent:t,childNodes:[t]}};}},
  fetch(u, opts){submittedUrl=u;submitted=String(opts.body);submittedHeaders=opts.headers;return new Promise(r=>resolve=r);}};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),context);
function mount(revision='s1', text='saved', instance='wisp', doc='p.md') {
  choice=null; raw={value:text}; sha={value:revision}; note={textContent:''}; toast=element();
  box={value:text,style:{},scrollHeight:20,focus(){},closest:()=>form};
  const path={value:doc}, button={};
  form={dataset:{post:`/docs/${instance}/save`,after:'doc-saved'},hidden:true,
    closest:q=>q==='.docview'?view:null,
    querySelectorAll:q=>q==='button[type=submit]'?[button]:[],
    querySelector:q=>({'textarea':box,'textarea[name=text]':box,'input[name=sha]':sha,
      'input[name=path]':path,'button[type=submit]':button,'[data-doc-draft]':note,
      '[data-doc-choice]':choice,'[data-refusal]':{replaceChildren(...n){form.refusal=n;}}})[q]||null,
    appendChild(n){choice=n;},requestSubmit(){pending=submit();}};
  view={dataset:{doc, sha:revision},classList:classes(),querySelector:q=>({'form.docedit':form,
    'form.docedit textarea':box,'textarea.raw':raw,'.docmd':{},'[data-edit-doc]':{focus(){}}})[q]||null};
}
async function click(selector, target={closest:()=>view}) {
  for(const fn of handlers.click) await fn({target:{closest:q=>q===selector?target:null},preventDefault(){}});
}
async function type(text){box.value=text;for(const fn of handlers.input) await fn({target:box});}
async function submit(){for(const fn of handlers.submit) await fn({target:{closest:()=>form},preventDefault(){}});}
async function answer(ok=true){resolve({ok,status:ok?200:409,headers:{get:k=>({'X-Doc':'p.md','X-Doc-Sha':ok?'s2':'agent'})[k]||null},text:async()=>ok?'saved':'refused diff'});await pending;}
async function swap(){for(const fn of handlers['shaft:swapped']) await fn({target:{...panel,querySelector:()=>null}});}
function unload(){
  let prevented=false;
  const event={preventDefault(){prevented=true;}};
  for(const fn of unloadHandlers) fn(event);
  return prevented;
}
function popout() {
  const mount = {...element(), dataset:{docEditor:JSON.stringify(raw.value)}, hidden:true};
  const label = {hidden:false}, status = {hidden:true}, toggle = {closest:()=>form};
  const selectors = {'[data-doc-editor]':mount, '[data-doc-markdown]':label,
    '[data-doc-editor-status]':status, '[data-doc-editor-toggle]':toggle};
  const find = form.querySelector;
  form.querySelector = q => selectors[q] || find(q);
  panel.dataset.docPopout = 'web-a';
  const created = [];
  const bundle = {lossless:true, async create(root, {markdown, mode, onChange, onDecide, ...annotations}) {
    const ed = {lossless:bundle.lossless, markdown, mode, onDecide, annotations,
      isDirty(){return this.markdown !== markdown;},
      setMode(mode){this.mode=mode;},
      getSuggestions(){return {ok:true,suggestions:[{old:markdown,new:this.markdown,
        anchor:{exact:markdown,prefix:'',suffix:''}}]};},
      getMarkdown() {return this.error ? {ok:false,error:this.error} : {ok:true,markdown:this.markdown};},
      focus(){this.focused=true;}, destroy(){this.destroyed=true;},
      change(text){this.markdown=text;onChange(true);}};
    created.push(ed);
    return ed;
  }};
  context.window.ShaftDocEditor = bundle;
  return {mount, label, status, toggle, created, bundle};
}
(async()=>{mount();
""" + scenario + r"""
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        result = subprocess.run([NODE, '-e', script, str(JS)], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_popout_visual_editor_toggle_draft_and_save(self):
        self.run_editor(r"""
const {mount: editorMount, label, toggle, created, bundle} = popout();
delete context.window.ShaftDocEditor;
const assets = [];
document.querySelector = q => q === 'meta[name="static-version"]' ? {content:'v1'} : null;
document.head = {appendChild(asset) {
  assets.push(asset.src || asset.href);
  if (asset.src) context.window.ShaftDocEditor = bundle;
  asset.onload();
}};
await click('[data-edit-doc]');
assert.deepEqual(assets, ['/static/editor/doc-editor.css?v=v1', '/static/editor/doc-editor.js?v=v1']);
assert.equal(view.classList.contains('editing'), true);
assert.equal(label.hidden, true);
assert.equal(editorMount.hidden, false);
assert.equal(editorMount.children.length, 1);
assert.equal(created[0].markdown, 'saved');
assert.equal(created[0].focused, true);
created[0].change('visual edit');
assert.equal(JSON.parse([...storage.values()][0]).text, 'visual edit');
await click('[data-doc-editor-toggle]', toggle);
assert.equal(created[0].destroyed, true);
assert.equal(label.hidden, false);
assert.equal(box.value, 'visual edit');
await type('raw edit');
await click('[data-doc-editor-toggle]', toggle);
assert.equal(created[1].markdown, 'raw edit');
assert.equal(assets.length, 2);
created[1].markdown = 'ready to save'; // no change callback: submit itself must copy the Markdown
pending = submit();
assert.equal(box.value, 'ready to save');
assert.equal(new URLSearchParams(submitted).get('text'), 'ready to save');
await answer();
assert.equal(view.classList.contains('editing'), false);
assert.equal(created[1].destroyed, true);
assert.equal(storage.size, 0);
""")

    def test_visual_editor_input_does_not_cap_its_height_and_still_keeps_the_draft(self):
        self.run_editor(r"""
const {created, toggle} = popout();
await click('[data-edit-doc]');
created[0].change('visual edit');
storage.clear();
const prose = {isContentEditable:true, style:{}, scrollHeight:1000, closest:q=>q==='form.docedit'?form:null};
for (const fn of handlers.input) fn({target:prose});
assert.equal(prose.style.height, undefined);
assert.equal(JSON.parse([...storage.values()][0]).text, 'visual edit');
await click('[data-doc-editor-toggle]', toggle);
box.scrollHeight = 1000;
await type('raw edit');
assert.equal(box.style.height, '560px');
""")

    def test_popout_guard_blocks_submit_and_unmapped_document_opens_markdown(self):
        self.run_editor(r"""
const {mount: editorMount, label, status, toggle, created, bundle} = popout();
await click('[data-edit-doc]');
created[0].error = 'Saving here would rewrite parts of the document.';
await submit();
assert.equal(submitted, undefined);
assert.equal(toast.textContent, created[0].error);
assert.equal(unload(), true);
await click('[data-doc-editor-toggle]', toggle);
assert.equal(editorMount.hidden, false);
await click('[data-cancel-edit]');
bundle.lossless = false;
await click('[data-edit-doc]');
assert.equal(label.hidden, false);
assert.equal(editorMount.hidden, true);
assert.equal(box.value, 'saved');
assert.match(status.textContent, /Markdown editor/);
assert.equal(created[1].destroyed, true);
""")

    def test_popout_exact_markdown_survives_textarea_line_ending_normalization(self):
        self.run_editor(r"""
mount('s1', 'Keep\r\n\r\nBefore\n\nAfter\r\n');
const {toggle, created} = popout();
let value = raw.value.replace(/\r\n/g, '\n');
Object.defineProperty(box, 'value', {
  get: () => value,
  set: text => {value = text.replace(/\r\n/g, '\n');},
});
await click('[data-edit-doc]');
assert.equal(created[0].markdown, raw.value);
const exact = raw.value.replace('Before', 'Edited');
created[0].change(exact);
await click('[data-doc-editor-toggle]', toggle);
assert.equal(box.value, exact.replace(/\r\n/g, '\n'));
await type(box.value.replace('Edited', 'Raw edit'));
const rawEdit = exact.replace('Edited', 'Raw edit');
await click('[data-doc-editor-toggle]', toggle);
assert.equal(created[1].markdown, rawEdit);
pending = submit();
assert.equal(new URLSearchParams(submitted).get('text'), rawEdit);
await answer();
assert.equal(form.hidden, true);
""")

    def test_popout_sends_tracked_suggestions_and_returns_to_view(self):
        self.run_editor(r"""
const {created} = popout();
document.querySelector = q => q === 'meta[name="csrf"]' ? {content:'csrf123'} : null;
const picker = {value:'view', dataset:{suggestUrl:'/docs/wisp/suggest'},
  closest:q=>q==='.docview'?view:q==='[data-doc-mode-picker]'?picker:null};
const find = view.querySelector;
view.querySelector = q => q === '[data-doc-mode-picker]' ? picker : find(q);
const editActions = {}, suggestActions = {};
const field = form.querySelector;
form.querySelector = q => ({'[data-doc-edit-actions]':editActions,
  '[data-doc-suggest-actions]':suggestActions})[q] || field(q);
for (const fn of handlers['shaft:swapped']) await fn({target:panel});
await new Promise(setImmediate);
assert.equal(created[0].mode, 'view');
picker.value = 'suggest';
for (const fn of handlers.change) await fn({target:picker});
assert.equal(created[1].mode, 'suggest');
assert.equal(editActions.hidden, true);
assert.equal(suggestActions.hidden, false);
assert.equal(storage.get('shaft.docMode'), 'suggest');
created[1].change('proposed');
await submit();
assert.equal(submitted, undefined);
const sent = click('[data-send-suggestions]');
await new Promise(setImmediate);
assert.equal(submittedUrl, '/docs/wisp/suggest');
assert.equal(submittedHeaders['X-CSRF-Token'], 'csrf123');
assert.equal(submittedHeaders['Content-Type'], 'application/json');
assert.deepEqual(JSON.parse(submitted), {path:'p.md',sha:'s1',suggestions:[
  {old:'saved',new:'proposed',anchor:{exact:'saved',prefix:'',suffix:''}}]});
resolve({ok:true});
await sent;
assert.equal(picker.value, 'view');
assert.equal(storage.get('shaft.docMode'), 'view');
assert.equal(view.classList.contains('editing'), false);
assert.equal(ticks, 1);
""")

    def test_popout_widget_submits_existing_accept_form(self):
        self.run_editor(r"""
const {mount: editorMount, created} = popout();
const item = {id:'p-one:0', old:'saved', new:'proposed', applies:true, by:'wisp'};
editorMount.dataset.docAnnotations = JSON.stringify({threads:[],suggestions:[item]});
const post = {dataset:{post:'/docs/wisp/suggestion',after:'comment-saved',docDecision:item.id,action:'accept'},
  _fields:{doc:'p.md',items:JSON.stringify([{pid:'p-one',n:0}]),action:'accept'},
  closest:()=>null, querySelector:()=>null,querySelectorAll:()=>[],
  requestSubmit(){pending=handlers.submit[0]({target:{closest:()=>post},preventDefault(){}});}};
view.querySelectorAll = () => [post];
await click('[data-edit-doc]');
assert.equal(created[0].annotations.suggestions[0].id, item.id);
created[0].onDecide(item.id, 'accept');
assert.equal(submittedUrl, '/docs/wisp/suggestion');
assert.deepEqual(Object.fromEntries(new URLSearchParams(submitted)), {...post._fields,cid:'web-a'});
resolve({ok:true,text:async()=>'<p>accepted</p>',headers:{get:()=>null}});
await pending;
assert.equal(ticks, 1);
""")

    def test_popout_only_exports_and_editor_assets_are_served(self):
        from supervisor import web, web_views

        for popout in (False, True):
            with self.subTest(popout=popout):
                view = web_views._document_view("wisp", "folder/a b.md", "# Markdown", "sha", popout=popout)
                self.assertEqual('href="/docs/wisp/word?path=folder%2Fa%20b.md" download' in view, popout)
                self.assertEqual('data-doc-google="/docs/wisp/google" data-path="folder/a b.md"' in view, popout)
                self.assertEqual('data-doc-mode-picker' in view, popout)
                self.assertEqual('data-edit-doc' in view, not popout)
        for asset in ("doc-editor.js", "doc-editor.css", "editor.html"):
            self.assertEqual(web._static(f"editor/{asset}").status, 200)
        self.assertEqual(web._static("editor/unlisted.js").status, 404)

    def test_popout_annotations_match_the_rendered_decision_forms(self):
        from html import unescape
        import re

        from supervisor import web_views

        anchor = {"exact": "current", "prefix": "", "suffix": ""}
        threads = [{"id": "c1", "by": "wisp", "anchor": anchor, "state": "open", "sha": "sha",
                    "posts": [{"pid": "p-one", "by": "wisp", "text": "Suggested change",
                               "turn": "example", "ts": "2026-12-14T10:00",
                               "suggestions": [
                                   {"state": "open", "old": "current", "new": "next"},
                                   {"state": "open", "old": "missing", "new": "stale"},
                               ]}]}]
        view = web_views._document_view("wisp", "note.md", "current", "sha", threads=threads, popout=True)
        [encoded] = re.findall(r'data-doc-annotations="([^"]*)"', view)
        self.assertEqual(json.loads(unescape(encoded)), {
            "threads": [{"id": "c1", **anchor}],
            "suggestions": [{"id": "p-one:0", "by": "wisp", "applies": True, "old": "current", "new": "next"}],
        })
        self.assertEqual(re.findall(r'data-post="/docs/wisp/suggestion"[^>]+data-doc-decision="p-one:0" '
                                    r'data-action="(accept|reject)"', view), ["accept", "reject"])

    def test_popout_google_export_picks_ready_account_and_posts_path(self):
        script = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const handlers = {}, requests = [], opens = [];
const element = () => ({children:[], dataset:{}, events:{}, isConnected:true, focus(){}, setAttribute(){},
  addEventListener(k, fn){this.events[k]=fn;}, append(...n){this.children.push(...n);},
  replaceChildren(...n){this.children=n;}, querySelector(){return null;},
  showModal(){this.open=true;}, close(){this.open=false; this.events.close();}, remove(){}});
const body = element(), toast = element();
const document = { body, createElement:element, readyState:'loading',
  addEventListener(k, fn){(handlers[k] ||= []).push(fn);}, getElementById:()=>toast,
  querySelectorAll:()=>[],
  querySelector:q=>q==='meta[name="csrf"]'?{content:'csrf123'}:null };
const tab = {location:{}, opener:{}, close(){this.closed=true;}};
const window = {addEventListener(){}, open(...args){opens.push(args);return tab;}};
const fail = {value:false};
// Interactive refusals (fix steps): an account that cannot export, and a refused export, show their steps.
const STALE = {kind:'google_scope', alias:'stale', address:'s@example.com', client:'stale', scope:'drive.file',
  command:'shaft google login stale s@example.com', web:true,
  console:'https://console.cloud.google.com/auth/scopes?project=123'};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'), {document,window,navigator:{},URL,URLSearchParams,
  setTimeout(){}, clearTimeout(){}, setInterval(){},
  async fetch(url, opts) {
    requests.push({url, opts});
    const json = opts.method === 'POST'
      ? fail.value ? {error:{message:'Export refused.', fix: fail.fix}} : {url:'https://docs.google.com/document/d/abc/edit'}
      : {accounts:[{alias:'stale',ready:false,why:'Exporting needs Log in again.',fix:STALE},
                   {alias:'work',email:'work@example.com',ready:true}]};
    return {ok:!fail.value,status:fail.value?409:200,async json(){return json;}};
  },
});
const source = {...element(),dataset:{docGoogle:'/docs/wisp/google',path:'sub/f ü.md'}};
async function pick() {
  for (const fn of handlers.click)
    await fn({target:{closest:q=>q==='[data-doc-google]'?source:null},preventDefault(){}});
  const dialog = body.children.at(-1), picker = dialog.children[2];
  assert.deepEqual(picker.children.map(button=>button.textContent),
                   ['work · work@example.com',
                    'Google account “stale” lacks drive.file. Add it in Google Cloud (Data Access), then log in again.', '']);
  steps(picker.children[2]);
  return {dialog, picker, upload:()=>picker.children[0].events.click()};
}
function steps(box) {
  const [cloud, , login, , copy] = box.children;
  assert.equal(cloud.textContent, 'Open Google Cloud (Data Access)');
  assert.equal(cloud.href, STALE.console);
  assert.equal(login.textContent, 'Log in again');
  assert.equal(login.href, '/google/login?alias=stale&name=wisp');
  assert.equal(copy.textContent, 'Copy command');
  assert.equal(copy.dataset.copyText, STALE.command);
}
(async()=>{
  const {dialog, upload} = await pick();
  await upload();
  assert.equal(requests.length, 2);
  assert.equal(requests[0].url, '/docs/wisp/google');
  assert.equal(requests[0].opts.method, undefined);
  assert.equal(requests[1].url, '/docs/wisp/google');
  assert.equal(requests[1].opts.method, 'POST');
  assert.equal(requests[1].opts.headers['X-CSRF-Token'], 'csrf123');
  assert.deepEqual(JSON.parse(requests[1].opts.body), {path:'sub/f ü.md',account:'work'});
  assert.deepEqual(opens, [['about:blank','_blank']]);
  assert.equal(tab.location.href, 'https://docs.google.com/document/d/abc/edit');
  assert.equal(tab.opener, null);
  assert.equal(dialog.open, false);
  const retry = await pick();
  fail.value = true;
  await retry.upload();
  assert.equal(tab.closed, true);
  assert.equal(toast.textContent, 'Export refused.');
  fail.value = false;
  const third = await pick();
  fail.value = true;
  fail.fix = STALE;
  toast.textContent = '';
  await third.upload();
  steps(third.picker.children.at(-1));
  assert.equal(toast.textContent, '');      // the steps are shown in the dialog, not a toast
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_new_document_opens_once_created(self):
        """Found in the click-through: Create left focus in the name field, and a refresh never replaces a panel with a
        field being typed in (busyIn), so the new document showed only after a click elsewhere. And the address left
        ?dir= behind: a reload went back to the folder instead of the document."""
        self.run_editor(r"""
const name={blur(){document.activeElement=null;this.blurred=true;}};
form.closest=()=>null; form.contains=el=>el===name; document.activeElement=name;
url=context.location.href='https://shaft.test/i/wisp/chat?dir=ucg';
pending=submit(); await answer();
assert.equal(name.blurred,true);
assert.equal(url,'https://shaft.test/i/wisp/chat?doc=p.md');
assert.equal(panel.dataset.poll,'/fragment/docs/wisp?doc=p.md');
""")

    def test_issue_22_typing_during_save(self):
        """Reverting #22 closes the editor and loses text typed during Save."""
        self.run_editor(r"""
await click('[data-edit-doc]'); await type('sent'); pending=submit();
await type('newer'); await answer();
assert.equal(form.hidden,false); assert.equal(box.value,'newer'); assert.equal(sha.value,'s2');
assert.equal(raw.value,'sent'); assert.equal(JSON.parse([...storage.values()][0]).sha,'s2');
pending=submit(); await answer(); assert.equal(form.hidden,true); assert.equal(storage.size,0);
""")

    def test_issue_22_switch_choices(self):
        """Reverting #22 changes the URL before a choice and leaves the old editor open."""
        self.run_editor(r"""
await click('[data-edit-doc]'); await type('mine');
const open=()=>click('[data-open-doc]',{dataset:{openDoc:'other.md'}});
await open(); assert.equal(url,'https://shaft.test/i/wisp/chat?doc=p.md');
assert.equal(panel.dataset.poll,'/fragment/docs/wisp?doc=p.md');
assert.deepEqual(choice.children.map(b=>b.textContent),['Save','Discard','Stay']);
choice.children[2].click(); assert.equal(box.value,'mine'); assert.equal(form.hidden,false);
await open(); choice.children[0].click(); await answer(false);
assert.match(url,/doc=p.md$/); assert.equal(form.hidden,false); assert.equal(form.refusal[0],'refused diff');
await open(); choice.children[0].click(); await type('later'); await answer();
assert.match(url,/doc=p.md$/); assert.equal(box.value,'later');
await open(); choice.children[0].click(); await answer(); assert.match(url,/doc=other.md$/);
mount(); await click('[data-edit-doc]'); await type('discard me'); await open();
choice.children[1].click(); assert.equal(storage.size,0); assert.equal(form.hidden,true);
""")

    def test_issue_5_draft_recovery_and_stale_save(self):
        """Reverting #5 loses local drafts and their original compare-and-set revision on reopening."""
        self.run_editor(r"""
await click('[data-edit-doc]'); await type('mine'); assert.equal(storage.size,1);
await click('[data-toggle-nav], [data-close-docs], nav a',{matches:q=>q==='[data-close-docs]'}); assert.equal(storage.size,1);
mount(); await swap(); assert.equal(box.value,'mine'); assert.equal(form.hidden,false);
assert.equal(note.textContent,'Unsaved draft restored');
mount('s1','saved','other'); await swap(); assert.equal(form.hidden,true);
mount('s1','saved','wisp','other.md'); await swap(); assert.equal(form.hidden,true);
mount('agent','agent text'); await swap(); assert.equal(box.value,'mine'); assert.equal(sha.value,'s1');
assert.equal(note.textContent,'Unsaved draft restored — started from an older version');
pending=submit(); assert.match(submitted,/sha=s1/); await answer(false);
assert.equal(box.value,'mine'); assert.equal(form.refusal[0],'refused diff');
await type('mine again'); assert.equal(JSON.parse([...storage.values()][0]).sha,'s1');
mount('agent','agent text'); await swap(); assert.equal(sha.value,'s1');
await click('[data-cancel-edit]'); assert.equal(storage.size,0);
mount(); await swap(); assert.equal(form.hidden,true); assert.equal(box.value,'saved');
""")

    def test_issue_5_beforeunload_only_when_dirty(self):
        """Reverting #5 allows reload or leaving without warning about unsaved document edits."""
        self.run_editor(r"""
await click('[data-edit-doc]'); assert.equal(unload(),false);
await type('mine'); assert.equal(unload(),true);
await type('saved'); assert.equal(unload(),false); assert.equal(storage.size,0);
await type('mine'); pending=submit(); await answer(); assert.equal(unload(),false);
""")

    def test_document_editor_does_not_clear_a_newer_window_draft(self):
        self.run_editor(r"""
await click('[data-edit-doc]'); await type('from drawer');
const drawer = {view, form, box, raw, sha, note};
mount();
panel.dataset.docPopout = 'web-a';
await swap(); await type('from popout');
const popout = {view, form, box, raw, sha, note};
({view, form, box, raw, sha, note} = drawer);
assert.equal(unload(), true);
assert.equal(JSON.parse([...storage.values()][0]).text, 'from popout');
pending = submit(); await answer();
assert.equal(JSON.parse([...storage.values()][0]).text, 'from popout');
assert.equal(new URLSearchParams(submitted).get('cid'), 'web-a');
({view, form, box, raw, sha, note} = popout);
await type('latest');
({view, form, box, raw, sha, note} = drawer);
await click('[data-cancel-edit]');
assert.equal(JSON.parse([...storage.values()][0]).text, 'latest');
""")

    def test_a_draft_being_written_in_another_window_opens_no_editor_here(self):
        """Found in the click-through (2026-12-11): while the pop-out was edited, the drawer's next refresh opened an
        editor on the pop-out's unsaved text, and kept it after the pop-out had saved."""
        self.run_editor(r"""
const key = 'shaft.draft.doc./docs/wisp/save.p.md', other = JSON.stringify({text:'theirs', sha:'s1'});
storage.set(key, other);
for (const fn of storageHandlers) fn({key, newValue: other});
mount('s2', 'saved'); await swap();
assert.equal(view.classList.contains('editing'), false);
const left = JSON.stringify({text:'left behind', sha:'s1'});
storage.set(key, left);                                   // written before this page was there: restored
mount('s2', 'saved'); await swap();
assert.equal(box.value, 'left behind');
storage.set(key, other); mount('s2', 'saved'); await swap();
assert.equal(view.classList.contains('editing'), false);
await click('[data-edit-doc]');                           // asked for here: the other window may be closed by now
assert.equal(box.value, 'theirs');
""")

    def test_suggestion_form_confirms_posts_to_the_popout_thread_and_refreshes(self):
        self.run_editor(r"""
panel.dataset.docPopout = 'web-a';
form.dataset = {post:'/docs/wisp/suggestion', after:'comment-saved', confirm:'Accept all applicable suggestions?'};
form._fields = {doc:'p.md', action:'accept', items:'[{"pid":"p-a","n":0},{"pid":"p-a","n":1}]'};
context.window.confirm = () => false;
await submit();
assert.equal(submitted, undefined);
context.window.confirm = () => true;
pending = submit();
assert.equal(submittedUrl, '/docs/wisp/suggestion');
assert.equal(new URLSearchParams(submitted).get('cid'), 'web-a');
assert.equal(new URLSearchParams(submitted).get('items'), form._fields.items);
await answer();
assert.equal(ticks, 1);
""")

    def test_history_keeps_its_view_until_navigation_and_popout_quote_has_a_fallback(self):
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
let selected = false, editing = false, opened = "", handed = "", ticks = 0;
const panel = {id:"docs", dataset:{docPopout:"web-a",
  poll:"/fragment/docs/wisp?doc=p.md&popout=1&cid=web-a&history=1"},
  classList:{contains:()=>false,add(){}}, setAttribute(){},
  querySelector:q=>q==="[data-doc-version]"?{}:null,
  querySelectorAll:q=>q===".editing"&&editing?[{getClientRects:()=>[1]}]:[],
  contains:()=>true, _tick(){ticks++;}};
panel.dataset.shown = panel.dataset.poll;
const document = { readyState:"loading", addEventListener(){}, querySelector:()=>null,
  querySelectorAll:()=>[], getElementById:id=>id==="docs"?panel:{setAttribute(){}} };
const location = {href:"https://shaft.test/i/wisp/doc?path=p.md&cid=web-a&history=1"};
const window = {addEventListener(){}, getSelection:()=>selected?{isCollapsed:false,rangeCount:1,
  getRangeAt:()=>({commonAncestorContainer:{}}),removeAllRanges(){selected=false;}}:null,
  open(href){opened=href;return {focus(){}};}};
const source = fs.readFileSync(process.argv[1],"utf8").replace(/\}\)\(\);\s*$/,
  "window.test = {busyIn, showDocHistory, replyFromPopout}; })();");
vm.runInNewContext(source,{document,window,location,URL,URLSearchParams,navigator:{},
  history:{replaceState(a,b,u){location.href=String(u);}},setTimeout(){},clearTimeout(){},setInterval(){}});
const {busyIn, showDocHistory, replyFromPopout} = window.test;
assert.equal(busyIn(panel), true);
showDocHistory("", "p.md");
assert.equal(panel.dataset.poll, "/fragment/docs/wisp?doc=p.md&popout=1&cid=web-a");
assert.equal(location.href, "https://shaft.test/i/wisp/doc?path=p.md&cid=web-a");
assert.equal(ticks, 1);
assert.equal(busyIn(panel), false);
selected = true; assert.equal(busyIn(panel), true);
selected = false; editing = true; assert.equal(busyIn(panel), true);
const quote = {text:"First\nSecond & more", doc:"p.md", chat:"/i/wisp/chat?id=web-a"};
window.opener = {location:{href:"https://shaft.test/i/wisp/chat?id=web-a"},focus(){},
  shaftWeb:{receiveDocQuote(text, doc){handed=text+doc;return true;}}};
replyFromPopout(quote);
assert.equal(handed, quote.text+quote.doc);
assert.equal(opened, "");
window.opener.location.href = "https://other.test/i/wisp/chat?id=web-a";
replyFromPopout(quote);
const fallback = new URL(opened);
assert.equal(fallback.searchParams.get("id"), "web-a");
assert.equal(new URLSearchParams(fallback.hash.slice(1)).get("docQuote"), quote.text);
window.open = () => null;
replyFromPopout(quote);
assert.equal(location.href, opened);
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_issue_58_load_with_doc_query_opens_closed_panel_and_clears_remembered_close(self):
        """Reverting #58 re-adds .hidedocs on load when shaft.docs.closed is set, leaving a ?doc= page with the panel closed."""
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
function runLoad(href, closed, narrowSheet) {
  const handlers = {}, storage = new Map(closed ? [["shaft.docs.closed", "1"]] : []);
  const classes = () => { const s = new Set(); return { contains: k => s.has(k), add: k => s.add(k),
    remove: k => s.delete(k), toggle(k, on) { if (on === undefined) on = !s.has(k); on ? s.add(k) : s.delete(k); return on; } }; };
  const attrs = () => { const m = new Map(); return { setAttribute: (k, v) => m.set(k, String(v)),
    getAttribute: k => m.get(k) ?? null, hasAttribute: k => m.has(k), removeAttribute: k => m.delete(k) }; };
  const body = { classList: classes(), children: [], appendChild(n) { this.children.push(n); } };
  const main = { children: [], ...attrs() };
  const grid = { dataset: { conversationDocs: "0" }, querySelector: () => null,
    classList: classes(), parentElement: main, ...attrs() };
  const chat = { parentElement: grid, ...attrs() };
  const docclose = { tabIndex: 0, getClientRects: () => [1], focus() { document.activeElement = this; }, closest: () => null };
  const docs = { id: "docs", dataset: { poll: "/fragment/docs/tundra?doc=plan.md" }, parentElement: grid, ...attrs(),
    getClientRects: () => !grid.classList.contains("hidedocs") && (!narrowSheet || grid.classList.contains("showdocs")) ? [1] : [],
    querySelector: q => q === "[data-close-docs]" ? docclose : null, querySelectorAll: q => q === "[data-fullscreen-doc]" ? [] : [docclose], focus() {} };
  grid.children = [chat, docs]; main.children = [grid]; body.children = [main];
  const docbtn = { ...attrs(), getClientRects: () => [1], focus() {} };
  const document = { readyState: "loading", body, activeElement: null,
    addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
    createElement: () => ({ classList: classes(), setAttribute() {}, remove() {} }),
    querySelector: q => ({ ".chatgrid": grid, "[data-show-docs]": docbtn })[q] || null,
    querySelectorAll: q => q === "[data-show-docs]" ? [docbtn] : [],
    getElementById: id => id === "docs" ? docs : null };
  const window = { addEventListener() {}, matchMedia: () => ({ matches: true, addEventListener() {} }) };
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), { document, window, URL,
    location: { href }, history: { replaceState() {} }, navigator: {}, setInterval() {}, setTimeout() {}, clearTimeout() {},
    localStorage: { getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    getComputedStyle: el => ({ position: el === docs && narrowSheet ? "fixed" : "static" }),
    ResizeObserver: class { observe() {} } });
  for (const fn of handlers.DOMContentLoaded || []) fn();
  return { showdocs: grid.classList.contains("showdocs"), hidedocs: grid.classList.contains("hidedocs"),
    closedKey: storage.get("shaft.docs.closed") || null, expanded: docbtn.getAttribute("aria-expanded"),
    role: docs.getAttribute("role") };
}
const wide = runLoad("https://shaft.test/i/tundra/chat?doc=model-brainstorm.md", true, false);
assert.deepEqual(wide, { showdocs: true, hidedocs: false, closedKey: null, expanded: "true", role: null });
const sheet = runLoad("https://shaft.test/i/tundra/chat?doc=model-brainstorm.md", true, true);
assert.deepEqual(sheet, { showdocs: true, hidedocs: false, closedKey: null, expanded: "true", role: "dialog" });
const plain = runLoad("https://shaft.test/i/tundra/chat", true, false);
assert.deepEqual(plain, { showdocs: false, hidedocs: true, closedKey: "1", expanded: "false", role: null });
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], text=True, capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_issue_58_clicking_doc_card_opens_closed_panel_and_missing_doc_says_so(self):
        """Reverting #58 leaves a closed panel hidden when a dirty draft is inside it, drops a card click during an in-flight poll, or omits the missing-document notice in an archived panel."""
        from supervisor import web_views
        for archived in (False, True):
            with self.subTest(archived=archived):
                missing = str(web_views.docs_panel("tundra", [], "gone.md", None, "none", set(), archived=archived))
                self.assertIn('<p class="dim">gone.md is not there (any more).</p>', missing)
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const handlers = {}, storage = new Map([["shaft.docs.closed", "1"]]), fetched = [];
let url = "https://shaft.test/i/tundra/chat", editingView = null, inFlightResolve = null, timers = [];
const classes = () => { const s = new Set(["hidedocs"]); return { contains: k => s.has(k), add: k => s.add(k),
  remove: k => s.delete(k), toggle(k, on) { if (on === undefined) on = !s.has(k); on ? s.add(k) : s.delete(k); return on; } }; };
const attrs = () => { const m = new Map(); return { setAttribute: (k, v) => m.set(k, String(v)),
  getAttribute: k => m.get(k) ?? null, hasAttribute: k => m.has(k), removeAttribute: k => m.delete(k) }; };
const body = { classList: classes(), children: [], appendChild(n) { this.children.push(n); } };
const main = { children: [], ...attrs() };
const grid = { dataset: { conversationDocs: "0" }, querySelector: () => null,
    classList: classes(), parentElement: main, ...attrs() };
const chat = { parentElement: grid, ...attrs() };
const docclose = { tabIndex: 0, getClientRects: () => [1], focus() { document.activeElement = this; }, closest: () => null, matches: () => false };
const panel = { id: "docs", dataset: { poll: "/fragment/docs/tundra?list=1", lazy: "1", etag: '"old"', etagUrl: "/fragment/docs/tundra?list=1" },
  isConnected: true, parentElement: grid, innerHTML: "", classList: classes(), ...attrs(),
  contains: n => n === panel || n === docclose,
  getClientRects: () => !grid.classList.contains("hidedocs") && grid.classList.contains("showdocs") ? [1] : [],
  querySelector: q => q === "[data-close-docs]" ? docclose : null,
  querySelectorAll: q => q === "[data-close-docs]" ? [docclose] : [],
  closest: () => null, dispatchEvent() {}, focus() {} };
grid.children = [chat, panel]; main.children = [grid]; body.children = [main];
const docbtn = { ...attrs(), getClientRects: () => [1], focus() {} };
const document = { readyState: "loading", visibilityState: "visible", body, activeElement: null,
  addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
  createElement: () => ({ dataset: {}, children: [], classList: classes(), setAttribute() {}, addEventListener(k, fn) { this[k] = fn; },
    appendChild(n) { this.children.push(n); this.lastElementChild = n; }, focus() {}, remove() {} }),
  querySelector: q => ({ ".chatgrid": grid, "[data-show-docs]": docbtn, "#docs .docview.editing": editingView })[q] || null,
  querySelectorAll: q => ({ "[data-show-docs]": [docbtn], "[data-poll]": [panel] })[q] || [],
  getElementById: id => id === "docs" ? panel : null };
const window = { addEventListener() {}, innerHeight: 800, scrollY: 0, getSelection: () => null,
  matchMedia: () => ({ matches: true, addEventListener() {} }) };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), { document, window, URL, CustomEvent: class {}, AbortController,
  location: { get href() { return url; } }, history: { replaceState(a, b, u) { url = String(u); } }, navigator: { onLine: true },
  setInterval() {}, setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
  localStorage: { getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
  getComputedStyle: el => ({ position: el === panel ? "fixed" : "static" }),
  ResizeObserver: class { observe() {} },
  fetch(u) { fetched.push(u); return new Promise(r => { inFlightResolve = r; }); } });
for (const fn of handlers.DOMContentLoaded || []) fn();
const clickCard = async (openDoc, openThread) => {
  const a = { dataset: { openDoc, ...(openThread ? { openThread } : {}) }, isConnected: true, getClientRects: () => [1], focus() {} };
  for (const fn of handlers.click) await fn({ target: { closest: q => q === "[data-open-doc]" ? a : null }, preventDefault() {} });
};
(async () => {
  // Start an in-flight list poll before clicking the card.
  const firstTick = panel._tick();
  assert.equal(fetched.length, 1);
  assert.equal(grid.classList.contains("hidedocs"), true);
  await clickCard("model-brainstorm.md");
  assert.equal(grid.classList.contains("showdocs"), true);
  assert.equal(grid.classList.contains("hidedocs"), false);
  assert.equal(storage.has("shaft.docs.closed"), false);
  assert.equal(url, "https://shaft.test/i/tundra/chat?doc=model-brainstorm.md");
  assert.equal(panel.dataset.poll, "/fragment/docs/tundra?doc=model-brainstorm.md");
  assert.equal(panel.dataset.etag, undefined);
  // Finish the old in-flight poll: because the card click set again=true, it schedules an immediate 0 ms retry.
  timers = [];
  inFlightResolve({ ok: true, status: 200, headers: { get: () => "" }, text: async () => "list" });
  await firstTick;
  assert.equal(timers.at(-1).ms, 0);
  // Close the panel while a dirty draft for p.md is inside #docs:
  // clicking a card for p.md itself opens the panel directly without prompting to overwrite;
  // clicking a card for other.md opens the panel so the Save/Discard/Stay prompt is visible.
  grid.classList.remove("showdocs"); grid.classList.add("hidedocs");
  let promptBox = null;
  const form = { dataset: {}, appendChild(n) { promptBox = n; }, querySelector: () => null };
  editingView = { dataset: { doc: "p.md" }, querySelector: q => ({ "form.docedit": form,
    "form.docedit textarea": { value: "unsaved" }, "textarea.raw": { value: "saved" } })[q] || null };
  await clickCard("p.md");
  assert.equal(grid.classList.contains("showdocs"), true);
  assert.equal(grid.classList.contains("hidedocs"), false);
  assert.equal(promptBox, null);
  grid.classList.remove("showdocs"); grid.classList.add("hidedocs");
  await clickCard("other.md");
  assert.equal(grid.classList.contains("showdocs"), true);
  assert.equal(grid.classList.contains("hidedocs"), false);
  assert.ok(promptBox);
  // Clicking a comment chip opens the panel at that thread.
  editingView = null;
  grid.classList.remove("showdocs"); grid.classList.add("hidedocs");
  await clickCard("plan.md", "c1");
  assert.equal(grid.classList.contains("showdocs"), true);
  assert.equal(url, "https://shaft.test/i/tundra/chat?doc=plan.md&thread=c1");
  assert.equal(panel.dataset.poll, "/fragment/docs/tundra?doc=plan.md&thread=c1");
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], text=True, capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_text_attachment_opens_in_the_panel_and_back_returns_to_the_list(self):
        """Reverting the attachment preview makes a click on a text file a download, leaves ?att= in the poll after
        ← Documents or a document card, or loads a ?att= page with the panel closed."""
        script = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
function boot(href) {
  const handlers = {}, storage = new Map([["shaft.docs.closed", "1"]]);
  let url = href;
  const classes = () => { const s = new Set(["hidedocs"]); return { contains: k => s.has(k), add: k => s.add(k),
    remove: k => s.delete(k), toggle(k, on) { if (on === undefined) on = !s.has(k); on ? s.add(k) : s.delete(k); return on; } }; };
  const attrs = () => { const m = new Map(); return { setAttribute: (k, v) => m.set(k, String(v)),
    getAttribute: k => m.get(k) ?? null, hasAttribute: k => m.has(k), removeAttribute: k => m.delete(k) }; };
  const body = { classList: classes(), children: [], appendChild(n) { this.children.push(n); } };
  const main = { children: [], ...attrs() };
  const grid = { dataset: { conversationDocs: "0" }, querySelector: () => null,
    classList: classes(), parentElement: main, ...attrs() };
  const chat = { parentElement: grid, ...attrs() };
  const panel = { id: "docs", dataset: { poll: "/fragment/docs/wisp?doc=" }, isConnected: true, parentElement: grid,
    classList: classes(), ...attrs(), contains: n => n === panel,
    getClientRects: () => !grid.classList.contains("hidedocs") ? [1] : [],
    querySelector: () => null, querySelectorAll: () => [], closest: () => null, dispatchEvent() {}, focus() {} };
  grid.children = [chat, panel]; main.children = [grid]; body.children = [main];
  const document = { readyState: "loading", visibilityState: "visible", body, activeElement: null,
    addEventListener(k, fn) { (handlers[k] ||= []).push(fn); },
    createElement: () => ({ classList: classes(), setAttribute() {}, remove() {} }),
    querySelector: q => ({ ".chatgrid": grid })[q] || null, querySelectorAll: () => [],
    getElementById: id => id === "docs" ? panel : null };
  const window = { addEventListener() {}, innerHeight: 800, scrollY: 0, getSelection: () => null,
    matchMedia: () => ({ matches: false, addEventListener() {} }) };
  vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), { document, window, URL, CustomEvent: class {}, AbortController,
    location: { get href() { return url; } }, history: { replaceState(a, b, u) { url = String(u); } }, navigator: { onLine: true },
    setInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
    localStorage: { getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    getComputedStyle: () => ({ position: "static" }), ResizeObserver: class { observe() {} },
    fetch: () => new Promise(() => {}) });
  for (const fn of handlers.DOMContentLoaded || []) fn();
  const click = async (selector, dataset, keys = {}) => {
    const a = { dataset, isConnected: true, getClientRects: () => [1], focus() {} };
    let prevented = false;
    for (const fn of handlers.click) await fn({ ...keys, target: { closest: q => q === selector ? a : null },
                                               preventDefault() { prevented = true; } });
    return prevented;
  };
  return { grid, panel, click, url: () => url };
}
(async () => {
  const t = boot("https://shaft.test/i/wisp/chat");
  assert.equal(await t.click("[data-open-att]", { openAtt: "m3.md/0" }, { metaKey: true }), false);  // ⌘: the download
  assert.equal(t.grid.classList.contains("showdocs"), false);
  assert.equal(await t.click("[data-open-att]", { openAtt: "m3.md/0" }), true);
  assert.equal(t.grid.classList.contains("showdocs"), true);
  assert.equal(t.url(), "https://shaft.test/i/wisp/chat?att=m3.md%2F0");
  assert.equal(t.panel.dataset.poll, "/fragment/docs/wisp?att=m3.md%2F0");
  await t.click("[data-back-docs]", {});
  assert.equal(t.url(), "https://shaft.test/i/wisp/chat");
  assert.equal(t.panel.dataset.poll, "/fragment/docs/wisp?list=1");
  await t.click("[data-open-att]", { openAtt: "m3.md/0" });
  await t.click("[data-open-doc]", { openDoc: "plan.md" });
  assert.equal(t.url(), "https://shaft.test/i/wisp/chat?doc=plan.md");
  assert.equal(t.panel.dataset.poll, "/fragment/docs/wisp?doc=plan.md");
  const loaded = boot("https://shaft.test/i/wisp/chat?att=m3.md%2F0");
  assert.equal(loaded.grid.classList.contains("showdocs"), true);
  assert.equal(loaded.grid.classList.contains("hidedocs"), false);
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
        result = subprocess.run([NODE, "-e", script, str(JS)], text=True, capture_output=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

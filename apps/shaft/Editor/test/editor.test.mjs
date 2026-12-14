import assert from 'node:assert/strict';
import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { runInContext } from 'node:vm';
import { JSDOM } from 'jsdom';

const files = new URL('../../../../supervisor/web_static/editor/', import.meta.url);
const bundle = await readFile(new URL('doc-editor.js', files), 'utf8');
const dom = new JSDOM('<main></main>', { runScripts: 'outside-only', pretendToBeVisual: true });
const container = dom.window.document.querySelector('main');
dom.window.TextDecoder = TextDecoder;
runInContext(bundle, dom.getInternalVMContext());

for (const name of ['window', 'document', 'navigator', 'Node', 'HTMLElement', 'Element', 'DOMParser',
  'MutationObserver', 'getComputedStyle', 'Text', 'DocumentFragment', 'KeyboardEvent', 'InputEvent',
  'CustomEvent', 'Event', 'addEventListener', 'removeEventListener', 'dispatchEvent']) {
  const value = name === 'window' ? dom.window : dom.window[name];
  Object.defineProperty(globalThis, name, { configurable: true, value: typeof value === 'function' &&
    ['getComputedStyle', 'addEventListener', 'removeEventListener', 'dispatchEvent'].includes(name) ?
    value.bind(dom.window) : value });
}
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;
dom.window.Range.prototype.getBoundingClientRect = () => new dom.window.DOMRect();
dom.window.Range.prototype.getClientRects = () => [];

const { Editor, documentSerializerCtx, editorViewCtx, markdownSourceKey, serializerCtx } =
  await import('@milkdown/kit/core');
const { TextSelection } = await import('@milkdown/kit/prose/state');
const { create } = await import('../src/editor.js');

const fixtures = {
  'front matter': '---\r\ntitle: "Résumé"\r\ntags: [a, b]\r\n---\r\n\r\nBody.',
  'footnotes': 'Text with a note.[^note]\n\n[^note]: First line\n\n    Second paragraph.\n',
  'raw HTML': '<div class="sample">\nHTML block\n</div>\n\nA <em>literal tag</em> and <script>dummy</script>.\n',
  'reference links': '[the link][ref] and [another ref].\n\n[ref]: /path "Title"\n[another ref]: https://example.com\n',
  emphasis: 'An _underscore_ and *asterisk* with __bold__ and **strong**.',
  'tight and loose lists with mixed bullet markers': '+ alpha\n+ beta\n\n* first\n\n* second\n',
  'table alignment and padding': '| a  |   b | c  |\n| :--- | :---: | ---: |\n| x | y | z |\n',
  'setext headings': 'Title   \n==========\n\nSubtitle\n---\n',
  'hard breaks': 'One  \nTwo\\\nThree\n',
  'HTML comment': 'Before\n\n<!-- keep me -->\n\nAfter\n',
  'nested quote': '> Outer\n>\n>> Inner\n>>\n>> * a list\n',
  'tilde fence': '~~~js\nconsole.log("hi")\n~~~~\n',
  math: 'Inline $x^2$ and \\(y\\).\n\n$$\nE=mc^2\n$$\n',
  'empty document': '',
  'BOM and CRLF': '\ufeffFirst\r\n\r\nSecond\r\n',
};

async function unchanged(markdown) {
  const editor = await dom.window.ShaftDocEditor.create(container, { markdown });
  try {
    assert.equal(editor.isDirty(), false);
    const result = editor.getMarkdown();
    assert.equal(result.ok, true);
    assert.equal(result.markdown, markdown);
    assert.equal(container.querySelector('.ProseMirror').getAttribute('contenteditable'), 'true');
  } finally { await editor.destroy(); }
}

const docs = fileURLToPath(new URL('../../../../docs/', import.meta.url));
for (const path of (await readdir(docs, { recursive: true })).filter(path => path.endsWith('.md')).sort()) {
  test('round trip docs/' + path, async () => unchanged(await readFile(join(docs, path), 'utf8')));
}
test('round trip README.md', async () => unchanged(await readFile(new URL('../../../../README.md', import.meta.url), 'utf8')));
for (const [name, markdown] of Object.entries(fixtures)) {
  test('round trip ' + name, () => unchanged(markdown));
}

test('the offline bundle exposes all toolbar controls and inserts a three-column, two-row table', async () => {
  assert.doesNotMatch(bundle, /\bhttps?:\/\/[a-z\d]|\beval\(|\bnew Function\(/i);
  const editor = await dom.window.ShaftDocEditor.create(container, { markdown: '' });
  try {
    const buttons = [...container.querySelectorAll('.shaft-editor-toolbar button')];
    assert.deepEqual(buttons.map(button => button.getAttribute('aria-label')), [
      'Undo', 'Redo', 'Paragraph', 'H1', 'H2', 'H3', 'Bold', 'Italic', 'Strikethrough', 'Inline code',
      'Bulleted list', 'Numbered list', 'Task list', 'Quote', 'Code block', 'Link', 'Table', 'Horizontal rule',
    ]);
    assert.equal(buttons.find(button => button.getAttribute('aria-label') === 'Bold').title, 'Bold (⌘B)');
    assert.equal(editor.exec('table'), true);
    assert.deepEqual([...container.querySelectorAll('tr')].map(row => row.cells.length), [3, 3]);
  } finally { await editor.destroy(); }
});

async function edit(markdown, run, options = {}) {
  let milkdown;
  const make = Editor.make;
  Editor.make = (...args) => (milkdown = make(...args));
  let editor;
  const changes = [];
  try {
    editor = await create(container, { markdown, onChange: dirty => changes.push(dirty), ...options });
  } finally { Editor.make = make; }
  try {
    const view = milkdown.action(ctx => ctx.get(editorViewCtx));
    await run(editor, view, changes, milkdown);
  } finally { await editor.destroy(); }
}

const before = 'Heading\n=========\n\n';
const after = '\n\n+   neighbour\n+   still here\n';
const paragraph = 'Target _word_ here.';
const source = before + paragraph + after;

function output(editor) {
  const result = editor.getMarkdown();
  assert.equal(result.ok, true, result.error);
  return result.markdown;
}

function position(view, word) {
  let start;
  view.state.doc.descendants((node, at) => {
    if (node.isText && node.text.includes(word)) start = at + node.text.indexOf(word);
  });
  assert.notEqual(start, undefined, word);
  return start;
}

test('insert text in a paragraph, then undo and redo', () => edit(source, (editor, view, changes) => {
  assert.equal(editor.lossless, true);
  const at = position(view, 'Target');
  view.dispatch(view.state.tr.insertText('New ', at));
  assert.equal(output(editor), before + 'New ' + paragraph + after);
  assert.equal(editor.isDirty(), true);
  assert.equal(editor.exec('undo'), true);
  assert.equal(output(editor), source);
  assert.equal(editor.isDirty(), false);
  assert.equal(editor.exec('redo'), true);
  assert.equal(output(editor), before + 'New ' + paragraph + after);
  assert.deepEqual(changes, [true, false, true]);
}));

test('bold only changes the selected word’s block', () => edit(source, (editor, view) => {
  const at = position(view, 'Target');
  view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, at, at + 6)));
  assert.equal(editor.exec('bold'), true);
  assert.equal(output(editor), before + '**Target** _word_ here.' + after);
}));

test('editing one paragraph leaves mixed line endings in its neighbours intact', () => {
  const markdown = 'Heading\r\n=========\r\n\r\nTarget.\n\n+   neighbour\r\n+   still here\r\n';
  return edit(markdown, (editor, view) => {
    view.dispatch(view.state.tr.insertText('New ', position(view, 'Target')));
    const saved = output(editor);
    assert.ok(saved.startsWith('Heading\r\n=========\r\n'));
    assert.match(saved, /New Target\./);
    assert.ok(saved.endsWith('+   neighbour\r\n+   still here\r\n'));
  });
});

test('add a list item without changing the neighbouring blocks', () => {
  const tail = '\n\nEnding  \nline.\n';
  return edit(before + '+ first\n+ second' + tail, (editor, view) => {
    const at = position(view, 'second') + 'second'.length;
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, at)));
    view.dom.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true }));
    view.dispatch(view.state.tr.insertText('third'));
    const result = output(editor);
    assert.ok(result.startsWith(before));
    assert.ok(result.endsWith(tail));
    assert.match(result, /[*+-] third\n/);
  });
});

test('deleting a block keeps both neighbours byte-identical', () => edit(source, (editor, view) => {
  const start = view.state.doc.child(0).nodeSize;
  view.dispatch(view.state.tr.delete(start, start + view.state.doc.child(1).nodeSize));
  assert.equal(output(editor), before + after.slice(2));
}));

test('losing Milkdown’s source state blocks full reserialization', () => edit(source, (editor, view) => {
  view.dispatch(view.state.tr.insertText('Change ', position(view, 'Target'))
    .setMeta(markdownSourceKey, { source: null }));
  assert.equal(editor.isDirty(), true);
  assert.deepEqual(editor.getMarkdown(), {
    ok: false, error: 'Saving here would rewrite parts of the document you did not change. Use Edit Markdown instead.',
  });
}));

test('rejects rewrites outside the changed block with mapped source still present', () => edit(source, (editor, view, changes, milkdown) => {
  milkdown.action(ctx => ctx.set(documentSerializerCtx, ctx.get(serializerCtx)));
  view.dispatch(view.state.tr.insertText('Change ', position(view, 'Target')));
  assert.equal(editor.getMarkdown().ok, false);
}));

test('edits leave front matter and untouched HTML, footnotes, references and math intact', () => {
  const prefix = '---\ntitle: Front matter\n---\n\n';
  const suffix = '\n\n' + [fixtures['raw HTML'], fixtures.footnotes, fixtures['reference links'], fixtures.math].join('\n');
  return edit(prefix + 'Target.' + suffix, (editor, view) => {
    assert.equal(editor.lossless, true);
    assert.equal(container.textContent.includes('title: Front matter'), false);
    assert.equal(container.querySelector('.ProseMirror script'), null);
    view.dispatch(view.state.tr.insertText('New ', position(view, 'Target')));
    assert.equal(output(editor), prefix + 'New Target.' + suffix);
  });
});

test('refuses to drop a reference definition when changing its only reference', () => {
  const markdown = before + '[Target][ref]\n\n[ref]: /keep-me\n';
  return edit(markdown, (editor, view) => {
    const at = position(view, 'Target');
    const link = view.state.schema.marks.link;
    view.dispatch(view.state.tr.removeMark(at, at + 'Target'.length, link));
    assert.match(editor.getMarkdown().error, /Edit Markdown/);
  });
});

test('protects an untouched block between two edited blocks', () => {
  const markdown = before + 'First target.\n\n+   keep\n\nSecond target.' + after;
  return edit(markdown, (editor, view, changes, milkdown) => {
    const first = position(view, 'First'), second = position(view, 'Second');
    milkdown.action(ctx => ctx.set(documentSerializerCtx, () =>
      markdown.replace('First', 'New First').replace('Second', 'New Second').replace('+   keep', '- keep')));
    view.dispatch(view.state.tr.insertText('New ', second).insertText('New ', first));
    assert.equal(editor.getMarkdown().ok, false);
  });
});

test('link command accepts relative and HTTPS URLs and rejects other schemes', () => edit(source, (editor, view) => {
  const at = position(view, 'Target');
  view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, at, at + 6)));
  const prompt = dom.window.prompt;
  try {
    for (const url of ['javascript:alert(1)', 'ftp://example.com', 'f\u200btp://example.com']) {
      dom.window.prompt = () => url;
      assert.equal(editor.exec('link'), false);
    }
    for (const url of ['../test.md', 'https://example.com', 'mailto:a@example.com']) {
      dom.window.prompt = () => url;
      assert.equal(editor.exec('link'), true);
      assert.ok(output(editor).includes(`[Target](${url})`));
    }
  } finally { dom.window.prompt = prompt; }
}));

test('a task checkbox edits the document and is disabled in read-only mode', async () => {
  const markdown = before + '- [ ] Do the task\n';
  await edit(markdown, editor => {
    const box = container.querySelector('.milkdown-task-checkbox');
    assert.equal(box.checked, false);
    box.click();
    assert.equal(box.checked, true);
    assert.match(output(editor), /\[x\] Do the task/);
  });
  await edit(markdown, (editor, view) => {
    assert.equal(view.dom.getAttribute('contenteditable'), 'false');
    assert.equal(container.querySelector('.milkdown-task-checkbox').disabled, true);
    assert.equal(editor.exec('bold'), false);
    assert.equal(output(editor), markdown);
  }, { readOnly: true });
});

test('the standalone bridge loads UTF-8 exactly, sets zoom and responds to save and ⌘S', async () => {
  const html = await readFile(new URL('editor.html', files), 'utf8');
  const native = new JSDOM(html, { runScripts: 'outside-only', pretendToBeVisual: true });
  const messages = [];
  native.window.TextDecoder = TextDecoder;
  native.window.webkit = { messageHandlers: { shaftEditor: { postMessage: m => messages.push(m) } } };
  runInContext(bundle, native.getInternalVMContext());
  const bridge = native.window.ShaftEditorHost;
  const markdown = '\ufeff# Café 🐈\r\n\r\n';
  try {
    await bridge.load(Buffer.from(markdown).toString('base64'), 1.15);
    assert.equal(messages[0].type, 'ready');
    assert.equal(messages[1].type, 'loaded');
    assert.equal(messages[1].lossless, true);
    const mount = native.window.document.querySelector('main');
    assert.equal(mount.style.getPropertyValue('--doc-zoom'), '1.15');
    bridge.setZoom(1.3);
    assert.equal(mount.style.getPropertyValue('--doc-zoom'), '1.3');
    bridge.save();
    assert.equal(messages.at(-1).type, 'markdown');
    assert.equal(messages.at(-1).markdown, markdown);
    native.window.document.dispatchEvent(new native.window.KeyboardEvent('keydown', { key: 's', metaKey: true }));
    assert.equal(messages.at(-1).requested, 'shortcut');
    assert.equal(messages.at(-1).markdown, markdown);
    await bridge.load('invalid base64!', 1);
    assert.equal(messages.at(-1).type, 'error');
  } finally { native.window.close(); }
});

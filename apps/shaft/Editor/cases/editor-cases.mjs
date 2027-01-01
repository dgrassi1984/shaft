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
const { footnotes } = await import('../src/footnotes.js');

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
      'Bulleted list', 'Numbered list', 'Task list', 'Quote', 'Code block', 'Link', 'Footnote', 'Table', 'Horizontal rule',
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

test('delete a paragraph without saving a stray <br /> line', async () => {
  await edit(source, (editor, view) => {
    const start = view.state.doc.child(0).nodeSize + 1;
    view.dispatch(view.state.tr.delete(start, start + view.state.doc.child(1).content.size));
    assert.equal(output(editor), before + after.slice(2));
  });
  await edit(paragraph + '\n', (editor, view) => {
    view.dispatch(view.state.tr.delete(1, 1 + view.state.doc.firstChild.content.size));
    assert.equal(output(editor), '');
  });
});

test('insert hr after a paragraph without a stray <br /> line or extra blank lines', () => edit('Target.\n', (editor, view) => {
  const end = position(view, 'Target.') + 'Target.'.length;
  view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, end)));
  assert.equal(editor.exec('hr'), true);
  assert.equal(output(editor), 'Target.\n\n***\n');
}));

test('code blocks avoid a double background while inline code stays shaded', async () => {
  const css = await readFile(new URL('doc-editor.css', files), 'utf8');
  assert.match(css, /\.ProseMirror :where\(pre,code,\[data-type=["']?html["']?\]\)\{[^}]*background:/);
  assert.match(css, /\.ProseMirror pre code\{[^}]*background:transparent/);
});

test('native Link toolbar prompt has a text input delegate attached to the editor web view', async () => {
  // The headless bridge tests run without WebKit. Check the Swift wiring that handles its prompt.
  const swift = await readFile(new URL('../../Shared/Documents/DocumentRichEditor.swift', import.meta.url), 'utf8');
  assert.match(swift, /view\.uiDelegate = NavigationGuard\.shared/);
  assert.match(swift, /class NavigationGuard: NSObject, WKNavigationDelegate, WKUIDelegate/);
  assert.match(swift, /func webView\(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,/);
});

test('document images render placeholders instead of broken images and keep their Markdown', async () => {
  const image = 'See ![a diagram](relative.png "Original title") and ![](other.png).';
  const markdown = 'Target.\n\n' + image;
  await edit(markdown, (editor, view) => {
    const placeholders = [...view.dom.querySelectorAll('span.shaft-image')];
    assert.deepEqual(placeholders.map(span => [span.textContent, span.title, span.getAttribute('contenteditable')]), [
      ['🖼 a diagram', 'relative.png', 'false'], ['🖼 image', 'other.png', 'false'],
    ]);
    assert.equal(view.dom.querySelector('img'), null);
    assert.equal(output(editor), markdown);
    view.dispatch(view.state.tr.insertText('New ', position(view, 'Target')));
    assert.equal(output(editor), 'New Target.\n\n' + image);
  });
});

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

test('a thematic break at the top is not front matter (bug: the text up to the next --- was hidden)', () => {
  const markdown = '---\n\nIntro text.\n\n---\n\nFinal.\n';
  return edit(markdown, (editor, view) => {
    assert.equal(container.textContent.includes('Intro text.'), true);
    view.dispatch(view.state.tr.insertText('New ', position(view, 'Final')));
    assert.equal(output(editor), '---\n\nIntro text.\n\n---\n\nNew Final.\n');
  });
});

test('editing a paragraph keeps its reference links as references (bug: saved inline, then refused)', async () => {
  for (const markdown of [
    'Reference [ref link][r] and more.\n\n[r]: https://example.org\n',
    'Collapsed [r][] and shortcut [r].\n\n[r]: https://example.org "T"\n\nAfter.\n',
    'A [ref link][r] here.\n\nOther [use][r].\n\n[r]: https://example.org\n',
  ]) {
    await edit(markdown, (editor, view) => {
      view.dispatch(view.state.tr.insertText('New ', 1));
      assert.equal(output(editor), 'New ' + markdown);
    });
  }
});

test('a reference link pointed elsewhere is written inline', () => {
  const markdown = 'Keep [ref link][r].\n\nOther [use][r].\n\n[r]: https://example.org\n';
  return edit(markdown, (editor, view) => {
    const at = position(view, 'ref link');
    const link = view.state.schema.marks.link;
    view.dispatch(view.state.tr.addMark(at, at + 'ref link'.length, link.create({ href: 'https://new.example' })));
    assert.equal(output(editor), 'Keep [ref link](https://new.example).\n\nOther [use][r].\n\n[r]: https://example.org\n');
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

test('the standalone bridge loads UTF-8 exactly, sets zoom, gives its text and responds to ⌘S', async () => {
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
    assert.equal(bridge.read().markdown, markdown);
    native.window.document.dispatchEvent(new native.window.KeyboardEvent('keydown', { key: 's', metaKey: true }));
    assert.equal(messages.at(-1).requested, 'shortcut');
    assert.equal(messages.at(-1).markdown, markdown);
    await bridge.load('invalid base64!', 1);
    assert.equal(messages.at(-1).type, 'error');
  } finally { native.window.close(); }
});

test('mode picker switches editability, formatting controls, and task checkboxes', () => edit('- [ ] Task', (editor, view) => {
  const toolbar = container.querySelector('.shaft-editor-toolbar');
  const picker = container.querySelector('select[aria-label="Mode"]');
  assert.equal(picker.value, 'view');
  assert.equal(view.editable, false);
  assert.equal(toolbar.hidden, true);
  picker.value = 'suggest';
  picker.dispatchEvent(new Event('change'));
  assert.equal(view.editable, true);
  assert.equal(toolbar.hidden, false);
  assert.equal(container.querySelector('.milkdown-task-checkbox').disabled, false);
  editor.setMode('view');
  assert.equal(container.querySelector('.milkdown-task-checkbox').disabled, true);
  editor.setMode('edit');
  assert.equal(view.editable, true);
  assert.equal(picker.value, 'edit');
}, { readOnly: true, modePicker: true }));

test('comment highlights choose the passage by context, report overlapping IDs, and preserve Markdown', () => {
  const markdown = 'Before **target**.\n\nHere _target_ again.';
  const clicks = [];
  return edit(markdown, editor => {
    editor.setAnnotations({ threads: [
      { id: 'one', exact: 'target', prefix: 'Here ', suffix: ' again.' },
      { id: 'two', exact: 'target again', prefix: 'Here ' },
      { id: 'missing', exact: 'absent' },
    ] });
    assert.equal(container.querySelector('strong .shaft-thread'), null);
    const highlight = container.querySelector('em .shaft-thread, .shaft-thread em').closest('.shaft-thread');
    highlight.click();
    assert.deepEqual(clicks, [['one', 'two']]);
    let revealed = false;
    highlight.scrollIntoView = () => { revealed = true; };
    editor.reveal('one');
    assert.equal(revealed, true);
    assert.equal(output(editor), markdown);
  }, { mode: 'view', onThreads: ids => clicks.push(ids) });
});

test('inline suggestion widgets follow the text and dispatch both decisions', () => {
  const markdown = 'A _quiet_ day and a **quiet** evening.';
  const decisions = [];
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'p-one:0', old: '**quiet**', new: '[loud](example.md)', applies: true, by: 'example' },
      { id: 'missing', old: 'gone', new: 'skip', applies: true },
      { id: 'stale', old: '_quiet_', new: 'skip', applies: false },
    ] });
    assert.equal(container.querySelector('em .shaft-deleted, .shaft-deleted em'), null);
    const strike = container.querySelector('strong .shaft-deleted, .shaft-deleted strong');
    assert.equal(strike.textContent, 'quiet');
    const widget = container.querySelector('.shaft-suggestion');
    assert.equal(widget.contentEditable, 'false');
    assert.equal(widget.querySelector('ins').textContent, 'loud');
    widget.querySelector('[title="Accept"]').click();
    widget.querySelector('[title="Reject"]').click();
    assert.deepEqual(decisions, [['p-one:0', 'accept'], ['p-one:0', 'reject']]);
    editor.setMode('edit');
    assert.equal(container.querySelectorAll('.shaft-suggestion').length, 1);
    assert.equal(output(editor), markdown);
  }, { mode: 'view', onDecide: (...args) => decisions.push(args) });
});

test('a block suggestion strikes and inserts only the replaced word', () => {
  const markdown = 'The **quiet** cat sleeps.';
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'one', old: markdown, new: 'The **loud** cat sleeps.', applies: true },
    ] });
    assert.deepEqual([...container.querySelectorAll('.shaft-deleted')].map(node => node.textContent), ['quiet']);
    const inserted = [...container.querySelectorAll('.shaft-suggestion ins')];
    assert.deepEqual(inserted.map(node => node.textContent), ['loud']);
    assert.equal(inserted[0].parentElement.contentEditable, 'false');
    assert.deepEqual([...container.querySelectorAll('.shaft-suggestion button')].map(node => node.textContent), ['✓', '✗']);
    assert.equal(container.querySelector('.ProseMirror p').textContent, 'The quietloud✓✗ cat sleeps.');
    assert.equal(output(editor), markdown);
  });
});

test('a pure insertion leaves all document text unstruck', () => {
  const markdown = 'The cat sleeps.';
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'one', old: markdown, new: 'The small cat sleeps.', applies: true },
    ] });
    assert.equal(container.querySelector('.shaft-deleted'), null);
    assert.deepEqual([...container.querySelectorAll('.shaft-suggestion ins')].map(node => node.textContent), ['small ']);
    assert.equal(container.querySelector('.ProseMirror p').textContent, 'The small ✓✗cat sleeps.');
    assert.equal(output(editor), markdown);
  });
});

test('a pure deletion shows the removed text and controls without an insertion', () => {
  const markdown = 'The small cat sleeps.';
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'one', old: markdown, new: 'The cat sleeps.', applies: true },
    ] });
    assert.deepEqual([...container.querySelectorAll('.shaft-deleted')].map(node => node.textContent), ['small ']);
    assert.equal(container.querySelector('.shaft-suggestion ins'), null);
    assert.equal(container.querySelector('.ProseMirror p').textContent, 'The small ✓✗cat sleeps.');
    assert.equal(output(editor), markdown);
  });
});

test('separated changes share one pair of controls at the last change', () => {
  const markdown = 'A quiet cat naps nearby.';
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'one', old: markdown, new: 'A loud cat sleeps nearby.', applies: true },
    ] });
    assert.deepEqual([...container.querySelectorAll('.shaft-deleted')].map(node => node.textContent), ['quiet', 'naps']);
    assert.deepEqual([...container.querySelectorAll('.shaft-suggestion ins')].map(node => node.textContent), ['loud', 'sleeps']);
    assert.equal(container.querySelector('.ProseMirror p').textContent, 'A quietloud cat napssleeps✓✗ nearby.');
    assert.equal(output(editor), markdown);
  });
});

test('a suggestion is drawn by the cases the server and the apps are held to', async () => {
  const { wordDiff } = await import('../src/word-diff.js');
  const cases = JSON.parse(await readFile(new URL('./word-diff.json', import.meta.url), 'utf8'));
  assert.ok(cases.length > 30);
  const op = { equal: '=', delete: '-', insert: '+' };
  for (const { name, old, new: replacement, shown } of cases) {
    assert.deepEqual(wordDiff(old, replacement).map(({ type, text }) => [op[type], text]), shown, name);
  }
  const long = word => `Start. ${`${word} `.repeat(6000)}`;
  assert.deepEqual(wordDiff(long('rye'), long('oats')).map(({ type }) => type), ['equal', 'delete', 'insert', 'equal']);
});

test('bug: a hundred thousand words at once were too many arguments', async () => {
  const { wordDiff } = await import('../src/word-diff.js');
  const many = 'rye '.repeat(150_000);
  for (const [old, replacement, types] of [
    ['A b.', `A ${many}b.`, ['equal', 'insert', 'equal']],
    [`A ${many}b.`, 'A b.', ['equal', 'delete', 'equal']],
    [`red ${many}`, `blue ${many}`, ['delete', 'insert', 'equal']],
    [`red ${'- '.repeat(150_000)}flag`, `blue ${'- '.repeat(150_000)}flag`, ['delete', 'insert', 'equal']],
  ]) {
    const shown = wordDiff(old, replacement);
    assert.deepEqual(shown.map(({ type }) => type), types);
    assert.ok(shown.filter(({ type }) => type !== 'insert').map(({ text }) => text).join('') === old);
    assert.ok(shown.filter(({ type }) => type !== 'delete').map(({ text }) => text).join('') === replacement);
  }
});

test('bug: a sentence mostly rewritten was drawn word by word; it is one suggestion still', () => {
  const kept = 'The garden is quiet.', old = 'The **bakery** sells rye bread and oat cakes to the village.';
  const markdown = `${kept} ${old} The gate is red.`;
  const decided = [];
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [{
      id: 'one', old: markdown, applies: true,
      new: `${kept} The bakery now offers fresh loaves with seeds for every guest. The gate is blue.`,
    }] });
    assert.equal([...container.querySelectorAll('.shaft-deleted')].map(node => node.textContent).join('|'),
      'The |bakery| sells rye bread and oat cakes to the village.|red');
    assert.deepEqual([...container.querySelectorAll('.shaft-suggestion ins')].map(node => node.textContent),
      ['The bakery now offers fresh loaves with seeds for every guest.', 'blue']);
    const buttons = [...container.querySelectorAll('.shaft-suggestion button')];
    assert.deepEqual(buttons.map(node => node.textContent), ['✓', '✗']);
    for (const button of buttons) button.click();
    assert.deepEqual(decided, [['one', 'accept'], ['one', 'reject']]);
    assert.equal(output(editor), markdown);
  }, { onDecide: (...said) => decided.push(said) });
});

test('bug: words changed in a row in three sentences were drawn old, new, old, new; each sentence is whole, in its turn', async () => {
  const cases = JSON.parse(await readFile(new URL('./word-diff.json', import.meta.url), 'utf8'));
  for (const { old, new: replacement, shown } of cases.filter(({ name }) => name.startsWith('three long sentences'))) {
    const texts = op => shown.filter(([kind]) => kind === op).map(([, text]) => text);
    assert.equal(texts('-').length, 3);
    await edit(old, editor => {
      editor.setAnnotations({ suggestions: [{ id: 'one', old, new: replacement, applies: true }] });
      assert.deepEqual([...container.querySelectorAll('.shaft-deleted')].map(node => node.textContent), texts('-'));
      assert.deepEqual([...container.querySelectorAll('.shaft-suggestion ins')].map(node => node.textContent), texts('+'));
      const drawn = container.querySelector('.ProseMirror p').textContent.replace(/[✓✗]/g, '');
      assert.equal(drawn, shown.map(([, text]) => text).join(''));
      assert.deepEqual([...container.querySelectorAll('.shaft-suggestion button')].map(node => node.textContent), ['✓', '✗']);
      assert.equal(output(editor), old);
    });
  }
});

test('a suggestion located by blocks keeps the whole-range preview', () => {
  const markdown = 'The quiet cat.\n\nIt sleeps.';
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'one', old: markdown, new: 'The loud cat.\n\nIt sleeps.', applies: true },
    ] });
    assert.deepEqual([...container.querySelectorAll('p.shaft-deleted')].map(node => node.textContent),
      ['The quiet cat.', 'It sleeps.']);
    const widget = container.querySelector('.shaft-suggestion');
    assert.equal(widget.previousElementSibling.textContent, 'It sleeps.');
    assert.equal(widget.querySelector('ins').textContent, 'The loud cat.\nIt sleeps.');
    assert.deepEqual([...widget.querySelectorAll('button')].map(node => node.textContent), ['✓', '✗']);
    assert.equal(output(editor), markdown);
  });
});

test('a change across an unmappable list separator keeps the whole-range preview', () => {
  const markdown = '- quiet\n- cat';
  return edit(markdown, editor => {
    editor.setAnnotations({ suggestions: [
      { id: 'one', old: markdown, new: '- quiet cat', applies: true },
    ] });
    assert.deepEqual([...container.querySelectorAll('.shaft-deleted')].map(node => node.textContent), ['quiet', 'cat']);
    assert.equal(container.querySelector('.shaft-suggestion ins').textContent, 'quiet cat');
    assert.equal(container.querySelectorAll('.shaft-suggestion button').length, 2);
    assert.equal(output(editor), markdown);
  });
});

function patches(editor, markdown) {
  const result = editor.getSuggestions();
  assert.equal(result.ok, true, result.error);
  let patched = markdown;
  for (const { old, new: replacement } of result.suggestions.toReversed()) {
    assert.equal(markdown.indexOf(old), markdown.lastIndexOf(old), old);
    patched = patched.replace(old, () => replacement);
  }
  assert.equal(patched, output(editor));
  return result.suggestions;
}

test('Suggest tracks a paragraph edit and discard restores original bytes', () => edit(source, (editor, view) => {
  assert.deepEqual(editor.getSuggestions(), { ok: true, suggestions: [] });
  view.dispatch(view.state.tr.insertText('New ', position(view, 'Target')));
  const [change] = patches(editor, source);
  assert.equal(change.old, paragraph);
  assert.equal(change.new, 'New ' + paragraph);
  assert.equal(change.anchor.exact, 'Target word here.');
  assert.equal(container.querySelector('p.shaft-changed').textContent, 'New Target word here.');
  assert.equal(container.querySelector('.shaft-original').textContent, 'Target word here.');
  editor.discardChanges();
  assert.equal(output(editor), source);
  assert.deepEqual(editor.getSuggestions(), { ok: true, suggestions: [] });
  assert.equal(container.querySelector('.shaft-original'), null);
}, { mode: 'suggest' }));

test('Suggest tracks deletion of a paragraph including its separator', () => edit(source, (editor, view) => {
  const start = view.state.doc.child(0).nodeSize;
  view.dispatch(view.state.tr.delete(start, start + view.state.doc.child(1).nodeSize));
  const [change] = patches(editor, source);
  assert.equal(change.old, paragraph + '\n\n');
  assert.equal(change.new, '');
  assert.equal(container.querySelector('.shaft-original').textContent, 'Target word here.');
}, { mode: 'suggest' }));

test('Suggest attaches an inserted block to the previous block', () => edit(source, (editor, view) => {
  const at = view.state.doc.child(0).nodeSize + view.state.doc.child(1).nodeSize;
  view.dispatch(view.state.tr.insert(at, view.state.schema.nodes.paragraph.create(null, view.state.schema.text('New block.'))));
  const [change] = patches(editor, source);
  assert.equal(change.old, paragraph);
  assert.equal(change.new, paragraph + '\n\nNew block.');
  assert.equal(container.querySelector('p.shaft-changed').textContent, 'New block.');
}, { mode: 'suggest' }));

test('Suggest expands repeated passages and groups consecutive changes separately from later ones', () => {
  const markdown = 'Repeat.\n\nKeep this.\n\nRepeat.\n\nAlso keep.\n\nStill keep.\n\nAnother edit.';
  return edit(markdown, (editor, view) => {
    const at = position(view, 'Repeat.'), last = position(view, 'Another edit.');
    view.dispatch(view.state.tr.insertText('Last ', last).insertText('Second ', at));
    const changes = patches(editor, markdown);
    assert.equal(changes.length, 2);
    assert.equal(changes[0].old, 'Repeat.\n\nAlso keep.');
    assert.equal(changes[1].old, 'Another edit.');
  }, { mode: 'suggest' });
});

test('Suggest groups consecutive changed paragraphs and refuses an insertion into an empty file', async () => {
  const markdown = 'First.\n\nSecond.\n\nThird.';
  await edit(markdown, (editor, view) => {
    view.dispatch(view.state.tr.insertText('New ', position(view, 'Second')).insertText('New ', position(view, 'First')));
    const changes = patches(editor, markdown);
    assert.deepEqual(changes.map(change => change.old), ['First.\n\nSecond.']);
  }, { mode: 'suggest' });
  await edit('', (editor, view) => {
    view.dispatch(view.state.tr.insertText('New text'));
    assert.match(editor.getSuggestions().error, /unique passage/);
  }, { mode: 'suggest' });
});

test('the bridge receives modes and annotations and posts decisions, selections and suggestions', async () => {
  const native = new JSDOM('<main data-shaft-native-editor></main>', { runScripts: 'outside-only', pretendToBeVisual: true });
  const messages = [];
  const { window } = native;
  window.TextDecoder = TextDecoder;
  window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();
  window.Range.prototype.getClientRects = () => [];
  window.webkit = { messageHandlers: { shaftEditor: { postMessage: m => messages.push(JSON.parse(JSON.stringify(m))) } } };
  runInContext(bundle, native.getInternalVMContext());
  const bridge = window.ShaftEditorHost;
  const encode = text => Buffer.from(text).toString('base64');
  try {
    await bridge.load(encode('Before _café_ after.'), 1, 'view');
    const editor = window.document.querySelector('.ProseMirror');
    assert.equal(editor.getAttribute('contenteditable'), 'false');
    assert.equal(window.document.querySelector('[aria-label="Mode"]'), null);
    bridge.setAnnotations(encode(JSON.stringify({
      threads: [{ id: 'c1', exact: 'café' }],
      suggestions: [{ id: 'p-one:0', old: 'Before', new: 'Après', applies: true }],
    })));
    window.document.querySelector('.shaft-thread').click();
    assert.deepEqual(messages.at(-1), { type: 'threads', ids: ['c1'] });
    window.document.querySelector('[title="Accept"]').click();
    assert.deepEqual(messages.at(-1), { type: 'decide', id: 'p-one:0', action: 'accept' });
    const word = editor.querySelector('.shaft-thread').textContent === 'café'
      ? window.document.createTreeWalker(editor.querySelector('.shaft-thread'), window.NodeFilter.SHOW_TEXT).nextNode()
      : null;
    assert.ok(word);
    window.getSelection().setBaseAndExtent(word, 0, word, 4);
    window.document.dispatchEvent(new window.Event('selectionchange'));
    await new Promise(resolve => setTimeout(resolve, 30));
    const selected = messages.at(-1);
    assert.deepEqual({ ...selected, rect: undefined }, {
      type: 'selection', anchor: { exact: 'café', prefix: 'Before ', suffix: ' after.' }, rect: undefined,
    });
    // where the selection ends, for the apps' floating 💬 Comment: four numbers (jsdom lays nothing out: zeros)
    assert.equal(selected.rect.length, 4);
    assert.ok(selected.rect.every(Number.isFinite));
    // a scroll moves it on screen: told again while there is a selection
    const told = messages.length;
    window.dispatchEvent(new window.Event('scroll'));
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.equal(messages.length, told + 1);
    assert.deepEqual(messages.at(-1).anchor, selected.anchor);
    window.getSelection().collapse(word, 4);
    window.document.dispatchEvent(new window.Event('selectionchange'));
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.deepEqual(messages.at(-1), { type: 'selection', anchor: null, rect: null });
    const cleared = messages.length;
    window.dispatchEvent(new window.Event('scroll'));
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.equal(messages.length, cleared);                 // nothing selected: a scroll says nothing
    bridge.setMode('suggest');
    assert.equal(editor.getAttribute('contenteditable'), 'true');
    bridge.suggestions();
    assert.deepEqual(messages.at(-1), { type: 'suggestions', ok: true, suggestions: [] });
    bridge.discard();
  } finally { window.close(); }
});

test('Suggest applies first and last block deletions and attaches a leading insertion', async () => {
  const markdown = 'First.\r\n\r\nSecond.\n\nLast.\n';
  for (const index of [0, 2]) {
    await edit(markdown, (editor, view) => {
      let at = 0;
      for (let i = 0; i < index; i++) at += view.state.doc.child(i).nodeSize;
      view.dispatch(view.state.tr.delete(at, at + view.state.doc.child(index).nodeSize));
      const [change] = patches(editor, markdown);
      const start = markdown.indexOf(change.old);
      const end = start + change.old.length;
      assert.ok(change.new || markdown[end] !== '\n' || (start > 0 && markdown[start - 1] !== '\n'));
    }, { mode: 'suggest' });
  }
  await edit(markdown, (editor, view) => {
    view.dispatch(view.state.tr.insert(0, view.state.schema.nodes.paragraph.create(null, view.state.schema.text('New block.'))));
    const [change] = patches(editor, markdown);
    assert.equal(change.old, 'First.');
    assert.equal(change.new, 'New block.\r\n\r\nFirst.');
  }, { mode: 'suggest' });
});

test('Suggest extends a duplicate insertion past the identical text already in the file', () => {
  const markdown = 'First.\n\nSecond.';
  return edit(markdown, (editor, view) => {
    const at = view.state.doc.child(0).nodeSize;
    view.dispatch(view.state.tr.insert(at, view.state.schema.nodes.paragraph.create(null, view.state.schema.text('Second.'))));
    const [change] = patches(editor, markdown);
    assert.equal(change.old, markdown);
    assert.equal(change.new, 'First.\n\nSecond.\n\nSecond.');
  }, { mode: 'suggest' });
});

test('bridge debounces snapshots in edit mode, flushes immediately, cancels on load, and skips view/suggest', async () => {
  const native = new JSDOM('<main data-shaft-native-editor></main>', { runScripts: 'outside-only', pretendToBeVisual: true });
  const messages = [];
  const { window } = native;
  window.TextDecoder = TextDecoder;
  window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();
  window.Range.prototype.getClientRects = () => [];
  window.webkit = { messageHandlers: { shaftEditor: { postMessage: m => messages.push(JSON.parse(JSON.stringify(m))) } } };
  runInContext(bundle, native.getInternalVMContext());
  const bridge = window.ShaftEditorHost;
  const encode = text => Buffer.from(text).toString('base64');
  const snapshots = () => messages.filter(m => m.type === 'snapshot');
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  try {
    await bridge.load(encode('- [ ] First\n- [ ] Second\n'), 1, 'edit');
    const boxes = () => [...window.document.querySelectorAll('.milkdown-task-checkbox')];

    // Two changes 200 ms apart debounce into a single snapshot 400 ms after the second change.
    boxes()[0].click();
    assert.equal(messages.at(-1).type, 'changed');
    assert.equal(messages.at(-1).dirty, true);
    assert.equal(snapshots().length, 0);
    await wait(200);
    boxes()[1].click();
    await wait(250);
    assert.equal(snapshots().length, 0);
    await wait(220);
    assert.equal(snapshots().length, 1);
    assert.deepEqual(snapshots().at(-1), { type: 'snapshot', ok: true, markdown: '- [x] First\n- [x] Second\n' });

    // flush() posts immediately and cancels the pending debounce timer.
    boxes()[0].click();
    bridge.flush();
    assert.equal(snapshots().length, 2);
    assert.deepEqual(snapshots().at(-1), { type: 'snapshot', ok: true, markdown: '- [ ] First\n- [x] Second\n' });
    await wait(450);
    assert.equal(snapshots().length, 2);

    // Pending snapshot is cancelled by load(), and changes in view or suggest mode post no snapshot.
    boxes()[1].click();
    await bridge.load(encode('- [ ] Task\n'), 1, 'view');
    boxes()[0].click();
    bridge.exec('hr');
    bridge.setMode('suggest');
    const beforeSuggest = messages.length;
    boxes()[0].click();
    assert.ok(messages.slice(beforeSuggest).some(m => m.type === 'changed' && m.dirty === true));
    await wait(450);
    assert.equal(snapshots().length, 2);

    // Leaving edit mode cancels any pending snapshot timer.
    bridge.setMode('edit');
    boxes()[0].click();
    bridge.setMode('view');
    await wait(450);
    assert.equal(snapshots().length, 2);
  } finally { window.close(); }
});

test('caret() and placeCaret() restore caret across insertions above, after-context fallback, and block boundaries', async () => {
  const original = 'First paragraph.\n\nSecond paragraph with _target_ words here.\n\nThird paragraph.\n';
  let saved, startOfPara2, endOfPara1;
  await edit(original, (editor, view) => {
    const afterTarget = position(view, 'target') + 'target'.length;
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, afterTarget)));
    saved = editor.caret();
    assert.ok(saved.before.endsWith('target'));
    assert.ok(saved.after.startsWith(' words here.'));

    const p1End = position(view, 'First paragraph.') + 'First paragraph.'.length;
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, p1End)));
    endOfPara1 = editor.caret();

    const p2Start = position(view, 'Second paragraph');
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, p2Start)));
    startOfPara2 = editor.caret();
  });

  // Text inserted ABOVE the caret: caret lands right after the same words.
  const insertedAbove = 'New heading\n\nAdded paragraph above.\n\n' + original;
  await edit(insertedAbove, (editor, view) => {
    editor.placeCaret(saved);
    const head = view.state.selection.head;
    assert.ok(view.state.doc.textBetween(0, head, '\n').endsWith('Second paragraph with target'));
    assert.ok(view.state.doc.textBetween(head, view.state.doc.content.size, '\n').startsWith(' words here.'));

    // Paragraph boundary distinction: end of para 1 vs start of para 2.
    editor.placeCaret(endOfPara1);
    assert.ok(view.state.doc.textBetween(0, view.state.selection.head, '\n').endsWith('First paragraph.'));
    assert.ok(view.state.doc.textBetween(view.state.selection.head, view.state.doc.content.size, '\n').startsWith('\nSecond paragraph'));

    editor.placeCaret(startOfPara2);
    assert.ok(view.state.doc.textBetween(0, view.state.selection.head, '\n').endsWith('First paragraph.\n'));
    assert.ok(view.state.doc.textBetween(view.state.selection.head, view.state.doc.content.size, '\n').startsWith('Second paragraph'));
  });

  // Fallback to after-context when text before the caret changed.
  const rewrittenBefore = 'Completely different intro.\n\nOther words here.\n\nThird paragraph.\n';
  await edit(rewrittenBefore, (editor, view) => {
    editor.placeCaret(saved);
    const head = view.state.selection.head;
    assert.ok(view.state.doc.textBetween(head, view.state.doc.content.size, '\n').startsWith(' words here.'));
  });

  // Fallback to relative offset when neither context matches.
  const unrelated = 'One two three four five six seven eight nine ten.\n';
  await edit(unrelated, (editor, view) => {
    editor.placeCaret(saved);
    const beforeLen = view.state.doc.textBetween(0, view.state.selection.head, '\n').length;
    const expected = Math.round((saved.offset / saved.length) * (unrelated.length - 1));
    assert.equal(beforeLen, expected);
  });
});

// jsdom lays nothing out: each passage gets a height by its length, one under the other, so a scroll can be checked.
async function reading(run) {
  const native = new JSDOM('<!doctype html><main data-shaft-native-editor></main>', {
    runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const messages = [];
  const { window } = native;
  const { document } = window;
  const page = document.documentElement;
  Object.defineProperty(document, 'scrollingElement', { configurable: true, value: page });
  window.TextDecoder = TextDecoder;
  window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();
  window.Range.prototype.getClientRects = () => [];
  const passages = () => [...document.querySelectorAll('.ProseMirror :is(p, h1, h2, pre)')];
  const height = element => 20 * Math.max(1, Math.ceil(element.textContent.length / 40));
  window.Element.prototype.getBoundingClientRect = function () {
    const all = passages(), at = all.indexOf(this);
    if (at < 0) return new window.DOMRect();
    const top = all.slice(0, at).reduce((sum, element) => sum + height(element), 0) - page.scrollTop;
    return new window.DOMRect(0, top, 300, height(this));
  };
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 100 });
  window.webkit = { messageHandlers: { shaftEditor: { postMessage: m => messages.push(JSON.parse(JSON.stringify(m))) } } };
  runInContext(bundle, native.getInternalVMContext());
  const bridge = window.ShaftEditorHost;
  const encode = text => Buffer.from(text).toString('base64');
  try {
    await run({
      window, document, page, messages, bridge, encode,
      load: (text, mode = 'view') => bridge.load(encode(text), 1, mode, true),
      annotate: suggestions => bridge.setAnnotations(encode(JSON.stringify({ threads: [], suggestions }))),
      top: text => passages().find(element => element.textContent.startsWith(text)).getBoundingClientRect().top,
    });
  } finally { window.close(); }
}

const garden = Array.from({ length: 20 }, (_, i) => `Bed ${i + 1} holds sage.`);
const longer = 'Bed 2 holds sage, and thyme, and mint, and rye, and oats, and all that the bakery asks for.';
const text = lines => lines.join('\n\n') + '\n';
const having = (at, ...lines) => garden.toSpliced(at, 1, ...lines);

test('bug: accepting a suggestion sent the reader to the top of the document', async () => {
  for (const mode of ['view', 'suggest', 'edit']) {
    await reading(async ({ load, page, top }) => {
      await load(text(garden), mode);
      page.scrollTop = 205;
      const before = top('Bed 11 ');
      await load(text(having(1, longer)), mode);
      assert.equal(top('Bed 11 '), before);
      assert.equal(page.scrollTop, 245);
    });
  }
});

test('the apps ask for the place to be kept at every load', async () => {
  const swift = await readFile(new URL('../../Shared/Documents/DocumentRichEditor.swift', import.meta.url), 'utf8');
  assert.deepEqual(swift.match(/ShaftEditorHost\.load\(.*?\)"\)/g)?.map(call => call.slice(-19)), [', true, \\(loads))")']);
});

test('what is read stays in place whatever changed: above, below, removed, all suggestions at once', async () => {
  for (const lines of [having(1), having(1, 'New.', garden[1]), having(15, longer), having(1, longer).toSpliced(14, 1, longer)]) {
    await reading(async ({ load, page, top }) => {
      await load(text(garden));
      page.scrollTop = 205;
      const before = top('Bed 11 ');
      await load(text(lines));
      assert.equal(top('Bed 11 '), before);
    });
  }
});

test('a passage changed at the top of the screen leaves the next one in place, and one that fills it stays', async () => {
  await reading(async ({ load, page, top }) => {
    await load(text(garden));
    page.scrollTop = 205;
    const next = top('Bed 12 ');
    await load(text(having(10, longer)));
    assert.equal(top('Bed 12 '), next);
  });
  await reading(async ({ load, page, top }) => {
    const long = 'Bed 11 holds sage. '.repeat(20);
    await load(text(having(10, long)));
    page.scrollTop = 220;
    const before = top('Bed 11 ');
    await load(text(having(10, long.replace('sage', 'rye'))).replace(garden[1], longer));
    assert.equal(top('Bed 11 '), before);
  });
});

test('of passages that read the same, the reader stays at theirs', async () => {
  await reading(async ({ load, page, document }) => {
    const beds = Array.from({ length: 20 }, () => 'Empty bed.');
    beds[12] = 'Bakery.';
    await load(text(beds));
    page.scrollTop = 205;
    const place = () => document.querySelectorAll('.ProseMirror p')[page.scrollTop > 205 ? 11 : 10].getBoundingClientRect().top;
    const before = place();
    await load(text(['New bed.', ...beds]));
    assert.equal(page.scrollTop, 225);
    assert.equal(place(), before);
  });
});

test('a suggestion rejected or drawn above does not move what is read', async () => {
  await reading(async ({ load, page, top, annotate }) => {
    await load(text(garden));
    page.scrollTop = 205;
    const before = top('Bed 11 ');
    annotate([{ id: 'p:0', old: garden[1], new: longer, applies: true }]);
    assert.ok(page.scrollTop > 205);
    assert.equal(top('Bed 11 '), before);
    annotate([]);
    assert.equal(page.scrollTop, 205);
    assert.equal(top('Bed 11 '), before);
  });
});

test('at the very top of the document what is added there is seen', async () => {
  await reading(async ({ load, page }) => {
    await load(text(garden));
    await load(text(['New bed.', ...garden]));
    assert.equal(page.scrollTop, 0);
  });
});

test('the page is never emptied while a newer version is made ready, nor the place lost when two come at once', async () => {
  await reading(async ({ load, page, top, document, messages }) => {
    await load(text(garden));
    page.scrollTop = 205;
    const before = top('Bed 11 ');
    const first = load(text(having(1)));
    assert.equal(document.querySelectorAll('.ProseMirror p').length, 20);
    const second = load(text(having(1, longer)));
    assert.equal(document.querySelectorAll('.ProseMirror p').length, 20);
    await Promise.all([first, second]);
    assert.equal(document.querySelectorAll('.ProseMirror').length, 1);
    assert.equal(top('Bed 11 '), before);
    assert.equal(messages.filter(m => m.type === 'loaded').length, 2);
    assert.deepEqual(messages.filter(m => m.type === 'error'), []);
    assert.equal(document.querySelectorAll('.ProseMirror p')[1].textContent, longer);
  });
});

test('text selected to read or comment stays selected while its words are there', async () => {
  await reading(async ({ window, document, load, messages }) => {
    const wait = () => new Promise(resolve => setTimeout(resolve, 30));
    await load(text(garden));
    const words = [...document.querySelectorAll('.ProseMirror p')][10].firstChild;
    window.getSelection().setBaseAndExtent(words, 0, words, 6);
    document.dispatchEvent(new window.Event('selectionchange'));
    await wait();
    assert.equal(messages.at(-1).anchor.exact, 'Bed 11');
    await load(text(having(1, longer)));
    assert.equal(window.getSelection().toString(), 'Bed 11');
    assert.equal(messages.findLast(m => m.type === 'selection').anchor.exact, 'Bed 11');
    await load(text(having(10, 'The bakery.')));
    assert.equal(window.getSelection().toString(), '');
    assert.equal(messages.findLast(m => m.type === 'selection').anchor, null);
  });
});

test('a twin far below is not taken for the passage in sight that was rewritten', async () => {
  await reading(async ({ load, page, top }) => {
    const beds = [...garden];
    beds[10] = beds[60] = 'Status';
    beds[9] = beds[59] = 'Gate';
    await load(text(beds));
    page.scrollTop = 205;
    const next = [...beds];
    next[10] = 'Now in leaf';
    next[9] = 'Door';
    next[59] = 'Wall';
    next[61] = 'Rye';
    next[1] = longer;
    const before = top('Bed 12 ');
    await load(text(next));
    assert.equal(top('Bed 12 '), before);
  });
});

test('a selection stays when words are added right before it', async () => {
  await reading(async ({ window, load, document, messages }) => {
    await load('Alpha Beta Gamma\n');
    const node = document.querySelector('.ProseMirror p').firstChild;
    window.getSelection().setBaseAndExtent(node, 10, node, 6);
    document.dispatchEvent(new window.Event('selectionchange'));
    await new Promise(resolve => setTimeout(resolve, 60));
    await load('Alpha New Beta Gamma\n');
    assert.equal(window.getSelection().toString(), 'Beta');
  });
});

test('a selection whose words are gone is not moved to the same words elsewhere', async () => {
  await reading(async ({ window, load, document, messages }) => {
    await load('Alpha Beta Gamma\n\nZeta Beta Omega\n');
    const node = document.querySelector('.ProseMirror p').firstChild;
    window.getSelection().setBaseAndExtent(node, 6, node, 10);
    document.dispatchEvent(new window.Event('selectionchange'));
    await new Promise(resolve => setTimeout(resolve, 60));
    await load('Alpha Kappa Gamma\n\nZeta Beta Omega\n');
    assert.equal(window.getSelection().toString(), '');
  });
});

test('the app is told which version is in', async () => {
  await reading(async ({ window, messages }) => {
    await window.ShaftEditorHost.load(window.btoa('Sage'), 1, 'view', true, 7);
    assert.equal(messages.findLast(m => m.type === 'loaded').load, 7);
  });
});

test('nothing is typed into a version that is going away', async () => {
  await reading(async ({ load, document, messages }) => {
    await load('- [ ] Sage\n', 'edit');
    const loading = load('- [ ] Sage\n- [ ] Mint\n', 'edit');
    const told = messages.length;
    document.querySelector('.milkdown-task-checkbox').click();
    assert.deepEqual(messages.slice(told).filter(m => m.type === 'changed'), []);
    await loading;
    document.querySelector('.milkdown-task-checkbox').click();
    assert.equal(messages.at(-1).dirty, true);
  });
});

test('a passage above that is laid out a frame later does not move what is read', async () => {
  await reading(async ({ window, load, page, top }) => {
    await load(text(garden));
    page.scrollTop = 205;
    const before = top('Bed 11 ');
    const measure = window.Element.prototype.getBoundingClientRect;
    let later = 0;
    window.requestAnimationFrame(() => { later = 30; });
    window.Element.prototype.getBoundingClientRect = function () {
      const box = measure.call(this);
      return box.height ? new window.DOMRect(box.x, box.y + later, box.width, box.height) : box;
    };
    await load(text(having(1, longer)));
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.equal(top('Bed 11 '), before);
  });
});

test('bridge load with keep restores scroll, focus, and caret when text is inserted above', async () => {
  const native = new JSDOM('<!doctype html><html><body><main data-shaft-native-editor></main></body></html>', {
    runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const messages = [];
  const { window } = native;
  const { document } = window;
  Object.defineProperty(document, 'scrollingElement', { configurable: true, value: document.documentElement });
  window.TextDecoder = TextDecoder;
  window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();
  window.Range.prototype.getClientRects = () => [];
  window.webkit = { messageHandlers: { shaftEditor: { postMessage: m => messages.push(JSON.parse(JSON.stringify(m))) } } };
  runInContext(bundle, native.getInternalVMContext());
  const bridge = window.ShaftEditorHost;
  const encode = text => Buffer.from(text).toString('base64');
  const mount = document.querySelector('main');
  const body = 'Intro paragraph.\n\nKeep the caret after these words right here.\n\nClosing paragraph.\n';
  try {
    await bridge.load(encode(body), 1, 'edit');
    const pm = document.querySelector('.ProseMirror');
    pm.focus();
    assert.equal(document.activeElement, pm);

    // Place DOM caret right after "these words" and let ProseMirror sync selection.
    const walker = document.createTreeWalker(pm, window.NodeFilter.SHOW_TEXT);
    let targetNode;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.textContent.includes('these words')) { targetNode = node; break; }
    }
    assert.ok(targetNode);
    const offset = targetNode.textContent.indexOf('these words') + 'these words'.length;
    window.getSelection().collapse(targetNode, offset);
    document.dispatchEvent(new window.Event('selectionchange'));
    await new Promise(resolve => setTimeout(resolve, 30));

    document.scrollingElement.scrollTop = 240;
    mount.scrollTop = 75;

    const updated = 'Inserted top paragraph.\n\nAnother added block.\n\n' + body;
    await bridge.load(encode(updated), 1, 'edit', true);

    const newPm = document.querySelector('.ProseMirror');
    assert.notEqual(newPm, pm);
    assert.equal(document.scrollingElement.scrollTop, 240);
    assert.equal(mount.scrollTop, 75);
    assert.equal(document.activeElement, newPm);
    const sel = window.getSelection();
    assert.ok(sel.anchorNode);
    assert.ok(sel.anchorNode.textContent.slice(0, sel.anchorOffset).endsWith('these words'));
    assert.ok(sel.anchorNode.textContent.slice(sel.anchorOffset).startsWith(' right here.'));

    // Reloading with keep while unfocused preserves scroll without stealing focus.
    newPm.blur();
    assert.notEqual(document.activeElement, newPm);
    document.scrollingElement.scrollTop = 180;
    mount.scrollTop = 40;
    await bridge.load(encode('Even earlier.\n\n' + updated), 1, 'edit', true);
    assert.notEqual(document.activeElement, document.querySelector('.ProseMirror'));
    assert.equal(document.scrollingElement.scrollTop, 180);
    assert.equal(mount.scrollTop, 40);
  } finally { window.close(); }
});

/// The bundled page as the app drives it, with what it posted.
async function hosted(run) {
  const native = new JSDOM('<!doctype html><html><body><main data-shaft-native-editor></main></body></html>', {
    runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const messages = [];
  const { window } = native;
  window.TextDecoder = TextDecoder;
  window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();
  window.Range.prototype.getClientRects = () => [];
  window.webkit = { messageHandlers: { shaftEditor: { postMessage: m => messages.push(JSON.parse(JSON.stringify(m))) } } };
  runInContext(bundle, native.getInternalVMContext());
  const bridge = window.ShaftEditorHost;
  const encode = text => Buffer.from(text).toString('base64');
  try {
    await run({
      window, bridge, messages, encode,
      tick: () => window.document.querySelector('.milkdown-task-checkbox').click(),      // a change made by hand
      held: () => bridge.read().markdown,
      count: type => messages.filter(m => m.type === type).length,
      wait: ms => new Promise(resolve => setTimeout(resolve, ms)),
    });
  } finally { window.close(); }
}

// The bug: the app merged the text it had read, and what was typed between that reading and the swap went with the old page.
test('a version made from an older text does not replace what was typed since', async () => {
  await hosted(async ({ bridge, encode, tick, held, count, wait }) => {
    const read = '- [ ] Water the beds\n';
    await bridge.load(encode(read), 1, 'edit');
    tick();                                                       // after the app read the text, before the swap
    assert.equal(await bridge.load(encode(read + '\nSow the peas.\n'), 1, 'edit', true, 0, encode(read)), false);
    assert.equal(held(), '- [x] Water the beds\n');
    assert.equal(count('loaded'), 1);
    await wait(450);
    assert.equal(count('snapshot'), 1);                           // and it still goes out to be saved
  });
});

test('what is typed while a version is being put in stays, and the version waits', async () => {
  await hosted(async ({ bridge, encode, tick, held, count, wait }) => {
    const read = '- [ ] Water the beds\n';
    await bridge.load(encode(read), 1, 'edit');
    const loading = bridge.load(encode(read + '\nSow the peas.\n'), 1, 'edit', true, 0, encode(read));
    tick();
    assert.equal(await loading, false);
    assert.equal(held(), '- [x] Water the beds\n');
    await wait(450);
    assert.equal(count('snapshot'), 1);
    // Merged again from what was typed, it goes in.
    const merged = '- [x] Water the beds\n\nSow the peas.\n';
    assert.equal(await bridge.load(encode(merged), 1, 'edit', true, 0, encode(held())), true);
    assert.equal(held(), merged);
    assert.equal(count('loaded'), 2);
  });
});

test('a line just opened is not taken away by a version put in', async () => {
  await hosted(async ({ window, bridge, encode }) => {
    await bridge.load(encode('Sage.\n'), 1, 'edit');
    const view = window.document.querySelector('.ProseMirror');
    const text = view.querySelector('p').firstChild;
    view.focus();
    window.getSelection().collapse(text, 5);
    window.document.dispatchEvent(new window.Event('selectionchange'));
    await new Promise(resolve => setTimeout(resolve, 60));
    view.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true, cancelable: true }));
    assert.equal(view.querySelectorAll('p').length, 2);
    assert.equal(bridge.read().markdown, 'Sage.\n');             // the Markdown does not tell it yet
    assert.equal(await bridge.load(encode('Sage.\n\nMint.\n'), 1, 'edit', true, 0, encode('Sage.\n')), false);
    assert.equal(window.document.querySelectorAll('.ProseMirror p').length, 2);
  });
});

// The bug: with the caret on a line just opened the page refused the text as saved, and Discard went back to before Edit.
test('after Edit is left on a new line, Discard goes back to what was saved', async () => {
  for (const mode of ['suggest', 'view']) await hosted(async ({ window, bridge, encode, held }) => {
    await bridge.load(encode('Sage.\n'), 1, 'edit');
    const view = window.document.querySelector('.ProseMirror');
    const enter = async at => {
      view.focus();
      window.getSelection().collapse([...view.querySelectorAll('p')].at(-1).firstChild, at);
      window.document.dispatchEvent(new window.Event('selectionchange'));
      await new Promise(resolve => setTimeout(resolve, 60));
      view.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true, cancelable: true }));
    };
    await enter(2);
    await enter(3);
    const saved = held();
    assert.equal(saved, 'Sa\n\nge.\n');
    assert.equal(await bridge.load(encode(saved), 1, 'edit', true, 0, encode(saved)), false);  // in Edit the line stays
    bridge.setMode(mode);
    assert.equal(await bridge.load(encode(saved), 1, mode, true, 0, encode(saved)), true);
    bridge.discard();
    assert.equal(held(), saved);
  });
});

test('a version that is in is said to be, whatever fails after', async () => {
  await hosted(async ({ window, bridge, encode, held, count }) => {
    await bridge.load(encode('Sage.\n'), 1, 'edit');
    const root = window.document.querySelector('main').firstChild.firstChild;
    root.remove = () => { throw new Error('gone already'); };
    assert.equal(await bridge.load(encode('Mint.\n'), 1, 'edit', true, 0, encode('Sage.\n')), true);
    assert.equal(held(), 'Mint.\n');
    assert.equal(count('error'), 1);
  });
});

test('a version put in says which load it was, and one reloaded takes the mode chosen meanwhile', async () => {
  await hosted(async ({ window, bridge, messages, encode }) => {
    await bridge.load(encode('Sage.\n'), 1, 'edit', true, 1);
    assert.equal(await bridge.load(encode('Mint.\n'), 1, 'edit', true, 1, encode('Sage.\n')), true);
    const loading = bridge.load(encode('Thyme.\n'), 1, 'view', true, 2);
    bridge.setMode('suggest');
    await loading;
    assert.deepEqual(messages.filter(m => m.type === 'loaded').map(m => m.load), [1, 1, 2]);
    assert.equal(window.document.querySelector('.ProseMirror').getAttribute('contenteditable'), 'true');
  });
});

test('leaving Edit reads the text and takes no more of it', async () => {
  await hosted(async ({ window, bridge, encode, tick }) => {
    const editable = () => window.document.querySelector('.ProseMirror').getAttribute('contenteditable');
    await bridge.load(encode('- [ ] Water the beds\n'), 1, 'edit');
    tick();
    const left = bridge.leaveEdit();
    assert.equal(left.markdown, '- [x] Water the beds\n');
    assert.equal(editable(), 'false');
    // Loaded again as saved: that is where suggestions start from, and what Discard goes back to.
    assert.equal(await bridge.load(encode(left.markdown), 1, 'view', true, 0, encode(left.markdown)), true);
    bridge.setMode('suggest');
    tick();
    bridge.discard();
    assert.equal(bridge.read().markdown, left.markdown);
  });
});

test('Edit left while a version is being put in stays left', async () => {
  await hosted(async ({ window, bridge, encode, held }) => {
    await bridge.load(encode('Sage.\n'), 1, 'edit');
    const putting = bridge.load(encode('Sage.\n\nMint.\n'), 1, 'edit', true, 0, encode('Sage.\n'));
    assert.equal(bridge.leaveEdit().ok, true);
    assert.equal(await putting, true);
    assert.equal(held(), 'Sage.\n\nMint.\n');
    assert.equal(window.document.querySelector('.ProseMirror').getAttribute('contenteditable'), 'false');
  });
});

test('Edit is not left with a change that has no Markdown', async () => {
  await hosted(async ({ window, bridge, encode }) => {
    await bridge.load(encode('[Target][ref]\n\n[ref]: /keep-me\n'), 1, 'edit');
    const link = window.document.querySelector('.ProseMirror a').firstChild;
    link.data = 'Else';                                           // typed over: the only use of the definition may go
    link.parentNode.replaceWith(link);
    await new Promise(resolve => setTimeout(resolve, 60));
    const left = bridge.leaveEdit();
    assert.equal(left.ok, false);
    assert.equal(window.document.querySelector('.ProseMirror').getAttribute('contenteditable'), 'true');
  });
});

test('a change taken back since the text was read keeps the page as it is too', async () => {
  await hosted(async ({ bridge, encode, tick, held, count }) => {
    await bridge.load(encode('- [ ] Water the beds\n'), 1, 'edit');
    tick();
    const read = held();
    tick();
    assert.equal(await bridge.load(encode(read + '\nSow the peas.\n'), 1, 'edit', true, 0, encode(read)), false);
    assert.equal(held(), '- [ ] Water the beds\n');
    assert.equal(count('loaded'), 1);
  });
});

// Table column widths (tables.js): an HTML comment on the line before the table, read into the table and written back
// with it; every other block stays byte-identical.
const { dragged, fitted, parseWidths, rounded } = await import('../src/tables.js');
const sizedTable = '<!-- columns: 30% 50% 20% -->\n| a | b | c |\n| --- | --- | --- |\n| x | y | z |\n';
const plainTable = '| a | b | c |\n| --- | --- | --- |\n| x | y | z |\n';
// A table the editor writes again: the GFM writer's own delimiter row and padding (as for any edited table).
const writtenTable = '| a | b | c |\n| - | - | - |\n| x | y | z |\n';
const tableAround = ['Intro  \nline.\n\n', '\n+   neighbour\n'];

for (const [name, markdown] of Object.entries({
  'table widths comment': sizedTable,
  'table widths comment after a blank line': '<!-- columns: 30% 50% 20% -->\n\n' + plainTable,
  'table widths in a list item': '- item\n\n  <!-- columns: 40% 60% -->\n  | a | b |\n  | - | - |\n  | x | y |\n',
  'table widths comment that does not fit its table': '<!-- columns: 50% 50% -->\n' + plainTable,
  'table widths above 100%': '<!-- columns: 60% 50% 20% -->\n' + plainTable,
})) {
  test('round trip ' + name, () => unchanged(tableAround[0] + markdown + tableAround[1]));
}

function tableAt(view) {
  let found;
  view.state.doc.descendants((node, at) => {
    if (!found && node.type.name === 'table') found = { node, at };
  });
  assert.ok(found, 'a table');
  return found;
}

test('a widths comment becomes the table’s widths, shown as its columns and not as text', () =>
  edit(tableAround[0] + sizedTable + tableAround[1], (editor, view) => {
    assert.deepEqual(tableAt(view).node.attrs.widths, [30, 50, 20]);
    const table = view.dom.querySelector('table');
    assert.equal(table.className, 'shaft-sized');
    assert.equal(table.style.width, '100%');
    assert.deepEqual([...table.querySelectorAll('col')].map(col => col.style.width), ['30%', '50%', '20%']);
    assert.doesNotMatch(view.dom.textContent, /columns:/);
    assert.equal(view.dom.querySelectorAll('.shaft-table-handle').length, 3);
  }));

test('a comment that does not fit its table stays a visible HTML block and the table keeps its automatic width', () =>
  edit('<!-- columns: 50% 50% -->\n' + plainTable, (editor, view) => {
    assert.equal(tableAt(view).node.attrs.widths, null);
    assert.match(view.dom.textContent, /columns: 50% 50%/);
    assert.equal(view.dom.querySelector('table').className, '');
  }));

test('setting, changing and clearing widths rewrites only the table block', () =>
  edit(tableAround[0] + plainTable + tableAround[1], (editor, view) => {
    const set = widths => view.dispatch(view.state.tr.setNodeAttribute(tableAt(view).at, 'widths', widths));
    set([25, 25, 50]);
    assert.equal(output(editor), tableAround[0] + '<!-- columns: 25% 25% 50% -->\n\n' + writtenTable + tableAround[1]);
    set([10, 40, 30]);
    assert.equal(output(editor), tableAround[0] + '<!-- columns: 10% 40% 30% -->\n\n' + writtenTable + tableAround[1]);
    set(null);
    assert.equal(output(editor), tableAround[0] + plainTable + tableAround[1]);
    assert.equal(editor.isDirty(), false);
  }));

test('editing a cell keeps the widths comment, written with a blank line before the table', () =>
  edit(tableAround[0] + sizedTable + tableAround[1], (editor, view) => {
    view.dispatch(view.state.tr.insertText('new ', position(view, 'y')));
    assert.equal(output(editor), tableAround[0] +
      '<!-- columns: 30% 50% 20% -->\n\n| a | b     | c |\n| - | ----- | - |\n| x | new y | z |\n' + tableAround[1]);
  }));

test('widths written in a list item stay inside the item', () =>
  edit('- item\n\n  | a | b |\n  | - | - |\n  | x | y |\n', (editor, view) => {
    view.dispatch(view.state.tr.setNodeAttribute(tableAt(view).at, 'widths', [40, 60]));
    const saved = output(editor);
    assert.match(saved, /\n {2}<!-- columns: 40% 60% -->\n\n {2}\| a/);
    // The saved text reads back as the same widths.
    return edit(saved, (_, again) => assert.deepEqual(tableAt(again).node.attrs.widths, [40, 60]));
  }));

test('dragging a column border in Edit mode saves its new width; View mode has no drag', () =>
  edit(tableAround[0] + sizedTable + tableAround[1], async (editor, view) => {
    Object.defineProperty(view.dom.querySelector('.shaft-table'), 'clientWidth', { configurable: true, value: 500 });
    const handle = view.dom.querySelectorAll('.shaft-table-handle')[0];
    const drag = (dx) => {
      handle.dispatchEvent(new window.MouseEvent('pointerdown', { bubbles: true, clientX: 100, button: 0 }));
      handle.dispatchEvent(new window.MouseEvent('pointermove', { bubbles: true, clientX: 100 + dx }));
      handle.dispatchEvent(new window.MouseEvent('pointerup', { bubbles: true, clientX: 100 + dx }));
    };
    drag(50);                                   // +10% of 500 px: the first column grows, the second gives way
    assert.deepEqual(tableAt(view).node.attrs.widths, [40, 40, 20]);
    assert.equal(output(editor), tableAround[0] + '<!-- columns: 40% 40% 20% -->\n\n' + writtenTable + tableAround[1]);
    editor.setMode('view');
    view.dom.querySelectorAll('.shaft-table-handle')[0].dispatchEvent(
      new window.MouseEvent('pointerdown', { bubbles: true, clientX: 100, button: 0 }));
    assert.deepEqual(tableAt(view).node.attrs.widths, [40, 40, 20]);
    editor.setMode('edit');
    view.dom.querySelectorAll('.shaft-table-handle')[0].dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true }));
    assert.equal(output(editor), tableAround[0] + writtenTable + tableAround[1]);   // automatic width: no comment
  }));

test('widths: parse, drag arithmetic and rounding', () => {
  assert.deepEqual(parseWidths('<!-- columns: 30% 50% 20% -->', 3), [30, 50, 20]);
  assert.deepEqual(parseWidths('<!--columns:12.5% 87.5%-->', 2), [12.5, 87.5]);
  assert.equal(parseWidths('<!-- columns: 30% 50% 20% -->', 2), null);
  assert.equal(parseWidths('<!-- columns: 0% 100% -->', 2), null);
  assert.equal(parseWidths('<!-- columns: 70% 50% -->', 2), null);
  assert.equal(parseWidths('<!-- columns: 50.25% 50.25% -->', 2), null);      // no slack above 100%
  assert.equal(parseWidths('<!-- a note -->', 1), null);
  assert.deepEqual(dragged([20, 30], 0, 10), [30, 30]);                // room left: only the column grows
  assert.deepEqual(dragged([50, 50], 0, 20), [70, 30]);                // at 100%: the next column gives way
  assert.deepEqual(dragged([50, 50], 0, 60), [95, 5]);                 // never below 5%
  assert.deepEqual(dragged([50, 50], 1, 20), [50, 50]);                // the last column cannot pass 100%
  assert.deepEqual(dragged([50, 50], 1, -30), [50, 20]);               // but it can narrow the table
  assert.deepEqual(dragged([10, 90], 0, -50), [5, 90]);
  assert.deepEqual(dragged([1, 1, 98], 0, -1), [1, 1, 98]);           // a column under 5% never grows against the drag
  assert.deepEqual(rounded([20.4, 29.6, 50], [12.5, 37.5, 50]), [20, 30, 50]);
  assert.deepEqual(rounded([13.3, 37.5], [12.5, 37.5]), [13, 37.5]);     // only what the drag changed is rounded
  assert.deepEqual(rounded([33.4, 33.4, 33.4]), [33, 33, 33]);
  assert.deepEqual(rounded([33.6, 33.6, 33.6]), [33, 33, 34]);
  assert.deepEqual(rounded([0.2, 99.8]), [1, 99]);
});

test('a reference definition between a widths comment and its table is never taken into the table (resize kept it)', () =>
  edit('[use][ref]\n\n<!-- columns: 40% 60% -->\n[ref]: /path\n\n| a | b |\n| --- | --- |\n| c | d |\n\nEnd\n', (editor, view) => {
    assert.equal(tableAt(view).node.attrs.widths, null);
    view.dispatch(view.state.tr.setNodeAttribute(tableAt(view).at, 'widths', [50, 50]));
    assert.match(output(editor), /\[ref\]: \/path/);
  }));

test('a press without a move, a cancelled drag or a drag ended in View mode saves nothing', () =>
  edit('<!-- columns: 12.5% 87.5% -->\n| a | b |\n| --- | --- |\n| c | d |\n', (editor, view) => {
    const tableBox = view.dom.querySelector('.shaft-table');
    Object.defineProperty(tableBox, 'clientWidth', { configurable: true, value: 500 });
    const handle = () => view.dom.querySelectorAll('.shaft-table-handle')[0];
    const send = (type, x, pointerId = 1) => {
      const event = new window.MouseEvent(type, { bubbles: true, clientX: x, button: 0 });
      Object.defineProperty(event, 'pointerId', { value: pointerId });
      handle().dispatchEvent(event);
    };
    send('pointerdown', 100); send('pointerup', 100);
    assert.equal(editor.isDirty(), false);
    send('pointerdown', 100); send('pointermove', 150); send('pointercancel', 150);
    assert.equal(editor.isDirty(), false);
    send('pointerdown', 100); send('pointermove', 150); send('pointerup', 150, 2);   // another pointer's up
    editor.setMode('view'); send('pointerup', 150);
    assert.equal(editor.isDirty(), false);
    assert.deepEqual([...view.dom.querySelectorAll('col')].map(col => col.style.width), ['12.5%', '87.5%']);
    editor.setMode('edit');
    send('pointerdown', 100); send('pointermove', 150); send('pointerup', 150);
    assert.deepEqual(tableAt(view).node.attrs.widths, [23, 77]);
  }));

test('a copied table keeps its widths when pasted', () =>
  edit(sizedTable, async (editor, view) => {
    const { DOMSerializer, DOMParser: Parser } = await import('@milkdown/kit/prose/model');
    const node = tableAt(view).node;
    const dom = DOMSerializer.fromSchema(view.state.schema).serializeNode(node);
    assert.equal(dom.getAttribute('data-widths'), '30 50 20');
    const wrapper = document.createElement('div');
    wrapper.append(dom);
    let parsed;
    Parser.fromSchema(view.state.schema).parse(wrapper).descendants(child => {
      if (!parsed && child.type.name === 'table') parsed = child;
    });
    assert.deepEqual(parsed.attrs.widths, [30, 50, 20]);
  }));

function tableOptions(view, word) {
  view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, position(view, word))));
  const block = view.dom.querySelector('.shaft-table-block');
  const button = block.querySelector('[aria-haspopup="menu"]');
  const menu = block.querySelector('[role="menu"]');
  button.dispatchEvent(new window.MouseEvent('click', { bubbles: true, detail: 1 }));
  assert.equal(menu.hidden, false);
  return { block, button, menu, item: label =>
    [...menu.querySelectorAll('[role="menuitem"]')].find(item => item.textContent === label) };
}

test('the active table offers options in Edit and closes the menu on toggle, Escape, and outside pointerdown', () =>
  edit('Intro\n\n' + plainTable, (editor, view) => {
    const visible = () => container.querySelector('.shaft-editor[data-mode="edit"] .shaft-table-active > .shaft-table-tools');
    assert.equal(visible(), null);
    const { block, button, menu, item } = tableOptions(view, 'y');
    assert.ok(visible());
    assert.equal(button.getAttribute('aria-label'), 'Table options');
    assert.equal(button.getAttribute('contenteditable'), 'false');
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    assert.equal(block.querySelector('.shaft-table').contains(button), false);
    assert.equal(menu.querySelectorAll('[role="separator"]').length, 4);
    for (const target of [button, item('Fit to page width')]) {
      const down = new window.MouseEvent('mousedown', { bubbles: true, cancelable: true });
      target.dispatchEvent(down);
      assert.equal(down.defaultPrevented, true);
      assert.equal(view.state.selection.head, position(view, 'y'));
    }
    button.click();
    assert.equal(menu.hidden, true);
    button.click();
    assert.equal(document.activeElement, item('Fit to page width'));
    document.activeElement.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    assert.equal(document.activeElement, item('Insert row above'));
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' }));
    assert.equal(menu.hidden, true);
    assert.equal(button.getAttribute('aria-expanded'), 'false');
    button.click();
    view.dom.dispatchEvent(new window.MouseEvent('pointerdown', { bubbles: true }));
    assert.equal(menu.hidden, true);
    for (const mode of ['view', 'suggest']) {
      editor.setMode(mode);
      assert.equal(visible(), null);
      button.click();
      assert.equal(menu.hidden, true);
    }
    assert.equal(output(editor), 'Intro\n\n' + plainTable);
  }));

test('an untouched automatic-width table round-trips byte for byte', () => unchanged(plainTable));

test('automatic fitting protects short columns and shares the remaining width by natural size', () => {
  assert.deepEqual(fitted([160, 100, 40], [100, 50, 40], 180, 40), [80, 60, 40]);
  assert.deepEqual(fitted([160, 100, 40], [100, 50, 40], 120, 40), [40, 40, 40]);
  assert.deepEqual(fitted([40, 40], [40, 40], 80, 40), [40, 40]);
});

test('automatic table CSS starts with auto layout and a capped width', async () => {
  const css = await readFile(new URL('../src/editor.css', import.meta.url), 'utf8');
  const rule = css.match(/\.ProseMirror table\s*\{([^}]*)\}/)[1];
  assert.match(rule, /\bwidth: auto;/);
  assert.match(rule, /max-width: 100%;/);
  assert.doesNotMatch(rule, /max-content|table-layout: fixed/);
});

test('fitting an overflowing table is view-only in every mode and reruns on width or content changes', async () => {
  let resize;
  globalThis.ResizeObserver = class {
    constructor(callback) { resize = callback; }
    observe() {}
    disconnect() {}
  };
  const style = document.createElement('style');
  style.textContent = 'table {font-size: 10px} th {min-width: 30px; padding: 4px; border: 1px solid}';
  document.head.append(style);
  try {
    await edit(plainTable, async (editor, view, changes) => {
      const table = view.dom.querySelector('table');
      const scroll = table.parentElement;
      let width = 180, passes = 0;
      Object.defineProperty(scroll, 'clientWidth', { get: () => width });
      Object.defineProperty(scroll, 'scrollWidth', { get: () => Math.max(width, table.offsetWidth) });
      Object.defineProperty(table, 'offsetWidth', { get: () => table.classList.contains('shaft-fitted') ? width : 190 });
      [...table.rows[0].cells].forEach((cell, i) => {
        cell.getBoundingClientRect = () => {
          const natural = table.style.width === 'max-content';
          if (natural) passes++;
          return { width: (natural ? [160, 100, 40] : [100, 50, 40])[i], right: 0 };
        };
      });
      const place = async () => { resize(); await new Promise(resolve => setTimeout(resolve, 10)); };
      const check = () => {
        assert.equal(tableAt(view).node.attrs.widths, null);
        assert.equal(output(editor), plainTable);
        assert.equal(editor.isDirty(), false);
        assert.deepEqual(changes, []);
      };
      scroll.scrollLeft = 7;
      for (const mode of ['edit', 'view', 'suggest']) {
        editor.setMode(mode);
        await place();
        assert.equal(table.className, 'shaft-tight shaft-fitted');
        assert.deepEqual([...table.querySelectorAll('col')].map(col => parseFloat(col.style.width)),
          fitted([161, 101, 41], [101, 51, 41], 180, 40).map(size => size / 180 * 100));
        assert.equal(passes, 3);
        assert.equal(scroll.scrollLeft, 7);
        check();
      }
      width = 100;
      await place();
      assert.equal(table.style.minWidth, '12em');
      assert.equal(passes, 6);
      check();
      width = 220;
      await place();
      assert.equal(table.className, '');
      assert.equal(table.querySelectorAll('col').length, 0);
      assert.equal(passes, 6);
      check();
      width = 180;
      await place();
      assert.equal(passes, 9);
      editor.setMode('edit');
      view.dispatch(view.state.tr.insertText('new ', position(view, 'y')));
      await place();
      assert.equal(passes, 12);
      assert.equal(tableAt(view).node.attrs.widths, null);
      assert.doesNotMatch(output(editor), /<!-- columns:/);
    });
  } finally {
    style.remove();
    delete globalThis.ResizeObserver;
  }
});

const narrowComment = '<!-- columns: 30% 50% 10% -->';
const withWidths = (comment, markdown) => comment ? comment + '\n\n' + markdown : markdown;

for (const comment of ['', narrowComment]) {
  const name = comment ? 'sized' : 'automatic-width';
  const source = withWidths(comment, plainTable);

  test('fit and restore automatic widths for a ' + name + ' table', () =>
    edit(source, (editor, view) => {
      const { item, menu } = tableOptions(view, 'y');
      if (!comment) {
        assert.equal(item('Automatic widths').disabled, true);
        Object.defineProperty(view.dom.querySelector('.shaft-table'), 'clientWidth', { value: 100 });
        [...view.dom.querySelectorAll('th')].forEach((cell, i) => {
          cell.getBoundingClientRect = () => ({ width: [30, 50, 10][i] });
        });
      }
      item('Fit to page width').click();
      assert.equal(menu.hidden, true);
      assert.deepEqual(tableAt(view).node.attrs.widths, [33, 56, 11]);
      assert.equal(output(editor), withWidths('<!-- columns: 33% 56% 11% -->', writtenTable));
      tableOptions(view, 'y').item('Automatic widths').click();
      assert.equal(output(editor), comment ? writtenTable : plainTable);
    }));

  test('insert and delete body rows in a ' + name + ' table', () =>
    edit(source, (editor, view) => {
      const empty = '|   |   |   |\n';
      const header = '| a | b | c |\n| - | - | - |\n';
      const body = '| x | y | z |\n';
      const { item } = tableOptions(view, 'a');
      assert.equal(item('Insert row above').disabled, true);
      assert.equal(item('Delete row').disabled, true);
      item('Insert row below').click();
      assert.equal(output(editor), withWidths(comment, header + empty + body));
      tableOptions(view, 'y').item('Insert row above').click();
      assert.equal(output(editor), withWidths(comment, header + empty + empty + body));
      tableOptions(view, 'y').item('Delete row').click();
      assert.equal(output(editor), withWidths(comment, header + empty + empty));
      assert.equal(tableAt(view).node.firstChild.type.name, 'table_header_row');
    }));

  const columnEdits = [
    ['Insert column left', '30% 25% 25% 10%', '| a |    | b | c |\n| - | :- | - | - |\n| x |    | y | z |\n'],
    ['Insert column right', '30% 25% 25% 10%', '| a | b |    | c |\n| - | - | :- | - |\n| x | y |    | z |\n'],
    ['Delete column', '67% 23%', '| a | c |\n| - | - |\n| x | z |\n'],
  ];
  for (const [label, widths, markdown] of columnEdits) {
    test(label + ' in a ' + name + ' table and undo it', () =>
      edit(source, (editor, view) => {
        tableOptions(view, 'y').item(label).click();
        assert.equal(output(editor), withWidths(comment && `<!-- columns: ${widths} -->`, markdown));
        assert.equal(editor.exec('undo'), true);
        assert.equal(output(editor), source);
      }));
  }

  test('align a whole column and delete a ' + name + ' table', () =>
    edit('Intro\n\n' + source, (editor, view) => {
      for (const [alignment, delimiter, heading, body] of [
        ['center', ':-:', ' b ', ' y '], ['right', '-:', ' b', ' y'], ['left', ':-', 'b ', 'y '],
      ]) {
        tableOptions(view, 'y').item('Align ' + alignment).click();
        const table = tableAt(view).node;
        table.forEach(row => assert.equal(row.child(1).attrs.alignment, alignment));
        const markdown = `| a | ${heading} | c |\n| - | ${delimiter} | - |\n| x | ${body} | z |\n`;
        assert.equal(output(editor), 'Intro\n\n' + withWidths(comment, markdown));
      }
      tableOptions(view, 'y').item('Delete table').click();
      assert.equal(output(editor), 'Intro\n');
    }));
}

test('the only body row and only column cannot be deleted from the table menu', () =>
  edit('| a |\n| - |\n| x |\n', (editor, view) => {
    const { item } = tableOptions(view, 'x');
    assert.equal(item('Delete row').disabled, true);
    assert.equal(item('Delete column').disabled, true);
  }));

// -- footnotes ------------------------------------------------------------------------------------------------------
const essay = 'Rome fell [3] in 476. The East lived on [4], [5-7].\n\nThen came others [8][9] (see [3]).\n\n## References\n\n[3] Gibbon, 1776.\n\n[4] Heather, 2005.\n';
const caretAfter = (view, word) => view.dispatch(view.state.tr.setSelection(
  TextSelection.create(view.state.doc, position(view, word) + word.length)));
const type = (view, text) => view.dispatch(view.state.tr.insertText(text));
const press = (view, key, more = {}) => view.someProp('handleKeyDown', handle =>
  handle(view, new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...more })));
const shownReferences = view => [...view.dom.querySelectorAll('.shaft-footnote-reference')].map(element => element.textContent);
const shownNotes = view => [...view.dom.querySelectorAll('.shaft-footnote')].map(element => element.textContent);

test('Footnote puts a reference at the caret and the caret in its note; bracketed references stay as written', () =>
  edit(essay, (editor, view) => {
    caretAfter(view, 'in 476');
    assert.equal(editor.exec('footnote'), true);
    type(view, 'By convention [3].');
    assert.equal(output(editor), essay.replace('in 476', 'in 476[^1]') + '\n[^1]: By convention [3].\n');
    assert.deepEqual(shownReferences(view), ['1']);
    assert.deepEqual(shownNotes(view), ['1.By convention [3].']);
    assert.equal(editor.exec('undo'), true);
    while (editor.isDirty() && editor.exec('undo'));
    assert.equal(output(editor), essay);
  }));

test('bug: an edit escaped the brackets of [3] in its paragraph', () => edit(essay, (editor, view) => {
  view.dispatch(view.state.tr.insertText('Old ', position(view, 'Rome')));
  view.dispatch(view.state.tr.insertText('New ', position(view, 'Then')));
  view.dispatch(view.state.tr.insertText('E. ', position(view, 'Gibbon')));
  assert.equal(output(editor), essay.replace('Rome', 'Old Rome').replace('Then', 'New Then').replace('Gibbon', 'E. Gibbon'));
}));

test('brackets that would open a link, a definition or a footnote are still escaped', async () => {
  const markdown = 'Target. \\[ref] \\[a](b) \\[^n] \\[x][ref] c\\\\[3]\n\n\\[9]: /not-a-definition\n\nA [link][ref] and a note[^n].\n\n[ref]: /path\n\n[^n]: N\n';
  await edit(markdown, (editor, view) => {
    view.dispatch(view.state.tr.insertText('New ', position(view, 'Target')));
    view.dispatch(view.state.tr.insertText('!', position(view, '/not-a-definition') + '/not-a-definition'.length));
    const saved = output(editor);
    assert.equal(saved, markdown.replace('Target', 'New Target').replace('definition\n', 'definition!\n')
      .replace('\\[a](b)', '[a]\\(b)'));                      // one of the two is escaped, whichever
  });
});

test('footnotes are numbered by their place in the text, and the notes follow that order', () => edit(essay, (editor, view) => {
  for (const [word, note] of [['others', 'Third.'], ['in 476', 'First.'], ['lived on', 'Second.']]) {
    caretAfter(view, word);
    editor.exec('footnote');
    type(view, note);
  }
  assert.deepEqual(shownReferences(view), ['1', '2', '3']);
  assert.deepEqual(shownNotes(view), ['1.First.', '2.Second.', '3.Third.']);
  assert.ok(output(editor).endsWith('\n[^2]: First.\n\n[^3]: Second.\n\n[^1]: Third.\n'));
}));

test('Find reads a note but neither its number nor the toolbar, as the search of all documents does (#700)', () =>
  edit('Plan[^a] 1. today.\n\n[^a]: Costs 1. apart.\n', async (editor, view) => {
    assert.match(shownNotes(view)[0], /^1\./);
    runInContext(await readFile(new URL('doc-find.js', files), 'utf8'), dom.getInternalVMContext());
    const find = dom.window.ShaftFind;
    assert.ok([...view.dom.ownerDocument.querySelectorAll('.shaft-editor-toolbar button')].some(b => b.textContent === '1.'));
    assert.equal(find.search('1.').count, 2);
    assert.equal(find.search('costs 1. apart').count, 1);
    find.search('');
  }));

test('⌥⌘F and the button insert a footnote only where the document can be edited', () => edit(essay, (editor, view) => {
  const shortcut = () => view.dom.dispatchEvent(new KeyboardEvent('keydown',
    { key: 'ƒ', code: 'KeyF', metaKey: true, altKey: true, bubbles: true, cancelable: true }));
  const button = () => container.querySelector('.shaft-editor-toolbar [aria-label="Footnote"]').click();
  caretAfter(view, 'in 476');
  editor.setMode('view');                                     // the caret and the focus stay where they were
  shortcut();
  button();
  press(view, 'ƒ', { code: 'KeyF', metaKey: true, altKey: true });
  assert.equal(editor.exec('footnote'), false);
  assert.equal(output(editor), essay);
  editor.setMode('edit');
  shortcut();
  assert.deepEqual(shownReferences(view), ['1']);
}));

const noted = 'One[^a] two[^b] three[^c].\n\nLast.\n\n[^a]: Alpha.\n\n[^b]: Beta.\n\n[^c]: Gamma.\n';
function removeReference(view, index) {
  const { pos } = footnotes(view.state.doc).references[index];
  view.dispatch(view.state.tr.delete(pos, pos + 1));
}

test('deleting a reference deletes its note and renumbers the rest; undo brings both back', () => edit(noted, (editor, view) => {
  removeReference(view, 0);
  assert.deepEqual(shownReferences(view), ['1', '2']);
  assert.deepEqual(shownNotes(view), ['1.Beta.', '2.Gamma.']);
  assert.equal(output(editor), 'One two[^b] three[^c].\n\nLast.\n\n[^b]: Beta.\n\n[^c]: Gamma.\n');
  editor.exec('undo');
  assert.equal(output(editor), noted);
}));

test('a note shared by two references goes only with the last one', () => {
  const shared = 'One[^a] two[^a] three[^b].\n\n[^a]: Alpha.\n\n[^b]: Beta.\n';
  return edit(shared, (editor, view) => {
    removeReference(view, 0);
    assert.equal(output(editor), shared.replace('One[^a]', 'One'));
    assert.deepEqual(shownNotes(view), ['1.Alpha.', '2.Beta.']);
    removeReference(view, 0);
    assert.equal(output(editor), 'One two three[^b].\n\n[^b]: Beta.\n');
    assert.deepEqual(shownNotes(view), ['1.Beta.']);
  });
});

test('a reference cut and pasted elsewhere keeps its note, in its new order', () => edit(noted, (editor, view) => {
  const { node } = footnotes(view.state.doc).references[0];
  removeReference(view, 0);
  view.dispatch(view.state.tr.insert(position(view, 'Last.') + 'Last.'.length, node));
  assert.deepEqual(shownNotes(view), ['1.Beta.', '2.Gamma.', '3.Alpha.']);
  assert.match(output(editor), /^One two\[\^b\] three\[\^c\]\.\n\nLast\.\[\^a\]\n\n\[\^b\]: Beta\.\n\n\[\^c\]: Gamma\.\n\n\[\^a\]: Alpha\.\n$/);
}));

test('moving text with its references reorders the notes', () => edit(noted, (editor, view) => {
  const { node, pos } = footnotes(view.state.doc).references[0];
  const tr = view.state.tr.delete(pos, pos + 1);
  view.dispatch(tr.insert(tr.mapping.map(position(view, 'Last.') + 'Last.'.length), node));
  assert.deepEqual(shownNotes(view), ['1.Beta.', '2.Gamma.', '3.Alpha.']);
  assert.match(output(editor), /Last\.\[\^a\]\n\n\[\^b\]: Beta\.\n\n\[\^c\]: Gamma\.\n\n\[\^a\]: Alpha\.\n$/);
}));

test('Backspace in an empty note deletes the footnote; at the start of a written one it keeps the note apart', () =>
  edit(essay, (editor, view) => {
    caretAfter(view, 'in 476');
    editor.exec('footnote');
    type(view, 'x');
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, view.state.selection.from - 1)));
    assert.equal(press(view, 'Backspace'), true);
    assert.deepEqual(shownNotes(view), ['1.x']);
    view.dispatch(view.state.tr.delete(view.state.selection.from, view.state.selection.from + 1));
    assert.equal(press(view, 'Backspace'), true);
    assert.deepEqual(shownNotes(view), []);
    assert.equal(output(editor), essay);
    assert.equal(view.state.selection.$from.parent.textContent.startsWith('Rome fell'), true);
  }));

test('an empty note is saved and read back as a footnote', async () => {
  let saved;
  await edit(essay, (editor, view) => {
    caretAfter(view, 'in 476');
    press(view, 'f', { code: 'KeyF', altKey: true, metaKey: true });
    saved = output(editor);
  });
  await edit(saved, (editor, view) => {
    assert.equal(editor.lossless, true);
    assert.deepEqual([shownReferences(view), shownNotes(view)], [['1'], ['1.']]);
  });
});

test('no footnote inside code, a note or the middle of a link', () => edit('Text [a link](/x) end[^1].\n\n```\ncode\n```\n\n[^1]: Note.\n', (editor, view) => {
  for (const word of ['code', 'Note']) {
    caretAfter(view, word);
    assert.equal(editor.exec('footnote'), false);
  }
  assert.equal(editor.isDirty(), false);
  caretAfter(view, 'a li');
  assert.equal(editor.exec('footnote'), true);
  assert.match(output(editor), /^Text \[a link\]\(\/x\)\[\^2\] end\[\^1\]\./);
}));

test('a new label avoids one written as plain text, and unused or repeated notes stay in the file', () => {
  const markdown = 'Text [^7] a[^2] b[^2].\n\n[^2]: Two.\n\n[^9x]: Unused.\n';
  return edit(markdown, (editor, view) => {
    assert.deepEqual(shownReferences(view), ['1', '1']);
    assert.deepEqual(shownNotes(view), ['1.Two.', '[^9x]Unused.']);
    removeReference(view, 0);
    assert.deepEqual(shownNotes(view), ['1.Two.', '[^9x]Unused.']);
    caretAfter(view, 'Text');
    editor.exec('footnote');
    type(view, 'New.');
    assert.equal(output(editor), 'Text[^8] [^7] a b[^2].\n\n[^8]: New.\n\n[^2]: Two.\n\n[^9x]: Unused.\n');
  });
});

test('text pasted with its notes gets labels of its own', () => edit(noted, (editor, view) => {
  let slice = view.state.doc.slice(0, view.state.doc.content.size);
  view.someProp('transformPasted', transform => { slice = transform(slice, view); });
  const pasted = footnotes(view.state.schema.topNodeType.create(null, slice.content));
  assert.equal(pasted.notes.length, 3);
  assert.ok(pasted.notes.every(note => !['a', 'b', 'c'].includes(note.key)));
  assert.deepEqual(pasted.references.map(reference => reference.key), pasted.notes.map(note => note.key));
}));

test('a footnote made in Suggest is sent as suggestions that rebuild the document', () => edit(essay, (editor, view) => {
  caretAfter(view, 'in 476');
  editor.exec('footnote');
  type(view, 'By convention.');
  const { ok, suggestions, error } = editor.getSuggestions();
  assert.equal(ok, true, error);
  const result = suggestions.reduce((text, item) => text.replace(item.old, () => item.new), essay);
  assert.equal(result, essay.replace('in 476', 'in 476[^1]') + '\n[^1]: By convention.\n');
}, { mode: 'suggest' }));

test('a comment’s anchor does not hold the footnote’s number', () => {
  let anchor;
  return edit(noted, (editor, view) => {
    const from = position(view, 'One');
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, from, from + 'One'.length + 1 + ' two'.length)));
    assert.equal(anchor.exact, 'One two');
  }, { onSelection: value => { anchor = value; } });
});

test('the toolbar stays in sight while the document scrolls, but not on paper', async () => {
  const css = await readFile(new URL('doc-editor.css', files), 'utf8');
  assert.match(css, /\.shaft-editor-toolbar\{[^}]*position:sticky;top:0;z-index:5;background:/);
  assert.match(css, /@media print\{\.shaft-editor-toolbar\{display:none\}\}/);
});

// -- footnotes: found in review -------------------------------------------------------------------------------------
function removeReferences(view) {
  const { references } = footnotes(view.state.doc);
  const tr = view.state.tr;
  for (const { pos } of [...references].reverse()) tr.delete(pos, pos + 1);
  view.dispatch(tr);
}
const paste = (view, slice, at = 1) => {
  view.someProp('transformPasted', transform => { slice = transform(slice, view); });
  view.dispatch(view.state.tr.replace(at, at, slice));
};

test('bug: deleting references cut the paragraph after a note that holds another definition', () =>
  edit('A[^x][^y]\n\n[^x]: alpha\n\n    [^y]: beta\n\nNEIGHBOUR\n', (editor, view) => {
    removeReferences(view);
    assert.match(output(editor), /^A\n\nNEIGHBOUR\n$/);
  }));

for (const [name, markdown, left] of [
  ['in a quote', 'A[^x]\n\n> [^x]: KEEP\n', 'A\n\n> [^x]: KEEP\n'],
  ['repeated', 'A[^x]\n\n[^x]: first\n\n[^x]: KEEP\n', 'A\n\n[^x]: KEEP\n'],
]) test(`bug: a definition ${name} was numbered and deleted like the note`, () => edit(markdown, (editor, view) => {
  assert.ok(shownNotes(view).includes('[^x]KEEP'));
  removeReferences(view);
  assert.equal(output(editor), left);
}));

test('bug: undo and Discard deleted a note that had no reference before the paste', async () => {
  const markdown = 'Body\n\n[^x]: KEEP\n';
  for (const back of [editor => editor.exec('undo'), editor => editor.discardChanges()]) {
    await edit(markdown, (editor, view) => {
      view.dispatch(view.state.tr.insert(5, view.state.schema.nodes.footnote_reference.create({ label: 'x' })));
      assert.deepEqual(shownNotes(view), ['1.KEEP']);
      back(editor);
      assert.equal(output(editor), markdown);
      assert.equal(editor.isDirty(), false);
    }, { mode: 'suggest' });
  }
});

test('bug: undo and Discard put the notes in another order than the file', async () => {
  const markdown = 'A[^a][^b]\n\n[^b]: B\n\n[^a]: A\n';
  for (const back of [editor => editor.exec('undo'), editor => editor.discardChanges()]) {
    await edit(markdown, (editor, view) => {
      removeReference(view, 0);
      back(editor);
      assert.equal(output(editor), markdown);
      assert.equal(editor.isDirty(), false);
      editor.exec('redo');
      assert.ok(footnotes(view.state.doc).notes.length <= 2);
    }, { mode: 'suggest' });
  }
});

test('bug: two pasted notes ended up with one label', () => {
  let slice;
  return edit('A[^1][^2]\n\n[^1]: first\n\n[^2]: second\n', (_, view) => { slice = view.state.doc.slice(0, view.state.doc.content.size).toJSON(); })
    .then(() => edit('B[^1]\n\n[^1]: other\n', async (editor, view) => {
      const { Slice } = await import('@milkdown/kit/prose/model');
      paste(view, Slice.fromJSON(view.state.schema, slice), 0);
      assert.equal(new Set(footnotes(view.state.doc).notes.map(note => note.key)).size, 3);
      assert.deepEqual(shownReferences(view), ['1', '2', '3']);
    }));
});

test('bug: a deleted note came back in another document', async () => {
  let reference;
  await edit('A[^1]\n\n[^1]: second\n', (_, view) => { reference = footnotes(view.state.doc).references[0].node.toJSON(); removeReference(view, 0); });
  await edit('A\n', (editor, view) => {
    view.dispatch(view.state.tr.insert(2, view.state.schema.nodeFromJSON(reference)));
    assert.doesNotMatch(output(editor), /second/);
  });
});

test('a reload of the same document still pastes a cut reference with its note', async () => {
  let kept, reference;
  await edit(noted, (editor, view) => {
    reference = footnotes(view.state.doc).references[0].node.toJSON();
    removeReference(view, 0);
    kept = editor.removedNotes;
  });
  await edit('One\n', (editor, view) => {
    view.dispatch(view.state.tr.insert(4, view.state.schema.nodeFromJSON(reference)));
    assert.equal(output(editor), 'One[^a]\n\n[^a]: Alpha.\n');
  }, { removedNotes: kept });
});

test('bug: a reload moved the caret to the other side of a reference', async () => {
  const markdown = 'A[^x]B\n\n[^x]: X\n';
  for (const at of [2, 3]) {
    let caret;
    await edit(markdown, (editor, view) => {
      view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, at)));
      caret = editor.caret();
    });
    await edit(markdown, (editor, view) => {
      editor.placeCaret(caret);
      assert.equal(view.state.selection.head, at);
    });
  }
});

test('bug: two new notes shared a label after a very large one', () => edit('A[^999999999]\n\n[^999999999]: Big\n', (editor, view) => {
  for (let i = 0; i < 2; i++) { caretAfter(view, 'A'); editor.exec('footnote'); }
  assert.equal(new Set(footnotes(view.state.doc).notes.map(note => note.key)).size, 3);
}));

test('bug: a bibliography line [3]: got a backslash when it was edited', async () => {
  await edit('[3]: Gibbon, Decline and Fall\n', (editor, view) => {
    caretAfter(view, 'Fall');
    type(view, '!');
    assert.equal(output(editor), '[3]: Gibbon, Decline and Fall!\n');
  });
  await edit('\\[3]: Gibbon\n\n\\[^3]: some words\n', (editor, view) => {      // these two would vanish as definitions
    caretAfter(view, 'words');
    type(view, '!');
    caretAfter(view, 'Gibbon');
    type(view, '!');
    assert.equal(output(editor), '\\[3]: Gibbon!\n\n\\[^3]: some words!\n');
  });
});

test('bug: a note referred to only in a deleted note was left behind', () => edit('A[^x]\n\n[^x]: first[^y]\n\n[^y]: second\n', (editor, view) => {
  removeReference(view, 0);
  assert.equal(output(editor), 'A\n');
  editor.exec('undo');
  assert.equal(output(editor), 'A[^x]\n\n[^x]: first[^y]\n\n[^y]: second\n');
}));

test('bug: the line being typed went out of sight when the page got shorter ("Saved" on a phone)', () => edit(noted, (editor, view) => {
  const height = window.innerHeight, seen = [];
  const dispatch = view.dispatch;
  view.dispatch = tr => { if (tr.scrolledIntoView) seen.push(tr); };
  view.hasFocus = () => true;
  let bottom = 600;
  view.coordsAtPos = () => ({ bottom });
  const resize = to => { window.innerHeight = to; window.dispatchEvent(new Event('resize')); };
  try {
    resize(700);
    seen.length = 0;
    resize(650);                                             // still in sight
    assert.equal(seen.length, 0);
    resize(550);
    assert.equal(seen.length, 1);
    bottom = 900;                                            // scrolled away from it before: the page is left alone
    resize(500);
    assert.equal(seen.length, 1);
  } finally {
    delete view.coordsAtPos;
    delete view.hasFocus;
    view.dispatch = dispatch;
    window.innerHeight = height;
  }
}));

test("bug: the toolbar covered a table's own button when the table was at the top of the window", async () => {
  const css = await readFile(new URL('doc-editor.css', files), 'utf8');
  const rule = css.match(/\.shaft-editor \.shaft-table-tools\s*\{([^}]*)\}/)[1];
  assert.match(rule, /position:\s*sticky/);
  assert.match(rule, /top:\s*calc\(var\(--shaft-editor-bar/);
  await edit(plainTable, (_, view) => {
    const block = view.dom.querySelector('.shaft-table-block');
    assert.equal(block.firstElementChild.className, 'shaft-table-tools');      // sticky holds only from its place on down
  });
});

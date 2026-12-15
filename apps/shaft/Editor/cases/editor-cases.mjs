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

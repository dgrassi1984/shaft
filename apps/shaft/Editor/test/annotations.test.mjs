import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { test } from 'node:test';

const deps = ['@milkdown/kit', 'jsdom'].map(name => new URL('../node_modules/' + name + '/package.json', import.meta.url));
if (deps.some(url => !existsSync(url))) {
  test('comment placement', { skip: 'run npm ci in apps/shaft/Editor first' }, () => {});
} else {
  const { JSDOM } = await import('jsdom');
  const { window } = new JSDOM('<main></main>', { pretendToBeVisual: true });
  for (const name of ['window', 'document', 'navigator', 'Node', 'HTMLElement', 'Element', 'DOMParser',
    'MutationObserver', 'getComputedStyle', 'Text', 'DocumentFragment', 'KeyboardEvent', 'InputEvent',
    'CustomEvent', 'Event', 'addEventListener', 'removeEventListener', 'dispatchEvent',
    'requestAnimationFrame', 'cancelAnimationFrame']) {
    const value = name === 'window' ? window : window[name];
    Object.defineProperty(globalThis, name, { configurable: true, value: [
      'getComputedStyle', 'addEventListener', 'removeEventListener', 'dispatchEvent',
      'requestAnimationFrame', 'cancelAnimationFrame',
    ].includes(name) ? value.bind(window) : value });
  }
  window.Range.prototype.getBoundingClientRect = () => new window.DOMRect();
  window.Range.prototype.getClientRects = () => [];

  const { create } = await import('../src/editor.js');
  const { decorations, placedOccurrence, selectionAnchor } = await import('../src/annotations.js');
  const { Schema } = await import('@milkdown/kit/prose/model');
  const container = document.querySelector('main');

  const cases = JSON.parse(readFileSync(new URL('../cases/comment-place.json', import.meta.url), 'utf8'));
  const schema = new Schema({ nodes: {
    doc: { content: 'paragraph' },
    paragraph: { content: 'inline*' },
    text: { group: 'inline' },
    image: { inline: true, group: 'inline', atom: true, attrs: { alt: {} } },
  } });
  for (const { name, text, place, want, sure } of cases) {
    test('shared comment place: ' + name, () => {
      // One text node keeps the fixture's whitespace and starts at ProseMirror position 1.
      const doc = schema.node('doc', null, [schema.node('paragraph', null, text ? schema.text(text) : null)]);
      const threads = [{ id: 'example', ...place }];
      const marks = decorations(doc, doc, null, { threads }, 'view').find();
      assert.deepEqual(marks.map(({ from, to }) => [from - 1, to - 1]), want ? [want] : []);
      assert.equal(placedOccurrence(text, place)?.sure ?? null, sure);
    });
  }

  test('an image label places the comment on the first of two matching passages', async () => {
    const tail = 'r'.repeat(35);
    const markdown = `left ![cat](url) red fox ${tail}\n\nother left 🖼 cat red  fox ${tail}`;
    const shown = `\nleft 🖼 cat red fox ${tail}\nother left 🖼 cat red  fox ${tail}`;
    const editor = await create(container, { markdown, mode: 'view' });
    try {
      const start = shown.indexOf('red fox');
      for (const prefix of [shown.slice(1, start), shown.slice(0, start)]) {
        editor.setAnnotations({ threads: [{
          id: 'example', exact: 'red fox', prefix, suffix: ' ' + 'r'.repeat(31), start,
        }] });
        const marks = [...container.querySelectorAll('[data-shaft-threads]')];
        assert.deepEqual(marks.map(mark => mark.textContent), ['red fox']);
        assert.equal(marks[0].closest('p'), container.querySelector('p'));
        // Both fit but for the white space, which the editor can draw otherwise: the right one, as approximate
        assert.ok(marks[0].classList.contains('shaft-thread-loose'));
      }
      editor.setAnnotations({ threads: [{
        id: 'only', exact: 'red fox', prefix: '\nleft 🖼 cat ', suffix: ' ' + 'r'.repeat(31), start: 0,
      }] });
      assert.equal(container.querySelector('[data-shaft-threads]').closest('p'), container.querySelector('p'));
    } finally { await editor.destroy(); }
    const one = await create(container, { markdown: `left ![cat](url) red fox\n\nother left cat red fox`, mode: 'view' });
    try {
      one.setAnnotations({ threads: [{ id: 'one', exact: 'red fox', prefix: 'left 🖼 cat ', suffix: '', start: 12 }] });
      const [mark] = one && [...container.querySelectorAll('.shaft-thread')];
      assert.equal(mark.closest('p'), container.querySelector('p'));
    } finally { await one.destroy(); }
  });

  test('comments cover a whole image when the passage includes any of its label', async () => {
    const markdown = 'left ![ ](url "title") right';
    const shown = '\nleft 🖼 image right';
    const clicks = [];
    const editor = await create(container, { markdown, mode: 'view', onThreads: ids => clicks.push(ids) });
    try {
      editor.setAnnotations({ threads: [
        { id: 'after', exact: 'right', prefix: 'left 🖼 image ', start: shown.indexOf('right') },
        { id: 'across', exact: 'left 🖼 image', suffix: ' right', start: 1 },
        { id: 'part', exact: 'age', prefix: 'left 🖼 im', suffix: ' right', start: shown.indexOf('age') },
      ] });
      const marks = [...container.querySelectorAll('.shaft-thread')];
      assert.deepEqual(marks.map(mark => mark.textContent), ['left ', '🖼 image', 'right']);
      const image = container.querySelector('.shaft-image');
      assert.equal(marks[1], image);
      image.click();
      assert.deepEqual(clicks, [['across', 'part']]);
    } finally { await editor.destroy(); }
  });

  test('a selection across or ending at an image includes its full label', () => {
    const doc = schema.node('doc', null, [schema.node('paragraph', null, [
      schema.text('left '), schema.node('image', { alt: 'cat' }), schema.text(' right'),
    ])]);
    assert.deepEqual(selectionAnchor(doc, { from: 4, to: 10, empty: false }), {
      exact: 't 🖼 cat ri', prefix: 'lef', suffix: 'ght',
    });
    assert.deepEqual(selectionAnchor(doc, { from: 6, to: 7, empty: false }), {
      exact: '🖼 cat', prefix: 'left ', suffix: ' right',
    });
  });

  test('a rewritten place matches whitespace across blocks and a loose place can be clicked and revealed', async () => {
    const markdown = 'First (draft)\n\nbudget stop.\n\nSecond (draft)\n\nbudget end.\n\nThe nearby paragraph.';
    const clicks = [];
    const editor = await create(container, { markdown, mode: 'view', onThreads: ids => clicks.push(ids) });
    try {
      editor.setAnnotations({ threads: [
        { id: 'rewritten', exact: '(draft) budget', prefix: '  Second ', suffix: ' end.  ', start: 0, loose: false },
        { id: 'removed', exact: 'Old\nThe nearby paragraph.', start: 0, loose: true },
        { id: 'missing', exact: 'No matching text', start: 0, loose: true },
      ] });
      const marks = [...container.querySelectorAll('.shaft-thread')];
      assert.deepEqual(marks.map(mark => mark.textContent), ['(draft)', 'budget']);
      assert.deepEqual(marks.map(mark => mark.closest('p').textContent), ['Second (draft)', 'budget end.']);

      const loose = [...container.querySelectorAll('.shaft-thread-loose')];
      assert.equal(loose.length, 1);
      assert.equal(loose[0].textContent, 'The nearby paragraph.');
      loose[0].click();
      assert.deepEqual(clicks, [['removed']]);
      let revealed = false;
      loose[0].scrollIntoView = () => { revealed = true; };
      loose[0].animate = () => assert.fail('a loose mark gained a highlight');
      editor.reveal('removed');
      assert.equal(revealed, true);
      assert.equal(editor.getMarkdown().markdown, markdown);
    } finally { await editor.destroy(); }
  });

  test('a same place without fitting context marks the nearest occurrence as loose', async () => {
    const editor = await create(container, { markdown: 'First copy.\n\nSecond copy.', mode: 'view' });
    try {
      editor.setAnnotations({ threads: [
        { id: 'same', exact: 'copy', prefix: 'Old ', suffix: '!', start: 19, loose: false },
      ] });
      const marks = [...container.querySelectorAll('.shaft-thread-loose')];
      assert.equal(marks.length, 1);
      assert.equal(marks[0].closest('p').textContent, 'Second copy.');
      marks[0].scrollIntoView = () => {};
      marks[0].animate = () => assert.fail('a place only the editor finds approximate was pointed at as certain');
      editor.reveal('same');
    } finally { await editor.destroy(); }
  });
  test('equally contextual passages use the nearest start', async () => {
    for (const [exact, shown] of [['copy', 'copy'], ['co py', 'co  py']]) {
      const paragraph = `A ${shown}.`;
      const editor = await create(container, { markdown: `${paragraph}\n\n${paragraph}`, mode: 'view' });
      try {
        for (const [prefix, suffix] of [['A ', '.'], ['', '']]) {
          editor.setAnnotations({ threads: [
            { id: 'same', exact, prefix, suffix, start: paragraph.length + 3 },
          ] });
          const marks = [...container.querySelectorAll('.shaft-thread-loose')];
          assert.equal(marks.length, 1);
          assert.equal(marks[0].closest('p'), container.querySelectorAll('p')[1]);
        }
      } finally { await editor.destroy(); }
    }
  });

  test('literal and whitespace-tolerant placements can overlap', async () => {
    for (const [markdown, exact, start] of [['aaaa', 'aaa', 1], ['a  a  a', 'a a', 3]]) {
      const editor = await create(container, { markdown, mode: 'view' });
      try {
        editor.setAnnotations({ threads: [{ id: 'same', exact, start }] });
        const mark = container.querySelector('.shaft-thread-loose');
        assert.ok(mark);
        const before = document.createRange();
        before.setStart(mark.closest('p'), 0);
        before.setEndBefore(mark);
        assert.equal(before.toString(), markdown.slice(0, start));
      } finally { await editor.destroy(); }
    }
  });

  test('the longest line can match tolerantly and blank places do not mark text', async () => {
    const markdown = 'First item second item';
    const editor = await create(container, { markdown, mode: 'view' });
    try {
      editor.setAnnotations({ threads: [
        { id: 'removed', exact: 'Old header\nFirst item  second item', start: 0, loose: true },
        { id: 'blank', exact: ' ', start: 0 },
        { id: 'empty', exact: '', start: 0 },
      ] });
      const marks = [...container.querySelectorAll('[data-shaft-threads]')];
      assert.deepEqual(marks.map(mark => mark.textContent), [markdown]);
      assert.deepEqual(JSON.parse(marks[0].dataset.shaftThreads), ['removed']);
    } finally { await editor.destroy(); }
  });
}

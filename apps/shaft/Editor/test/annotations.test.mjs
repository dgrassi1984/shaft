import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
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
  const container = document.querySelector('main');

  test('a rewritten place matches whitespace across blocks and a loose place can be clicked and revealed', async () => {
    const markdown = 'First (draft)\n\nbudget stop.\n\nSecond (draft)\n\nbudget end.\n\nThe nearby paragraph.';
    const clicks = [];
    const editor = await create(container, { markdown, mode: 'view', onThreads: ids => clicks.push(ids) });
    try {
      editor.setAnnotations({ threads: [
        { id: 'rewritten', exact: '(draft) budget', prefix: 'Second ', suffix: ' end.', start: 0, loose: false },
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

  test('a new place picks the equal occurrence nearest its start when context changed', async () => {
    const editor = await create(container, { markdown: 'First copy.\n\nSecond copy.', mode: 'view' });
    try {
      editor.setAnnotations({ threads: [
        { id: 'same', exact: 'copy', prefix: 'Old ', suffix: '!', start: 19, loose: false },
      ] });
      const marks = [...container.querySelectorAll('.shaft-thread')];
      assert.equal(marks.length, 1);
      assert.equal(marks[0].closest('p').textContent, 'Second copy.');
    } finally { await editor.destroy(); }
  });
}

import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInContext } from 'node:vm';

if (!existsSync(new URL('../node_modules/jsdom/package.json', import.meta.url))) {
  test('find tests', { skip: 'run `npm ci` in apps/shaft/Editor first: jsdom is not installed' }, () => {});
} else {
  const { JSDOM } = await import('jsdom');
  const script = readFileSync(new URL('../src/find.js', import.meta.url), 'utf8');

  function setup(t, html) {
    const dom = new JSDOM(html, { runScripts: 'outside-only', pretendToBeVisual: true });
    t.after(() => dom.window.close());
    const install = () => runInContext(script, dom.getInternalVMContext());
    install();
    const { window } = dom;
    return { window, document: window.document, find: window.ShaftFind, install };
  }

  test('search is case-insensitive and literal, and treats NBSP as space', t => {
    const { find } = setup(t, '<p>A+B&nbsp;C a+b c aab c</p>');
    assert.deepEqual({ ...find.search('a+b c') }, { count: 2, index: 0 });
    assert.deepEqual(Array.from(find._matches()), ['A+B\u00a0C', 'a+b c']);
    assert.deepEqual({ ...find.search('A+B\u00a0C') }, { count: 2, index: 0 });
  });

  test('matches span inline nodes and stop at block and BR boundaries', t => {
    const { find } = setup(t, '<p>ab<strong>cd</strong></p><p>ab</p><p>cd</p>' +
      '<p>ab<br>cd</p><p>ab<span style="display:block">cd</span></p>');
    assert.deepEqual({ ...find.search('bc') }, { count: 1, index: 0 });
    assert.deepEqual(Array.from(find._matches()), ['bc']);
  });

  test('next and previous wrap, and an empty query clears state', t => {
    const { find } = setup(t, '<p>one one</p>');
    find.search('one');
    assert.deepEqual({ ...find.previous() }, { count: 2, index: 1 });
    assert.deepEqual({ ...find.next() }, { count: 2, index: 0 });
    assert.deepEqual({ ...find.search('') }, { count: 0, index: -1 });
    assert.deepEqual({ ...find.state() }, { query: '', count: 0, index: -1 });
  });

  test('near picks the closest occurrence within matching folded context', t => {
    const { document, find } = setup(t, '<p>plan WORD&nbsp;done</p><p>word</p>' +
      '<p>word</p><p>PLAN <strong>word</strong>   done</p>');
    const near = { before: 'plan ', after: ' done', occurrence: 2 };
    assert.deepEqual({ ...find.search('word', near) }, { count: 4, index: 3 });
    document.body.insertAdjacentHTML('afterbegin', '<p>word</p>');
    assert.deepEqual({ ...find.refresh() }, { count: 5, index: 4 });
    assert.deepEqual({ ...find.next() }, { count: 5, index: 0 });
    assert.deepEqual({ ...find.previous() }, { count: 5, index: 4 });
  });

  test('near falls back to the occurrence when context is missing and clamps to the available matches', t => {
    const { find } = setup(t, '<p>one One ONE</p>');
    const near = { before: 'gone ', after: '', occurrence: 1 };
    assert.deepEqual({ ...find.search('one', near) }, { count: 3, index: 1 });
    assert.deepEqual({ ...find.search('one', { ...near, occurrence: 99 }) }, { count: 3, index: 2 });
    assert.deepEqual({ ...find.search('one', { ...near, occurrence: -1 }) }, { count: 3, index: 0 });
    assert.deepEqual({ ...find.search('oné', near) }, { count: 0, index: -1 });
    assert.deepEqual({ ...find.search('one') }, { count: 3, index: 0 });
  });

  test('a passage around a note number or in a code block is the one the server found (#700)', t => {
    const { find } = setup(t, '<p>Alpha plan<sup class="shaft-footnote-reference">1</sup> today.</p>' +
      '<p>The plan today stands.</p><pre><code>call foo\nbar()\ncall foo bar()</code></pre>');
    assert.deepEqual({ ...find.search('plan today', { before: 'Alpha ', after: '.', occurrence: 0 }) },
      { count: 2, index: 0 });
    assert.deepEqual({ ...find.search('foo bar', { before: 'call ', after: '()', occurrence: 0 }) },
      { count: 1, index: 0 });
  });

  test('excluded subtrees contribute no matches', t => {
    const { find } = setup(t, '<main><p>word</p><script>word</script><style>/* word */</style>' +
      '<noscript>word</noscript><template>word</template><svg><style>/* word */</style></svg>' +
      '<div hidden><span>word</span></div><div aria-hidden="true">word</div>' +
      '<div data-find-skip><p>word</p></div></main>');
    assert.deepEqual({ ...find.search('word') }, { count: 1, index: 0 });
  });

  test('refresh follows the old match location and clamps after removal', t => {
    const { document, find } = setup(t, '<p>word</p><p>WORD</p>');
    find.search('word');
    find.next();
    document.body.insertAdjacentHTML('afterbegin', '<p>word</p>');
    assert.deepEqual({ ...find.refresh() }, { count: 3, index: 2 });
    document.body.lastElementChild.remove();
    assert.deepEqual({ ...find.refresh() }, { count: 2, index: 1 });
  });

  test('the debounced observer refreshes and posts only after mutations', { timeout: 2000 }, async t => {
    const { window, document, find } = setup(t, '<p>word</p>');
    const messages = [];
    let posted;
    const firstPost = new Promise(resolve => { posted = resolve; });
    window.webkit = { messageHandlers: { shaftFind: {
      postMessage(state) {
        messages.push({ ...state });
        posted();
      },
    } } };
    find.search('word');
    find.next();
    find.previous();
    assert.equal(messages.length, 0);
    document.querySelector('p').firstChild.appendData(' word');
    document.body.insertAdjacentHTML('beforeend', '<p>word</p>');
    await firstPost;
    assert.deepEqual(messages, [{ count: 3, index: 0 }]);
    assert.deepEqual({ ...find.state() }, { query: 'word', count: 3, index: 0 });
    find.clear();
    document.body.append(' word');
    await new Promise(resolve => window.setTimeout(resolve, 200));
    assert.equal(messages.length, 1);
  });

  test('the observer also refreshes without a native bridge', async t => {
    const { window, document, find } = setup(t, '<p>word</p>');
    find.search('word');
    document.querySelector('p').firstChild.appendData(' word');
    // Let the mutation callback queue its debounce timer before queuing our check.
    await Promise.resolve();
    await new Promise(resolve => window.setTimeout(resolve, 200));
    assert.deepEqual({ ...find.state() }, { query: 'word', count: 2, index: 0 });
  });

  test('a second install preserves the API object and current search', t => {
    const { window, find, install } = setup(t, '<p>word word</p>');
    find.search('word');
    find.next();
    install();
    assert.equal(window.ShaftFind, find);
    assert.deepEqual({ ...find.state() }, { query: 'word', count: 2, index: 1 });
  });

  test('lowercase expansions preserve range offsets', t => {
    const { find } = setup(t, '<p>İ <strong>Alpha</strong> İALPHA</p>');
    assert.deepEqual({ ...find.search('alpha') }, { count: 2, index: 0 });
    assert.deepEqual(Array.from(find._matches()), ['Alpha', 'ALPHA']);
    assert.deepEqual({ ...find.search('i\u0307') }, { count: 2, index: 0 });
    assert.deepEqual(Array.from(find._matches()), ['İ', 'İ']);
  });

  test('search chooses a match at or below the viewport top and scrolls only clipped matches', t => {
    const { window, document, find } = setup(t, '<p>word</p><p>word</p><p>word</p>');
    const tops = [-20, 20, window.innerHeight + 20];
    const paragraphs = Array.from(document.querySelectorAll('p'));
    const scrolled = [];
    window.Range.prototype.getBoundingClientRect = function () {
      return new window.DOMRect(0, tops[paragraphs.indexOf(this.startContainer.parentElement)], 20, 10);
    };
    paragraphs.forEach(p => {
      p.scrollIntoView = ({ block }) => scrolled.push([paragraphs.indexOf(p), block]);
    });
    assert.deepEqual({ ...find.search('word') }, { count: 3, index: 1 });
    assert.deepEqual(scrolled, []);
    assert.deepEqual({ ...find.next() }, { count: 3, index: 2 });
    assert.deepEqual(scrolled, [[2, 'center']]);
  });

  // Review finding: a line break or a run of spaces in the source shows as one space, and "alpha beta" missed it.
  test('a run of white space in the page matches one space in the query', t => {
    const { find } = setup(t, '<p>alpha\n   beta</p><p>alpha beta</p>');
    assert.deepEqual({ ...find.search('alpha beta') }, { count: 2, index: 0 });
    assert.deepEqual(Array.from(find._matches()), ['alpha\n   beta', 'alpha beta']);
  });

  // Review finding: hiding a match (an attribute change) left the count stale.
  test('a match hidden after the search drops out once the page settles', async t => {
    const { document, find } = setup(t, '<p>word</p><p id="b">word</p>');
    assert.deepEqual({ ...find.search('word') }, { count: 2, index: 0 });
    document.getElementById('b').setAttribute('hidden', '');
    await new Promise(resolve => setTimeout(resolve, 300));
    assert.deepEqual({ ...find.state() }, { query: 'word', count: 1, index: 0 });
  });

  // Review finding: a match deep in a block taller than the window stayed off screen after its block was scrolled to.
  test('a match still outside the window after its block scrolls is brought to the middle', t => {
    const { window, document, find } = setup(t, '<p>word</p>');
    const scrolled = [];
    window.Range.prototype.getBoundingClientRect = () => new window.DOMRect(0, window.innerHeight + 500, 20, 10);
    document.querySelector('p').scrollIntoView = () => {};
    window.scrollBy = (x, y) => scrolled.push(y);
    find.search('word');
    assert.deepEqual(scrolled, [500 + window.innerHeight / 2]);
  });
}

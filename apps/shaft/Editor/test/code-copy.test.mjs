import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInContext } from 'node:vm';

if (!existsSync(new URL('../node_modules/jsdom/package.json', import.meta.url))) {
  test('code copy tests', { skip: 'run `npm ci` in apps/shaft/Editor first: jsdom is not installed' }, () => {});
} else {
  const { JSDOM } = await import('jsdom');
  const script = readFileSync(new URL('../src/code-copy.js', import.meta.url), 'utf8');

  function setup(t, html) {
    const dom = new JSDOM(html, { runScripts: 'outside-only', pretendToBeVisual: true });
    const { window } = dom;
    const { document } = window;
    const observers = [];
    window.MutationObserver = class extends window.MutationObserver {
      constructor(callback) {
        super(callback);
        observers.push(this);
      }
    };
    t.after(() => {
      observers.forEach(observer => observer.disconnect());
      window.close();
    });
    let shadow;
    const attachShadow = window.Element.prototype.attachShadow;
    window.Element.prototype.attachShadow = function (options) {
      shadow = attachShadow.call(this, options);
      return shadow;
    };
    window.HTMLPreElement.prototype.getBoundingClientRect = () => new window.DOMRect(10, 10, 300, 100);
    Object.defineProperty(window.HTMLPreElement.prototype, 'isContentEditable', {
      get() { return !!this.closest('[contenteditable]'); },
    });
    const original = document.body.innerHTML;
    runInContext(script, dom.getInternalVMContext());
    const frame = () => new Promise(resolve => window.requestAnimationFrame(resolve));
    return { window, document, original, shadow, frame, text: window.ShaftCodeCopy.text };
  }

  test('reads text and inline code verbatim, including CRLF already in a text node', t => {
    const { document, text } = setup(t, '<pre>plain</pre><pre><code>\t  one&nbsp;two  <br>  end  </code></pre>');
    const [plain, code] = document.querySelectorAll('pre');
    assert.equal(text(plain), 'plain');
    assert.equal(text(code), '\t  one\u00a0two  \n  end  ');
    plain.textContent = 'line 1\r\nline 2\r\nline 3';
    assert.equal(text(plain), 'line 1\r\nline 2\r\nline 3');
  });

  test('keeps empty block lines and does not double a line ending inside a block', t => {
    const { document, text } = setup(t, '<pre><div>a</div><div></div><div>b\n</div>' +
      '<span style="display:block">c</span><span style="display:block"></span>' +
      '<span style="display:block">d</span></pre>');
    assert.equal(text(document.querySelector('pre')), 'a\n\nb\nc\n\nd');
  });

  test('a line drawn as a block with its newline kept after it is one line, an empty one too', t => {
    const { document, text } = setup(t, '<pre><code style="display:grid"><span style="display:block">a</span>\n' +
      '<span style="display:block"></span>\n<span style="display:block">  b</span>\n</code></pre>');
    assert.equal(text(document.querySelector('pre')), 'a\n\n  b');
  });

  test('skips indentation between grid and flex children', t => {
    const lines = '<span style="display:block">a</span>\n  ' +
      '<span style="display:block"></span>\n  <span style="display:block">  b</span>';
    const { document, text } = setup(t, `<pre><code style="display:grid">${lines}</code></pre>` +
      `<pre style="display:flex">${lines}</pre>`);
    const [grid, flex] = document.querySelectorAll('pre');
    assert.equal(text(grid), 'a\n\n  b');
    assert.equal(text(flex), 'a\n\n  b');
  });

  test('skips indentation between table rows and cells', t => {
    const { document, text } = setup(t, '<pre><table>\n  <tbody>\n    <tr>\n      <td>one</td>\n    </tr>\n' +
      '    <tr>\n      <td>  two</td>\n    </tr>\n  </tbody>\n</table></pre>');
    assert.equal(text(document.querySelector('pre')), 'one\n  two');
  });

  test('preserves whitespace in a table cell and between inline tokens', t => {
    const { document, text } = setup(t, '<pre><table><tr><td>  </td>' +
      '<td><span>a</span> \t <span>b</span></td></tr></table></pre>');
    assert.equal(text(document.querySelector('pre')), '  a \t b');
  });

  test('skips hidden and collapsed text and breaks but copies visible descendants', t => {
    const { document, text } = setup(t, '<pre>a<span style="visibility:hidden">hidden<br>' +
      '<span style="visibility:visible">b<br>c</span></span>' +
      '<span style="visibility:collapse">collapsed<br></span>d</pre>');
    assert.equal(text(document.querySelector('pre')), 'ab\ncd');
  });

  test('separates flex, grid, list-item and table-row lines', t => {
    const { document, text } = setup(t, '<pre><span style="display:flex">a</span>' +
      '<span style="display:grid">b</span><span style="display:list-item">c</span>' +
      '<span style="display:table-row">d</span></pre>');
    assert.equal(text(document.querySelector('pre')), 'a\nb\nc\nd');
  });

  test('drops exactly one terminal newline and ignores the ProseMirror trailing break', t => {
    const { document, text } = setup(t, '<pre>code\n\n<br class="ProseMirror-trailingBreak"></pre>');
    assert.equal(text(document.querySelector('pre')), 'code\n');
  });

  test('drops hljs line-number cells and keeps Prism code and standalone digits', t => {
    const { document, text } = setup(t, '<pre><table><tbody><tr><td class="hljs-ln-numbers">1</td>' +
      '<td>one</td></tr><tr><td class="hljs-ln-numbers">2</td><td>two</td></tr></tbody></table></pre>' +
      '<pre class="line-numbers"><code>42<span class="line-numbers-rows"><span></span></span></code></pre>' +
      '<pre>123</pre><pre><span class="gutter">1: .| </span><span class="gutter">code</span></pre>');
    const [hljs, prism, digits, gutter] = document.querySelectorAll('pre');
    assert.equal(text(hljs), 'one\ntwo');
    assert.equal(text(prism), '42');
    assert.equal(text(digits), '123');
    assert.equal(text(gutter), 'code');
  });

  test('skips hidden, unselectable and control subtrees', t => {
    const { document, text } = setup(t, '<pre><span aria-hidden="true">1</span>' +
      '<span style="user-select:none">2</span><span hidden>3</span><span style="display:none">4</span>' +
      '<script>5</script><style>6</style><template>7</template><button>8</button><select><option>9</option></select>' +
      '<span class="ProseMirror-widget">10</span>code</pre>' +
      '<pre style="user-select:none"><span style="user-select:none">42</span></pre>');
    const [excluded, unselectable] = document.querySelectorAll('pre');
    assert.equal(text(excluded), 'code');
    assert.equal(text(unselectable), '42');
  });

  test('keeps the overlay in a closed shadow root outside the body', async t => {
    const { document, original, shadow, frame } = setup(t, '<pre>code</pre>');
    await frame();
    assert.equal(shadow.host.parentNode, document.documentElement);
    assert.equal(shadow.host.shadowRoot, null);
    assert.ok(shadow.host.hasAttribute('data-find-skip'));
    assert.equal(document.body.innerHTML, original);
    assert.equal(shadow.querySelector('button').getAttribute('aria-label'), 'Copy code');
    assert.equal(shadow.textContent, '');
  });

  test('excludes editable, nested, empty and line-number blocks', async t => {
    const { document, shadow, frame } = setup(t, '<div contenteditable><pre>editable</pre></div>' +
      '<pre></pre><div class="line-number"><pre>1\n2</pre></div>' +
      '<table><tr><td class="linenos"><pre>1\n2</pre></td></tr></table>' +
      '<pre class="line-numbers">42</pre><pre>outer</pre>');
    const nested = document.createElement('pre');
    nested.textContent = 'inner';
    document.body.lastElementChild.append(nested);
    await frame();
    assert.equal(shadow.querySelectorAll('button').length, 2);
  });

  test('adds buttons for new blocks and restores the host after it is removed', async t => {
    const { document, shadow, frame } = setup(t, '<pre>one</pre>');
    await frame();
    document.body.insertAdjacentHTML('beforeend', '<pre>two</pre>');
    shadow.host.remove();

    const deadline = Date.now() + 1000;
    while (shadow.querySelectorAll('button').length !== 2 && Date.now() < deadline) await frame();
    assert.equal(shadow.querySelectorAll('button').length, 2);
    assert.equal(shadow.host.parentNode, document.documentElement);
  });

  test('places relative to the host, moves left of a corner control and hides behind a header', async t => {
    const { window, document, shadow, frame } = setup(t, '<pre>code<button></button></pre><header></header>');
    const pre = document.querySelector('pre');
    const control = pre.querySelector('button');
    const header = document.querySelector('header');
    shadow.host.getBoundingClientRect = () => new window.DOMRect(5, 3, 0, 0);
    control.getBoundingClientRect = () => new window.DOMRect(275, 12, 31, 32);
    header.getBoundingClientRect = () => new window.DOMRect(0, 0, 400, 40);
    let front = control;
    document.elementsFromPoint = x => [shadow.host, ...(x >= 275 ? [front] : []), pre];
    await frame();
    const button = shadow.querySelector('button');
    assert.equal(button.style.left, '236px');
    assert.equal(button.style.top, '13px');

    front = header;
    window.dispatchEvent(new window.Event('scroll'));
    await frame();
    assert.equal(button.hidden, true);
  });

  test('consumes copy gestures at window capture and rejects an untrusted click', async t => {
    const { window, shadow, frame } = setup(t, '<pre>code</pre>');
    let copies = 0;
    let received = 0;
    window.webkit = { messageHandlers: { shaftCodeCopy: {
      postMessage() { copies++; return true; },
    } } };
    for (const type of ['click', 'mousedown', 'keydown']) {
      window.addEventListener(type, () => { received++; }, true);
    }
    await frame();
    const button = shadow.querySelector('button');
    button.focus();
    button.click();
    const mousedown = new window.MouseEvent('mousedown', { composed: true, cancelable: true });
    button.dispatchEvent(mousedown);
    const enter = new window.KeyboardEvent('keydown', { key: 'Enter', composed: true, cancelable: true });
    button.dispatchEvent(enter);
    assert.equal(copies, 0);
    assert.equal(received, 0);
    assert.equal(mousedown.defaultPrevented, true);
    assert.equal(enter.defaultPrevented, false);
    button.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'f', metaKey: true, composed: true }));
    assert.equal(received, 1);
  });

  test('WebKit says user-select only with its prefix: those numbers are left out too', t => {
    const { window, document, text } = setup(t, '<pre><span class="n">1</span>code</pre>');
    const computed = window.getComputedStyle;
    window.getComputedStyle = element => {
      const style = computed.call(window, element);
      return { display: style.display, userSelect: undefined, webkitUserSelect: element.className === 'n' ? 'none' : 'text' };
    };
    assert.equal(text(document.querySelector('pre')), 'code');
  });

  test('a body that scrolls as the window does not hide the blocks below its own box', t => {
    const { window, document } = setup(t, '<body style="overflow-x:hidden;overflow-y:auto"><pre>code</pre></body>');
    document.body.getBoundingClientRect = () => new window.DOMRect(0, 0, 400, 5);
    assert.equal(window.ShaftCodeCopy.place(), 1);
  });

  test('a one-line block in a wrapper that clips keeps its button; one scrolled out of its box has none', t => {
    const { window, document } = setup(t, '<div style="overflow-x:hidden;overflow-y:hidden"><pre>code</pre></div>');
    const box = document.querySelector('div'), pre = document.querySelector('pre');
    let top = 10;
    for (const [name, value] of [['clientWidth', 300], ['clientHeight', 20]]) Object.defineProperty(box, name, { value });
    box.getBoundingClientRect = () => new window.DOMRect(10, 10, 300, 20);
    pre.getBoundingClientRect = () => new window.DOMRect(10, top, 300, 20);
    assert.equal(window.ShaftCodeCopy.place(), 1);
    top = -40;
    assert.equal(window.ShaftCodeCopy.place(), 0);
  });
}

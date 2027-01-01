(() => {
  'use strict';
  if (window.ShaftFind) return;

  const blockTags = new Set(('P DIV LI UL OL H1 H2 H3 H4 H5 H6 TABLE TR TD TH ' +
    'BLOCKQUOTE PRE SECTION ARTICLE HEADER FOOTER MAIN NAV ASIDE FIGURE FIGCAPTION DT DD').split(' '));
  const skipped = 'script, style, noscript, template, [hidden], [aria-hidden="true"], [data-find-skip], ' +
    '.shaft-footnote-reference, ' +      // a note's number is not one of the words around it
    '.shaft-editor button, .shaft-editor select';      // the editor's controls: a note's "1.", the toolbar, a table's
  let query = '';
  let ranges = [];
  let index = -1;
  let observer;
  let timer;
  let styled = false;

  function fold(text, offsets) {
    let folded = '';
    let offset = 0;
    for (const character of text) {
      offset += character.length;
      // A run of white space reads as one space, as the page shows it (a line break in the source, NBSP).
      if (/\s/.test(character)) {
        if (folded.endsWith(' ')) continue;
        folded += ' ';
      } else {
        folded += character.toLowerCase();
      }
      if (offsets) offsets[folded.length] = offset;
    }
    return folded;
  }

  function findRanges(context = '', candidates = []) {
    const body = document.body;
    if (!body || body.matches(skipped)) return [];
    const needle = fold(query);
    const found = [];
    const blocks = new WeakMap([[body, body]]);
    const visibility = new WeakMap();
    const canCheckVisibility = typeof window.Element.prototype.checkVisibility === 'function';
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        return node.nodeType === Node.ELEMENT_NODE && node.matches(skipped)
          ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      },
    });

    function nearestBlock(element) {
      if (!blocks.has(element)) {
        // The usual HTML blocks take the fast path. Cache CSS lookups for other elements.
        const display = element.style?.display || (blockTags.has(element.tagName)
          ? 'block' : window.getComputedStyle?.(element).display);
        const block = display && display !== 'inline' && display !== 'contents' && display !== 'none';
        blocks.set(element, block ? element : nearestBlock(element.parentElement));
      }
      return blocks.get(element);
    }

    let parts = [];
    let text = '';
    let previousBlock;

    function scan() {
      if (!parts.length) return;
      const offsets = [0];
      const haystack = fold(text, offsets);
      let partIndex = 0;
      let contextStart = context ? haystack.indexOf(context) : -1;
      for (let start = haystack.indexOf(needle); start !== -1;) {
        const end = start + needle.length;
        // A lowercase expansion can match only at the original character boundaries.
        if (offsets[start] === undefined || offsets[end] === undefined) {
          start = haystack.indexOf(needle, start + 1);
          continue;
        }
        while (parts[partIndex].end <= offsets[start]) partIndex++;
        const first = parts[partIndex];
        while (parts[partIndex].end < offsets[end]) partIndex++;
        const last = parts[partIndex];
        const range = document.createRange();
        range.setStart(first.node, offsets[start] - first.start);
        range.setEnd(last.node, offsets[end] - last.start);
        while (contextStart !== -1 && contextStart + context.length < end) {
          contextStart = haystack.indexOf(context, contextStart + 1);
        }
        if (contextStart !== -1 && contextStart <= start) candidates.push(found.length);
        found.push(range);
        start = haystack.indexOf(needle, end);
      }
      parts = [];
      text = '';
    }

    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        if (node.tagName === 'BR' || nearestBlock(node) === node) scan();
        continue;
      }
      if (!node.data) continue;
      const parent = node.parentElement;
      if (canCheckVisibility) {
        if (!visibility.has(parent)) visibility.set(parent, parent.checkVisibility());
        if (!visibility.get(parent)) continue;
      }
      const block = nearestBlock(parent);
      if (block !== previousBlock) scan();
      previousBlock = block;
      const start = text.length;
      // Each line of a code block is its own, as a paragraph is: a match never runs from one into the next.
      text += block.tagName === 'PRE' ? node.data.replaceAll('\n', '\ue000') : node.data;
      parts.push({ node, start, end: text.length });
    }
    scan();
    return found;
  }

  function installStyles() {
    if (styled) return;
    const rules = '::highlight(shaft-find){background-color:rgba(255,204,0,.45);color:inherit}' +
      '::highlight(shaft-find-current){background-color:#ff9500;color:#000}';
    if ('adoptedStyleSheets' in document && typeof window.CSSStyleSheet?.prototype.replaceSync === 'function') {
      const sheet = new window.CSSStyleSheet();
      sheet.replaceSync(rules);
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    } else {
      const style = document.createElement('style');
      style.setAttribute('data-shaft-find', '');
      style.textContent = rules;
      document.head.appendChild(style);
    }
    styled = true;
  }

  function paint() {
    const highlights = window.CSS?.highlights;
    if (!highlights || typeof window.Highlight !== 'function') return;
    if (index === -1) {
      highlights.delete('shaft-find');
      highlights.delete('shaft-find-current');
      return;
    }
    installStyles();
    const all = new window.Highlight();
    for (const range of ranges) all.add(range);
    const current = new window.Highlight(ranges[index]);
    current.priority = 1;
    highlights.set('shaft-find', all);
    highlights.set('shaft-find-current', current);
  }

  function matchRect(range) {
    const rect = range.getBoundingClientRect?.()
      ?? range.startContainer.parentElement?.getBoundingClientRect?.();
    return rect && (rect.top || rect.bottom || rect.left || rect.right || rect.width || rect.height)
      ? rect : null;
  }

  function scrollCurrent() {
    const range = ranges[index];
    if (!range) return;
    const outside = rect => rect && (rect.top < 0 || rect.bottom > window.innerHeight ||
      rect.left < 0 || rect.right > window.innerWidth);
    if (!outside(matchRect(range))) return;
    range.startContainer.parentElement?.scrollIntoView?.({ block: 'center' });
    // A block taller than the window: bring the match itself to the middle.
    const rect = matchRect(range);
    if (outside(rect)) window.scrollBy?.(0, rect.top - window.innerHeight / 2);
  }

  function result() {
    return { count: ranges.length, index };
  }

  function observe() {
    if (observer || !document.body || typeof window.MutationObserver !== 'function') return;
    observer = new window.MutationObserver(() => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        const state = refresh();
        window.webkit?.messageHandlers?.shaftFind?.postMessage?.(state);
      }, 150);
    });
    observer.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true,
      attributeFilter: ['hidden', 'aria-hidden', 'style'] });
  }

  function clear() {
    observer?.disconnect();
    observer = undefined;
    window.clearTimeout(timer);
    query = '';
    ranges = [];
    index = -1;
    paint();
    return result();
  }

  function search(value, near) {
    if (!value) return clear();
    query = value;
    if (near) {
      const candidates = [];
      ranges = findRanges(fold(near.before + value + near.after), candidates);
      index = Math.min(Math.max(near.occurrence, 0), ranges.length - 1);
      if (candidates.length) {
        index = candidates.reduce((best, candidate) =>
          Math.abs(candidate - near.occurrence) < Math.abs(best - near.occurrence) ? candidate : best);
      }
    } else {
      ranges = findRanges();
      index = ranges.findIndex(range => {
        const rect = matchRect(range);
        return rect && rect.top >= 0;
      });
      if (index === -1 && ranges.length) index = 0;
    }
    paint();
    observe();
    scrollCurrent();
    return result();
  }

  function move(step) {
    if (!ranges.length) return result();
    index = (index + step + ranges.length) % ranges.length;
    paint();
    scrollCurrent();
    return result();
  }

  function refresh() {
    if (!query) return result();
    const previous = ranges[index];
    ranges = findRanges();
    index = ranges.length ? 0 : -1;
    if (previous && ranges.length) {
      // The old range's live start tracks edits. Choose the first start at or after it.
      index = ranges.findIndex(range => range.compareBoundaryPoints(Range.START_TO_START, previous) >= 0);
      if (index === -1) index = ranges.length - 1;
    }
    paint();
    return result();
  }

  window.ShaftFind = {
    search,
    next: () => move(1),
    previous: () => move(-1),
    refresh,
    clear,
    state: () => ({ query, ...result() }),
    _matches: () => ranges.map(range => range.toString()),
  };
})();

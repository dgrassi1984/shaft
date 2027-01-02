(() => {
  'use strict';

  const labels = window.__shaftCodeCopyLabels ?? { copy: 'Copy code', copied: 'Copied' };
  const host = document.createElement('div');
  host.setAttribute('data-find-skip', '');
  const shadow = host.attachShadow({ mode: 'closed' });
  if ('adoptedStyleSheets' in shadow && typeof CSSStyleSheet.prototype.replaceSync === 'function') {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`
      :host {
        all: initial !important;
        position: absolute !important;
        inset: 0 auto auto 0 !important;
        width: 0 !important;
        height: 0 !important;
        z-index: 2147483647 !important;
        pointer-events: none !important;
      }
      button {
        appearance: none;
        position: absolute;
        box-sizing: border-box;
        display: grid;
        place-items: center;
        padding: 0;
        width: 28px;
        height: 28px;
        border: 1px solid color-mix(in srgb, currentColor 24%, transparent);
        border-radius: 6px;
        cursor: pointer;
        pointer-events: auto;
      }
      button[hidden] { display: none; }
      button:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
      /* The icon is dimmed, not the button: the code under it must not show through. */
      svg { pointer-events: none; opacity: .8; }
      button:hover svg, button:focus-visible svg { opacity: 1; }
      @media (pointer: coarse) { button { width: 40px; height: 40px; } }
      @media print { :host { display: none !important; } }
    `);
    shadow.adoptedStyleSheets = [sheet];
  }

  const numberClass = /^(?:linenos?|line-numbers?|line-numbers-rows|hljs-ln-numbers|gutter)$/i;
  const hasNumberClass = (element, exceptPrism = false) => element &&
    Array.from(element.classList).some(token => numberClass.test(token) &&
      !(exceptPrism && token === 'line-numbers'));
  const ignored = 'script, style, template, button, select, .ProseMirror-widget, [aria-hidden="true"], [hidden]';
  const blockDisplay = /^(?:block|flex|grid|list-item|table-row)(?: |$)/;
  const skipsWhitespace = new Set(['grid', 'inline-grid', 'flex', 'inline-flex', 'table', 'inline-table',
    'table-row-group', 'table-header-group', 'table-footer-group', 'table-row']);
  const invisible = style => style.visibility === 'hidden' || style.visibility === 'collapse';

  // WebKit has only the prefixed name.
  const unselectable = style => (style.webkitUserSelect || style.userSelect) === 'none';

  function text(pre) {
    const ownStyle = getComputedStyle(pre);
    if (pre.matches(ignored) || ownStyle.display === 'none') return '';
    const skipUnselectable = !unselectable(ownStyle);
    let result = '';
    let ended = false;      // the last line was ended here, by its block
    function walk(node, parentStyle) {
      if (node.nodeType === Node.TEXT_NODE) {
        if (!node.data || invisible(parentStyle)) return;
        // These layouts do not draw whitespace-only text children.
        if (skipsWhitespace.has(parentStyle.display) && /^[ \t\r\n]*$/.test(node.data)) return;
        // A highlighter that draws each line as a block keeps the line's own newline after it: one line end, not two.
        result += ended && node.data[0] === '\n' ? node.data.slice(1) : node.data;
        ended = false;
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE || node.matches(ignored) ||
          (hasNumberClass(node) && /^[\d\s.:|]*$/.test(node.textContent))) return;
      const style = getComputedStyle(node);
      if (style.display === 'none' || (skipUnselectable && unselectable(style))) return;
      if (node.localName === 'br') {
        if (!invisible(parentStyle) && !invisible(style) && !node.classList.contains('ProseMirror-trailingBreak')) {
          result += '\n';
          ended = false;
        }
        return;
      }

      const block = blockDisplay.test(style.display);
      if (block && result && !result.endsWith('\n')) result += '\n';
      const start = result.length;
      for (const child of node.childNodes) walk(child, style);
      if (block && (result.length === start || !result.endsWith('\n'))) {
        result += '\n';
        ended = true;
      }
    }
    for (const child of pre.childNodes) walk(child, ownStyle);
    return result.endsWith('\n') ? result.slice(0, -1) : result;
  }

  const buttons = new Map();
  const sources = new WeakMap();
  const coarsePointer = window.matchMedia?.('(pointer: coarse)');
  const svgNS = 'http://www.w3.org/2000/svg';

  function show(button, copied) {
    const label = copied ? labels.copied : labels.copy;
    button.setAttribute('aria-label', label);
    button.title = label;
    const icon = document.createElementNS(svgNS, 'svg');
    icon.setAttribute('viewBox', '0 0 16 16');
    icon.setAttribute('width', '16');
    icon.setAttribute('height', '16');
    icon.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(svgNS, 'path');
    path.setAttribute('d', copied
      ? 'M3.5 8.5 6.5 11.5 12.5 5'
      : 'M5.5 4.5V3a1 1 0 0 1 1-1H12a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1h-1.5 M4 5h5a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Z');
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.3');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    icon.append(path);
    button.replaceChildren(icon);
  }

  function makeButton(pre) {
    const button = document.createElement('button');
    button.type = 'button';
    show(button, false);
    const entry = { button, pre, timer: 0 };
    sources.set(button, entry);
    shadow.append(button);
    return entry;
  }

  function eligible(pre) {
    return !pre.parentElement?.closest('pre') && !pre.isContentEditable && !pre.closest('td.linenos') &&
      !(/^\s*\d[\d\s]*$/.test(pre.textContent) &&
        (hasNumberClass(pre, true) || hasNumberClass(pre.parentElement))) && text(pre).trim() !== '';
  }

  function opaque(color) {
    if (!color || color === 'transparent') return false;
    const alpha = color.match(/(?:\/|^rgba\([^,]+,[^,]+,[^,]+,)\s*([\d.]+)(%?)\s*\)$/);
    return !alpha || Number(alpha[1]) > (alpha[2] ? 50 : 0.5);
  }

  function placement(pre, size, read) {
    const { rect, style } = read(pre);
    if (!rect.width || !rect.height || style.visibility === 'hidden' || style.visibility === 'collapse') return null;
    const top = rect.top + Math.min(6, (rect.height - size) / 2);
    const scrollbar = Math.max(0, pre.offsetWidth - pre.clientWidth - 2 * pre.clientLeft);
    let left = rect.right - scrollbar - size - 6;
    let background = style.backgroundColor;
    const clips = [];
    for (let ancestor = pre.parentElement; ancestor; ancestor = ancestor.parentElement) {
      const info = read(ancestor);
      if (!opaque(background)) background = info.style.backgroundColor;
      if (info.clip) clips.push(info.clip);
    }
    // By its centre: on a one-line block the button is taller than the block and its wrapper.
    function clipped(x) {
      const cx = x + size / 2;
      const cy = top + size / 2;
      return clips.some(clip => cx < clip.left || cx > clip.right || cy < clip.top || cy > clip.bottom);
    }
    function hit(x) {
      const cx = x + size / 2;
      const cy = top + size / 2;
      if (cx < 0 || cx >= innerWidth || cy < 0 || cy >= innerHeight) return null;
      return document.elementsFromPoint?.(cx, cy).find(element => element !== host) ?? null;
    }
    function cornerControl(element) {
      if (!element || element.contains(pre)) return null;
      const bounds = read(element).rect;
      return bounds.width <= 3 * size && bounds.height <= 2 * size &&
        bounds.left >= rect.left && bounds.right <= rect.right &&
        bounds.top >= rect.top && bounds.bottom <= rect.bottom ? bounds : null;
    }
    const belongsToPre = element => !element || pre.contains(element) || element.contains(pre);
    if (clipped(left)) return null;
    const front = hit(left);
    const occupied = cornerControl(front);
    if (occupied) {
      left = occupied.left - size - 6;
      if (left < rect.left || clipped(left)) return null;
      const shifted = hit(left);
      if (!belongsToPre(shifted) || cornerControl(shifted)) return null;
    } else if (!belongsToPre(front)) {
      return null;
    }
    return { left, top, color: style.color, background: opaque(background) ? background : 'Canvas' };
  }

  const resizeObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(() => schedule(false)) : null;
  let pres = new Set();
  let candidates = [];
  let scan = true;
  let frame = 0;
  let delay = 0;
  let nextMutationPass = 0;

  function refresh() {
    frame = 0;
    clearTimeout(delay);
    delay = 0;
    const root = document.documentElement;
    if (!root) return;
    if (host.parentNode !== root) root.append(host);
    const start = performance.now();

    if (scan) {
      scan = false;
      const current = new Set(document.querySelectorAll('pre'));
      for (const pre of pres) if (!current.has(pre)) resizeObserver?.unobserve(pre);
      for (const pre of current) if (!pres.has(pre)) resizeObserver?.observe(pre);
      pres = current;
      candidates = Array.from(pres).filter(eligible);
    }

    // Read geometry before touching the buttons to avoid redoing layout for each block.
    const measured = new Map();
    function read(element) {
      if (measured.has(element)) return measured.get(element);
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      const clipX = style.overflowX && style.overflowX !== 'visible';
      const clipY = style.overflowY && style.overflowY !== 'visible';
      let clip;
      // The overflow of <html>, or of <body> when <html> sets none, is the window's: it clips nothing at the element's box.
      const windows = element === document.documentElement || (element === document.body &&
        ['', 'visible'].includes(getComputedStyle(document.documentElement).overflowX));
      if ((clipX || clipY) && !windows) {
        const left = rect.left + element.clientLeft;
        const top = rect.top + element.clientTop;
        clip = {
          left: clipX ? left : -Infinity,
          right: clipX ? left + element.clientWidth : Infinity,
          top: clipY ? top : -Infinity,
          bottom: clipY ? top + element.clientHeight : Infinity,
        };
      }
      const info = { rect, style, clip };
      measured.set(element, info);
      return info;
    }

    const origin = host.getBoundingClientRect();
    const size = coarsePointer?.matches ? 40 : 28;
    const placements = new Map(candidates.map(pre => [pre, placement(pre, size, read)]));
    for (const [pre, entry] of buttons) {
      if (placements.has(pre)) continue;
      clearTimeout(entry.timer);
      entry.button.remove();
      buttons.delete(pre);
    }
    for (const [pre, position] of placements) {
      let entry = buttons.get(pre);
      if (!entry && !position) continue;
      if (!entry) {
        entry = makeButton(pre);
        buttons.set(pre, entry);
      }
      const { button } = entry;
      button.hidden = !position;
      if (!position) continue;
      button.style.left = `${position.left - origin.left}px`;
      button.style.top = `${position.top - origin.top}px`;
      button.style.color = position.color;
      button.style.backgroundColor = position.background;
    }

    const end = performance.now();
    nextMutationPass = end + 10 * (end - start);
  }

  function schedule(mutation, rescan = false) {
    scan ||= rescan;
    if (frame) return;
    const wait = nextMutationPass - performance.now();
    if (mutation && wait > 0) {
      if (!delay) delay = setTimeout(() => schedule(false), Math.ceil(wait));
      return;
    }
    frame = requestAnimationFrame(refresh);
  }

  const observer = new MutationObserver(records => {
    if (host.parentNode !== document.documentElement || records.some(record => record.target !== host &&
        (record.type !== 'childList' ||
          [...record.addedNodes, ...record.removedNodes].some(node => node !== host)))) {
      schedule(true, true);
    }
  });
  observer.observe(document, {
    subtree: true, childList: true, characterData: true, attributes: true,
    attributeFilter: ['class', 'style', 'hidden', 'open', 'contenteditable', 'aria-hidden'],
  });
  window.addEventListener('scroll', () => schedule(false), { capture: true, passive: true });
  for (const type of ['resize', 'load', 'toggle', 'transitionend', 'animationend']) {
    window.addEventListener(type, () => schedule(false, true), true);
  }
  coarsePointer?.addEventListener('change', () => schedule(false));

  async function copy(entry) {
    const { pre, button } = entry;
    if (button.hidden || !pre.isConnected || pre.isContentEditable) return;
    const value = text(pre);
    if (!value) return;
    try {
      if (await window.webkit?.messageHandlers?.shaftCodeCopy?.postMessage(value) !== true || !button.isConnected) return;
      clearTimeout(entry.timer);
      show(button, true);
      entry.timer = setTimeout(() => show(button, false), 1500);
    } catch {
      // Keep the copy icon if the native bridge fails.
    }
  }

  function capture(event) {
    if (event.target !== host) return;
    if (event.type.startsWith('key') && event.key !== 'Enter' && event.key !== ' ') return;
    event.stopImmediatePropagation();
    if (event.type === 'mousedown') event.preventDefault();
    if (event.type !== 'click' || !event.isTrusted) return;

    // VoiceOver can send a zero-detail click with a point. Keyboard activation can use focus.
    const hit = (event.detail || event.clientX || event.clientY)
      ? shadow.elementFromPoint?.(event.clientX, event.clientY)?.closest('button')
      : null;
    const entry = sources.get(hit) ?? (event.detail === 0 ? sources.get(shadow.activeElement) : null);
    if (entry) void copy(entry);
  }

  for (const type of ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'touchstart', 'touchend',
    'click', 'dblclick', 'keydown', 'keyup']) {
    window.addEventListener(type, capture, { capture: true, passive: type.startsWith('touch') });
  }

  // For tests: places the buttons now and says how many show.
  function place() {
    scan = true;
    refresh();
    return Array.from(buttons.values()).filter(entry => !entry.button.hidden).length;
  }

  window.ShaftCodeCopy = { text, place };
  schedule(false);
})();

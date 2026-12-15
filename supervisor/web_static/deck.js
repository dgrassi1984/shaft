(() => {
  "use strict";

  const words = {
    slides: "Slides", stage: "Current slide", nextSlide: "Next slide", previous: "Previous slide", next: "Next slide",
    all: "All slides", back: "Back to slide", notes: "Notes", noNotes: "No speaker notes.", noNext: "No next slide.",
    present: "Present", presentNotes: "Present with notes", leave: "Exit presenter view", exit: "Stop presenting", reset: "Reset timer",
    elapsed: "Elapsed time", clock: "Current time", comment: "Comment", slideComment: "Comment on slide",
    skipped: "Skipped", empty: "No slides.", changed: "The commented object changed.", thread: "Comment thread",
    comments: "Open comments", slide: "Slide", imagePending: "Image pending", badChart: "This chart could not be drawn.",
    chart: "Chart", kinds: {text: "Text", image: "Image", table: "Table", chart: "Chart", drawing: "Drawing", group: "Group"},
  };
  const modes = new Set(["edit", "grid", "present", "presenter"]);
  const kinds = new Set(["slide", ...Object.keys(words.kinds)]);
  const chartTypes = new Set(["bar", "hbar", "stacked", "line", "area", "pie", "doughnut"]);
  const palette = ["#2457c5", "#2f6b5b", "#bb542b", "#7956a3", "#9a6700", "#137b8a", "#b34060"];
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const string = value => typeof value === "string";
  const slideID = value => string(value) && /^[a-z\d_-]{1,64}$/i.test(value);
  const imagePath = value => string(value) && /^images\/[^/]+\.(?:png|jpe?g|gif|webp|svg)$/i.test(value);
  const imageData = value => string(value) && /^data:image\/[\w.+-]+[;,]/i.test(value);
  const text = value => (value || "").trim().replace(/\s+/g, " ");
  const clip = (value, limit) => Array.from(value.slice(0, limit * 2)).slice(0, limit).join("");
  const elements = node => Array.from(node.children).filter(child => child.localName !== "aside");
  const headingText = root => text(Array.from(root.querySelectorAll("h1, h2, h3, h4"))
    .find(heading => !heading.closest("aside"))?.textContent);

  function elementPath(root, node) {
    if (!root.contains(node)) return null;
    if (node.id || node === root) return node.id || "";
    return childPath(root, node);
  }

  function childPath(root, node) {
    const path = [];
    while (node !== root) {
      const parent = node?.parentElement;
      if (!parent) return null;
      const index = elements(parent).indexOf(node);
      if (index < 0) return null;
      path.unshift(index);
      node = parent;
    }
    return path.join("/");
  }

  function atPath(root, path) {
    if (path === "") return root;
    if (path === null) return null;
    return path.split("/").reduce((node, part) => node && elements(node)[Number(part)] || null, root);
  }

  function findElement(root, el) {
    if (el === "") return root;
    const byID = Array.from(root.querySelectorAll("[id]")).find(node => node.id === el);
    if (byID) return byID;
    if (/^\d+(?:\/\d+)*$/.test(el)) {
      const byPath = atPath(root, el);
      if (byPath) return byPath;
    }
    return el === root.id ? root : null;
  }

  function objectKind(node) {
    switch (node.localName) {
      case "h1": case "h2": case "h3": case "h4": case "p": case "li": case "blockquote":
      case "pre": case "figcaption": case "caption": case "td": case "th": return "text";
      case "b": case "strong": case "i": case "em": case "u": case "s": case "span": case "a":
      case "code": case "sub": case "sup": return node.id || node.localName === "a" ? "text" : null;
      case "img": return "image";
      case "table": return "table";
      case "x-chart": return "chart";
      case "svg": case "hr": return "drawing";
      case "div": case "header": case "footer": case "figure": case "ul": case "ol": return "group";
      default: return null;
    }
  }

  const originalText = new WeakMap();
  // A chart is named by what it shows, never by its JSON: the operator reads it in the comment, and it still names
  // the chart after its numbers change.
  function chartWords(source) {
    try {
      const {series, labels} = JSON.parse(source);
      return `${series.map(s => s.name).filter(Boolean).join(", ")} (${labels.join(", ")})`;
    } catch { return ""; }
  }

  // Words of neighbouring blocks stay apart: a card reads "Prepare beds Loosen the soil", not "bedsLoosen".
  function wordsOf(node) {
    if (!node.childNodes) return node.textContent;
    return Array.from(node.childNodes, child => child.nodeType === 3 ? child.nodeValue :
      child.nodeType !== 1 ? "" : marks.has(child.localName) && child.localName !== "br" ? wordsOf(child) :
        ` ${originalText.has(child) && child.localName === "x-chart" ? chartWords(originalText.get(child)) : wordsOf(child)} `)
      .join("");
  }

  function exactOf(node, kind) {
    const words = kind === "chart" ? originalText.get(node) ?? node.textContent : wordsOf(node);
    return clip(text(node.getAttribute("alt")) || text(kind === "chart" ? chartWords(words) : words) || kind, 2000);
  }

  function resolveAnchor(root, anchor) {
    if (anchor.kind === "slide") return root;
    const matches = node => node && node !== root && objectKind(node) === anchor.kind &&
      exactOf(node, anchor.kind) === anchor.exact;
    const named = findElement(root, anchor.el);
    if (matches(named)) return named;
    const candidates = Array.from(root.querySelectorAll("*")).filter(matches);
    return candidates.length === 1 ? candidates[0] : null;
  }

  function diffState(previous, next) {
    const old = new Map(previous.slides.map(slide => [slide.id, slide.sha]));
    const current = new Set(next.slides.map(slide => slide.id));
    return {
      changed: next.slides.filter(slide => old.get(slide.id) !== slide.sha).map(slide => slide.id),
      removed: previous.slides.filter(slide => !current.has(slide.id)).map(slide => slide.id),
      css: previous.css !== next.css,
    };
  }

  const marks = new Set(["b", "strong", "i", "em", "u", "s", "a", "code", "sub", "sup", "span", "br"]);
  const allowedLink = value => string(value) && /^(?:https?:|mailto:|#[a-z\d_-]{1,64}$)/i.test(value);

  // Return inline nodes in segments. An explicitly inserted list break starts a new item.
  function filterInline(root, linkOf, styleOf) {
    const segments = [[]];
    for (const child of root.childNodes) {
      if (child.nodeType === 3) segments.at(-1).push(child.nodeValue);
      if (child.nodeType !== 1) continue;
      const tag = child.localName;
      if (["script", "style", "template"].includes(tag)) continue;
      if (tag === "br" && child.hasAttribute("data-deck-item")) {
        segments.push([]);
        continue;
      }
      const nested = filterInline(child, linkOf, styleOf);
      nested.forEach((children, i) => {
        if (i) segments.push([]);
        if (marks.has(tag)) {
          const attrs = {};
          const href = tag === "a" && linkOf(child);
          const style = tag === "span" && styleOf(child);
          if (allowedLink(href)) attrs.href = href;
          if (style) attrs.style = style;
          segments.at(-1).push({tag, attrs, children});
        } else segments.at(-1).push(...children);
      });
    }
    return segments;
  }

  function hasInlineText(parts) {
    return parts.some(part => string(part) ? Boolean(text(part)) : hasInlineText(part.children));
  }

  function chartLayout(width, height, round, names, legend) {
    const font = 24 * Math.min(1, width / 360, height / 240);
    const side = legend && round && width >= height * 1.4;
    const gap = font * .75;
    const rowHeight = font * 1.25;
    const legendWidth = side ? Math.min(width * .36, 12 * font) : width - 2 * gap;
    const columns = side ? 1 : Math.min(4, names, Math.max(1, Math.floor(legendWidth / (6 * font))));
    const rows = legend ? Math.min(Math.ceil(names / columns),
      Math.max(1, Math.floor(height * (side ? .9 : .28) / rowHeight))) : 0;
    const plotWidth = side ? width - legendWidth - gap : width;
    const plotHeight = side ? height : height - rows * rowHeight - (rows ? gap : 0);
    return {font, columns, rows, rowHeight, plotWidth, plotHeight, legendWidth,
      legendX: side ? plotWidth : gap, legendY: side ? (height - rows * rowHeight) / 2 : plotHeight + gap};
  }

  const metadata = ["order", "skipped", "title"];
  const equalEdit = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  function mergeEdits(older, newer) {
    return {...older, ...newer, slides: {...older.slides, ...newer.slides}};
  }

  function pushUndo(stack, entry) {
    const last = stack.at(-1);
    if (entry.key && last?.key === entry.key && entry.time - last.time <= 800) {
      last.after = mergeEdits(last.after, entry.after);
      // The earliest value for each field must survive coalescing.
      last.before = mergeEdits(entry.before, last.before);
      last.time = entry.time;
    } else {
      stack.push(entry);
      if (stack.length > 100) stack.shift();
    }
  }

  function conflictDecision(base, current, mine, other) {
    if (equalEdit(mine, other)) return "use-other";
    return equalEdit(base, current) ? "retry" : "choose";
  }

  function snapAxis(moving, stationary, tolerance) {
    let best = null;
    for (const edge of moving) for (const guide of stationary) {
      const delta = guide - edge;
      if (Math.abs(delta) <= tolerance && (!best || Math.abs(delta) < Math.abs(best.delta)))
        best = {delta, guide};
    }
    return best;
  }

  function chartTicks(min, max, target = 5) {
    min = Math.min(min, 0);
    max = Math.max(max, 0);
    if (min === max) max = 1;
    const rough = max / target - min / target;
    const magnitude = 10 ** Math.floor(Math.log10(rough));
    const step = ([1, 2, 2.5, 5, 10].find(n => n >= rough / magnitude) || 10) * magnitude;
    if (!Number.isFinite(step) || step === 0) return [...new Set([min, 0, max])];
    let start = Math.floor(min / step);
    let end = Math.ceil(max / step);
    if (!Number.isFinite(start * step)) start++;
    if (!Number.isFinite(end * step)) end--;
    const ticks = Array.from({length: end - start + 1}, (_, i) => Number(((i + start) * step).toPrecision(12)));
    if (ticks[0] > min) ticks.unshift(min);
    if (ticks.at(-1) < max) ticks.push(max);
    return ticks;
  }

  if (typeof document === "undefined") {
    globalThis.__shaftDeckTest = {chartTicks, elementPath, childPath, atPath, findElement, resolveAnchor, diffState,
      filterInline, hasInlineText, headingText, chartLayout, projectedState, mergeEdits, pushUndo, conflictDecision,
      snapAxis, slideSelector};
    return;
  }

  function validState(state) {
    return record(state) && string(state.slug) && string(state.title) &&
      (string(state.version) || Number.isSafeInteger(state.version)) &&
      (state.size === "16:9" || state.size === "4:3") && string(state.css) &&
      Array.isArray(state.order) && state.order.every(slideID) &&
      Array.isArray(state.skipped) && state.skipped.every(slideID) &&
      Array.isArray(state.problems) && state.problems.every(string) &&
      Array.isArray(state.slides) && state.slides.length <= 300 &&
      state.slides.every(slide => record(slide) && slideID(slide.id) && string(slide.sha) && string(slide.html)) &&
      record(state.images) && Object.entries(state.images).every(([path, image]) =>
        imagePath(path) && record(image) && string(image.sha) && (image.data === undefined || imageData(image.data)));
  }

  function validThread(thread) {
    if (!record(thread) || !string(thread.id) || !string(thread.state) || !Number.isSafeInteger(thread.n) || thread.n < 1)
      return false;
    const a = thread.anchor;
    return record(a) && slideID(a.slide) && string(a.el) && kinds.has(a.kind) &&
      string(a.exact) && Boolean(a.exact) && clip(a.exact, 2000) === a.exact;
  }

  function send(type, fields = {}) {
    const message = {shaft: "deck", type, ...fields};
    const handler = window.webkit?.messageHandlers?.shaftDeck;
    if (handler) handler.postMessage(message);
    else if (window.parent !== window) window.parent.postMessage(message, "*");
  }

  // CSSOM parses selectors and declarations before we rebuild only rules that can live in the slide.
  function slideSelector(selector) {
    const mapped = selector.replace(/\[(?:[^\]"'\\]|\\.|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')*\]|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\\.|:root(?![\w-])|[\w-]+/gi,
      (token, offset) => {
        if (token.toLowerCase() === ":root" && selector[offset - 1] !== ":") return ":scope";
        if (/^(html|body)$/i.test(token) && (!offset || /[\s,(>+~]/.test(selector[offset - 1]))) return ":scope";
        return token;
      }).replace(/:scope(?:\s*>\s*|\s+):scope\b/g, ":scope");
    const selectors = [];
    let start = 0, depth = 0, brackets = 0, scoped = false, pseudoStart = -1;
    function append(end) {
      selectors.push(mapped.slice(start, end).trim());
      if (!scoped) {
        const base = mapped.slice(start, pseudoStart < 0 ? end : pseudoStart).trim() || "*";
        const pseudo = pseudoStart < 0 ? "" : mapped.slice(pseudoStart, end).trimEnd();
        selectors.push(`:where(:scope):is(${base})${pseudo}`);
      }
    }

    // Scan CSSOM selector text without treating commas in arguments or attribute values as separators.
    for (const {0: token, index} of mapped.matchAll(/\\(?:[\da-f]{1,6}\s?|[\s\S])|"(?:[^"\\]|\\[\s\S])*"|'(?:[^'\\]|\\[\s\S])*'|::?[\w\u0080-\uFFFF-]+|[\s\S]/gi)) {
      if (token === "[") brackets++;
      if (brackets) {
        if (!depth && token === "[") pseudoStart = -1;
        if (token === "]") brackets--;
        continue;
      }
      if (token.toLowerCase() === ":scope") scoped = true;
      if (!depth) {
        if (token === ",") {
          append(index);
          start = index + 1;
          scoped = false;
          pseudoStart = -1;
        } else if (/^(?:::|:(?:before|after|first-line|first-letter)$)/i.test(token)) {
          pseudoStart = index;
        } else if (token !== "(" && /\S/.test(token)) {
          pseudoStart = -1;
        }
      }
      if (token === "(") depth++;
      if (token === ")") depth--;
    }
    append(mapped.length);
    return selectors.join(", ");
  }

  function deckStyles(source, width, height) {
    const input = new CSSStyleSheet();
    input.replaceSync(source);
    function rules(list, global = false) {
      return Array.from(list, rule => {
        if (rule instanceof CSSStyleRule) {
          if (global) return "";
          const nested = rule.cssRules ? rules(rule.cssRules) : "";
          return `${slideSelector(rule.selectorText)} {${rule.style.cssText}\n${nested}}`;
        }
        if (rule instanceof CSSKeyframesRule || rule instanceof CSSFontFaceRule) return global ? rule.cssText : "";
        if (rule instanceof CSSMediaRule || rule instanceof CSSSupportsRule) {
          const condition = rule.conditionText.replace(/\(\s*prefers-color-scheme\s*:\s*(dark|light)\s*\)/gi,
            (_, scheme) => scheme.toLowerCase() === "light" ? "(width >= 0px)" : "(width < 0px)");
          return `@${rule instanceof CSSMediaRule ? "media" : "supports"} ${condition} {${rules(rule.cssRules, global)}}`;
        }
        switch (rule.constructor.name) {
          case "CSSContainerRule":
            return global ? "" : `@container ${rule.containerName} ${rule.containerQuery} {${rules(rule.cssRules)}}`;
          case "CSSLayerBlockRule":
            return `@layer ${rule.name} {${rules(rule.cssRules, global)}}`;
          case "CSSStartingStyleRule":
            return global ? "" : `@starting-style {${rules(rule.cssRules)}}`;
          case "CSSNestedDeclarations":
            return global ? "" : rule.style.cssText;
          default:
            return "";
        }
      }).join("\n");
    }
    return `${rules(input.cssRules, true)}\n@scope (.slide-root) {\n${rules(input.cssRules)}\n}
      @page { size: ${width}px ${height}px; margin: 0; }`;
  }

  function node(tag, className = "", label = "") {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (label) el.textContent = label;
    return el;
  }

  function button(label, action, className = "", visible = label) {
    const el = node("button", className, visible);
    el.type = "button";
    el.setAttribute("aria-label", label);
    el.addEventListener("click", action);
    return el;
  }

  function svgNode(parent, tag, attributes = {}, label = "") {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
    if (label) el.textContent = label;
    parent.append(el);
    return el;
  }

  const ICONS = {
    "chevron-left":  "M12.5 5 7.5 10l5 5",
    "chevron-right": "M7.5 5l5 5-5 5",
    grid:     "M4.2 3h3.1a1.2 1.2 0 0 1 1.2 1.2v3.1a1.2 1.2 0 0 1-1.2 1.2H4.2A1.2 1.2 0 0 1 3 7.3V4.2A1.2 1.2 0 0 1 4.2 3Zm8.5 0h3.1A1.2 1.2 0 0 1 17 4.2v3.1a1.2 1.2 0 0 1-1.2 1.2h-3.1a1.2 1.2 0 0 1-1.2-1.2V4.2A1.2 1.2 0 0 1 12.7 3ZM4.2 11.5h3.1a1.2 1.2 0 0 1 1.2 1.2v3.1A1.2 1.2 0 0 1 7.3 17H4.2A1.2 1.2 0 0 1 3 15.8v-3.1a1.2 1.2 0 0 1 1.2-1.2Zm8.5 0h3.1a1.2 1.2 0 0 1 1.2 1.2v3.1a1.2 1.2 0 0 1-1.2 1.2h-3.1a1.2 1.2 0 0 1-1.2-1.2v-3.1a1.2 1.2 0 0 1 1.2-1.2Z",
    notes:    "M3.5 5h13M3.5 8.5h13M3.5 12h10M3.5 15.5h7",
    comment:  "M5.2 3.5h9.6a2.2 2.2 0 0 1 2.2 2.2v5.6a2.2 2.2 0 0 1-2.2 2.2H8.2l-3.7 3 .7-3a2.2 2.2 0 0 1-2.2-2.2V5.7a2.2 2.2 0 0 1 2.2-2.2Z",
    undo:     "M7.2 4.3 4 7.5l3.2 3.2M4 7.5h8a4 4 0 0 1 0 8H7.5",
    redo:     "M12.8 4.3 16 7.5l-3.2 3.2M16 7.5H8a4 4 0 0 0 0 8h4.5",
    plus:     "M10 4.5v11M4.5 10h11",
    export:   "M10 11.5V3M6.8 6.2 10 3l3.2 3.2M7 8.5H6a2 2 0 0 0-2 2V15a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-4.5a2 2 0 0 0-2-2h-1",
    ellipsis: "M5 9.5a.5.5 0 1 0 0 1 .5.5 0 0 0 0-1Zm5 0a.5.5 0 1 0 0 1 .5.5 0 0 0 0-1Zm5 0a.5.5 0 1 0 0 1 .5.5 0 0 0 0-1Z",
    play:     "M6.5 4.8 15.5 10l-9 5.2Z",
  };

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    for (const [k, v] of Object.entries({viewBox: "0 0 20 20", fill: "none", stroke: "currentColor",
      "stroke-width": "1.6", "stroke-linecap": "round", "stroke-linejoin": "round",
      "aria-hidden": "true", focusable: "false", class: "deck-svg"})) svg.setAttribute(k, v);
    svgNode(svg, "path", {d: ICONS[name]});
    return svg;
  }

  function iconButton(label, glyph, action, className = "", textLabel = "") {
    const el = button(label, action, textLabel ? className : `deck-icon${className ? ` ${className}` : ""}`, "");
    el.title = label;
    el.append(icon(glyph));
    if (textLabel) el.append(node("span", "deck-label", textLabel));
    return el;
  }

  function parseChart(source) {
    const chart = JSON.parse(source);
    if (!record(chart) || !chartTypes.has(chart.type) || !Array.isArray(chart.labels) || !chart.labels.length ||
        !chart.labels.every(string) || !Array.isArray(chart.series) || !chart.series.length ||
        !chart.series.every(s => record(s) && string(s.name) && Array.isArray(s.values) &&
          s.values.length === chart.labels.length && s.values.every(Number.isFinite)) ||
        (chart.legend !== undefined && typeof chart.legend !== "boolean") ||
        (chart.unit !== undefined && !string(chart.unit)) || (chart.max !== undefined && !Number.isFinite(chart.max)) ||
        (chart.colors !== undefined && (!Array.isArray(chart.colors) || !chart.colors.every(string)))) throw new Error();
    return chart;
  }

  function shortLabel(label, width, font) {
    const chars = Array.from(label);
    const limit = Math.max(2, Math.floor(width / (font * .55)));
    return chars.length > limit ? chars.slice(0, limit - 1).join("") + "…" : label;
  }

  function chartText(svg, x, y, label, width, align = "start") {
    const short = shortLabel(label, width, Number(svg.getAttribute("font-size")));
    const el = svgNode(svg, "text", {x, y, "text-anchor": align, "dominant-baseline": "middle"}, short);
    if (short !== label) svgNode(el, "title", {}, label);
  }

  function chartLine(svg, x1, y1, x2, y2, stroke = "#dae0e8") {
    svgNode(svg, "line", {x1, x2, y1, y2, stroke, "stroke-width": 2});
  }

  function cartesian(svg, chart, color, {font, plotWidth, plotHeight}) {
    const horizontal = chart.type === "hbar";
    const stacked = chart.type === "stacked";
    const {labels, series} = chart;
    const totals = (i, sign) => series.reduce((sum, s) => sum + Math.max(0, sign * s.values[i]), 0) * sign;
    let min = 0, max = chart.max || 0;
    for (let i = 0; i < labels.length; i++) {
      if (stacked) {
        min = Math.min(min, totals(i, -1));
        max = Math.max(max, totals(i, 1));
      } else {
        for (const s of series) {
          min = Math.min(min, s.values[i]);
          max = Math.max(max, s.values[i]);
        }
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) throw new Error();
    const ticks = chartTicks(min, max);
    const unit = chart.unit || "";
    const format = new Intl.NumberFormat("en", {maximumSignificantDigits: 5});
    const tickText = value => (value && (Math.abs(value) >= 1e7 || Math.abs(value) < 1e-3) ?
      value.toExponential(1) : format.format(value)) + unit;
    const longest = (horizontal ? labels : ticks.map(tickText)).reduce((max, label) => Math.max(max, label.length), 0);
    const left = Math.min(plotWidth * .28, font * (1 + .55 * longest));
    const right = plotWidth - font * (horizontal ? 1.65 : .75);
    const top = font * .8, bottom = plotHeight - font * 1.65;
    const low = ticks[0], high = ticks.at(-1);
    const divisor = Math.max(Math.abs(low), Math.abs(high));
    const fraction = value => (value / divisor - low / divisor) / (high / divisor - low / divisor);
    const valueAt = horizontal ? value => left + fraction(value) * (right - left) :
      value => bottom - fraction(value) * (bottom - top);
    const span = (horizontal ? bottom - top : right - left) / labels.length;
    const at = i => (horizontal ? top : left) + (i + 0.5) * span;
    const baseline = valueAt(0);

    for (const tick of ticks) {
      const v = valueAt(tick);
      const stroke = tick === 0 ? "#8f9dad" : undefined;
      if (horizontal) {
        chartLine(svg, v, top, v, bottom, stroke);
        chartText(svg, v, bottom + font * .9, tickText(tick), (right - left) / ticks.length, "middle");
      } else {
        chartLine(svg, left, v, right, v, stroke);
        chartText(svg, left - font / 2, v, tickText(tick), left - font * .75, "end");
      }
    }
    const labelStep = Math.max(1, Math.ceil(font * (horizontal ? 1.2 : 3.65) / span));
    labels.forEach((label, i) => {
      if (i % labelStep !== 0) return;
      if (horizontal) chartText(svg, left - font / 2, at(i), label, left - font * .75, "end");
      else chartText(svg, at(i), bottom + font * .9, label, span * labelStep - font * .4, "middle");
    });

    if (chart.type === "line" || chart.type === "area") {
      series.forEach((s, j) => {
        const points = s.values.map((value, i) => `${at(i)},${valueAt(value)}`).join(" ");
        if (chart.type === "area")
          svgNode(svg, "polygon", {points: `${at(0)},${baseline} ${points} ${at(labels.length - 1)},${baseline}`,
            fill: color(j), "fill-opacity": .2});
        svgNode(svg, "polyline", {points, fill: "none", stroke: color(j), "stroke-width": 4,
          "stroke-linejoin": "round", "stroke-linecap": "round"});
        if (span >= 12) s.values.forEach((value, i) => {
          const dot = svgNode(svg, "circle", {cx: at(i), cy: valueAt(value), r: 5, fill: color(j)});
          svgNode(dot, "title", {}, `${labels[i]} · ${s.name} · ${tickText(value)}`);
        });
      });
      return;
    }

    const band = span * .74 / (stacked ? 1 : series.length);
    labels.forEach((label, i) => {
      let positive = 0, negative = 0;
      series.forEach((s, j) => {
        const value = s.values[i];
        const from = stacked ? (value >= 0 ? positive : negative) : 0;
        if (stacked && value >= 0) positive += value;
        if (stacked && value < 0) negative += value;
        const a = valueAt(from), b = valueAt(from + value);
        const offset = at(i) - span * .37 + (stacked ? 0 : j * band);
        const length = Math.abs(b - a), width = band * (stacked ? 1 : .9);
        const bar = svgNode(svg, "rect", horizontal ?
          {x: Math.min(a, b), y: offset, width: length, height: width, fill: color(j)} :
          {x: offset, y: Math.min(a, b), width, height: length, fill: color(j)});
        svgNode(bar, "title", {}, `${label} · ${s.name} · ${tickText(value)}`);
      });
    });
  }

  function circular(svg, chart, color, {font, plotWidth, plotHeight}) {
    const values = chart.series[0].values.map(value => Math.max(0, value));
    const max = values.reduce((a, b) => Math.max(a, b), 0);
    const parts = values.map(value => max ? value / max : 0);
    const total = parts.reduce((a, b) => a + b, 0);
    const cx = plotWidth / 2, cy = plotHeight / 2;
    const radius = Math.min(cx, cy) - font * .3;
    const ring = chart.type === "doughnut";
    const line = ring ? radius * .44 : radius;
    const r = radius - line / 2, circumference = 2 * Math.PI * r;
    let offset = 0;
    svgNode(svg, "circle", {cx, cy, r, fill: "none", stroke: "#e1e6ed", "stroke-width": line});
    parts.forEach((part, i) => {
      if (!part) return;
      const length = part / total * circumference;
      const slice = svgNode(svg, "circle", {cx, cy, r, fill: "none", stroke: color(i),
        "stroke-width": line, "stroke-dasharray": `${length} ${circumference}`, "stroke-dashoffset": -offset,
        transform: `rotate(-90 ${cx} ${cy})`});
      svgNode(slice, "title", {}, `${chart.labels[i]} · ${values[i]}${chart.unit || ""}`);
      offset += length;
    });
  }

  const chartSizes = new WeakMap();
  function drawChart(box) {
    if (!box.isConnected) return;
    const style = getComputedStyle(box);
    const width = box.clientWidth - numberOf(style.paddingLeft) - numberOf(style.paddingRight);
    const height = box.clientHeight - numberOf(style.paddingTop) - numberOf(style.paddingBottom);
    if (width <= 0 || height <= 0) return;
    const size = `${width} ${height}`;
    if (chartSizes.get(box) === size) return;
    chartSizes.set(box, size);
    try {
      const chart = parseChart(originalText.get(box));
      const round = chart.type === "pie" || chart.type === "doughnut";
      const names = round ? chart.labels : chart.series.map(s => s.name);
      const layout = chartLayout(width, height, round, names.length, chart.legend !== false);
      const {font, columns, rows, rowHeight, legendWidth, legendX, legendY} = layout;
      const drawing = document.createDocumentFragment();
      const svg = svgNode(drawing, "svg", {viewBox: `0 0 ${size}`, role: "img", class: "deck-chart",
        fill: "#263448", "font-size": font, "font-family": "system-ui"});
      svg.setAttribute("aria-label", box.getAttribute("aria-label") || `${words.chart} · ${chart.series.map(s => s.name).join(", ")}`);
      const color = i => {
        const chosen = chart.colors?.[i];
        return chosen && CSS.supports("color", chosen) ? chosen : palette[i % palette.length];
      };
      if (round) circular(svg, chart, color, layout);
      else cartesian(svg, chart, color, layout);
      const columnWidth = legendWidth / columns;
      names.slice(0, rows * columns).forEach((name, i) => {
        const x = legendX + i % columns * columnWidth, y = legendY + (Math.floor(i / columns) + .5) * rowHeight;
        svgNode(svg, "rect", {x, y: y - font / 3, width: font * 2 / 3, height: font * 2 / 3, rx: 3, fill: color(i)});
        chartText(svg, x + font, y, i === rows * columns - 1 && i < names.length - 1 ?
          `${name} (+${names.length - i - 1})` : name, columnWidth - font * 1.35);
      });
      box.replaceChildren(drawing);
    } catch {
      box.replaceChildren(node("span", "deck-chart-error", words.badChart));
    }
  }

  const empty = {slug: "", title: "", version: "", size: "16:9", css: "", order: [], skipped: [],
    problems: [], slides: [], images: {}};
  const model = {
    state: empty, slides: new Map(), order: [], skipped: new Set(), slide: null, mode: "edit", beforePresent: "edit",
    selection: null, hover: null, threads: [], images: new Map(), requested: new Map(), fragment: 0,
    notes: false, started: 0, can: {}, sources: new Map(), markedSlides: new Set(),
  };
  const saving = {
    host: empty, draft: {slides: {}}, bases: new Map(), conflicts: new Map(), undo: [], redo: [],
    flight: null, timer: null, serial: 0, reason: "", saved: false, dirty: false,
  };
  let editor, chartEdit, gesture, slideAnchor, draggedSlides;
  const small = () => matchMedia("(width < 760px)").matches;          // the tools in a row of their own
  const phone = () => matchMedia("(width < 760px) and (pointer: coarse)").matches;     // no moving or resizing there
  const editable = () => model.can.edit && model.mode === "edit";

  const slideTitles = new WeakMap();
  function slideTitle(slide) {
    if (!slide) return "";
    const root = sourceOf(slide);
    if (!slideTitles.has(root)) slideTitles.set(root, headingText(root));
    return slideTitles.get(root);
  }

  // Project the document and interaction state before touching the DOM.
  function viewOf({state, slides, order, skipped, slide, mode, selection, notes, threads, fragment}) {
    const playable = order.filter(id => !skipped.has(id));
    const sequence = mode === "present" || mode === "presenter" ? playable : order;
    const position = sequence.indexOf(slide);
    const open = new Map();
    for (const thread of threads) {
      if (thread.state !== "open") continue;
      const list = open.get(thread.anchor.slide) || [];
      list.push(thread);
      open.set(thread.anchor.slide, list);
    }
    return {
      slides, order, skipped, open, notes, fragment, canPresent: playable.length > 0,
      mode, slide, index: order.indexOf(slide) + 1, count: order.length, title: state.title,
      slideTitle: slideTitle(slides.get(slide)),
      selected: selection ? [{el: selection.el, kind: selection.kind, label: selection.label}] : [],
      position, total: sequence.length, previous: sequence[position - 1] || null,
      next: sequence[position + 1] || null, width: state.size === "4:3" ? 1440 : 1920, height: 1080,
    };
  }

  const ui = {};
  const thumbnails = new Map(), pins = new Map(), observed = new WeakMap();
  const scroll = {edit: [0, 0], grid: [0, 0]};
  const styles = new CSSStyleSheet();
  const transparent = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='320' height='180'/%3E";
  let resize, intersection, cursorTimer, clockTimer, pointer, lastAnnouncement;

  function viewport(el) {
    const slot = {el, slide: null, sha: null, root: null, frame: null, fragments: [], images: []};
    observed.set(el, slot);
    resize.observe(el);
    return slot;
  }

  function fit(slot) {
    if (!slot.frame) return;
    const width = slot.el.clientWidth, height = slot.el.clientHeight;
    if (!width || !height) return;
    const scale = Math.min(width / slot.width, height / slot.height);
    if (scale === slot.scale) return;
    slot.scale = scale;
    slot.frame.style.setProperty("--deck-scale", scale);
  }

  function showImage(image) {
    const data = model.images.get(image.path)?.data;
    if (image.el.getAttribute("src") === (data || transparent)) return;
    image.el.src = data || transparent;
    image.el.classList.toggle("deck-image-pending", !data);
    if (!data) image.el.title = words.imagePending;
    else if (image.title === null) image.el.removeAttribute("title");
    else image.el.title = image.title;
  }

  function parseSection(slide) {
    const template = node("template");
    template.innerHTML = slide.html;
    const section = template.content.firstElementChild;
    return section?.localName === "section" ? section : node("section");
  }

  function sourceOf(slide) {
    const cached = model.sources.get(slide.id);
    if (cached?.slide.html === slide.html) return cached.root;
    const root = parseSection(slide);
    model.sources.set(slide.id, {slide, root});
    return root;
  }

  function prepareSlide(slide, decorative) {
    const root = sourceOf(slide).cloneNode(true);
    const notes = root.lastElementChild?.localName === "aside" ? root.lastElementChild : null;
    const noteText = notes?.textContent.trim() || "";
    notes?.remove();
    root.classList.add("slide-root");
    if (!root.hasAttribute("aria-label")) root.setAttribute("aria-label", slideTitle(slide) || slide.id);
    root.inert = decorative;
    // The host follows links. The DOM target stays local for browser-native link actions.
    for (const link of root.querySelectorAll("a[href], a[xlink\\:href]")) {
      links.set(link, link.getAttribute("href") || link.getAttribute("xlink:href"));
      link.setAttribute("href", "#");
      link.removeAttribute("xlink:href");
    }
    const charts = Array.from(root.querySelectorAll("x-chart"));
    for (const chart of charts) {
      for (let ancestor = chart; ancestor && !originalText.has(ancestor); ancestor = ancestor.parentElement)
        originalText.set(ancestor, ancestor.textContent);
    }
    for (const chart of charts) chart.replaceChildren();
    const images = Array.from(root.querySelectorAll("img[src]")).filter(el => imagePath(el.getAttribute("src")))
      .map(el => ({el, path: el.getAttribute("src"), title: el.getAttribute("title")}));
    images.forEach(showImage);
    const fragments = Array.from(root.querySelectorAll(".fragment")).map(el => ({
      el, opacity: el.style.getPropertyValue("opacity"), priority: el.style.getPropertyPriority("opacity"),
    }));
    return {root, images, fragments, noteText, charts};
  }

  function observeCharts(charts) {
    for (const chart of charts) {
      resize.observe(chart);
      drawChart(chart);
    }
  }

  function unobserveCharts(root) {
    for (const chart of root.querySelectorAll("x-chart")) resize.unobserve(chart);
  }

  function mount(slot, slide, view, decorative = false) {
    const remount = slot.slide !== slide?.id || slot.html !== slide?.html;
    if (remount) {
      slot.slide = slide?.id;
      slot.html = slide?.html;
      unobserveCharts(slot.el);
      slot.el.replaceChildren();
      slot.frame = null;
      slot.scale = null;
      slot.root = null;
      slot.fragments = [];
      slot.images = [];
      slot.noteText = "";
      if (slide) {
        Object.assign(slot, prepareSlide(slide, decorative));
        slot.frame = node("div", "deck-canvas");
        slot.frame.append(slot.root);
        slot.el.append(slot.frame);
      }
    }
    if (slot.frame && (slot.width !== view.width || slot.height !== view.height || !slot.frame.style.width)) {
      slot.width = view.width;
      slot.height = view.height;
      slot.frame.style.width = `${view.width}px`;
      slot.frame.style.height = `${view.height}px`;
      fit(slot);
    }
    if (remount && slot.frame) observeCharts(slot.charts);
  }

  function updateFragments(view) {
    ui.current.fragments.forEach(({el, opacity, priority}, index) => {
      const hidden = view.mode === "present" && index >= view.fragment;
      if (hidden) el.style.setProperty("opacity", "0", "important");
      else if (opacity) el.style.setProperty("opacity", opacity, priority);
      else el.style.removeProperty("opacity");
      el.inert = hidden;
    });
  }

  function anchorFor(root, el) {
    const kind = el === root ? "slide" : objectKind(el);
    return {slide: model.slide, el: elementPath(root, el) || model.slide,
      kind, exact: (kind === "slide" && clip(slideTitle(model.slides.get(model.slide)), 2000)) || exactOf(el, kind)};
  }

  function choose(el) {
    if (!el) model.selection = null;
    else {
      const anchor = anchorFor(ui.current.root, el);
      const label = anchor.exact === anchor.kind ? words.kinds[anchor.kind] : clip(anchor.exact, 100);
      model.selection = {...anchor, label};
    }
    ui.selection = {root: ui.current.root, anchor: model.selection, el};
  }

  function meaningful(root, target) {
    if (!root || !target || !root.contains(target)) return null;
    const atomic = target.closest("svg, x-chart");
    if (atomic && objectKind(atomic)) return atomic.closest("x-chart") || atomic;
    while (target && target !== root) {
      if (objectKind(target) && (editable() || !["td", "th"].includes(target.localName))) return target;
      target = target.parentElement;
    }
    return null;
  }

  function bounds(el, outside) {
    const {left, top, right, bottom} = el.getBoundingClientRect();
    const x = Math.max(outside.left, Math.min(left, outside.right));
    const y = Math.max(outside.top, Math.min(top, outside.bottom));
    return {x, y, width: Math.max(0, Math.min(right, outside.right) - x),
      height: Math.max(0, Math.min(bottom, outside.bottom) - y)};
  }

  function position(el, left, top) {
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
  }

  function placeOutline(outline, target, box, canvas) {
    outline.hidden = !target;
    if (!target) return;
    const {x, y, width, height} = bounds(target, canvas);
    outline.hidden = !width || !height;
    const room = 3;                             // around the words, never over them
    position(outline, x - box.left - room, y - box.top - room);
    outline.style.width = `${width + 2 * room}px`;
    outline.style.height = `${height + 2 * room}px`;
  }

  function selectedElement() {
    const root = ui.current.root, anchor = model.selection;
    if (!anchor || !root) return null;
    if (ui.selection?.root !== root || ui.selection.anchor !== anchor)
      ui.selection = {root, anchor, el: resolveAnchor(root, anchor)};
    return ui.selection.el;
  }

  function slideEdit(id, mutate, options = {}) {
    const slide = model.slides.get(id);
    if (!slide) return false;
    const root = sourceOf(slide).cloneNode(true);
    const path = mutate(root);
    if (path === false) return false;
    return queueEdit({slides: {[id]: root.outerHTML}}, {...options, path: id === model.slide ? path : undefined});
  }

  function objectEdit(mutate, key) {
    const selected = selectedElement();
    if (!selected || !editable()) return;
    const path = childPath(ui.current.root, selected);
    return slideEdit(model.slide, root => {
      const target = atPath(root, path);
      return target ? mutate(target) ?? childPath(root, target) : false;
    }, {key});
  }

  function inlineContent(parent, content) {
    for (const part of content) {
      if (string(part)) parent.append(part);
      else {
        const el = node(part.tag);
        for (const [key, value] of Object.entries(part.attrs)) el.setAttribute(key, value);
        inlineContent(el, part.children);
        parent.append(el);
      }
    }
  }

  function editTarget(target) {
    const root = ui.current.root;
    if (!root?.contains(target)) return null;
    const cell = target.closest("td, th");
    if (cell) return cell;
    if (objectKind(target) === "text") {
      return target.closest("h1, h2, h3, h4, p, li, blockquote, pre, figcaption, caption") || target;
    }
    return target.localName === "table" ? target.querySelector("td, th") : null;
  }

  function beginText(target, event) {
    if (!editable() || editor || !target) return;
    const path = childPath(ui.current.root, target);
    if (path === null || !atPath(sourceOf(model.slides.get(model.slide)), path)) return;
    choose(target);
    const styles = new WeakMap(Array.from(target.querySelectorAll("span[style]"), el => [el, el.getAttribute("style")]));
    editor = {el: target, path, key: slideKey(model.slide), slide: model.slide, before: target.innerHTML,
      styles, base: saving.bases.get(slideKey(model.slide)) || saving.host, visible: model.state};
    target.contentEditable = "true";
    target.focus({preventScroll: true});
    const range = document.createRange();
    const caret = event && document.caretPositionFromPoint?.(event.clientX, event.clientY);
    const webkit = event && !caret && document.caretRangeFromPoint?.(event.clientX, event.clientY);
    const hit = caret?.offsetNode || webkit?.startContainer;
    if (hit && target.contains(hit)) range.setStart(hit, caret?.offset ?? webkit.startOffset);
    else {
      range.selectNodeContents(target);
      range.collapse(false);
    }
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    refresh();
  }

  function beginField(el, key) {
    if (!model.can.edit || presenting() || editor) return;
    editor = {el, key, slide: slideField(key), before: key === "title" ? model.state.title : ui.current.noteText,
      base: saving.bases.get(key) || saving.host, visible: model.state};
  }

  function finishText() {
    if (!editor) return true;
    if (editor.composing) {
      editor.finish = true;
      return false;
    }
    const active = editor;
    editor = null;
    ui.app?.classList.remove("is-typing");
    const {el, key, slide, path, base, before} = active;
    let changed = false;
    if (path !== undefined) {
      el.removeAttribute("contenteditable");
      if (el.innerHTML !== before) {
        const groups = filterInline(el, link => links.get(link) || link.getAttribute("href"), span => active.styles.get(span));
        changed = slideEdit(slide, root => {
          const target = atPath(root, path);
          if (!target) return false;
          target.replaceChildren();
          if (hasInlineText(groups[0])) inlineContent(target, groups[0]);
          let previous = target;
          for (const group of groups.slice(1)) {
            const item = node("li");
            inlineContent(item, group);
            previous.after(item);
            previous = item;
          }
          return path;
        }, {base, key: `${key}/${path}/text`});
      }
    } else if (el.value !== before) {
      if (key === "title") {
        const title = clip(el.value.trim(), 120) || before;
        changed = queueEdit({slides: {}, title}, {base, key: "title"});
      } else {
        changed = slideEdit(slide, root => {
          let note = root.lastElementChild;
          if (note?.localName !== "aside") root.append(note = node("aside"));
          note.textContent = el.value;
        }, {base, key: `${key}/notes`});
      }
    }
    if (!changed) {
      // Rebuild if the browser changed markup which filtered to the same source.
      if (path !== undefined && el.innerHTML !== before) ui.current.html = null;
      renderDraft(path);
    }
    return true;
  }

  function insertText(value, listItem = false) {
    const fragment = node("div");
    value.split(/\r\n?|\n/).forEach((line, i) => {
      if (i) {
        const br = node("br");
        if (listItem) br.setAttribute("data-deck-item", "");
        fragment.append(br);
      }
      fragment.append(line);
    });
    document.execCommand("insertHTML", false, fragment.innerHTML);
    reportDirty();
  }

  function formatMark(mark) {
    document.execCommand("styleWithCSS", false, false);
    document.execCommand(mark);
    reportDirty();
  }

  function typingKey(event) {
    if (!editor?.el.contains(event.target) && !event.target.closest?.("input, textarea, select, [contenteditable]")) return false;
    if (event.isComposing || editor?.composing || event.keyCode === 229) return true;
    if (event.key === "Escape" && editor) {
      event.preventDefault();
      const active = editor.el;
      finishText();
      if (active.isConnected) active.blur();
      ui.stage.focus({preventScroll: true});
    } else if (editor?.path !== undefined) {
      const mark = {b: "bold", i: "italic", u: "underline"}[event.key.toLowerCase()];
      if ((event.metaKey || event.ctrlKey) && !event.altKey && mark) {
        event.preventDefault();
        formatMark(mark);
      } else if (event.key === "Enter") {
        event.preventDefault();
        insertText("\n", editor.el.localName === "li");
      }
    } else if (editor?.key === "title" && event.key === "Enter") {
      event.preventDefault();
      editor.el.blur();
    }
    return true;
  }

  const handles = ["nw", "n", "ne", "w", "e", "sw", "s", "se"];
  const numberOf = value => Number.parseFloat(value) || 0;
  const px = value => `${Math.round(value * 100) / 100}px`;

  function geometry(target) {
    const scale = ui.current.scale || 1;
    const canvas = ui.current.frame.getBoundingClientRect();
    const boxOf = el => {
      const rect = el.getBoundingClientRect();
      return {x: (rect.left - canvas.left) / scale, y: (rect.top - canvas.top) / scale,
        w: rect.width / scale, h: rect.height / scale};
    };
    const box = boxOf(target), css = getComputedStyle(target), padding = getComputedStyle(ui.current.root);
    const offset = (axis, margin) => css[axis] !== "auto" ? numberOf(css[axis]) :
      css.position === "absolute" ? target[axis === "left" ? "offsetLeft" : "offsetTop"] - numberOf(css[margin]) : 0;
    const {width, height} = viewOf(model);
    const xs = [width / 2, numberOf(padding.paddingLeft) || width * .05,
      width - (numberOf(padding.paddingRight) || width * .05)];
    const ys = [height / 2, numberOf(padding.paddingTop) || height * .05,
      height - (numberOf(padding.paddingBottom) || height * .05)];
    const neighbours = new Set([...target.parentElement.children, ...ui.current.root.children]);
    for (const el of neighbours) {
      if (el.contains(target) || target.contains(el) || !el.getClientRects().length) continue;
      const {x, y, w, h} = boxOf(el);
      xs.push(x, x + w / 2, x + w);
      ys.push(y, y + h / 2, y + h);
    }
    return {box, scale, xs, ys, width: numberOf(css.width) || box.w, height: numberOf(css.height) || box.h,
      left: offset("left", "marginLeft"), top: offset("top", "marginTop"),
      rightAnchored: css.right !== "auto", bottomAnchored: css.bottom !== "auto",
      absolute: css.position === "absolute", inline: css.display === "inline", image: target.localName === "img"};
  }

  function layoutChange(start, dx, dy, handle = "", alt = true, shift = false) {
    const {x, y, w, h} = start.box;
    const west = handle.includes("w"), east = handle.includes("e");
    const north = handle.includes("n"), south = handle.includes("s");
    const edges = (at, size, delta, near, far) => handle ? near ? [at + delta] :
      far ? [at + size + delta] : [] : [at + delta, at + size / 2 + delta, at + size + delta];
    const sx = !alt && snapAxis(edges(x, w, dx, west, east), start.xs, Math.min(24, 6 / start.scale));
    const sy = !alt && snapAxis(edges(y, h, dy, north, south), start.ys, Math.min(24, 6 / start.scale));
    dx += sx?.delta || 0;
    dy += sy?.delta || 0;
    const properties = {};
    if (!handle) {
      if (dx) {
        properties.left = px(start.left + dx);
        if (start.rightAnchored) {
          properties.right = "auto";
          if (start.absolute) properties.width = px(start.width);
        }
      }
      if (dy) {
        properties.top = px(start.top + dy);
        if (start.bottomAnchored) {
          properties.bottom = "auto";
          if (start.absolute) properties.height = px(start.height);
        }
      }
    } else {
      let width = Math.max(8, start.width + (west ? -dx : east ? dx : 0));
      let height = Math.max(8, start.height + (north ? -dy : south ? dy : 0));
      if (start.image && !shift && start.width > 0 && start.height > 0) {
        const ratio = start.width / start.height;
        if (!(north || south) || (west || east) && Math.abs(dx) >= Math.abs(dy * ratio)) height = width / ratio;
        else width = height * ratio;
      }
      if (width !== start.width) properties.width = px(width);
      if (height !== start.height) properties.height = px(height);
      if (west && properties.width) properties.left = px(start.left + start.width - width);
      if (north && properties.height) properties.top = px(start.top + start.height - height);
      if (start.inline && !start.image && (properties.width || properties.height)) properties.display = "inline-block";
    }
    if (!start.absolute && (properties.left || properties.top)) properties.position = "relative";
    if (start.absolute && properties.width) properties.right = "auto";
    if (start.absolute && properties.height) properties.bottom = "auto";
    return {properties, guides: [sx?.guide, sy?.guide]};
  }

  function dragPointer(event) {
    if (event.type === "pointerdown") {
      if (!editable() || editor || phone() || event.button !== 0) return false;
      const handle = event.target.dataset.handle;
      if (!handle && (event.target.closest("button, a") || !ui.current.root?.contains(event.target))) return false;
      const target = handle ? selectedElement() : meaningful(ui.current.root, event.target);
      if (!target) return false;
      // A finger moves only what is already selected: on anything else it swipes to the next slide.
      if (event.pointerType === "touch" && !handle && !selectedElement()?.contains(event.target)) return false;
      gesture = {target: event.pointerType === "touch" ? selectedElement() : target, handle, id: event.pointerId, x: event.clientX, y: event.clientY,
        geometry: geometry(target), style: target.getAttribute("style")};
      return false;
    }
    if (!gesture || event.pointerId !== gesture.id) return false;
    const active = gesture;
    if (!active.target.isConnected || !editable()) {
      gesture = null;
      ui.stage.classList.remove("is-dragging");
      return false;
    }
    const dx = event.clientX - active.x, dy = event.clientY - active.y;
    if (event.type === "pointermove") {
      if (!active.change && Math.hypot(dx, dy) < 4) return false;
      if (!active.change) {
        ui.stage.setPointerCapture(event.pointerId);
        window.getSelection()?.removeAllRanges();
        choose(active.target);
        ui.stage.classList.add("is-dragging");
      }
      const {scale} = active.geometry;
      active.change = layoutChange(active.geometry, dx / scale, dy / scale, active.handle, event.altKey, event.shiftKey);
      restoreAttribute(active.target, "style", active.style);
      Object.assign(active.target.style, active.change.properties);
      placeOverlays();
      return true;
    }
    gesture = null;
    if (!active.change) return false;
    restoreAttribute(active.target, "style", active.style);
    ui.stage.classList.remove("is-dragging");
    if (event.type === "pointerup") {
      const {scale} = active.geometry;
      const {properties} = layoutChange(active.geometry, dx / scale, dy / scale, active.handle, event.altKey, event.shiftKey);
      objectEdit(target => { Object.assign(target.style, properties); });
      pointer = {swiped: true};
    }
    placeOverlays();
    return true;
  }

  function restoreAttribute(target, attribute, value) {
    if (value === null) target.removeAttribute(attribute);
    else target.setAttribute(attribute, value);
  }

  function changeObject(action) {
    objectEdit(target => {
      const siblings = elements(target.parentElement);
      const index = siblings.indexOf(target);
      if (action === "delete") { target.remove(); return null; }
      if (action === "duplicate") {
        const copy = target.cloneNode(true);
        renameIDs(copy, target.closest("section"));
        target.after(copy);
        return childPath(copy.closest("section"), copy);
      }
      const other = siblings[index + (action === "forward" ? 1 : -1)];
      if (!other) return false;
      if (action === "forward") other.after(target);
      else other.before(target);
    });
  }

  function renameIDs(copy, root) {
    const used = new Set([root.id, ...Array.from(root.querySelectorAll("[id]"), el => el.id)]);
    const ids = new Map();
    for (const el of [copy, ...copy.querySelectorAll("[id]")]) {
      if (!el.id) continue;
      let count = 1, name;
      do { name = `${clip(el.id, 180)}-copy-${count++}`; } while (used.has(name));
      ids.set(el.id, name);
      used.add(name);
      el.id = name;
    }
    for (const el of [copy, ...copy.querySelectorAll("*")]) for (const attr of Array.from(el.attributes)) {
      if (el.namespaceURI === "http://www.w3.org/2000/svg" && attr.value.startsWith("#") &&
          ["href", "xlink:href"].includes(attr.name) && ids.has(attr.value.slice(1)))
        el.setAttribute(attr.name, `#${ids.get(attr.value.slice(1))}`);
      else if (attr.value.includes("url(#"))
        el.setAttribute(attr.name, attr.value.replace(/url\(#([^)]*)\)/g, (match, id) => ids.has(id) ? `url(#${ids.get(id)})` : match));
    }
  }

  function field(tag, label, value = "", type = "text") {
    const el = node(tag);
    if (tag === "input") el.type = type;
    el.value = value;
    el.setAttribute("aria-label", label);
    return el;
  }

  function labelled(label, control) {
    const wrapper = node("label", "", label);
    wrapper.append(control);
    return wrapper;
  }

  function selectField(label, options, value) {
    const select = field("select", label);
    for (const [id, name] of options) {
      const option = node("option", "", name);
      option.value = id;
      select.append(option);
    }
    select.value = value;
    return select;
  }

  function cssColor(value) {
    if (!CSS.supports("color", value) || /^(currentcolor|transparent|inherit|initial|unset|revert)/i.test(value)) return null;
    const ctx = colorContext ||= node("canvas").getContext("2d");
    ctx.fillStyle = "#000000";
    ctx.fillStyle = value;
    return /^#[\da-f]{6}$/i.test(ctx.fillStyle) ? ctx.fillStyle : null;
  }

  let colorContext;
  function usedColors() {
    const counts = new Map();
    const add = value => {
      const color = cssColor(value?.trim());
      if (color) counts.set(color, (counts.get(color) || 0) + 1);
    };
    const variables = [...new Set(model.state.css.match(/--[-\w]+(?=\s*:)/g) || [])];
    for (const match of model.state.css.matchAll(/--[-\w]+\s*:\s*([^;}]+)/g)) add(match[1]);
    const view = viewOf(model);
    const layout = node("div", "deck-export-layout");
    const frame = node("div", "deck-canvas");
    frame.style.width = px(view.width);
    frame.style.height = px(view.height);
    layout.append(frame);
    document.body.append(layout);
    try {
      for (const id of view.order) {
        const mounted = id === view.slide ? ui.current.root : thumbnails.get(id)?.slot?.root;
        const root = mounted || prepareSlide(view.slides.get(id), true).root;
        if (!mounted) frame.replaceChildren(root);
        for (const el of [root, ...root.querySelectorAll("*")]) {
          const css = getComputedStyle(el);
          for (const key of ["color", "backgroundColor", "borderTopColor", "fill", "stroke"]) add(css[key]);
          if (el === root || el.hasAttribute("style") || el.hasAttribute("class"))
            for (const key of variables) add(css.getPropertyValue(key));
        }
      }
    } finally { layout.remove(); }
    return [...counts].sort((a, b) => b[1] - a[1]).slice(0, 16).map(([color]) => color);
  }

  function openPanel(anchor, children, className = "") {
    ui.menu.className = `deck-menu ${className}`;
    ui.menu.replaceChildren(...children);
    ui.menu.hidden = false;
    const box = anchor.getBoundingClientRect();
    const rect = ui.menu.getBoundingClientRect();
    position(ui.menu, Math.max(4, Math.min(box.left, innerWidth - rect.width - 4)),
      box.bottom + rect.height + 4 <= innerHeight ? box.bottom + 4 : Math.max(4, box.top - rect.height - 4));
    ui.menu.anchor = anchor;
    ui.menu.querySelector("button, input, select")?.focus({preventScroll: true});
  }

  function closePanel(focus = false) {
    const anchor = ui.menu.anchor;
    const active = chartEdit;
    chartEdit = null;
    ui.menu.hidden = true;
    ui.menu.replaceChildren();
    ui.menu.anchor = null;
    if (active && saving.host !== active.base) renderDraft();
    if (focus) anchor?.focus({preventScroll: true});
  }

  function menuButton(label, action) {
    return button(label, event => {
      closePanel(true);
      action(event);
    });
  }

  function colorPanel(anchor, label, current, apply) {
    if (!finishText()) return;
    const colors = node("div", "deck-swatches");
    for (const color of usedColors()) {
      const swatch = menuButton(color, () => apply(color));
      swatch.style.backgroundColor = color;
      swatch.title = color;
      swatch.textContent = "";
      colors.append(swatch);
    }
    const custom = field("input", label, cssColor(current) || "#000000", "color");
    custom.addEventListener("change", () => { const value = custom.value; closePanel(true); apply(value); });
    openPanel(anchor.isConnected ? anchor : ui.tools.querySelector(`[aria-label="${label}"]`) || ui.tools,
      [colors, labelled("Custom", custom)]);
  }

  function updateTools(target) {
    const kind = target && objectKind(target);
    if (ui.tools.target === target && ui.tools.kind === kind && ui.tools.css === model.state.css) return;
    ui.tools.target = target;
    ui.tools.kind = kind;
    ui.tools.css = model.state.css;
    ui.tools.replaceChildren();
    if (!target) return;
    const css = getComputedStyle(target);
    const applyStyle = (property, value, key) => {
      if (finishText()) objectEdit(el => { el.style[property] = value; }, key);
    };
    const action = (label, fn, visible, className = "") => {
      const control = button(label, event => fn(event.currentTarget), className, visible);
      control.title = label;
      ui.tools.append(control);
      return control;
    };
    action(words.comment, () => { if (finishText()) askComment(false); }, `💬 ${words.comment}`);
    if (kind === "text") {
      const size = field("input", "Text size", numberOf(css.fontSize), "number");
      size.min = 1;
      size.max = 1000;
      const setSize = value => {
        if (Number.isFinite(value)) applyStyle("fontSize", px(Math.max(1, Math.min(1000, value))));
      };
      action("Decrease text size", () => setSize(size.valueAsNumber - 4), "−");
      size.addEventListener("change", () => setSize(size.valueAsNumber));
      ui.tools.append(size);
      action("Increase text size", () => setSize(size.valueAsNumber + 4), "+");
      for (const [label, command, prop, on, off, enabled, letter] of [
        ["Bold", "bold", "fontWeight", "bold", "normal", numberOf(css.fontWeight) >= 600, "B"],
        ["Italic", "italic", "fontStyle", "italic", "normal", css.fontStyle !== "normal", "I"],
        ["Underline", "underline", "textDecorationLine", "underline", "none", css.textDecorationLine.includes("underline"), "U"],
      ]) {
        const control = action(label, () => {
          if (editor?.path !== undefined) formatMark(command);
          else applyStyle(prop, enabled ? off : on);
        }, letter, `deck-format-${command}`);
        control.setAttribute("aria-pressed", String(enabled));
      }
      action("Text colour", anchor => colorPanel(anchor, "Text colour", css.color,
        value => applyStyle("color", value)), "Colour");
      const alignment = selectField("Text alignment", [["start", "Start"], ["left", "Left"], ["center", "Centre"],
        ["end", "End"], ["right", "Right"], ["justify", "Justify"]], css.textAlign);
      alignment.addEventListener("change", () => applyStyle("textAlign", alignment.value));
      ui.tools.append(alignment);
    }
    if (["group", "table", "drawing"].includes(kind))
      action("Fill colour", anchor => colorPanel(anchor, "Fill colour", css.backgroundColor,
        value => applyStyle("backgroundColor", value)), "Fill");
    if (kind === "chart") action("Edit data", chartPanel);
    if (kind === "image" && model.images.size) action("Replace image", imagePanel, "Replace");
    for (const [label, operation, icon] of [["Bring forward", "forward", "↑"], ["Send backward", "back", "↓"],
      ["Duplicate", "duplicate", "Duplicate"], ["Delete", "delete", "Delete"]]) {
      action(label, () => { if (finishText()) changeObject(operation); }, icon,
        operation === "delete" ? "" : "deck-arrange");
    }
  }

  function placeEditorTools(selected, box, canvas) {
    const visible = editable() && selected && !ui.outline.hidden;
    // On a narrow frame the tools have a row of their own. It is always there: a row that came with the selection moved
    // the slide between the two clicks of a double click, which then landed on another object.
    ui.tools.hidden = !visible && !(small() && editable());
    ui.tools.classList.toggle("is-idle", !visible);
    ui.stage.classList.toggle("can-drag", Boolean(visible) && !phone());
    ui.handles.hidden = !visible || phone() || Boolean(editor?.path !== undefined);
    if (visible) {
      updateTools(selected);
      const {x, y, width, height} = bounds(selected, canvas);
      position(ui.handles, x - box.left, y - box.top);
      ui.handles.style.width = px(width);
      ui.handles.style.height = px(height);
      ui.comment.hidden = true;                 // the tools start with it
      if (!small()) {
        // Never over the object: a second click on it must reach the object, not a button.
        ui.tools.style.maxWidth = px(box.width - 8);
        const toolsWidth = ui.tools.offsetWidth, toolsHeight = ui.tools.offsetHeight, gap = 12;
        const top = y - box.top, above = top - toolsHeight - gap, below = top + height + gap;
        const left = Math.max(4, Math.min(x - box.left + width / 2 - toolsWidth / 2, box.width - toolsWidth - 4));
        position(ui.tools, ui.stage.offsetLeft + left,
          ui.stage.offsetTop + (above >= 0 ? above : Math.min(below, box.height - toolsHeight - 4)));
      } else ui.tools.style.removeProperty("max-width");
    }
    const guides = gesture?.change?.guides || [];
    for (const [i, guide] of ui.guides.entries()) {
      guide.hidden = guides[i] === undefined;
      if (!guide.hidden) {
        const at = guides[i] * ui.current.scale;
        position(guide, canvas.left - box.left + (i ? 0 : at), canvas.top - box.top + (i ? at : 0));
        if (i) guide.style.width = px(canvas.width);
        else guide.style.height = px(canvas.height);
      }
    }
  }

  function imagePanel(anchor) {
    const options = [...model.images.keys()].map(path => menuButton(path.slice(7),
      () => objectEdit(target => { target.setAttribute("src", path); })));
    openPanel(anchor, options);
  }

  function chartPanel(anchor) {
    const path = childPath(ui.current.root, selectedElement());
    const key = slideKey(model.slide);
    const active = {path, key, slide: model.slide, base: saving.bases.get(key) || saving.host, visible: model.state};
    const target = atPath(sourceOf(model.slides.get(active.slide)), path);
    let data;
    try { data = parseChart(target.textContent); }
    catch { data = {type: "bar", labels: ["Label"], series: [{name: "Series", values: [0]}]}; }
    const scroll = node("div", "deck-chart-grid");
    const type = selectField("Chart type", [...chartTypes].map(kind => [kind, kind]), data.type);
    const colors = field("input", "Chart colours", data.colors?.join(", ") || "");
    const error = node("p");
    error.setAttribute("role", "alert");
    function drawGrid() {
      const table = node("table");
      const header = table.insertRow();
      header.insertCell().textContent = "Labels";
      data.series.forEach((series, i) => {
        const input = field("input", `Series ${i + 1}`, series.name);
        input.addEventListener("input", () => { series.name = input.value; });
        header.insertCell().append(input);
      });
      data.labels.forEach((label, i) => {
        const row = table.insertRow();
        const input = field("input", `Label ${i + 1}`, label);
        input.addEventListener("input", () => { data.labels[i] = input.value; });
        row.insertCell().append(input);
        data.series.forEach((series, j) => {
          const value = field("input", `Value ${i + 1}, series ${j + 1}`, series.values[i], "number");
          value.step = "any";
          value.addEventListener("input", () => { series.values[i] = value.valueAsNumber; });
          row.insertCell().append(value);
        });
      });
      scroll.replaceChildren(table);
    }
    drawGrid();
    const controls = node("div", "deck-panel-actions");
    controls.append(button("Add row", () => {
      data.labels.push("");
      data.series.forEach(series => series.values.push(0));
      drawGrid();
    }), button("Remove last row", () => {
      if (data.labels.length <= 1) return;
      data.labels.pop();
      data.series.forEach(series => series.values.pop());
      drawGrid();
    }), button("Add series", () => {
      data.series.push({name: "", values: data.labels.map(() => 0)});
      drawGrid();
    }), button("Remove last series", () => {
      if (data.series.length <= 1) return;
      data.series.pop();
      drawGrid();
    }), button("Apply", () => {
      const chosen = colors.value.trim() ? colors.value.split(/,(?![^()]*\))/).map(value => value.trim()) : [];
      if (chosen.some(value => !CSS.supports("color", value)) ||
          data.series.some(series => !series.values.every(Number.isFinite))) {
        error.textContent = "Enter a number in every cell and use valid CSS colours.";
        return;
      }
      data.type = type.value;
      if (chosen.length || data.colors) data.colors = chosen;
      slideEdit(active.slide, root => {
        const chart = atPath(root, path);
        if (!chart) return false;
        chart.textContent = JSON.stringify(data);
        return path;
      }, {base: active.base});
      closePanel(true);
    }), menuButton("Cancel", () => {}));
    chartEdit = active;
    openPanel(anchor, [labelled("Type", type), labelled("Colours", colors), scroll, controls, error], "deck-chart-panel");
  }

  function placeOverlays() {
    const root = ui.current.root;
    ui.overlay.hidden = model.mode !== "edit" || !root;
    if (ui.overlay.hidden) {
      ui.tools.hidden = true;
      return;
    }
    const box = ui.overlay.getBoundingClientRect();
    const canvas = ui.current.frame.getBoundingClientRect();
    const selected = selectedElement();
    placeOutline(ui.hover, selected === model.hover ? null : model.hover, box, canvas);
    placeOutline(ui.outline, selected, box, canvas);
    ui.comment.hidden = !selected || ui.outline.hidden;
    if (!ui.comment.hidden) {
      const {x, y, width, height} = bounds(selected, canvas);
      const left = Math.max(0, Math.min(x + width - box.left + 6, box.width - ui.comment.offsetWidth - 4));
      const above = y - box.top - ui.comment.offsetHeight - 4;
      const top = above >= 0 ? above : Math.min(box.height - ui.comment.offsetHeight, y + height - box.top + 4);
      position(ui.comment, left, Math.max(0, top));
    }
    placeEditorTools(selected, box, canvas);
    const positions = new Map();
    for (const {button: pin, target} of pins.values()) {
      const {x, y, width} = bounds(target, canvas);
      const key = `${x + width}/${y}`;
      const offset = positions.get(key) || 0;
      positions.set(key, offset + 1);
      const left = Math.min(box.width - pin.offsetWidth, x + width - box.left - pin.offsetWidth * (offset + 1));
      position(pin, Math.max(0, left), Math.min(box.height - pin.offsetHeight, Math.max(0, y - box.top)));
    }
  }

  function updatePins(view) {
    const root = ui.current.root;
    const visible = new Set();
    if (root && view.mode === "edit") for (const thread of view.open.get(view.slide) || []) {
      visible.add(thread.id);
      const target = resolveAnchor(root, thread.anchor);
      if (!pins.has(thread.id)) {
        const pin = button(words.thread, () => send("thread", {id: thread.id}), "deck-pin");
        pins.set(thread.id, {button: pin, target: root});
        ui.overlay.append(pin);
      }
      const entry = pins.get(thread.id);
      entry.target = target || ui.current.frame;
      entry.button.textContent = thread.n;
      const label = `${words.thread} ${thread.n}${view.slideTitle ? ` · ${view.slideTitle}` : ""}` +
        (target ? "" : ` · ${words.changed}`);
      entry.button.title = label;
      entry.button.setAttribute("aria-label", label);
    }
    for (const [id, pin] of pins) if (!visible.has(id)) {
      pin.button.remove();
      pins.delete(id);
    }
  }

  function slideSelection(id) {
    return model.mode === "grid" && model.markedSlides.has(id) ?
      model.order.filter(item => model.markedSlides.has(item)) : [id];
  }

  function markSlide(id, extend = false) {
    if (extend) {
      const from = model.order.indexOf(slideAnchor || model.slide), to = model.order.indexOf(id);
      const first = from < 0 ? to : from;
      model.markedSlides = new Set(model.order.slice(Math.min(first, to), Math.max(first, to) + 1));
    } else {
      if (model.markedSlides.has(id)) model.markedSlides.delete(id);
      else model.markedSlides.add(id);
      slideAnchor = id;
    }
    refresh();
  }

  function clickThumbnail(event, id) {
    if (model.can.edit && model.mode === "grid" && (event.metaKey || event.ctrlKey || event.shiftKey)) {
      markSlide(id, event.shiftKey);
      return;
    }
    slideAnchor = id;
    model.markedSlides.clear();
    goTo(id);
    if (model.mode === "grid") {
      setMode("edit");
      keepThumbnailVisible();
    }
  }

  function newSlideID(id, additions) {
    let result, count = 1;
    do { result = `${id.slice(0, 48)}-${count++}`; }
    while (model.slides.has(result) || saving.host.slides.some(slide => slide.id === result) ||
      Object.hasOwn(saving.draft.slides, result) || Object.hasOwn(additions, result));
    return result;
  }

  function slideAction(id, action) {
    if (!model.can.edit || presenting() || !finishText()) return;
    const focused = document.activeElement?.closest(".deck-thumbnail-wrap");
    const ids = slideSelection(id);
    const order = model.order.slice(), skipped = new Set(model.skipped);
    const changes = {slides: {}};
    let next;
    if (action === "add" || action === "duplicate") {
      if (order.length + (action === "add" ? 1 : ids.length) > 300) return;
      const made = [];
      for (const original of action === "add" ? [id] : ids) {
        const target = newSlideID(original || "slide", changes.slides);
        const source = model.slides.get(original);
        const root = source ? sourceOf(source).cloneNode(action === "duplicate") : node("section");
        root.id = target;
        if (action === "add") {
          for (const attribute of Array.from(root.attributes)) {
            if (!["class", "style", "id"].includes(attribute.name)) root.removeAttribute(attribute.name);
          }
          for (const prop of Array.from(root.style)) if (!prop.startsWith("background") && !prop.startsWith("--"))
            root.style.removeProperty(prop);
          const drawn = original === model.slide && ui.current.root || thumbnails.get(original)?.slot?.root;
          if (drawn) {
            const css = getComputedStyle(drawn);
            for (const prop of ["backgroundColor", "backgroundImage", "backgroundSize", "backgroundPosition",
              "backgroundRepeat", "backgroundOrigin", "backgroundClip", "backgroundAttachment"])
              root.style[prop] = css[prop];
          }
          root.append(node("h1", "", "Slide title"));
        } else if (skipped.has(original)) skipped.add(target);
        setField(changes, slideKey(target), root.outerHTML);
        made.push(target);
      }
      order.splice(order.indexOf(action === "add" ? id : ids.at(-1)) + 1, 0, ...made);
      next = made[0];
      if (action === "duplicate" && model.mode === "grid") model.markedSlides = new Set(made);
    } else if (action === "delete") {
      for (const item of ids) {
        setField(changes, slideKey(item), null);
        skipped.delete(item);
        order.splice(order.indexOf(item), 1);
      }
      ids.forEach(item => model.markedSlides.delete(item));
    } else {
      for (const item of ids) {
        if (action === "skip") skipped.add(item);
        else skipped.delete(item);
      }
    }
    changes.order = order;
    changes.skipped = order.filter(item => skipped.has(item));
    if (!queueEdit(changes)) return;
    if (focused && !focused.isConnected) {
      (thumbnails.get(model.slide)?.tile ||
        (matchMedia("(width < 760px)").matches ? ui.more : ui.all)).focus({preventScroll: true});
    }
    if (next) goTo(next);
    if (action === "add") {
      setMode("edit");
      beginText(ui.current.root.querySelector("h1"));
    }
  }

  function slideMenu(id, anchor) {
    if (!model.can.edit || presenting()) return;
    const ids = id ? slideSelection(id) : [];
    const options = [menuButton("Add slide after", () => slideAction(id, "add"))];
    if (id) {
      if (model.mode === "grid")
        options.unshift(menuButton(model.markedSlides.has(id) ? "Deselect slide" : "Select slide", () => markSlide(id)));
      options.push(menuButton("Duplicate", () => slideAction(id, "duplicate")));
      if (model.order.indexOf(ids[0]) > 0) options.push(menuButton("Move earlier", () => shiftSlides(id, -1)));
      if (model.order.indexOf(ids.at(-1)) < model.order.length - 1)
        options.push(menuButton("Move later", () => shiftSlides(id, 1)));
      if (ids.some(item => !model.skipped.has(item))) options.push(menuButton("Skip", () => slideAction(id, "skip")));
      if (ids.some(item => model.skipped.has(item))) options.push(menuButton("Unskip", () => slideAction(id, "unskip")));
      options.push(menuButton("Delete", () => slideAction(id, "delete")));
    }
    openPanel(anchor, options);
  }

  function moveSlides(ids, to, after) {
    if (!model.can.edit || presenting() || !ids.length || ids.includes(to) || !finishText()) return;
    const order = model.order.filter(id => !ids.includes(id));
    const index = order.indexOf(to);
    if (index < 0) return;
    order.splice(index + Number(after), 0, ...ids);
    queueEdit({slides: {}, order});
  }

  function shiftSlides(id, direction) {
    const ids = slideSelection(id);
    const edge = model.order.indexOf(direction < 0 ? ids[0] : ids.at(-1));
    const target = model.order[edge + direction];
    if (target) moveSlides(ids, target, direction > 0);
    thumbnails.get(id)?.tile.focus({preventScroll: true});
  }

  function thumbnailEvents(item, id) {
    const {tile, wrap, menu} = item;
    let press, pointerType, openFromPress = false;
    const stop = () => { clearTimeout(press?.timer); press = null; };
    const openFromTouch = () => {
      stop();
      if (openFromPress) return;
      openFromPress = true;
      slideMenu(id, menu);
    };
    wrap.addEventListener("contextmenu", event => {
      if (!model.can.edit) return;
      event.preventDefault();
      if (event.pointerType === "touch" || event.pointerType === "pen" || press || openFromPress)
        openFromTouch();
      else slideMenu(id, menu);
    });
    tile.addEventListener("click", event => {
      if (!openFromPress || event.detail === 0) return;
      openFromPress = false;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    tile.addEventListener("pointerdown", event => {
      openFromPress = false;
      pointerType = event.pointerType;
      item.dragByPointer = pointerType === "mouse";
      tile.draggable = Boolean(model.can.edit) && item.dragByPointer;
      stop();
      if (!model.can.edit || !event.isPrimary || pointerType === "mouse") return;
      press = {x: event.clientX, y: event.clientY, timer: setTimeout(openFromTouch, 500)};
    });
    tile.addEventListener("pointermove", event => {
      if (press && Math.hypot(event.clientX - press.x, event.clientY - press.y) > 10) stop();
    });
    for (const name of ["pointerup", "pointercancel", "pointerleave"]) tile.addEventListener(name, stop);
    tile.addEventListener("dragstart", event => {
      if (!model.can.edit || (pointerType && pointerType !== "mouse") || openFromPress || !event.dataTransfer) {
        event.preventDefault();
        return;
      }
      stop();
      draggedSlides = slideSelection(id);
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", id);
    });
    tile.addEventListener("dragend", () => { draggedSlides = null; });
    wrap.addEventListener("dragover", event => {
      if (!draggedSlides || draggedSlides.includes(id)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    });
    wrap.addEventListener("drop", event => {
      if (!draggedSlides) return;
      event.preventDefault();
      const rect = tile.getBoundingClientRect();
      const after = model.mode === "grid" || matchMedia("(width < 760px)").matches ?
        event.clientX > rect.left + rect.width / 2 : event.clientY > rect.top + rect.height / 2;
      moveSlides(draggedSlides, id, after);
      draggedSlides = null;
    });
  }

  function thumbnail(id) {
    const preview = node("span", "deck-thumbnail-preview");
    preview.setAttribute("aria-hidden", "true");
    const label = node("span", "deck-thumbnail-label");
    const tile = button(words.slide, event => clickThumbnail(event, id), "deck-thumbnail", "");
    tile.dataset.slide = id;
    tile.append(preview, label);
    const wrap = node("div", "deck-thumbnail-wrap");
    const menu = button("Slide actions", () => slideMenu(id, menu), "deck-slide-menu", "⋯");
    menu.setAttribute("aria-haspopup", "true");
    wrap.append(tile, menu);
    thumbnails.set(id, {tile, preview, label, wrap, menu});
    thumbnailEvents(thumbnails.get(id), id);
    intersection.observe(tile);
    return thumbnails.get(id);
  }

  function updateThumbnails(view, changed) {
    for (const [id, item] of thumbnails) {
      if (view.slides.has(id)) continue;
      intersection.unobserve(item.tile);
      clearTimeout(item.highlight);
      if (item.slot) resize.unobserve(item.preview);
      unobserveCharts(item.preview);
      item.wrap.remove();
      thumbnails.delete(id);
    }
    for (const [i, id] of view.order.entries()) {
      const item = thumbnails.get(id) || thumbnail(id);
      if (ui.rail.children[i] !== item.wrap) ui.rail.insertBefore(item.wrap, ui.rail.children[i] || null);
      const skipped = view.skipped.has(id), count = view.open.get(id)?.length || 0;
      item.tile.classList.toggle("is-skipped", skipped);
      item.tile.classList.toggle("is-current", id === view.slide);
      item.tile.classList.toggle("is-marked", model.can.edit && view.mode === "grid" && model.markedSlides.has(id));
      if (model.can.edit && view.mode === "grid") item.tile.setAttribute("aria-pressed", String(model.markedSlides.has(id)));
      else item.tile.removeAttribute("aria-pressed");
      item.tile.draggable = Boolean(model.can.edit) &&
        (item.dragByPointer ?? matchMedia("(any-pointer: fine)").matches);
      item.menu.hidden = !model.can.edit;
      const title = slideTitle(view.slides.get(id));
      const slideLabel = `${words.slide} ${i + 1}${title ? ` · ${title}` : ""}`;
      item.menu.setAttribute("aria-label", `Actions for ${slideLabel}`);
      if (id === view.slide) item.tile.setAttribute("aria-current", "true");
      else item.tile.removeAttribute("aria-current");
      const label = `${i + 1}${skipped ? ` · ${words.skipped}` : ""}${count ? ` · 💬 ${count}` : ""}`;
      if (item.label.textContent !== label) item.label.textContent = label;
      item.tile.setAttribute("aria-label", slideLabel + (skipped ? ` · ${words.skipped}` : "") +
        (count ? ` · ${words.comments} ${count}` : ""));
      item.preview.style.aspectRatio = `${view.width} / ${view.height}`;
      if (item.slot) mount(item.slot, view.slides.get(id), view, true);
      if (changed.has(id)) {
        clearTimeout(item.highlight);
        item.tile.classList.add("is-changed");
        item.highlight = setTimeout(() => item.tile.classList.remove("is-changed"), 850);
      }
    }
  }

  function tickClock() {
    const seconds = Math.max(0, Math.floor((Date.now() - model.started) / 1000));
    const time = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .map(n => String(n).padStart(2, "0")).join(":");
    ui.elapsed.textContent = time;
    ui.clock.textContent = new Date().toLocaleTimeString(undefined, {hour: "numeric", minute: "2-digit"});
  }

  function render(view, changed = new Set()) {
    ui.app.dataset.mode = view.mode;
    // With a phone's keyboard up there is room for the slide and the tools, nothing else.
    ui.app.classList.toggle("is-typing", editor?.path !== undefined && phone());
    const presenter = view.mode === "presenter";
    const editing = view.mode === "edit";
    ui.rail.hidden = view.mode === "present" || presenter;
    ui.stage.hidden = view.mode === "grid";
    ui.footer.hidden = view.mode === "present";
    ui.side.hidden = !presenter && !(editing && view.notes);
    ui.upNext.hidden = !presenter;
    ui.presentNotes.hidden = !editing;
    ui.times.hidden = !presenter;
    ui.reset.hidden = !presenter;
    ui.present.hidden = !editing;
    ui.notesToggle.hidden = !editing;
    const notesOpen = editing && view.notes;
    ui.notesToggle.setAttribute("aria-expanded", String(notesOpen));
    ui.notesToggle.setAttribute("aria-pressed", String(notesOpen));
    ui.all.hidden = presenter;
    ui.more.hidden = presenter;
    const inGrid = view.mode === "grid";
    const allLabel = inGrid ? words.back : words.all;
    ui.all.setAttribute("aria-label", allLabel);
    ui.all.title = allLabel;
    ui.all.setAttribute("aria-pressed", String(inGrid));
    ui.leave.hidden = !presenter;
    ui.slideComment.hidden = !editing;
    ui.slideComment.disabled = !view.slide;
    const commentLabel = view.slideTitle ? `${words.slideComment} · ${view.slideTitle}` : words.slideComment;
    ui.slideComment.setAttribute("aria-label", commentLabel);
    ui.slideComment.title = commentLabel;
    ui.stage.setAttribute("aria-label", view.slideTitle ? `${words.stage} · ${view.slideTitle}` : words.stage);
    const editingChrome = Boolean(model.can.edit) && (editing || view.mode === "grid");
    ui.title.hidden = !editingChrome;
    if (editor?.el !== ui.title && ui.title.value !== view.title) ui.title.value = view.title;
    ui.controls.hidden = !editingChrome;
    ui.addSlide.hidden = !editingChrome;
    ui.addSlide.disabled = view.total >= 300;
    ui.exports.hidden = !editingChrome;
    ui.history.hidden = !model.can.history || presenter || view.mode === "present";
    ui.more.classList.toggle("has-overflow", editingChrome || !ui.history.hidden);
    ui.previous.disabled = !view.previous;
    ui.next.disabled = !view.next;
    ui.present.disabled = !view.canPresent;
    ui.presentNotes.disabled = ui.present.disabled;
    ui.count.textContent = `${view.position + 1} / ${view.total}`;
    ui.empty.hidden = Boolean(view.slide);
    const slide = view.slides.get(view.slide);
    mount(ui.current, slide, view);
    mount(ui.preview, presenter ? view.slides.get(view.next) : null, view, true);
    ui.noNext.hidden = Boolean(view.next);
    const notes = ui.current.noteText || words.noNotes;
    if (ui.note.textContent !== notes) ui.note.textContent = notes;
    ui.notesEdit.hidden = !editable() || !view.slide;
    ui.note.hidden = !ui.notesEdit.hidden;
    if (editor?.el !== ui.notesEdit && ui.notesEdit.value !== ui.current.noteText) ui.notesEdit.value = ui.current.noteText;
    if (!ui.rail.hidden || changed.size) updateThumbnails(view, changed);
    updateFragments(view);
    updatePins(view);
    placeOverlays();
    updateSaveUI();
    const announcement = slide ? `${words.slide} ${view.index} / ${view.count}${view.slideTitle ? ` · ${view.slideTitle}` : ""}` :
      words.empty;
    if (lastAnnouncement !== announcement) {
      lastAnnouncement = announcement;
      ui.live.textContent = announcement;
    }
  }

  function refresh(changed, initial = false) {
    const view = viewOf(model);
    render(view, changed);
    if (initial) send("ready");
    const {mode, slide, index, count, title, slideTitle, selected} = view;
    send("view", {mode, slide: slide || "", index, count, title, slideTitle, selected});
  }

  function presenting() {
    return model.mode === "present" || model.mode === "presenter";
  }

  function nearest(index) {
    for (let distance = 0; distance < model.order.length; distance++) {
      for (const i of [index + distance, index - distance]) {
        const id = model.order[i];
        if (id && (!presenting() || !model.skipped.has(id))) return id;
      }
    }
    return null;
  }

  function keepThumbnailVisible() {
    const tile = thumbnails.get(model.slide)?.tile;
    if (!tile || ui.rail.hidden) return;
    const inner = tile.getBoundingClientRect(), outer = ui.rail.getBoundingClientRect();
    const delta = (start, end, min, max) => start < min ? start - min : end > max ? end - max : 0;
    ui.rail.scrollLeft += delta(inner.left, inner.right, outer.left, outer.right);
    ui.rail.scrollTop += delta(inner.top, inner.bottom, outer.top, outer.bottom);
  }

  function showSlide(id) {
    if (model.slide === id) return;
    model.slide = id;
    model.selection = null;
    ui.selection = null;
    model.hover = null;
    model.fragment = 0;
  }

  function goTo(id, el, reveal = false) {
    if (!model.slides.has(id) || (presenting() && model.skipped.has(id))) return;
    if (id !== model.slide && !finishText()) return;
    if (id !== model.slide) closePanel();
    showSlide(id);
    const view = viewOf(model);
    mount(ui.current, model.slides.get(id), view);
    if (reveal) model.fragment = ui.current.fragments.length;
    if (el !== undefined && model.mode === "edit") {
      const match = findElement(ui.current.root, el);
      choose(match === ui.current.root ? null : meaningful(ui.current.root, match));
    }
    refresh();
    keepThumbnailVisible();
  }

  function step(direction) {
    if (model.mode === "present") {
      const fragment = model.fragment + direction;
      if (fragment >= 0 && fragment <= ui.current.fragments.length) {
        model.fragment = fragment;
        refresh();
        return;
      }
    }
    const view = viewOf(model);
    goTo(direction > 0 ? view.next : view.previous, undefined, direction < 0 && model.mode === "present");
  }

  function wakePointer() {
    ui.app.classList.remove("hide-cursor");
    clearTimeout(cursorTimer);
    if (model.mode === "present") cursorTimer = setTimeout(() => ui.app.classList.add("hide-cursor"), 2000);
  }

  function setMode(mode) {
    if (mode === model.mode) return;
    if (!finishText()) {
      editor.afterComposition = () => setMode(mode);
      return;
    }
    closePanel();
    const wasPresenting = presenting();
    if (!wasPresenting) {
      scroll[model.mode] = [ui.rail.scrollLeft, ui.rail.scrollTop];
      model.beforePresent = model.mode;
    }
    model.mode = mode;
    model.hover = null;
    model.fragment = 0;
    if (mode !== "edit") model.selection = null;
    if (!model.slide || (presenting() && model.skipped.has(model.slide)))
      showSlide(nearest(Math.max(0, model.order.indexOf(model.slide))));
    if (!wasPresenting && presenting()) {
      model.started = Date.now();
      flushSave();
    }
    clearInterval(clockTimer);
    if (mode === "presenter") {
      tickClock();
      clockTimer = setInterval(tickClock, 1000);
    }
    refresh();
    if (!presenting()) [ui.rail.scrollLeft, ui.rail.scrollTop] = scroll[mode];
    if (mode === "grid") {
      keepThumbnailVisible();
      (thumbnails.get(model.slide)?.tile ||
        (matchMedia("(width < 760px)").matches ? ui.more : ui.all)).focus({preventScroll: true});
    } else ui.stage.focus({preventScroll: true});
    wakePointer();
  }

  function askPresent(notes) {
    if (!finishText()) {
      editor.afterComposition = () => askPresent(notes);
      return;
    }
    if (!model.order.some(id => !model.skipped.has(id))) return;
    const hosted = window.parent !== window || window.webkit?.messageHandlers?.shaftDeck;
    setMode(notes && !hosted ? "presenter" : "present");
    if (presenting()) send("present", {on: true, notes});
  }

  function leavePresent() {
    setMode(model.beforePresent);
    send("present", {on: false, notes: false});
  }

  function askComment(whole) {
    if (!ui.current.root) return;
    const target = whole ? ui.current.root : selectedElement();
    if (target) send("comment", {anchor: anchorFor(ui.current.root, target)});
  }

  const imageFailures = new Map();

  function requestImages() {
    const missing = [];
    for (const [path, image] of model.images) {
      if (!image.data && model.requested.get(path) !== image.sha && (imageFailures.get(path) || 0) <= 2) {
        model.requested.set(path, image.sha);
        missing.push(path);
      }
    }
    if (missing.length) send("need", {paths: missing});
  }

  function updateImages(path) {
    for (const slot of [ui.current, ui.preview, ...Array.from(thumbnails.values(), item => item.slot),
      ...(ui.conflicts.slots || [])])
      for (const image of slot?.images || [])
        if (path === undefined || image.path === path) showImage(image);
    if (path !== undefined) model.requested.delete(path);
    placeOverlays();
  }

  const slideKey = id => `slide:${id}`;
  const editKeys = edit => [...Object.keys(edit.slides).map(slideKey), ...metadata.filter(key => Object.hasOwn(edit, key))];
  function slideField(key) {
    return key.startsWith("slide:") ? key.slice(6) : null;
  }
  function getField(edit, key) {
    const id = slideField(key);
    return id ? Object.hasOwn(edit.slides, id) ? edit.slides[id] : undefined : edit[key];
  }
  function setField(edit, key, value) {
    const id = slideField(key);
    if (id) {
      if (value === undefined) delete edit.slides[id];
      else Object.defineProperty(edit.slides, id, {value, enumerable: true, writable: true, configurable: true});
    } else if (value === undefined) delete edit[key];
    else edit[key] = value;
  }

  function stateField(state, key, fingerprint = false) {
    const id = slideField(key);
    if (!id) return state[key];
    const slide = state.slides.find(slide => slide.id === id);
    return fingerprint ? slide?.sha ?? "none" : slide?.html ?? null;
  }

  function projectedState(host, draft, editor, chartEdit) {
    const slides = new Map(host.slides.map(slide => [slide.id, slide]));
    const state = {...host};
    const editing = editor || chartEdit;
    const active = editing?.visible;
    for (const [id, html] of Object.entries(draft.slides)) {
      if (html === null) slides.delete(id);
      else if (html !== slides.get(id)?.html) slides.set(id, {id, html, sha: slides.get(id)?.sha || "none"});
    }
    for (const key of metadata) if (Object.hasOwn(draft, key)) state[key] = draft[key];
    if (active && (editor || getField(draft, editing.key) === undefined)) {
      const id = slideField(editing.key);
      if (id) slides.set(id, active.slides.find(slide => slide.id === id));
      else state[editing.key] = active[editing.key];
    }
    if (editor?.path !== undefined) {
      state.css = active.css;
      state.size = active.size;
    }
    state.slides = [...slides.values()];
    if (active && slideField(editing.key) && !state.order.includes(editing.slide)) {
      state.order = state.order.slice();
      state.order.splice(Math.max(0, active.order.indexOf(editing.slide)), 0, editing.slide);
    }
    return state;
  }

  function renderDraft(path) {
    applyState(projectedState(saving.host, saving.draft, editor, chartEdit));
    if (path !== undefined) {
      choose(atPath(ui.current.root, path));
      refresh();
    }
  }

  function pruneUndo(keys) {
    for (const stack of [saving.undo, saving.redo]) {
      for (let i = stack.length - 1; i >= 0; i--) {
        const {before, after} = stack[i];
        const touched = editKeys(after);
        if (!touched.some(key => keys.has(key))) continue;
        if (touched.some(key => metadata.includes(key))) {
          stack.splice(i, 1);
          continue;
        }
        for (const key of touched) if (keys.has(key)) {
          setField(before, key, undefined);
          setField(after, key, undefined);
        }
        if (!editKeys(after).length) stack.splice(i, 1);
      }
    }
  }

  function acceptHost(state, acknowledged = {slides: {}}, initial = false) {
    const old = saving.host;
    const changed = diffState(old, state);
    const keys = new Set([...changed.changed, ...changed.removed].map(slideKey));
    for (const key of metadata) if (!equalEdit(old[key], state[key])) keys.add(key);
    for (const key of keys) {
      if (getField(acknowledged, key) !== undefined || getField(saving.draft, key) !== undefined) keys.delete(key);
    }
    // Drop older undo now, even when the editor is still showing an earlier version of this slide.
    pruneUndo(keys);
    saving.host = state;
    for (const [key, conflict] of saving.conflicts) conflict.other = stateField(state, key);
    applyState(projectedState(saving.host, saving.draft, editor, chartEdit), initial);
  }

  function queueEdit(changes, {key, base = saving.host, history = true, path} = {}) {
    const before = {slides: {}}, after = {slides: {}};
    for (const field of editKeys(changes)) {
      const value = getField(changes, field);
      const old = stateField(model.state, field);
      if (equalEdit(old, value)) continue;
      setField(before, field, old);
      setField(after, field, value);
      if (!saving.bases.has(field)) saving.bases.set(field, base);
      if (saving.conflicts.has(field)) saving.conflicts.get(field).mine = value;
    }
    if (!editKeys(after).length) return false;
    if (history) {
      pushUndo(saving.undo, {before, after, key, time: Date.now()});
      saving.redo.length = 0;
    }
    saving.draft = mergeEdits(saving.draft, after);
    for (const field of editKeys(after)) {
      if ((!saving.flight || getField(saving.flight.draft, field) === undefined) &&
          !saving.conflicts.has(field) && equalEdit(getField(after, field), stateField(saving.bases.get(field), field))) {
        if (!equalEdit(stateField(saving.host, field, true), stateField(saving.bases.get(field), field, true)))
          pruneUndo(new Set([field]));
        clearDraft(field);
      }
    }
    renderDraft(path);
    scheduleSave();
    return true;
  }

  function undo(redo = false) {
    const from = redo ? saving.redo : saving.undo;
    const to = redo ? saving.undo : saving.redo;
    const entry = from.pop();
    if (!entry) return;
    entry.key = null;
    to.push(entry);
    queueEdit(redo ? entry.after : entry.before, {history: false});
    updateSaveUI();
  }

  function needsManifest(edit) {
    return metadata.some(key => Object.hasOwn(edit, key)) || Object.entries(edit.slides).some(([id, html]) =>
      html === null || stateField(saving.bases.get(slideKey(id)), slideKey(id)) === null);
  }

  function scheduleSave() {
    clearTimeout(saving.timer);
    saving.timer = setTimeout(flushSave, 600);
    updateSaveUI();
  }

  function flushSave() {
    clearTimeout(saving.timer);
    saving.timer = null;
    if (!model.can.edit || saving.flight || saving.reason || saving.conflicts.size) return;
    const rebased = rebaseDraft(saving.host, editKeys(saving.draft));
    if (saving.conflicts.size) saving.reason = "The deck changed while you were editing.";
    if (rebased || saving.conflicts.size) renderDraft();
    if (saving.conflicts.size) return;
    const draft = saving.draft;
    const keys = editKeys(draft);
    if (!keys.length) return;
    const base = {slides: {}};
    for (const id of Object.keys(draft.slides))
      Object.defineProperty(base.slides, id, {value: stateField(saving.bases.get(slideKey(id)), slideKey(id), true),
        enumerable: true});
    if (needsManifest(draft)) {
      base.deck = saving.host.sha;
      if (!string(base.deck) || !base.deck) {
        saving.reason = "The host did not provide the deck revision.";
        updateSaveUI();
        return;
      }
    }
    const id = String(++saving.serial);
    saving.flight = {id, draft: mergeEdits({slides: {}}, draft), bases: new Map(saving.bases)};
    send("edit", {id, edit: {...draft, base}});
    updateSaveUI();
  }

  function clearDraft(key) {
    setField(saving.draft, key, undefined);
    saving.bases.delete(key);
  }

  function rebaseDraft(state, keys, bases = saving.bases) {
    let cleared = false;
    for (const key of keys) {
      const base = stateField(bases.get(key), key, true), current = stateField(state, key, true);
      const mine = getField(saving.draft, key), other = stateField(state, key);
      const decision = conflictDecision(base, current, mine, other);
      if (decision === "use-other") {
        if (!equalEdit(base, current)) pruneUndo(new Set([key]));
        clearDraft(key);
        cleared = true;
      } else if (decision === "choose") saving.conflicts.set(key, {mine, other});
      else saving.bases.set(key, state);
    }
    return cleared;
  }

  function finishSave(message) {
    const flight = saving.flight;
    if (!flight || message.id !== flight.id) return;
    const success = message.type === "saved";
    const state = message.state;
    if ((success || state !== undefined) && !validState(state)) return;
    if (!success && !string(message.reason)) return;
    saving.flight = null;
    if (success) {
      for (const key of editKeys(flight.draft)) {
        if (equalEdit(getField(saving.draft, key), getField(flight.draft, key))) clearDraft(key);
        else saving.bases.set(key, state);
      }
      for (const active of [editor, chartEdit]) {
        if (active && getField(flight.draft, active.key) !== undefined) active.base = state;
      }
      saving.saved = true;
      acceptHost(state, flight.draft);
    } else {
      saving.reason = message.reason || "The host refused the edit.";
      if (state) {
        rebaseDraft(state, editKeys(flight.draft), flight.bases);
        acceptHost(state);
      }
    }
    updateSaveUI();
    if (success && !saving.timer) flushSave();
  }

  function resolveConflict(key, keep) {
    const id = slideField(key);
    if (editor?.key === key && !finishText()) return;
    saving.conflicts.delete(key);
    pruneUndo(new Set([key]));
    if (keep) {
      saving.bases.set(key, saving.host);
      // Re-create a locally edited slide if the other writer deleted it.
      if (id && !saving.host.order.includes(id) && getField(saving.draft, key) !== null) {
        setField(saving.draft, "order", model.order.includes(id) ? model.order : [...model.order, id]);
        saving.bases.set("order", saving.host);
      }
    } else {
      const local = getField(saving.draft, key);
      clearDraft(key);
      const hostOrder = saving.host.order;
      if (id && local === null && hostOrder.includes(id) && saving.draft.order && !saving.draft.order.includes(id)) {
        const order = saving.draft.order.slice();
        const next = hostOrder.slice(hostOrder.indexOf(id) + 1).find(item => order.includes(item));
        order.splice(next ? order.indexOf(next) : order.length, 0, id);
        saving.draft.order = order;
        if (saving.host.skipped.includes(id) && saving.draft.skipped && !saving.draft.skipped.includes(id))
          saving.draft.skipped = [...saving.draft.skipped, id];
      }
    }
    if (!saving.conflicts.size) saving.reason = "";
    renderDraft();
    flushSave();
    updateSaveUI();
  }

  function applyState(state, initial = false) {
    const previous = model.state;
    const diff = diffState(previous, state);
    const index = model.order.indexOf(model.slide);
    const stage = model.slide;
    const railScroll = [ui.rail.scrollLeft, ui.rail.scrollTop];
    const notesScroll = ui.side.scrollTop;
    model.state = state;
    model.slides = new Map(state.slides.map(slide => [slide.id, slide]));
    for (const id of model.sources.keys()) if (!model.slides.has(id)) model.sources.delete(id);
    model.order = [...new Set([...state.order, ...model.slides.keys()])].filter(id => model.slides.has(id));
    model.skipped = new Set(state.skipped.filter(id => model.slides.has(id)));
    if (!model.slides.has(model.slide) || (presenting() && model.skipped.has(model.slide)))
      showSlide(nearest(Math.min(Math.max(0, index), model.order.length - 1)));
    const priorImages = model.images;
    model.images = new Map(Object.entries(state.images).map(([path, image]) => {
      const before = priorImages.get(path);
      return [path, {sha: image.sha, data: image.data || (before?.sha === image.sha ? before.data : undefined)}];
    }));
    for (const [path, sha] of model.requested)
      if (model.images.get(path)?.sha !== sha || model.images.get(path)?.data) model.requested.delete(path);
    for (const path of imageFailures.keys())
      if (model.images.get(path)?.sha !== priorImages.get(path)?.sha || model.images.get(path)?.data)
        imageFailures.delete(path);
    const view = viewOf(model);
    if (initial || diff.css || previous.size !== state.size)
      styles.replaceSync(deckStyles(state.css, view.width, view.height));
    if (stage === model.slide && diff.changed.includes(stage) && model.slides.get(stage)?.html !== ui.current.html) {
      model.hover = null;
      mount(ui.current, model.slides.get(model.slide), view);
      if (model.selection) {
        const named = findElement(ui.current.root, model.selection.el);
        const sameID = named?.id === model.selection.el && objectKind(named) === model.selection.kind;
        choose(sameID ? named : selectedElement());
      }
      model.fragment = Math.min(model.fragment, ui.current.fragments.length);
    }
    const changed = new Set(initial ? [] : diff.css ? model.order : diff.changed);
    refresh(changed, initial);
    if (!ui.rail.hidden) [ui.rail.scrollLeft, ui.rail.scrollTop] = railScroll;
    ui.side.scrollTop = notesScroll;
    updateImages();
    requestImages();
  }

  function receive(message) {
    if (!record(message) || message.shaft !== "deck") return;
    switch (message.type) {
      case "state":
        if (validState(message.state)) acceptHost(message.state);
        break;
      case "can":
        if (["edit", "history", "google"].every(key => typeof message[key] === "boolean")) {
          if (!message.edit && model.can.edit && !finishText()) return;
          if (!message.edit && model.can.edit) closePanel();
          model.can = {edit: message.edit, history: message.history, google: message.google};
          refresh();
          if (model.can.edit && !saving.timer) flushSave();
        }
        break;
      case "flush":
        if (finishText()) flushSave();
        else editor.afterComposition = flushSave;
        break;
      case "saved": case "refused":
        finishSave(message);
        break;
      case "export":
        if (exportKinds.has(message.kind) && (message.to === "save" || message.to === "google"))
          void exportDeck(message.kind, message.to);
        break;
      case "image": {
        const {path, sha, data, failed} = message;
        if (!imagePath(path) || !model.requested.has(path)) return;
        const image = model.images.get(path);
        if (!image || model.requested.get(path) !== image.sha) return;
        if (failed === true) {
          model.requested.delete(path);
          imageFailures.set(path, (imageFailures.get(path) || 0) + 1);
          requestImages();
          break;
        }
        if (failed !== undefined || sha !== image.sha || !imageData(data)) return;
        image.data = data;
        model.requested.delete(path);
        imageFailures.delete(path);
        updateImages(path);
        break;
      }
      case "threads":
        if (Array.isArray(message.threads) && message.threads.every(validThread)) {
          model.threads = message.threads;
          render(viewOf(model));
        }
        break;
      case "go": {
        const {slide, index, el} = message;
        if ((el !== undefined && !string(el)) || (slide !== undefined && !slideID(slide)) ||
            (index !== undefined && (!Number.isSafeInteger(index) || index < 1))) return;
        goTo(slide || model.order[index - 1], el);
        break;
      }
      case "mode":
        if (modes.has(message.mode)) setMode(message.mode);
        break;
    }
  }

  function onKey(event) {
    if (event.defaultPrevented) return;
    const {key} = event;
    if (key === "Escape" && !ui.menu.hidden) {
      event.preventDefault();
      closePanel(true);
      return;
    }
    if (window.parent !== window && !presenting() && key.toLowerCase() === "p" &&
        event.metaKey !== event.ctrlKey && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      void exportDeck("pdf", "save");
      return;
    }
    if (typingKey(event)) return;
    if (model.can.edit && !presenting()) {
      const tile = event.target.closest?.(".deck-thumbnail");
      const command = event.metaKey || event.ctrlKey;
      if (command && !event.altKey && key.toLowerCase() === "z") {
        event.preventDefault();
        undo(event.shiftKey);
        return;
      }
      if (tile && event.altKey && !command && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(key)) {
        event.preventDefault();
        shiftSlides(tile.dataset.slide, key === "ArrowUp" || key === "ArrowLeft" ? -1 : 1);
        return;
      }
      if (tile && (key === "ContextMenu" || (key === "F10" && event.shiftKey))) {
        event.preventDefault();
        const {menu} = thumbnails.get(tile.dataset.slide);
        slideMenu(tile.dataset.slide, menu);
        return;
      }
      if (model.mode === "grid" && tile && !event.altKey && key === " ") {
        event.preventDefault();
        if (!event.repeat) markSlide(tile.dataset.slide, event.shiftKey);
        return;
      }
      if (model.mode === "grid" && tile && !command && !event.altKey && key === "Delete") {
        event.preventDefault();
        slideAction(tile.dataset.slide, "delete");
        return;
      }
      const target = selectedElement();
      if (editable() && target && !event.altKey && (!event.target.closest?.("button, a") || ui.tools.contains(event.target))) {
        if (key === "Enter" && !command && !event.target.closest?.("button") && editTarget(target)) {
          event.preventDefault();
          beginText(editTarget(target));
          return;
        }
        if ((!command && key === "Delete") ||
            (!phone() && (command && key.toLowerCase() === "d" || !command && ["[", "]"].includes(key)))) {
          event.preventDefault();
          changeObject(command ? "duplicate" : key === "Delete" ? "delete" : key === "[" ? "back" : "forward");
          return;
        }
        const nudge = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[key];
        if (!command && nudge && !phone()) {
          event.preventDefault();
          const unit = event.shiftKey ? 1 : 8;
          const {properties} = layoutChange(geometry(target), nudge[0] * unit, nudge[1] * unit);
          objectEdit(el => { Object.assign(el.style, properties); }, `${model.slide}/${model.selection.el}/nudge`);
          return;
        }
      }
    }
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (key === "Escape") {
      if (presenting()) leavePresent();
      else if (model.mode === "grid") setMode("edit");
      else if (model.selection) {
        choose(null);
        refresh();
        ui.stage.focus({preventScroll: true});
      } else if (model.notes) toggleNotes();
      else return;
      event.preventDefault();
      return;
    }
    if (ui.notesSection.contains(event.target) || model.mode === "grid") return;
    if ((key === " " || key === "Enter") && event.target.closest?.("button, a")) return;
    const directions = {ArrowRight: 1, ArrowDown: 1, PageDown: 1, " ": 1, ArrowLeft: -1, ArrowUp: -1, PageUp: -1};
    const direction = Object.hasOwn(directions, key) ? directions[key] : 0;
    if (presenting() || !model.selection && key !== "Enter") {
      if (direction) {
        if (key === " " && !presenting()) return;
        step(key === " " && event.shiftKey ? -1 : direction);
      } else if (key === "Home" || key === "End") {
        const order = presenting() ? model.order.filter(id => !model.skipped.has(id)) : model.order;
        goTo(order.at(key === "Home" ? 0 : -1));
      } else return;
    } else if (model.mode === "edit" && (direction || key === "Enter") && ui.current.root) {
      const objects = Array.from(ui.current.root.querySelectorAll("*")).filter(el => objectKind(el) &&
        (editable() || !["td", "th"].includes(el.localName)) &&
        !el.parentElement.closest("svg, x-chart") && el.getClientRects().length);
      const current = objects.indexOf(selectedElement());
      choose(objects[Math.max(0, Math.min(objects.length - 1, current + (direction || 1)))]);
      refresh();
    } else return;
    event.preventDefault();
  }

  const links = new WeakMap();
  function stageClick(event) {
    if (event.defaultPrevented) return;
    if (event.target.closest("button")) return;
    // WebKit calls the click of a finger "mouse": the pointer that went down before it says what it was.
    const touch = event.pointerType === "touch" || pointer?.type === "touch";
    const link = event.target.closest("a");
    const href = link && links.get(link);
    if (link) event.preventDefault();
    if (editor?.el.contains(event.target)) return;
    if (pointer?.swiped) {
      pointer = null;
      return;
    }
    if (href && (!editable() || event.metaKey || event.ctrlKey) && window.getSelection()?.isCollapsed !== false) {
      if (href.startsWith("#")) goTo(href.slice(1));
      else if (/^(https?:|mailto:)/i.test(href)) send("link", {href});
      return;
    }
    if (model.mode === "present") {
      const box = ui.stage.getBoundingClientRect();
      step(event.clientX < box.left + box.width / 2 ? -1 : 1);
    } else if (model.mode === "edit" && (event.detail <= 1 || editable() && touch) &&
        window.getSelection()?.isCollapsed !== false) {
      const root = ui.current.root;
      let target = meaningful(root, event.target);
      if (editable() && touch && target === selectedElement() && editTarget(target)) {
        beginText(editTarget(target), event);
        return;
      }
      if (target && target === selectedElement() && (!editable() || !touch))
        target = meaningful(root, target.parentElement) || target;
      choose(target);
      refresh();
    }
  }

  function stagePointer(event) {
    if (dragPointer(event) || editor?.el.contains(event.target)) return;
    if (model.mode === "present") wakePointer();
    if (event.type === "pointermove" && model.mode === "edit" && event.pointerType !== "touch") {
      model.hover = meaningful(ui.current.root, event.target);
      placeOverlays();
    }
    if (event.type === "pointerdown" && (event.pointerType === "touch" || event.pointerType === "pen"))
      pointer = {id: event.pointerId, type: event.pointerType, x: event.clientX, y: event.clientY};
    if (event.type === "pointerup" && pointer?.id === event.pointerId) {
      const dx = event.clientX - pointer.x, dy = event.clientY - pointer.y;
      pointer.swiped = Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.4;
      if (pointer.swiped) step(dx < 0 ? 1 : -1);
    }
    if (event.type === "pointercancel" || (event.type === "pointerdown" && pointer?.id !== event.pointerId)) pointer = null;
  }

  function toggleNotes() {
    if (!finishText()) return;
    model.notes = !model.notes;
    refresh();
    if (!model.notes && ui.side.contains(document.activeElement))
      (matchMedia("(width < 760px)").matches ? ui.more : ui.notesToggle).focus();
  }

  function reportDirty() {
    const typing = editor && (editor.composing ||
      (editor.path === undefined ? editor.el.value : editor.el.innerHTML) !== editor.before);
    const on = Boolean(typing || saving.flight || editKeys(saving.draft).length);
    if (on === saving.dirty) return;
    saving.dirty = on;
    send("dirty", {on});
  }

  function updateSaveUI() {
    reportDirty();
    const pending = editKeys(saving.draft).length > 0;
    ui.undo.disabled = !saving.undo.length;
    ui.redo.disabled = !saving.redo.length;
    const status = saving.reason || (pending || saving.flight ? "Saving…" : saving.saved ? "Saved" : "");
    if (ui.status.textContent !== status) ui.status.textContent = status;
    ui.saveLine.hidden = !status || !model.can.edit || presenting();
    ui.saveLine.classList.toggle("is-active", Boolean(saving.reason || pending || saving.flight));
    ui.retry.hidden = !saving.reason || Boolean(saving.conflicts.size);
    ui.conflicts.hidden = !model.can.edit || !saving.conflicts.size;
    const signature = JSON.stringify([...saving.conflicts]);
    if (ui.conflicts.signature === signature) return;
    ui.conflicts.signature = signature;
    for (const slot of ui.conflicts.slots || []) {
      resize.unobserve(slot.el);
      unobserveCharts(slot.el);
    }
    ui.conflicts.slots = [];
    ui.conflicts.replaceChildren();
    for (const [key, {mine, other}] of saving.conflicts) {
      const id = slideField(key);
      const section = node("section");
      section.append(node("h2", "", id ? `Slide changed: ${id}` : `Deck ${key} changed`));
      const versions = node("div", "deck-conflict-versions");
      for (const [label, value, keep] of [["Keep mine", mine, true], ["Use the other", other, false]]) {
        const version = node("div");
        const display = value === null ? "Deleted" : string(value) ? value : JSON.stringify(value);
        const source = node("pre", "", display);
        if (id && value !== null) {
          const preview = viewport(node("div", "deck-conflict-preview"));
          const view = viewOf(model);
          preview.el.style.aspectRatio = `${view.width} / ${view.height}`;
          const details = node("details");
          details.append(node("summary", "", "Slide source"), source);
          version.append(preview.el, details);
          versions.append(version);
          ui.conflicts.slots.push(preview);
          mount(preview, {id, html: value}, view, true);
        } else version.append(source);
        version.append(button(label, () => resolveConflict(key, keep)));
        versions.append(version);
      }
      section.append(versions);
      ui.conflicts.append(section);
    }
  }

  const exportKinds = new Set(["pptx", "html", "png", "pdf"]);
  const mimeTypes = {
    pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    html: "text/html", png: "image/png",
  };
  let htmlShell;
  function utf8Base64(value) {
    const bytes = new TextEncoder().encode(value);
    let binary = "";
    for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
    return btoa(binary);
  }

  function exportSections(kind, view, parent) {
    const ids = kind === "png" ? [view.slide] : view.order.filter(id => !view.skipped.has(id));
    return ids.filter(Boolean).map(id => {
      const frame = node("div", "deck-canvas");
      frame.style.width = px(view.width);
      frame.style.height = px(view.height);
      const {root, noteText, charts: boxes} = prepareSlide(view.slides.get(id), true);
      frame.append(root);
      parent.append(frame);
      observeCharts(boxes);
      const charts = new Map();
      if (kind === "pptx") for (const link of root.querySelectorAll("a[href]")) {
        const href = links.get(link);
        if (allowedLink(href)) link.setAttribute("href", href);
      }
      if (kind === "pptx") for (const chart of boxes) {
        try { charts.set(chart, parseChart(originalText.get(chart))); }
        catch { /* Leave an invalid chart drawn as its error message. */ }
      }
      return {section: root, notes: noteText, charts};
    });
  }

  async function waitForExportImages(paths) {
    const missing = () => paths.some(path => !model.images.get(path)?.data);
    if (!missing()) return;
    requestImages();
    const deadline = Date.now() + 3000;
    while (missing() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 100));
    if (missing()) throw new Error("Some deck images are still loading. Try the export again.");
  }

  async function exportDeck(kind, to) {
    let layout;
    try {
      if (!finishText()) throw new Error("Finish entering text before exporting.");
      const view = viewOf(model);
      if (kind === "pdf") {
        if (nativePrintTimer !== undefined) return;
        beforePrint();
        if (window.webkit?.messageHandlers?.shaftDeck) {
          nativePrintTimer = setTimeout(printed, 60000);
          send("print");
        } else window.print();
        return;
      }
      if (to === "google" && kind !== "pptx") throw new Error("Google Slides requires a PowerPoint export.");
      let data;
      if (kind === "html") {
        await waitForExportImages([...model.images.keys()]);
        const html = htmlShell.cloneNode(true);
        const state = {...model.state, order: view.order.filter(id => !view.skipped.has(id)), skipped: [],
          slides: model.state.slides.filter(slide => !view.skipped.has(slide.id)),
          images: Object.fromEntries(model.images)};
        html.querySelector("#shaft-deck").textContent = JSON.stringify(state).replace(/</g, "\\u003c");
        data = utf8Base64(`<!doctype html>\n${html.outerHTML}`);
      } else {
        const exporter = window.shaftDeckExport;
        if (typeof exporter?.[kind] !== "function") throw new Error("This host has no exporter for this format.");
        const ids = kind === "png" ? [view.slide] : view.order.filter(id => !view.skipped.has(id));
        const paths = ids.filter(Boolean).flatMap(id => Array.from(
          sourceOf(view.slides.get(id)).querySelectorAll("img[src]"), img => img.getAttribute("src")));
        await waitForExportImages([...new Set(paths.filter(path => model.images.has(path)))]);
        layout = node("div", "deck-export-layout");
        layout.setAttribute("aria-hidden", "true");
        document.body.append(layout);
        const slides = exportSections(kind, view, layout);
        const sections = slides.map(({section}) => section);
        if (!sections.length) throw new Error("There are no slides to export.");
        await document.fonts?.ready;
        await Promise.all(sections.flatMap(section => Array.from(section.querySelectorAll("img"), img => img.decode())));
        for (const chart of layout.querySelectorAll("x-chart")) drawChart(chart);
        data = kind === "pptx" ? await exporter.pptx({sections, slides, width: view.width, height: view.height,
          title: view.title, lang: document.documentElement.lang}) :
          await exporter.png(sections[0], view.width, view.height);
        if (!string(data) || !data.length) throw new Error("The exporter returned no file.");
      }
      const title = clip(view.title.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "-").trim(), 120) || "Deck";
      send("file", {name: `${title}${kind === "png" ? `-${view.slide}` : ""}.${kind}`, mime: mimeTypes[kind], data, to});
    } catch (error) {
      if (kind === "pdf") printed();
      send("failed", {what: kind, reason: error?.message || String(error)});
    } finally {
      if (layout) {
        unobserveCharts(layout);
        layout.remove();
      }
    }
  }

  function exportMenu(anchor) {
    const choices = [["PowerPoint", "pptx", "save"], ["PDF", "pdf", "save"],
      ["This slide as PNG", "png", "save"], ["HTML", "html", "save"]];
    if (model.can.google) choices.splice(1, 0, ["Google Slides", "pptx", "google"]);
    openPanel(anchor, choices.map(([label, kind, to]) => menuButton(label, () => void exportDeck(kind, to))));
  }

  function renameMenu() {
    const base = saving.bases.get("title") || saving.host;
    const input = field("input", "Deck title", model.state.title);
    input.maxLength = 120;
    const form = node("form", "deck-panel-actions");
    const save = button("Rename", () => {});
    save.type = "submit";
    form.append(input, save);
    form.addEventListener("submit", event => {
      event.preventDefault();
      const title = clip(input.value.trim(), 120);
      if (!title) return;
      closePanel(true);
      queueEdit({slides: {}, title}, {base, key: "title"});
    });
    openPanel(ui.more, [form]);
  }

  function moreMenu() {
    const items = [];
    const narrow = matchMedia("(width < 760px)").matches;
    if (narrow && !ui.all.hidden) items.push(menuButton(ui.all.getAttribute("aria-label") || words.all, () => ui.all.click()));
    if (narrow && !ui.notesToggle.hidden) items.push(menuButton(words.notes, toggleNotes));
    if (!ui.controls.hidden) {
      const add = menuButton("Add slide", () => slideAction(model.slide, "add"));
      add.disabled = model.order.length >= 300;
      items.push(add);
      if (narrow) {
        const redo = menuButton("Redo", () => undo(true));
        redo.disabled = ui.redo.disabled;
        items.push(redo, menuButton("Export", () => exportMenu(ui.more)));
      }
    }
    if (!ui.history.hidden) items.push(menuButton("History", () => send("history")));
    if (!ui.controls.hidden) items.push(menuButton("Rename", renameMenu));
    if (narrow && !ui.presentNotes.hidden) {
      const present = menuButton(words.presentNotes, () => askPresent(true));
      present.disabled = ui.presentNotes.disabled;
      items.push(present);
    }
    openPanel(ui.more, items);
  }

  function editEvents() {
    ui.stage.addEventListener("dblclick", event => {
      if (!editable() || editor) return;
      const target = editTarget(meaningful(ui.current.root, event.target));
      if (target) {
        event.preventDefault();
        beginText(target, event);
      }
    });
    document.addEventListener("pointerdown", event => {
      if (!ui.menu.hidden && !ui.menu.contains(event.target) && !ui.menu.anchor?.contains(event.target)) closePanel();
      if (editor && !editor.el.contains(event.target) && !ui.tools.contains(event.target)) {
        const path = ui.current.root?.contains(event.target) ? childPath(ui.current.root, event.target) : null;
        const slide = model.slide;
        if (!finishText()) return;
        // A commit can replace the original event target before its click.
        if (path && !event.target.isConnected && slide === model.slide && editable()) {
          const next = atPath(ui.current.root, path);
          choose(meaningful(ui.current.root, next));
          refresh();
        }
      }
    }, true);
    ui.tools.addEventListener("mousedown", event => {
      if (editor?.path !== undefined && event.target.closest("button")) event.preventDefault();
    });
    document.addEventListener("paste", event => {
      if (editor?.path === undefined || !editor.el.contains(event.target)) return;
      event.preventDefault();
      insertText(event.clipboardData?.getData("text/plain") || "");
    });
    document.addEventListener("beforeinput", event => {
      if (editor?.path === undefined || !editor.el.contains(event.target) || editor.composing || event.isComposing ||
          !["insertParagraph", "insertLineBreak"].includes(event.inputType)) return;
      event.preventDefault();
      insertText("\n", editor.el.localName === "li");
    });
    document.addEventListener("drop", event => {
      if (editor?.path !== undefined && editor.el.contains(event.target)) event.preventDefault();
    });
    document.addEventListener("input", reportDirty);
    document.addEventListener("compositionstart", event => {
      if (editor?.el !== event.target) return;
      editor.composing = true;
      reportDirty();
    });
    document.addEventListener("compositionend", event => {
      if (editor?.el !== event.target) return;
      const active = editor;
      active.composing = false;
      reportDirty();
      if (active.finish) setTimeout(() => {
        if (editor !== active) return;
        finishText();
        active.afterComposition?.();
        if (document.hidden) flushSave();
      }, 0);
    });
    document.addEventListener("focusout", event => {
      if (editor?.el !== event.target || ui.tools.contains(event.relatedTarget) || editor.el.contains(event.relatedTarget)) return;
      finishText();
    });
    document.addEventListener("focusin", event => {
      if (editor && !editor.el.contains(event.target) && !ui.tools.contains(event.target)) finishText();
    });
    for (const el of [ui.title, ui.notesEdit]) {
      const begin = () => beginField(el, el === ui.title ? "title" : slideKey(model.slide));
      el.addEventListener("focus", begin);
      el.addEventListener("input", begin);
    }
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) return;
      finishText();
      flushSave();
    });
    for (const query of ["(width < 760px)", "(pointer: coarse)"]) matchMedia(query).addEventListener("change", () => {
      closePanel();
      refresh();
    });
  }

  function buildEditUI() {
    ui.tools = node("div", "deck-tools");
    ui.tools.setAttribute("role", "group");
    ui.tools.setAttribute("aria-label", "Object formatting");
    ui.handles = node("div", "deck-handles");
    ui.handles.setAttribute("aria-hidden", "true");
    for (const handle of handles) {
      const grip = node("span", `deck-resize deck-resize-${handle}`);
      grip.dataset.handle = handle;
      ui.handles.append(grip);
    }
    ui.guides = ["vertical", "horizontal"].map(axis => node("div", `deck-guide deck-guide-${axis}`));
    ui.overlay.append(ui.handles, ...ui.guides);
    ui.title = field("input", "Deck title");
    ui.title.className = "deck-title";
    ui.controls = node("div", "deck-group deck-sep deck-edit-controls");
    ui.undo = iconButton("Undo", "undo", () => undo());
    ui.redo = iconButton("Redo", "redo", () => undo(true), "deck-wide");
    ui.addSlide = iconButton("Add slide", "plus", () => slideAction(model.slide, "add"), "deck-medium-overflow");
    ui.status = node("span", "deck-save-status");
    ui.status.setAttribute("role", "status");
    ui.retry = button("Try again", () => { saving.reason = ""; flushSave(); updateSaveUI(); });
    ui.controls.append(ui.undo, ui.redo, ui.addSlide);
    ui.saveLine = node("div", "deck-save-line");
    ui.saveLine.append(ui.status, ui.retry);
    ui.footer.prepend(ui.saveLine);
    ui.exports = iconButton("Export", "export", () => exportMenu(ui.exports), "deck-wide");
    ui.exports.setAttribute("aria-haspopup", "true");
    ui.history = button("History", () => send("history"), "deck-medium-overflow");
    ui.history.title = "History";
    ui.bar.insertBefore(ui.controls, ui.rightGroup);
    ui.bar.insertBefore(ui.title, ui.rightGroup);
    ui.rightGroup.insertBefore(ui.history, ui.more);
    ui.rightGroup.insertBefore(ui.exports, ui.more);
    ui.notesEdit = field("textarea", "Speaker notes");
    ui.notesSection.insertBefore(ui.notesEdit, ui.presentNotes);
    ui.menu = node("div", "deck-menu");
    ui.menu.hidden = true;
    ui.conflicts = node("div", "deck-conflicts");
    ui.conflicts.hidden = true;
    ui.conflicts.setAttribute("role", "region");
    ui.conflicts.setAttribute("aria-label", "Save conflicts");
    ui.app.append(ui.tools, ui.menu, ui.conflicts);
    editEvents();
  }

  function buildUI() {
    resize = new ResizeObserver(entries => {
      for (const {target} of entries) {
        if (target.localName === "x-chart") drawChart(target);
        else if (observed.has(target)) fit(observed.get(target));
      }
      placeOverlays();
    });
    intersection = new IntersectionObserver(entries => {
      const view = viewOf(model);
      for (const {target, isIntersecting} of entries) {
        const id = target.dataset.slide;
        const item = thumbnails.get(id);
        if (!item || item.tile !== target) continue;
        if (isIntersecting) {
          item.slot ||= viewport(item.preview);
          mount(item.slot, view.slides.get(id), view, true);
        } else if (item.slot) {
          resize.unobserve(item.preview);
          unobserveCharts(item.preview);
          item.preview.replaceChildren();
          item.slot = null;
        }
      }
    }, {rootMargin: "140px"});
    ui.app = node("div", "deck-app");
    ui.app.dataset.mode = model.mode;
    ui.stage = node("main", "deck-stage");
    ui.stage.setAttribute("aria-label", words.stage);
    ui.stage.tabIndex = 0;
    ui.current = viewport(node("div", "deck-stage-viewport"));
    ui.empty = node("p", "deck-empty", words.empty);
    ui.overlay = node("div", "deck-overlay");
    ui.overlay.hidden = true;
    ui.hover = node("div", "deck-hover");
    ui.outline = node("div", "deck-outline");
    ui.comment = button(words.comment, () => askComment(false), "deck-object-comment");
    ui.overlay.append(ui.hover, ui.outline, ui.comment);
    ui.exit = button(words.exit, event => { event.stopPropagation(); leavePresent(); }, "deck-exit", "✕");
    ui.stage.append(ui.current.el, ui.empty, ui.overlay, ui.exit);
    ui.rail = node("nav", "deck-rail");
    ui.rail.setAttribute("aria-label", words.slides);
    ui.footer = node("div", "deck-footer");
    ui.bar = node("nav", "deck-bar");
    ui.footer.append(ui.bar);
    ui.bar.setAttribute("aria-label", words.stage);
    ui.previous = iconButton(words.previous, "chevron-left", () => step(-1));
    ui.next = iconButton(words.next, "chevron-right", () => step(1));
    ui.count = node("span", "deck-count");
    ui.all = iconButton(words.all, "grid", () => setMode(model.mode === "grid" ? "edit" : "grid"));
    ui.all.setAttribute("aria-pressed", "false");
    ui.notesToggle = iconButton(words.notes, "notes", toggleNotes);
    ui.notesToggle.setAttribute("aria-controls", "shaft-deck-notes");
    ui.notesToggle.setAttribute("aria-pressed", "false");
    ui.slideComment = iconButton(words.slideComment, "comment", () => askComment(true));
    ui.present = iconButton(words.present, "play", () => askPresent(false), "deck-primary", words.present);
    ui.more = iconButton("More", "ellipsis", moreMenu, "deck-more");
    ui.more.setAttribute("aria-haspopup", "true");
    ui.leave = button(words.leave, leavePresent);
    ui.navGroup = node("div", "deck-group deck-nav");
    ui.navGroup.append(ui.previous, ui.count, ui.next);
    ui.viewGroup = node("div", "deck-group deck-sep deck-view deck-wide");
    ui.viewGroup.append(ui.all, ui.notesToggle);
    ui.collabGroup = node("div", "deck-group deck-sep deck-collab");
    ui.collabGroup.append(ui.slideComment);
    ui.rightGroup = node("div", "deck-group deck-right");
    ui.rightGroup.append(ui.more, ui.present, ui.leave);
    ui.bar.append(ui.navGroup, ui.viewGroup, ui.collabGroup, ui.rightGroup);
    ui.side = node("aside", "deck-side");
    ui.upNext = node("div", "deck-next");
    ui.upNext.append(node("h2", "", words.nextSlide));
    ui.preview = viewport(node("div", "deck-next-viewport"));
    ui.noNext = node("p", "", words.noNext);
    ui.upNext.append(ui.preview.el, ui.noNext);
    ui.notesSection = node("section", "deck-notes");
    ui.notesSection.id = "shaft-deck-notes";
    ui.notesSection.tabIndex = 0;
    ui.notesSection.setAttribute("aria-label", words.notes);
    ui.note = node("p");
    ui.presentNotes = button(words.presentNotes, () => askPresent(true), "deck-wide");
    ui.notesSection.append(node("h2", "", words.notes), ui.note, ui.presentNotes);
    ui.times = node("div", "deck-times");
    ui.elapsed = node("span");
    ui.elapsed.setAttribute("role", "timer");
    ui.elapsed.setAttribute("aria-label", words.elapsed);
    ui.reset = button(words.reset, () => { model.started = Date.now(); tickClock(); });
    ui.clock = node("span");
    ui.clock.setAttribute("aria-label", words.clock);
    ui.times.append(ui.elapsed, ui.reset, ui.clock);
    ui.side.append(ui.upNext, ui.times, ui.notesSection);
    ui.live = node("div", "deck-live");
    ui.live.setAttribute("role", "status");
    ui.live.setAttribute("aria-live", "polite");
    ui.app.append(ui.stage, ui.rail, ui.side, ui.footer, ui.live);
    buildEditUI();
    ui.print = node("div", "deck-print");
    document.body.append(ui.app, ui.print);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, styles];

    ui.stage.addEventListener("click", stageClick);
    ui.stage.addEventListener("auxclick", event => { if (event.target.closest("a")) event.preventDefault(); });
    for (const name of ["pointerdown", "pointermove", "pointerup", "pointercancel"])
      ui.stage.addEventListener(name, stagePointer);
    ui.stage.addEventListener("pointerleave", () => { model.hover = null; placeOverlays(); });
    ui.stage.addEventListener("load", placeOverlays, true);
    document.fonts?.addEventListener("loadingdone", placeOverlays);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", keepThumbnailVisible);
  }

  let nativePrintTimer;
  function printed() {
    clearTimeout(nativePrintTimer);
    nativePrintTimer = undefined;
    unobserveCharts(ui.print);
    ui.print.replaceChildren();
  }

  function beforePrint() {
    if (ui.print.childElementCount) return;
    ui.print.classList.add("is-preparing");
    try {
      const slides = exportSections("pdf", viewOf(model), ui.print);
      for (const {section} of slides) for (const el of [section, ...section.querySelectorAll("*")]) {
        if (getComputedStyle(el).boxShadow !== "none") {
          el.classList.add("deck-print-outline");
          el.style.setProperty("box-shadow", "none", "important");
        }
      }
    } finally {
      ui.print.classList.remove("is-preparing");
    }
  }

  function start() {
    if (!document.querySelector('meta[name="viewport"]')) {
      const meta = node("meta");
      meta.name = "viewport";
      meta.content = "width=device-width, initial-scale=1";
      document.head.append(meta);
    }
    htmlShell = document.documentElement.cloneNode(true);
    buildUI();
    window.shaftDeck = {receive, printed};
    window.addEventListener("message", event => {
      if (window.parent !== window && event.source === window.parent) receive(event.data);
    });
    window.addEventListener("beforeprint", beforePrint);
    window.addEventListener("afterprint", () => {
      if (nativePrintTimer === undefined) printed();
    });
    let state;
    try { state = JSON.parse(document.getElementById("shaft-deck")?.textContent || "null"); }
    catch { state = null; }
    acceptHost(validState(state) ? state : empty, undefined, true);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {once: true});
  else start();
})();

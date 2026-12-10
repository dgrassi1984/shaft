(() => {
  "use strict";

  const words = {
    slides: "Slides", stage: "Current slide", nextSlide: "Next slide", previous: "Previous slide", next: "Next slide",
    all: "All slides", back: "Back to slide", notes: "Notes", noNotes: "No speaker notes.", noNext: "No next slide.",
    present: "Present", presentNotes: "Present with notes", leave: "Exit presenter view", reset: "Reset timer",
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

  function elementPath(root, node) {
    if (!root.contains(node)) return null;
    if (node.id || node === root) return node.id || "";
    const path = [];
    while (node !== root) {
      const parent = node.parentElement;
      const index = elements(parent).indexOf(node);
      if (index < 0) return null;
      path.unshift(index);
      node = parent;
    }
    return path.join("/");
  }

  function findElement(root, el) {
    if (el === "") return root;
    const byID = Array.from(root.querySelectorAll("[id]")).find(node => node.id === el);
    if (byID) return byID;
    if (/^\d+(?:\/\d+)*$/.test(el)) {
      const byPath = el.split("/").reduce((node, part) => node && elements(node)[Number(part)] || null, root);
      if (byPath) return byPath;
    }
    return el === root.id ? root : null;
  }

  function objectKind(node) {
    switch (node.localName) {
      case "h1": case "h2": case "h3": case "h4": case "p": case "li": case "blockquote":
      case "pre": case "figcaption": case "caption": return "text";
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
  function exactOf(node, kind) {
    return clip(text(node.getAttribute("alt")) || text(originalText.get(node) ?? node.textContent) || kind, 2000);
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
    globalThis.__shaftDeckTest = {chartTicks, elementPath, findElement, resolveAnchor, diffState};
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
    return selector.replace(/\[(?:[^\]"'\\]|\\.|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')*\]|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\\.|:root(?![\w-])|[\w-]+/gi,
      (token, offset) => {
        if (token.toLowerCase() === ":root" && selector[offset - 1] !== ":") return ":scope";
        if (/^(html|body)$/i.test(token) && (!offset || /[\s,(>+~]/.test(selector[offset - 1]))) return ":scope";
        return token;
      }).replace(/:scope(?:\s*>\s*|\s+):scope\b/g, ":scope");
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

  function shortLabel(label, width) {
    const chars = Array.from(label);
    const limit = Math.max(2, Math.floor(width / 13));
    return chars.length > limit ? chars.slice(0, limit - 1).join("") + "…" : label;
  }

  function chartText(svg, x, y, label, width, align = "start") {
    const short = shortLabel(label, width);
    const el = svgNode(svg, "text", {x, y, "text-anchor": align, "dominant-baseline": "middle"}, short);
    if (short !== label) svgNode(el, "title", {}, label);
  }

  function chartLine(svg, x1, y1, x2, y2, stroke = "#dae0e8") {
    svgNode(svg, "line", {x1, x2, y1, y2, stroke, "stroke-width": 2});
  }

  function cartesian(svg, chart, color, bottom) {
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
    const left = horizontal ? 222 : Math.min(205, 24 + 13 * Math.max(...ticks.map(tick => tickText(tick).length)));
    const right = 960, top = 27;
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
        chartText(svg, v, bottom + 21, tickText(tick), (right - left) / ticks.length - 8, "middle");
      } else {
        chartLine(svg, left, v, right, v, stroke);
        chartText(svg, left - 12, v, tickText(tick), left - 18, "end");
      }
    }
    const labelStep = Math.max(1, Math.ceil((horizontal ? 28 : 88) / span));
    labels.forEach((label, i) => {
      if (i % labelStep !== 0) return;
      if (horizontal) chartText(svg, left - 12, at(i), label, left - 18, "end");
      else chartText(svg, at(i), bottom + 21, label, span * labelStep - 10, "middle");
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

  function circular(svg, chart, color, bottom) {
    const values = chart.series[0].values.map(value => Math.max(0, value));
    const max = values.reduce((a, b) => Math.max(a, b), 0);
    const parts = values.map(value => max ? value / max : 0);
    const total = parts.reduce((a, b) => a + b, 0);
    const radius = Math.max(30, (bottom - 14) / 2);
    const ring = chart.type === "doughnut";
    const line = ring ? radius * .44 : radius;
    const r = radius - line / 2, circumference = 2 * Math.PI * r;
    let offset = 0;
    svgNode(svg, "circle", {cx: 500, cy: bottom / 2, r, fill: "none", stroke: "#e1e6ed", "stroke-width": line});
    parts.forEach((part, i) => {
      if (!part) return;
      const length = part / total * circumference;
      const slice = svgNode(svg, "circle", {cx: 500, cy: bottom / 2, r, fill: "none", stroke: color(i),
        "stroke-width": line, "stroke-dasharray": `${length} ${circumference}`, "stroke-dashoffset": -offset,
        transform: `rotate(-90 500 ${bottom / 2})`});
      svgNode(slice, "title", {}, `${chart.labels[i]} · ${values[i]}${chart.unit || ""}`);
      offset += length;
    });
  }

  function drawChart(box) {
    const source = box.textContent;
    const drawing = document.createDocumentFragment();
    const svg = svgNode(drawing, "svg", {viewBox: "0 0 1000 540", role: "img", class: "deck-chart",
      fill: "#263448", "font-size": 23, "font-family": "system-ui"});
    try {
      const chart = parseChart(source);
      svg.setAttribute("aria-label", box.getAttribute("aria-label") || `${words.chart} · ${chart.series.map(s => s.name).join(", ")}`);
      const round = chart.type === "pie" || chart.type === "doughnut";
      const names = round ? chart.labels : chart.series.map(s => s.name);
      const color = i => {
        const chosen = chart.colors?.[i];
        return chosen && CSS.supports("color", chosen) ? chosen : palette[i % palette.length];
      };
      const columns = Math.min(4, names.length);
      const legend = chart.legend !== false;
      const rows = legend ? Math.min(5, Math.ceil(names.length / columns)) : 0;
      const legendTop = 522 - rows * 30;
      if (round) circular(svg, chart, color, legendTop);
      else cartesian(svg, chart, color, legendTop - 34);
      if (legend) {
        const width = 952 / columns;
        names.slice(0, rows * columns).forEach((name, i) => {
          const x = 24 + i % columns * width, y = legendTop + 26 + Math.floor(i / columns) * 30;
          svgNode(svg, "rect", {x, y: y - 8, width: 16, height: 16, rx: 3, fill: color(i)});
          chartText(svg, x + 24, y, i === rows * columns - 1 && i < names.length - 1 ?
            `${name} (+${names.length - i - 1})` : name, width - 32);
        });
      }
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
    notes: false, started: 0,
  };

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
  let resize, intersection, cursorTimer, clockTimer, pointer, lastAnnouncement, printing = false;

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

  function prepareSlide(slide, decorative) {
    const template = node("template");
    template.innerHTML = slide.html;
    const section = template.content.firstElementChild;
    const root = section?.localName === "section" ? section : node("section");
    const notes = root.lastElementChild?.localName === "aside" ? root.lastElementChild : null;
    const noteText = notes?.textContent.trim() || "";
    notes?.remove();
    root.classList.add("slide-root");
    if (!root.hasAttribute("aria-label")) {
      const heading = root.querySelector("h1, h2, h3, h4");
      root.setAttribute("aria-label", text(heading?.textContent) || slide.id);
    }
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
    for (const chart of charts) drawChart(chart);
    const images = Array.from(root.querySelectorAll("img[src]")).filter(el => imagePath(el.getAttribute("src")))
      .map(el => ({el, path: el.getAttribute("src"), title: el.getAttribute("title")}));
    images.forEach(showImage);
    const fragments = Array.from(root.querySelectorAll(".fragment")).map(el => ({
      el, opacity: el.style.getPropertyValue("opacity"), priority: el.style.getPropertyPriority("opacity"),
    }));
    return {root, images, fragments, noteText};
  }

  function mount(slot, slide, view, decorative = false) {
    if (slot.slide !== slide?.id || slot.sha !== slide?.sha) {
      slot.slide = slide?.id;
      slot.sha = slide?.sha;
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
      kind, exact: exactOf(el, kind)};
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
      if (objectKind(target)) return target;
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
    position(outline, x - box.left, y - box.top);
    outline.style.width = `${width}px`;
    outline.style.height = `${height}px`;
  }

  function selectedElement() {
    const root = ui.current.root, anchor = model.selection;
    if (!anchor || !root) return null;
    if (ui.selection?.root !== root || ui.selection.anchor !== anchor)
      ui.selection = {root, anchor, el: resolveAnchor(root, anchor)};
    return ui.selection.el;
  }

  function placeOverlays() {
    const root = ui.current.root;
    ui.overlay.hidden = model.mode !== "edit" || !root;
    if (ui.overlay.hidden) return;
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
      const label = `${words.thread} ${thread.n}${target ? "" : ` · ${words.changed}`}`;
      entry.button.title = label;
      entry.button.setAttribute("aria-label", label);
    }
    for (const [id, pin] of pins) if (!visible.has(id)) {
      pin.button.remove();
      pins.delete(id);
    }
  }

  function thumbnail(id) {
    const preview = node("span", "deck-thumbnail-preview");
    preview.setAttribute("aria-hidden", "true");
    const label = node("span", "deck-thumbnail-label");
    const tile = button(words.slide, () => {
      goTo(id);
      if (model.mode === "grid") {
        setMode("edit");
        keepThumbnailVisible();
      }
    }, "deck-thumbnail", "");
    tile.dataset.slide = id;
    tile.append(preview, label);
    thumbnails.set(id, {tile, preview, label});
    intersection.observe(tile);
    return thumbnails.get(id);
  }

  function updateThumbnails(view, changed) {
    for (const [id, item] of thumbnails) {
      if (view.slides.has(id)) continue;
      intersection.unobserve(item.tile);
      clearTimeout(item.highlight);
      if (item.slot) resize.unobserve(item.preview);
      item.tile.remove();
      thumbnails.delete(id);
    }
    for (const [i, id] of view.order.entries()) {
      const item = thumbnails.get(id) || thumbnail(id);
      if (ui.rail.children[i] !== item.tile) ui.rail.insertBefore(item.tile, ui.rail.children[i] || null);
      const skipped = view.skipped.has(id), count = view.open.get(id)?.length || 0;
      item.tile.classList.toggle("is-skipped", skipped);
      item.tile.classList.toggle("is-current", id === view.slide);
      if (id === view.slide) item.tile.setAttribute("aria-current", "true");
      else item.tile.removeAttribute("aria-current");
      const label = `${i + 1}${skipped ? ` · ${words.skipped}` : ""}${count ? ` · 💬 ${count}` : ""}`;
      if (item.label.textContent !== label) item.label.textContent = label;
      item.tile.setAttribute("aria-label", `${words.slide} ${i + 1}${skipped ? ` · ${words.skipped}` : ""}` +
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
    const presenter = view.mode === "presenter";
    const editing = view.mode === "edit";
    ui.rail.hidden = view.mode === "present" || presenter;
    ui.stage.hidden = view.mode === "grid";
    ui.bar.hidden = view.mode === "present";
    ui.side.hidden = !presenter && !(editing && view.notes);
    ui.upNext.hidden = !presenter;
    ui.presentNotes.hidden = !editing;
    ui.times.hidden = !presenter;
    ui.reset.hidden = !presenter;
    ui.present.hidden = !editing;
    ui.notesToggle.hidden = !editing;
    ui.notesToggle.setAttribute("aria-expanded", String(editing && view.notes));
    ui.all.hidden = presenter;
    ui.all.textContent = view.mode === "grid" ? words.back : words.all;
    ui.all.setAttribute("aria-label", ui.all.textContent);
    ui.leave.hidden = !presenter;
    ui.slideComment.hidden = !editing;
    ui.slideComment.disabled = !view.slide;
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
    if (!ui.rail.hidden || changed.size) updateThumbnails(view, changed);
    updateFragments(view);
    updatePins(view);
    placeOverlays();
    if (lastAnnouncement !== view.slide) {
      lastAnnouncement = view.slide;
      ui.live.textContent = slide ? `${words.slide} ${view.index} / ${view.count} · ${ui.current.root.getAttribute("aria-label")}` :
        words.empty;
    }
  }

  function refresh(changed, initial = false) {
    const view = viewOf(model);
    render(view, changed);
    if (initial) send("ready");
    const {mode, slide, index, count, title, selected} = view;
    send("view", {mode, slide: slide || "", index, count, title, selected});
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
    if (!wasPresenting && presenting()) model.started = Date.now();
    clearInterval(clockTimer);
    if (mode === "presenter") {
      tickClock();
      clockTimer = setInterval(tickClock, 1000);
    }
    refresh();
    if (!presenting()) [ui.rail.scrollLeft, ui.rail.scrollTop] = scroll[mode];
    if (mode === "grid") {
      keepThumbnailVisible();
      (thumbnails.get(model.slide)?.tile || ui.all).focus({preventScroll: true});
    } else ui.stage.focus({preventScroll: true});
    wakePointer();
  }

  function askPresent(notes) {
    if (!model.order.some(id => !model.skipped.has(id))) return;
    const hosted = window.parent !== window || window.webkit?.messageHandlers?.shaftDeck;
    setMode(notes && !hosted ? "presenter" : "present");
    send("present", {on: true, notes});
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

  function requestImages() {
    const missing = [];
    for (const [path, image] of model.images) {
      if (!image.data && model.requested.get(path) !== image.sha) {
        model.requested.set(path, image.sha);
        missing.push(path);
      }
    }
    if (missing.length) send("need", {paths: missing});
  }

  function updateImages(path) {
    for (const slot of [ui.current, ui.preview, ...Array.from(thumbnails.values(), item => item.slot)])
      for (const image of slot?.images || [])
        if (path === undefined || image.path === path) showImage(image);
    if (path !== undefined) model.requested.delete(path);
    placeOverlays();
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
    const view = viewOf(model);
    if (initial || diff.css || previous.size !== state.size)
      styles.replaceSync(deckStyles(state.css, view.width, view.height));
    if (stage === model.slide && diff.changed.includes(stage)) {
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
        if (validState(message.state)) applyState(message.state);
        break;
      case "image": {
        const {path, sha, data} = message;
        if (!imagePath(path) || !string(sha) || !imageData(data) || model.requested.get(path) !== sha ||
            model.images.get(path)?.sha !== sha) return;
        model.images.get(path).data = data;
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
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    const {key} = event;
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
    const link = event.target.closest("a");
    const href = link && links.get(link);
    if (link) event.preventDefault();
    if (pointer?.swiped) {
      pointer = null;
      return;
    }
    if (href && (!window.getSelection() || window.getSelection().isCollapsed)) {
      if (href.startsWith("#")) goTo(href.slice(1));
      else if (/^(https?:|mailto:)/i.test(href)) send("link", {href});
      return;
    }
    if (model.mode === "present") {
      const box = ui.stage.getBoundingClientRect();
      step(event.clientX < box.left + box.width / 2 ? -1 : 1);
    } else if (model.mode === "edit" && event.detail <= 1 && window.getSelection()?.isCollapsed !== false) {
      const root = ui.current.root;
      let target = meaningful(root, event.target);
      if (target && target === selectedElement()) target = meaningful(root, target.parentElement) || target;
      choose(target);
      refresh();
    }
  }

  function stagePointer(event) {
    if (model.mode === "present") wakePointer();
    if (event.type === "pointermove" && model.mode === "edit" && event.pointerType !== "touch") {
      model.hover = meaningful(ui.current.root, event.target);
      placeOverlays();
    }
    if (event.type === "pointerdown" && (event.pointerType === "touch" || event.pointerType === "pen"))
      pointer = {id: event.pointerId, x: event.clientX, y: event.clientY};
    if (event.type === "pointerup" && pointer?.id === event.pointerId) {
      const dx = event.clientX - pointer.x, dy = event.clientY - pointer.y;
      pointer.swiped = Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.4;
      if (pointer.swiped) step(dx < 0 ? 1 : -1);
    }
    if (event.type === "pointercancel" || (event.type === "pointerdown" && pointer?.id !== event.pointerId)) pointer = null;
  }

  function toggleNotes() {
    model.notes = !model.notes;
    refresh();
    if (!model.notes && ui.side.contains(document.activeElement)) ui.notesToggle.focus();
  }

  function buildUI() {
    resize = new ResizeObserver(entries => {
      for (const {target} of entries) fit(observed.get(target));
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
    ui.stage.append(ui.current.el, ui.empty, ui.overlay);
    ui.rail = node("nav", "deck-rail");
    ui.rail.setAttribute("aria-label", words.slides);
    ui.bar = node("nav", "deck-bar");
    ui.bar.setAttribute("aria-label", words.stage);
    ui.previous = button(words.previous, () => step(-1), "deck-arrow", "←");
    ui.next = button(words.next, () => step(1), "deck-arrow", "→");
    ui.count = node("span", "deck-count");
    ui.all = button(words.all, () => setMode(model.mode === "grid" ? "edit" : "grid"));
    ui.notesToggle = button(words.notes, toggleNotes);
    ui.notesToggle.setAttribute("aria-controls", "shaft-deck-notes");
    ui.present = button(words.present, () => askPresent(false), "deck-primary");
    ui.slideComment = button(words.slideComment, () => askComment(true), "", words.comment);
    ui.leave = button(words.leave, leavePresent);
    ui.bar.append(ui.previous, ui.next, ui.count, ui.all, ui.notesToggle, ui.slideComment, ui.present, ui.leave);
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
    ui.presentNotes = button(words.presentNotes, () => askPresent(true));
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
    ui.app.append(ui.stage, ui.rail, ui.side, ui.bar, ui.live);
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

  function beforePrint() {
    if (printing) return;
    printing = true;
    const {width, height} = viewOf(model);
    for (const id of model.order) {
      if (model.skipped.has(id)) continue;
      const frame = node("div", "deck-canvas");
      frame.style.width = `${width}px`;
      frame.style.height = `${height}px`;
      frame.append(prepareSlide(model.slides.get(id), true).root);
      ui.print.append(frame);
    }
  }

  function start() {
    if (!document.querySelector('meta[name="viewport"]')) {
      const meta = node("meta");
      meta.name = "viewport";
      meta.content = "width=device-width, initial-scale=1";
      document.head.append(meta);
    }
    buildUI();
    window.shaftDeck = {receive};
    window.addEventListener("message", event => {
      if (window.parent !== window && event.source === window.parent) receive(event.data);
    });
    window.addEventListener("beforeprint", beforePrint);
    window.addEventListener("afterprint", () => { ui.print.replaceChildren(); printing = false; });
    let state;
    try { state = JSON.parse(document.getElementById("shaft-deck")?.textContent || "null"); }
    catch { state = null; }
    applyState(validState(state) ? state : empty, true);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {once: true});
  else start();
})();

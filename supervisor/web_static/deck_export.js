"use strict";

(() => {
  // Both deck sizes use 144 slide pixels per inch.
  const inch = px => px / 144;
  const pt = px => px / 2;
  const px = value => parseFloat(value) || 0;
  const sides = ["Top", "Right", "Bottom", "Left"];
  const corners = ["TopLeft", "TopRight", "BottomRight", "BottomLeft"];
  const palette = ["2457C5", "2F6B5B", "BB542B", "7956A3", "9A6700", "137B8A", "B34060"];
  const generic = /^(system-ui|ui-.*|sans-serif|serif|monospace|cursive|fantasy|math|fangsong|emoji|apple-system|-apple-system|BlinkMacSystemFont)$/i;

  function canvasFor(width, height) {
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.ceil(width));
    canvas.height = Math.max(1, Math.ceil(height));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("A 2D canvas is unavailable.");
    return context;
  }

  function color(value, opacity = 1) {
    const hex = /^#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.exec(value ?? "");
    const rgb = /^rgba?\(([^)]+)\)$/i.exec(value ?? "");
    let channels;
    if (hex) {
      const pairs = hex[1].length < 5 ? [...hex[1]].map(c => c + c) : hex[1].match(/../g);
      channels = pairs.map(c => parseInt(c, 16));
      if (channels.length === 4) channels[3] /= 255;
    } else if (rgb) {
      channels = rgb[1].trim().split(/[,/\s]+/).map((part, i) =>
        part.endsWith("%") ? px(part) * (i === 3 ? 1 : 255) / 100 : Number(part));
    } else if (value && value !== "transparent" && typeof document !== "undefined" &&
        CSS.supports("color", value) && !/^(?:inherit|initial|unset|revert(?:-layer)?|currentcolor)$/i.test(value)) {
      // Canvas converts named and wide-gamut CSS colours to sRGB.
      const ctx = canvasFor(1, 1);
      ctx.fillStyle = value;
      ctx.fillRect(0, 0, 1, 1);
      channels = [...ctx.getImageData(0, 0, 1, 1).data];
      channels[3] /= 255;
    }
    if (!channels || channels.length < 3 || !channels.every(Number.isFinite))
      return {color: "000000", transparency: 100};
    const byte = n => Math.round(Math.max(0, Math.min(255, n))).toString(16).padStart(2, "0");
    return {color: channels.slice(0, 3).map(byte).join("").toUpperCase(),
      transparency: (1 - Math.max(0, Math.min(1, (channels[3] ?? 1) * opacity))) * 100};
  }

  function fontFace(family) {
    const first = family.match(/^\s*(?:"([^"]+)"|'([^']+)'|([^,]+))/);
    const name = (first?.[1] || first?.[2] || first?.[3] || "").trim();
    return !name || generic.test(name) ? "Arial" : name;
  }

  function placement(rect, origin, matrix) {
    const x = rect.left - origin.left, y = rect.top - origin.top;
    const w = rect.width * Math.hypot(matrix.a, matrix.b);
    const h = rect.height * Math.hypot(matrix.c, matrix.d);
    const center = matrix.transformPoint({x: x + rect.width / 2, y: y + rect.height / 2});
    const rotate = (Math.atan2(matrix.b, matrix.a) * 180 / Math.PI + 360) % 360;
    return {x: inch(center.x - w / 2), y: inch(center.y - h / 2), w: inch(w), h: inch(h), rotate};
  }

  const splitCSS = value => value.split(/,(?![^()]*\))/).map(part => part.trim());
  const cssParts = value => value.match(/(?:[^\s(]+\([^)]*\)|[^\s]+)/g) || [];
  const fraction = (value, size) => value.endsWith("%") ? px(value) / 100 : px(value) / size;

  function degrees(value) {
    return px(value) * (value.endsWith("turn") ? 360 : value.endsWith("grad") ? 0.9 :
      value.endsWith("rad") ? 180 / Math.PI : 1);
  }

  function gradientFill(ctx, source, w, h) {
    const match = /^(linear|radial|conic)-gradient\((.*)\)$/.exec(source);
    if (!match) return null;
    const [, type, body] = match;
    const stops = splitCSS(body);
    const prelude = !CSS.supports("color", cssParts(stops[0])[0]) ? stops.shift() : "";
    let fill, size;
    if (type === "linear") {
      const {x, y} = /\b(left|right|top|bottom)\b/.test(prelude) ?
        {x: prelude.includes("left") ? -h : prelude.includes("right") ? h : 0,
          y: prelude.includes("top") ? -w : prelude.includes("bottom") ? w : 0} :
        {x: Math.sin(degrees(prelude || "180deg") * Math.PI / 180),
          y: -Math.cos(degrees(prelude || "180deg") * Math.PI / 180)};
      const length = Math.hypot(x, y);
      size = (Math.abs(x) * w + Math.abs(y) * h) / length;
      const dx = x * size / length / 2, dy = y * size / length / 2;
      fill = ctx.createLinearGradient(w / 2 - dx, h / 2 - dy, w / 2 + dx, h / 2 + dy);
    } else {
      const [x = "50%", y = "50%"] = (prelude.match(/\bat (.+)$/)?.[1] || "").split(/\s+/).filter(Boolean);
      const cx = fraction(x, w) * w, cy = fraction(y, h) * h;
      if (type === "conic") {
        size = 360;
        fill = ctx.createConicGradient((degrees(prelude.match(/\bfrom (\S+)/)?.[1] || "0deg") - 90) * Math.PI / 180, cx, cy);
      } else {
        const [rx, ry = rx] = prelude.replace(/\bat .*$/, "").match(/[\d.]+(?:px|%)/g) || [];
        const closest = prelude.includes("closest");
        const pick = closest ? Math.min : Math.max;
        const circle = prelude.includes("circle") || (rx && rx === ry);
        let edgeX = rx ? fraction(rx, w) * w : pick(cx, w - cx);
        let edgeY = ry ? fraction(ry, h) * h : pick(cy, h - cy);
        if (!rx && circle) edgeX = edgeY = pick(edgeX, edgeY);
        if (!rx && !prelude.includes("side")) {
          const factor = circle ? Math.hypot(pick(cx, w - cx), pick(cy, h - cy)) / edgeX : Math.SQRT2;
          edgeX *= factor;
          edgeY *= factor;
        }
        size = edgeX;
        if (!(edgeX > 0 && edgeY > 0)) return null;
        ctx.scale(1, edgeY / edgeX);
        fill = ctx.createRadialGradient(cx, cy * edgeX / edgeY, 0, cx, cy * edgeX / edgeY, edgeX);
      }
    }
    const points = stops.flatMap(stop => {
      const [shade, ...positions] = cssParts(stop);
      if (!CSS.supports("color", shade)) return []; // A CSS colour hint has no Canvas equivalent.
      return (positions.length ? positions : [null]).map(position => ({
        shade, at: position === null ? null : type === "conic" && !position.endsWith("%") ?
          degrees(position) / 360 : fraction(position, size),
      }));
    });
    if (points.length < 2) return null;
    points[0].at ??= 0;
    points.at(-1).at ??= 1;
    let previous = 0;
    for (let i = 1; i < points.length; i++) {
      if (points[i].at === null) continue;
      points[i].at = Math.max(points[previous].at, points[i].at);
      for (let j = previous + 1; j < i; j++)
        points[j].at = points[previous].at + (points[i].at - points[previous].at) * (j - previous) / (i - previous);
      previous = i;
    }
    for (const {shade, at} of points) fill.addColorStop(Math.max(0, Math.min(1, at)), shade);
    return fill;
  }

  function radii(style, rect) {
    return corners.map(corner => {
      const [x, y = x] = style["border" + corner + "Radius"].split(" ");
      return {x: Math.max(0, fraction(x, rect.width) * rect.width),
        y: Math.max(0, fraction(y, rect.height) * rect.height)};
    });
  }

  function gradientPicture(style, rect, radius) {
    const images = splitCSS(style.backgroundImage).filter(layer => /^(linear|radial|conic)-gradient\(/.test(layer));
    if (!images.length) return null;
    const {width: w, height: h} = rect;
    const scale = Math.min(1, 320 / Math.max(w, h));
    const ctx = canvasFor(w * scale, h * scale);
    ctx.scale(ctx.canvas.width / w, ctx.canvas.height / h);
    ctx.beginPath();
    ctx.roundRect(0, 0, w, h, radius);
    ctx.clip();
    ctx.fillStyle = style.backgroundColor;
    ctx.fillRect(0, 0, w, h);
    for (const layer of images.reverse()) {
      ctx.save();
      const fill = gradientFill(ctx, layer, w, h);
      ctx.restore();
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fillRect(0, 0, w, h);
      }
    }
    const opaque = color(style.backgroundColor).transparency === 0 && !radius.some(r => r.x || r.y);
    return ctx.canvas.toDataURL(opaque ? "image/jpeg" : "image/png", 0.88);
  }

  function boxShadow(value, opacity) {
    const match = /^(rgba?\([^)]+\)) (-?[\d.]+)px (-?[\d.]+)px ([\d.]+)px [\d.]+px$/.exec(value);
    if (!match) return undefined;
    const [, shade, x, y, blur] = match;
    const ink = color(shade, opacity);
    return {type: "outer", color: ink.color, opacity: 1 - ink.transparency / 100,
      angle: (Math.round(Math.atan2(Number(y), Number(x)) * 180 / Math.PI) + 360) % 360,
      blur: pt(Number(blur)), offset: pt(Math.hypot(Number(x), Number(y)))};
  }

  function border(style, side, opacity) {
    const type = style["border" + side + "Style"];
    return {...color(style["border" + side + "Color"], opacity),
      width: pt(px(style["border" + side + "Width"])),
      type: type === "dashed" ? "dash" : type === "dotted" ? "dot" : type};
  }

  function paintBox(slide, pptx, style, rect, origin, matrix, opacity) {
    const pos = placement(rect, origin, matrix);
    const fill = color(style.backgroundColor, opacity);
    const borders = sides.map(side => border(style, side, opacity));
    const uniform = borders.every(line => JSON.stringify(line) === JSON.stringify(borders[0]));
    const radius = radii(style, rect);
    const round = Math.min(radius[0].x, radius[0].y, rect.width / 2, rect.height / 2);
    const shadow = boxShadow(style.boxShadow, opacity);
    const gradient = gradientPicture(style, rect, radius);
    const visible = line => line.width > 0 && line.transparency < 100;
    const lineStyle = line => ({...line, type: "solid", dashType: line.type === "dot" ? "sysDot" : line.type});
    if (gradient) slide.addImage({data: gradient, ...pos, shadow, transparency: (1 - opacity) * 100});
    if ((!gradient && (fill.transparency < 100 || shadow)) || (uniform && visible(borders[0]))) {
      slide.addShape(round ? pptx.ShapeType.roundRect : pptx.ShapeType.rect, {
        ...pos, rectRadius: inch(round), fill: gradient ? {...fill, transparency: 100} : fill,
        shadow: gradient ? undefined : shadow,
        line: uniform && visible(borders[0]) ? lineStyle(borders[0]) : {type: "none"},
      });
    }
    if (uniform) return;
    const {left, top, width, height} = rect;
    const offsets = [px(style.borderTopWidth) / 2, px(style.borderRightWidth) / 2,
      px(style.borderBottomWidth) / 2, px(style.borderLeftWidth) / 2];
    const edges = [
      {left: left + radius[0].x, top: top + offsets[0], width: width - radius[0].x - radius[1].x, height: 0},
      {left: left + width - offsets[1], top: top + radius[1].y, width: 0, height: height - radius[1].y - radius[2].y},
      {left: left + radius[3].x, top: top + height - offsets[2], width: width - radius[3].x - radius[2].x, height: 0},
      {left: left + offsets[3], top: top + radius[0].y, width: 0, height: height - radius[0].y - radius[3].y},
    ];
    borders.forEach((line, i) => {
      if (visible(line) && edges[i].width + edges[i].height > 0)
        slide.addShape(pptx.ShapeType.line, {...placement(edges[i], origin, matrix), line: lineStyle(line)});
    });
  }

  function hyperlink(el, slideIds) {
    const href = el.closest("a[href]")?.getAttribute("href")?.trim();
    if (href?.startsWith("#")) {
      const slide = slideIds.get(href.slice(1));
      return slide ? {slide} : undefined;
    }
    return /^(https?:\/\/|mailto:)/i.test(href || "") ? {url: href} : undefined;
  }

  function alignment(style) {
    if (["center", "right", "justify", "left"].includes(style.textAlign)) return style.textAlign;
    return (style.textAlign === "end") !== (style.direction === "rtl") ? "right" : "left";
  }

  function textStyle(el, style, opacity, slideIds, lang) {
    const decoration = new Set();
    for (let ancestor = el; ancestor; ancestor = ancestor.parentElement) {
      getComputedStyle(ancestor).textDecorationLine.split(" ").forEach(line => decoration.add(line));
      if (ancestor.matches("section")) break;
    }
    return {
      ...color(style.color, opacity),
      fontFace: fontFace(style.fontFamily), fontSize: pt(px(style.fontSize)),
      bold: Number(style.fontWeight) >= 600,
      italic: /^(italic|oblique)/.test(style.fontStyle),
      underline: decoration.has("underline") ? {style: "sng"} : undefined,
      strike: decoration.has("line-through"),
      subscript: !!el.closest("sub"), superscript: !!el.closest("sup"),
      charSpacing: pt(px(style.letterSpacing)),
      hyperlink: hyperlink(el, slideIds), lang,
    };
  }

  function inline(node) {
    if (node.nodeType === Node.TEXT_NODE) return true;
    if (node.nodeType !== Node.ELEMENT_NODE || node.matches("svg,img,x-chart,table,aside,script")) return false;
    const style = getComputedStyle(node);
    return style.display === "inline" && style.position === "static" &&
      style.transform === "none" && !node.querySelector("svg,img,x-chart,table");
  }

  function hidden(style) {
    return style.display === "none" || style.visibility !== "visible" || style.contentVisibility === "hidden";
  }

  const preservesSpace = style => /^(pre|pre-wrap|break-spaces)$/.test(style.whiteSpace) ||
    /^(preserve|break-spaces)$/.test(style.whiteSpaceCollapse);

  function textLines(nodes, opacity, slideIds, lang) {
    const range = document.createRange();
    const lines = [];
    let line, pendingSpace, breaks = 0, atWordStart = true;

    function append(text, options) {
      const last = line.runs.at(-1);
      if (last?.options === options) last.text += text;
      else line.runs.push({text, options});
    }

    function visit(node, alpha) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        const style = getComputedStyle(node);
        if (hidden(style) || Number(style.opacity) === 0 || node.matches("aside,script")) return;
        if (node.localName === "br") {
          breaks++;
          atWordStart = true;
        } else {
          for (const child of node.childNodes) visit(child, alpha * Number(style.opacity));
        }
        return;
      }
      if (node.nodeType !== Node.TEXT_NODE) return;
      const el = node.parentElement;
      const style = getComputedStyle(el);
      const options = textStyle(el, style, alpha, slideIds, lang);
      const preserve = preservesSpace(style);
      let offset = 0;
      for (const char of node.data) {
        range.setStart(node, offset);
        offset += char.length;
        range.setEnd(node, offset);
        if (char === "\n" && (preserve || style.whiteSpace === "pre-line")) {
          breaks++;
          atWordStart = true;
          continue;
        }
        const rect = range.getBoundingClientRect();
        const space = /^[ \r\n\t\f]$/.test(char);
        if (!rect.height || (!rect.width && !/\p{Mark}/u.test(char))) continue;
        if (space && !preserve) {
          pendingSpace ??= {options, text: " "};
          atWordStart = true;
          continue;
        }
        const overlap = line && Math.min(line.bottom, rect.bottom) - Math.max(line.top, rect.top);
        if (!line || breaks || overlap < Math.min(line.height, rect.height) / 2) {
          line = {top: rect.top, bottom: rect.bottom, height: rect.height, left: rect.left, breaks, runs: []};
          lines.push(line);
          pendingSpace = null;
          breaks = 0;
        } else {
          line.left = Math.min(line.left, rect.left);
        }
        if (pendingSpace) append(pendingSpace.text, pendingSpace.options);
        pendingSpace = null;
        let text = char;
        if (style.textTransform.includes("uppercase") || (atWordStart && style.textTransform.includes("capitalize")))
          text = char.toLocaleUpperCase(options.lang);
        else if (style.textTransform.includes("lowercase")) text = char.toLocaleLowerCase(options.lang);
        if (char === "\t") text = "\u00a0".repeat(Math.max(1, Math.round(rect.width / (px(style.fontSize) / 4))));
        else if (preserve && char === " ") text = "\u00a0";
        append(text, options);
        atWordStart = space || !/[\p{L}\p{M}\p{N}'’]/u.test(char);
      }
    }

    for (const node of nodes) visit(node, opacity);
    return lines;
  }

  function lineRuns(lines) {
    const runs = [];
    for (const [index, line] of lines.entries()) {
      // A soft break needs a preceding run in PptxGenJS, including for a leading blank line.
      for (let i = index ? 1 : 0; i < line.breaks; i++)
        runs.push({text: "\u00a0", options: {...line.runs[0].options, softBreakBefore: runs.length > 0}});
      line.runs.forEach((run, part) => runs.push({
        text: run.text, options: {...run.options, softBreakBefore: (index > 0 || line.breaks > 0) && part === 0},
      }));
    }
    return runs;
  }

  function listLevel(el) {
    let level = 0;
    for (let ancestor = el.parentElement?.parentElement; ancestor; ancestor = ancestor.parentElement)
      if (ancestor.localName === "li") level++;
    return Math.min(8, level);
  }

  function listNumber(items, start, step, target) {
    let number = start;
    for (let i = 0; i <= target; i++) {
      if (items[i] != null) number = items[i];
      if (i !== target) number += step;
    }
    return number;
  }

  function listMarker(el, style) {
    const list = el.parentElement;
    if (el.localName !== "li" || style.listStyleType === "none" || (!list || !["ol", "ul"].includes(list.localName)))
      return {};
    const fontSize = px(style.fontSize);
    const type = style.listStyleType;
    const glyphs = {disc: "2022", circle: "25CB", square: "25AA"};
    const numbered = {decimal: "arabicPeriod", "lower-alpha": "alphaLcPeriod", "lower-latin": "alphaLcPeriod",
      "upper-alpha": "alphaUcPeriod", "upper-latin": "alphaUcPeriod", "lower-roman": "romanLcPeriod",
      "upper-roman": "romanUcPeriod"};
    const indentLevel = listLevel(el);
    if (glyphs[type] || list.localName === "ul") {
      const hanging = fontSize;
      return {hanging, indentLevel, bullet: {characterCode: glyphs[type] || glyphs.disc, indent: pt(hanging)}};
    }
    const items = [...list.children].filter(child => child.localName === "li");
    const start = list.hasAttribute("start") ? list.start : list.reversed ? items.length : 1;
    const numberStartAt = listNumber(items.map(item => item.hasAttribute("value") ? item.value : null),
      start, list.reversed ? -1 : 1, items.indexOf(el));
    const marker = `${numberStartAt}.`;
    const hanging = fontSize * Math.max(1, 0.6 * (marker.length + 1));
    if (numberStartAt < 1 || numberStartAt > 32767) return {marker, hanging};
    return {hanging, indentLevel, bullet: {type: "number", style: numbered[type] || numbered.decimal,
      numberStartAt, indent: pt(hanging)}};
  }

  function measuredText(el, nodes, style, rect, origin, matrix, opacity, slideIds, lang, withMarker) {
    const lines = textLines(nodes, opacity, slideIds, lang);
    if (!lines.length) return null;
    const fontSize = px(style.fontSize);
    const lineHeight = px(style.lineHeight) || fontSize * 1.2;
    const align = alignment(style);
    const first = lines[0], last = lines.at(-1);
    const contentLeft = rect.left + px(style.borderLeftWidth) + px(style.paddingLeft);
    const contentRight = rect.right - px(style.borderRightWidth) - px(style.paddingRight);
    const left = align === "left" ? Math.min(...lines.map(line => line.left)) : contentLeft;
    const {bullet, indentLevel, hanging = 0, marker} = withMarker ? listMarker(el, style) : {};
    const lineTop = first.top - Math.max(0, (lineHeight - first.height) / 2);
    const top = lineTop - first.breaks * lineHeight;
    const runs = lineRuns(lines);
    const scale = Math.hypot(matrix.c, matrix.d);
    if (bullet) {
      bullet.indent *= Math.hypot(matrix.a, matrix.b);
      runs[0].options.tabStops = [{position: bullet.indent / 72}];
    }
    for (const run of runs) {
      run.options.fontSize *= scale;
      run.options.charSpacing *= scale;
    }
    if (marker) runs.unshift({text: marker + "\u00a0", options: {...runs[0].options}});
    const box = {left: left - hanging, top, width: Math.max(1, contentRight - left + hanging),
      height: last.bottom - top + fontSize * 0.3};
    return {runs, options: {...placement(box, origin, matrix), align, valign: "top", margin: 0, wrap: false,
      lineSpacing: pt(lineHeight) * scale, fontSize: pt(fontSize) * scale, lang, indentLevel, bullet}};
  }

  function tableSpans(rows) {
    const occupiedUntil = [];
    return rows.map((row, y) => {
      let col = 0;
      return row.map(({colspan, rowspan}) => {
        while (occupiedUntil.slice(col, col + colspan).some(end => end > y)) col++;
        const x = col;
        for (; col < x + colspan; col++) occupiedUntil[col] = y + rowspan;
        return {col: x, colspan, rowspan};
      });
    });
  }

  function tableWidths(rows, width) {
    const count = Math.max(0, ...rows.flat().map(cell => cell.col + cell.colspan));
    if (!count) return [];
    const starts = Array(count + 1);
    const ends = Array(count + 1);
    for (const {col, colspan, left, right} of rows.flat()) {
      starts[col] = left;
      ends[col + colspan] = right;
    }
    const positions = Array.from({length: count + 1}, (_, i) =>
      starts[i] === undefined || ends[i] === undefined ? starts[i] ?? ends[i] ?? null : (starts[i] + ends[i]) / 2);
    positions[0] = 0;
    positions[count] = width;
    let known = 0;
    for (let i = 1; i < positions.length; i++) {
      if (positions[i] === null) continue;
      for (let j = known + 1; j < i; j++)
        positions[j] = positions[known] + (positions[i] - positions[known]) * (j - known) / (i - known);
      known = i;
    }
    return positions.slice(1).map((right, i) => right - positions[i]);
  }

  function measuredTable(table, rect, pos, opacity, slideIds, lang) {
    const sourceRows = [...table.rows].filter(row => getComputedStyle(row).display !== "none");
    const sourceCells = sourceRows.map(row => [...row.cells].filter(cell => getComputedStyle(cell).display !== "none"));
    const groupEnds = new Map();
    sourceRows.forEach((row, index) => groupEnds.set(row.parentElement, index + 1));
    const spans = tableSpans(sourceCells.map((row, i) => row.map(cell => {
      const limit = groupEnds.get(sourceRows[i].parentElement) - i;
      return {colspan: cell.colSpan, rowspan: Math.min(cell.rowSpan || limit, limit)};
    })));
    const rtl = getComputedStyle(table).direction === "rtl";
    const columns = spans.map((row, i) => row.map((span, j) => {
      const bounds = sourceCells[i][j].getBoundingClientRect();
      return {...span, left: rtl ? rect.right - bounds.right : bounds.left - rect.left,
        right: rtl ? rect.right - bounds.left : bounds.right - rect.left};
    }));
    let edge = 0;
    const colW = tableWidths(columns, rect.width).map(w => {
      const start = Math.round(edge);
      edge += w * pos.w / rect.width * 914400;
      return (Math.round(edge) - start) / 914400;
    });
    if (!colW.length) return null;
    const rowH = sourceRows.map(row => inch(row.getBoundingClientRect().height) * pos.h / inch(rect.height));
    const occupiedUntil = Array(colW.length).fill(0);
    const rows = sourceCells.map((cells, i) => {
      const byColumn = new Map(spans[i].map((span, j) => [span.col, j]));
      const rowCells = [];
      for (let col = 0; col < colW.length;) {
        if (occupiedUntil[col] > i) {
          col++;
          continue;
        }
        const j = byColumn.get(col);
        if (j === undefined) {
          rowCells.push("");
          col++;
          continue;
        }
        const cell = cells[j];
        const row = sourceRows[i];
        const style = getComputedStyle(cell);
        const alpha = opacity * Number(style.opacity) * Number(getComputedStyle(row).opacity);
        const background = [cell, row, row.parentElement, table].map(el => color(getComputedStyle(el).backgroundColor, alpha))
          .find(fill => fill.transparency < 100);
        const {colspan, rowspan} = spans[i][j];
        const options = {...textStyle(cell, style, alpha, slideIds, lang), fill: background, colspan, rowspan,
          align: alignment(style), valign: ({top: "top", bottom: "bottom", baseline: "top"})[style.verticalAlign] || "middle",
          lineSpacing: pt(px(style.lineHeight)) || undefined,
          margin: sides.map(side => inch(px(style["padding" + side]))),
          border: sides.map(side => {
            const line = border(style, side, alpha);
            return {...line, pt: line.width, type: line.width && line.transparency < 100 ? line.type : "none"};
          }),
        };
        const text = hidden(style) ? "" : lineRuns(textLines(cell.childNodes, alpha, slideIds, lang));
        rowCells.push({text, options});
        for (let k = col; k < col + colspan; k++) occupiedUntil[k] = i + rowspan;
        col += colspan;
      }
      return rowCells;
    });
    return {rows, options: {...pos, colW, rowH, autoPage: false, rtlMode: rtl, valign: "middle", lang}};
  }

  function chartOptions(data, pos, altText, opacity = 1) {
    const horizontal = data.type === "hbar";
    const stacked = data.type === "stacked";
    const round = ["pie", "doughnut"].includes(data.type);
    const type = horizontal || stacked ? "bar" : data.type;
    const series = (round ? data.series.slice(0, 1) : data.series).map(({name, values}) => ({
      name, labels: data.labels, values: round ? values.map(n => Math.max(0, n)) : values,
    }));
    const count = round ? data.labels.length : series.length;
    const chartColors = Array.from({length: count}, (_, i) => {
      const shade = color(data.colors?.[i]);
      return shade.transparency < 100 ? shade.color : palette[i % palette.length];
    });
    const suffix = data.unit?.replace(/["\\]/g, char => "\\" + char);
    const format = suffix ? `0.##"${suffix}"` : undefined;
    const font = pt(24 * Math.min(1, (pos.w || Infinity) / inch(360), (pos.h || Infinity) / inch(240)));
    const axisColor = "DAE0E8";
    return {type, series, options: {...pos, altText, chartColors,
      chartColorsOpacity: opacity * (type === "area" ? 20 : 100),
      barDir: horizontal ? "bar" : "col", barGrouping: stacked ? "stacked" : "clustered",
      catAxisOrientation: horizontal ? "maxMin" : "minMax", catAxisCrossesAt: horizontal ? "max" : undefined,
      showLegend: data.legend !== false, legendPos: round && pos.w >= 1.4 * pos.h ? "r" : "b", legendFontSize: font,
      catAxisLabelFontSize: font, valAxisLabelFontSize: font,
      catAxisLineColor: axisColor, valAxisLineColor: axisColor, catAxisLineSize: .5, valAxisLineSize: .5,
      valGridLine: {color: axisColor, size: .5},
      lineSize: pt(4), lineDataSymbol: "circle", lineDataSymbolSize: pt(10),
      valAxisMaxVal: round ? undefined : data.max, valAxisLabelFormatCode: format, dataLabelFormatCode: format,
    }};
  }

  function svgData(el, rect) {
    const clone = el.cloneNode(true);
    copyStyles(el, clone);
    clone.setAttribute("width", rect.width);
    clone.setAttribute("height", rect.height);
    clone.style.cssText += `;width:${rect.width}px;height:${rect.height}px;transform:none;opacity:1;margin:0`;
    const bytes = new TextEncoder().encode(new XMLSerializer().serializeToString(clone));
    let binary = "";
    for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
    return "data:image/svg+xml;base64," + btoa(binary);
  }

  async function imageData(el, forSnapshot = false) {
    const src = el.currentSrc || el.getAttribute("src") || "";
    if (!/^data:image\//i.test(src) && !/^blob:/i.test(src))
      throw new Error("A slide image has not been inlined.");
    await el.decode();
    if (/^data:image\/(?:png|jpe?g|gif|svg\+xml);base64,/i.test(src) ||
        (forSnapshot && /^data:image\//i.test(src))) return src;
    const ctx = canvasFor(el.naturalWidth, el.naturalHeight);
    ctx.drawImage(el, 0, 0);
    return ctx.canvas.toDataURL("image/png");
  }

  function imageBox(style, rect) {
    const left = rect.left + px(style.borderLeftWidth) + px(style.paddingLeft);
    const top = rect.top + px(style.borderTopWidth) + px(style.paddingTop);
    return {left, top, width: rect.right - px(style.borderRightWidth) - px(style.paddingRight) - left,
      height: rect.bottom - px(style.borderBottomWidth) - px(style.paddingBottom) - top};
  }

  async function exportImage(slide, el, style, rect, origin, matrix, opacity, slideIds) {
    const box = imageBox(style, rect);
    if (!(box.width > 0 && box.height > 0)) return;
    const data = await imageData(el);
    const {naturalWidth: nw, naturalHeight: nh} = el;
    const sx = box.width / nw, sy = box.height / nh;
    const scale = {cover: Math.max(sx, sy), contain: Math.min(sx, sy), none: 1,
      "scale-down": Math.min(1, sx, sy)}[style.objectFit];
    const image = {data, altText: el.getAttribute("alt") ?? (el.getAttribute("aria-label") || el.title || ""),
      hyperlink: hyperlink(el, slideIds), transparency: (1 - opacity) * 100};
    if (scale === undefined) {
      slide.addImage({...image, ...placement(box, origin, matrix)});
      return;
    }
    const [x = "50%", y = "50%"] = style.objectPosition.split(" ");
    const offset = (value, space) => value.endsWith("%") ? px(value) * space / 100 : px(value);
    const w = nw * scale, h = nh * scale;
    const dx = offset(x, box.width - w), dy = offset(y, box.height - h);
    const cropX = Math.max(0, -dx), cropY = Math.max(0, -dy);
    const clipped = {left: box.left + Math.max(0, dx), top: box.top + Math.max(0, dy),
      width: Math.min(w - cropX, box.width - Math.max(0, dx)),
      height: Math.min(h - cropY, box.height - Math.max(0, dy))};
    if (!(clipped.width > 0 && clipped.height > 0)) return;
    const pos = placement(clipped, origin, matrix);
    const ratioX = pos.w / clipped.width, ratioY = pos.h / clipped.height;
    slide.addImage({...image, ...pos, w: w * ratioX, h: h * ratioY, sizing: {
      type: "crop", w: pos.w, h: pos.h, x: cropX * ratioX, y: cropY * ratioY,
    }});
  }

  function copyStyles(el, clone) {
    const style = getComputedStyle(el);
    for (let i = 0; i < style.length; i++) {
      const name = style[i];
      const value = style.getPropertyValue(name);
      // The serialized drawing must never reference fonts or images outside the slide.
      if (/url\(\s*["']?(?!data:|#)[^)"']+/i.test(value)) continue;
      clone.style.setProperty(name, value);
    }
    for (let i = 0; i < el.children.length; i++) copyStyles(el.children[i], clone.children[i]);
  }

  function layer() {
    return {boxes: [], flow: [], stacking: []};
  }

  async function paintLayer(context) {
    context.stacking.sort((a, b) => a.z - b.z);
    const first = context.stacking.findIndex(item => item.z >= 0);
    const split = first < 0 ? context.stacking.length : first;
    for (const {paint} of context.stacking.slice(0, split)) await paint();
    for (const paint of context.boxes) await paint();
    for (const paint of context.flow) await paint();
    for (const {paint} of context.stacking.slice(split)) await paint();
  }

  function collect(slide, pptx, el, origin, parentMatrix, context, inheritedOpacity, spec, root = false,
    stackingContext = context) {
    if (el.matches("aside,script")) return;
    const style = getComputedStyle(el);
    if (hidden(style)) return;
    const opacity = inheritedOpacity * Number(style.opacity);
    if (!opacity) return;
    const transform = style.transform;
    const transformOrigin = style.transformOrigin;
    const originalStyle = el.getAttribute("style");
    if (transform !== "none") el.style.setProperty("transform", "none", "important");
    try {
      const rect = el.getBoundingClientRect();
      let matrix = parentMatrix;
      if (transform !== "none") {
        const [tx, ty] = transformOrigin.split(" ").map(px);
        const x = rect.left - origin.left + tx, y = rect.top - origin.top + ty;
        matrix = matrix.translate(x, y).multiply(new DOMMatrixReadOnly(transform)).translate(-x, -y);
      }
      const sized = rect.width > 0 && rect.height > 0;
      const pos = placement(rect, origin, matrix);
      const atomic = el.matches("table,x-chart,img,svg");
      const box = sized && !el.matches("table") ?
        () => paintBox(slide, pptx, style, rect, origin, matrix, opacity) : null;
      const parentDisplay = el.parentElement ? getComputedStyle(el.parentElement).display : "";
      const zApplies = style.position !== "static" || /(?:flex|grid)$/.test(parentDisplay);
      const z = zApplies && style.zIndex !== "auto" ? Number(style.zIndex) : 0;
      const stacking = (zApplies && style.zIndex !== "auto") || transform !== "none" ||
        style.opacity !== "1" || style.isolation === "isolate" || ["fixed", "sticky"].includes(style.position);
      let current = context;
      let stack = stackingContext;
      if (root) {
        if (box) box();
      } else if (stacking) {
        current = layer();
        stack = current;
        stackingContext.stacking.push({z, paint: async () => {
          box?.();
          await paintLayer(current);
        }});
      } else if (style.position !== "static") {
        current = layer();
        stackingContext.stacking.push({z: 0, paint: async () => {
          box?.();
          await paintLayer(current);
        }});
      } else if (box) {
        (atomic || style.display.startsWith("inline") ? current.flow : current.boxes).push(box);
      }
      const flow = current.flow;
      if (atomic) {
        if (!sized) return;
        const {slideIds, lang, charts} = spec;
        if (el.matches("table")) {
          const table = measuredTable(el, rect, pos, opacity, slideIds, lang);
          if (table) flow.push(() => slide.addTable(table.rows, table.options));
        } else if (el.matches("x-chart")) {
          const data = charts?.get(el);
          if (!data) return;
          const alt = el.getAttribute("aria-label") || el.getAttribute("alt") ||
            el.querySelector("svg")?.getAttribute("aria-label") || data.series.map(s => s.name).join(", ");
          const chart = chartOptions(data, pos, alt, opacity);
          flow.push(() => slide.addChart(chart.type, chart.series, chart.options));
        } else if (el.matches("svg")) {
          const data = svgData(el, rect);
          const altText = el.getAttribute("aria-label") || el.getAttribute("alt") ||
            el.querySelector("title")?.textContent || el.getAttribute("title") || "";
          flow.push(() => slide.addImage({data, ...pos, altText, hyperlink: hyperlink(el, slideIds),
            transparency: (1 - opacity) * 100}));
        } else {
          flow.push(() => exportImage(slide, el, style, rect, origin, matrix, opacity, slideIds));
        }
        return;
      }

      let span = [];
      let withMarker = true;
      function flush() {
        if (sized && span.length) {
          const measured = measuredText(el, span, style, rect, origin, matrix, opacity,
            spec.slideIds, spec.lang, withMarker);
          if (measured) {
            flow.push(() => slide.addText(measured.runs, measured.options));
            withMarker = false;
          }
        }
        span = [];
      }
      const children = [...el.childNodes];
      if (/(?:flex|grid)$/.test(style.display)) {
        const order = node => node.nodeType === Node.ELEMENT_NODE ? px(getComputedStyle(node).order) : 0;
        children.sort((a, b) => order(a) - order(b));
      }
      for (const child of children) {
        if (inline(child)) {
          span.push(child);
        } else if (child.nodeType === Node.ELEMENT_NODE) {
          flush();
          collect(slide, pptx, child, origin, matrix, current, opacity, spec, false, stack);
        }
      }
      flush();
    } finally {
      if (transform !== "none") {
        if (originalStyle === null) el.removeAttribute("style");
        else el.setAttribute("style", originalStyle);
      }
    }
  }

  async function writePptx(pptx) {
    const base64 = await pptx.write({outputType: "base64", compression: true});
    // 4.0.1 emits paragraph properties for each rich-text run.
    const zip = await JSZip.loadAsync(base64, {base64: true});
    let changed = false;
    for (const file of zip.file(/^ppt\/slides\/slide\d+\.xml$/)) {
      const xml = await file.async("string");
      const fixed = xml.replace(/<a:p(?:\s[^>]*)?>[\s\S]*?<\/a:p>/g, paragraph => {
        let seen = false;
        return paragraph.replace(/<a:pPr(?:\s[^>]*)?>[\s\S]*?<\/a:pPr>/g, properties => {
          if (seen) return "";
          seen = true;
          return properties;
        });
      });
      if (fixed !== xml) {
        zip.file(file.name, fixed);
        changed = true;
      }
    }
    // PptxGenJS emits area series fills, but its series-coloured line option applies only to line and radar charts.
    for (const file of zip.file(/^ppt\/charts\/chart\d+\.xml$/)) {
      const xml = await file.async("string");
      const fixed = xml.replace(/<c:areaChart>[\s\S]*?<\/c:areaChart>/g, area =>
        area.replace(/<c:ser>[\s\S]*?<\/c:ser>/g, series =>
          series.replace(/<c:spPr>([\s\S]*?)<\/c:spPr>/, (properties, children) => {
            const fill = children.match(/<a:solidFill><a:srgbClr val="([\dA-F]{6})"/i);
            if (!fill || children.includes("<a:ln")) return properties;
            return `<c:spPr>${children}<a:ln w="25400" cap="rnd"><a:solidFill><a:srgbClr val="${fill[1]}"/>` +
              "</a:solidFill><a:round/></a:ln></c:spPr>";
          })));
      if (fixed !== xml) {
        zip.file(file.name, fixed);
        changed = true;
      }
    }
    return changed ? zip.generateAsync({type: "base64", compression: "DEFLATE"}) : base64;
  }

  async function pptx({slides, width, height, title, lang}) {
    await document.fonts.ready;
    const file = new PptxGenJS();
    file.defineLayout({name: "SHAFT", width: inch(width), height: inch(height)});
    file.layout = "SHAFT";
    file.title = title;
    try {
      lang = Intl.getCanonicalLocales(lang)[0] || "en-US";
    } catch {
      lang = "en-US";
    }
    file.lang = lang;
    const slideIds = new Map(slides.map(({section}, i) => [section.id, i + 1]));
    for (const {section, notes, charts} of slides) {
      const slide = file.addSlide();
      const context = layer();
      collect(slide, file, section, section.getBoundingClientRect(), new DOMMatrixReadOnly(), context, 1,
        {slideIds, lang, charts}, true);
      await paintLayer(context);
      if (notes) slide.addNotes(notes);
    }
    return writePptx(file);
  }

  async function png(section, width, height) {
    await document.fonts.ready;
    const clone = section.cloneNode(true);
    copyStyles(section, clone);
    const originals = [...section.querySelectorAll("img")];
    const images = [...clone.querySelectorAll("img")];
    await Promise.all(images.map(async (image, i) => {
      image.removeAttribute("srcset");
      if (originals[i].getClientRects().length && !hidden(getComputedStyle(originals[i]))) {
        image.setAttribute("src", await imageData(originals[i], true));
      } else {
        image.removeAttribute("src");
      }
    }));
    clone.querySelectorAll("aside,script").forEach(el => el.remove());
    clone.style.cssText += `;position:relative;inset:auto;margin:0;transform:none;width:${width}px;height:${height}px`;
    const content = new XMLSerializer().serializeToString(clone);
    const markup = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}">` +
      `<foreignObject width="100%" height="100%">${content}</foreignObject></svg>`;
    const image = new Image();
    image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(markup);
    try {
      await image.decode();
      const ctx = canvasFor(width, height);
      ctx.drawImage(image, 0, 0, width, height);
      return ctx.canvas.toDataURL("image/png").split(",")[1];
    } catch (error) {
      if (error.name === "SecurityError") throw new Error("The browser tainted the slide canvas. The host must take a snapshot.");
      throw new Error("The browser could not rasterize the slide SVG. The host must take a snapshot.", {cause: error});
    }
  }

  if (typeof window !== "undefined") window.shaftDeckExport = {pptx, png};
  if (typeof module !== "undefined" && module.exports)
    module.exports = {inch, pt, color, listLevel, listNumber, chartOptions, tableSpans, tableWidths, writePptx};
})();

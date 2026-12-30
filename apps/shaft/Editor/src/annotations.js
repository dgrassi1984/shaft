import { Decoration, DecorationSet } from '@milkdown/kit/prose/view';

function blocks(doc) {
  const result = [];
  doc.forEach((node, pos) => result.push({ node, pos, end: pos + node.nodeSize }));
  return result;
}

// Keep plain text offsets tied to ProseMirror positions, including across marks.
function plain(node, start = 0) {
  let text = '';
  const runs = [];
  node.descendants((child, raw) => {
    const pos = start + raw;
    if (child.isTextblock && text && !text.endsWith('\n')) text += '\n';
    const value = child.isText ? child.text : child.type.name === 'hardbreak' ? '\n' : '';
    if (!value) return;
    runs.push({ pos, end: pos + child.nodeSize, offset: text.length, value });
    text += value;
  });
  return { text, runs };
}

function anchor(text, from, to) {
  return {
    exact: text.slice(from, to),
    prefix: Array.from(text.slice(0, from)).slice(-32).join(''),
    suffix: Array.from(text.slice(to)).slice(0, 32).join(''),
  };
}

export function selectionAnchor(doc, selection) {
  if (selection.empty) return null;
  const { text, runs } = plain(doc);
  const first = runs.find(run => run.end > selection.from);
  const last = runs.findLast(run => run.pos < selection.to);
  if (!first || !last) return null;
  const from = first.offset + Math.max(0, selection.from - first.pos);
  const to = last.offset + Math.min(last.value.length, selection.to - last.pos);
  return from < to ? anchor(text, from, to) : null;
}

function occurrence(text, { exact, prefix = '', suffix = '' }) {
  if (!exact) return -1;
  let best = -1, score = -1;
  for (let at = text.indexOf(exact); at >= 0; at = text.indexOf(exact, at + 1)) {
    let before = 0, after = 0;
    while (before < Math.min(prefix.length, at) && prefix.at(-before - 1) === text[at - before - 1]) before++;
    const end = at + exact.length;
    while (after < Math.min(suffix.length, text.length - end) && suffix[after] === text[end + after]) after++;
    if (before + after > score) {
      best = at;
      score = before + after;
    }
  }
  return best;
}

function escapeRegex(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function whitespacePattern(text) {
  return escapeRegex(text).replace(/\p{White_Space}+/gu, '\\p{White_Space}+');
}

const trimPlaceStart = text => text.replace(/^\p{White_Space}+/u, '');
const trimPlaceEnd = text => text.replace(/\p{White_Space}+(?![\s\S])/u, '');

function placedOccurrence(text, place) {
  function locate(exact, prefix, suffix, start, tolerant = false) {
    const pattern = tolerant ? whitespacePattern(trimPlaceEnd(trimPlaceStart(exact))) : escapeRegex(exact);
    const matches = new RegExp(pattern, tolerant ? 'gu' : 'g');
    const pre = tolerant ? trimPlaceStart(prefix) : prefix;
    const post = tolerant ? trimPlaceEnd(suffix) : suffix;
    const before = tolerant && pre ? new RegExp(whitespacePattern(pre) + '(?![\\s\\S])', 'u') : null;
    const after = tolerant && post ? new RegExp('^' + whitespacePattern(post), 'u') : null;
    // A long document can hold many matches: only the text beside each is searched for the context
    const preWindow = pre.length * 4 + 64, postWindow = post.length * 4 + 64;
    let nearest, contextual;
    let match;
    while ((match = matches.exec(text)) !== null) {
      const from = match.index, to = from + match[0].length;
      matches.lastIndex = from + (tolerant && text.codePointAt(from) > 0xffff ? 2 : 1);
      const range = { from, to };
      const distance = Math.abs(from - start);
      if (!nearest || distance < Math.abs(nearest.from - start)) nearest = range;
      const fits = tolerant
        ? (!before || before.test(text.slice(Math.max(0, from - preWindow), from)))
          && (!after || after.test(text.slice(to, to + postWindow)))
        : text.slice(Math.max(0, from - pre.length), from) === pre && text.startsWith(post, to);
      if (fits && (!contextual || distance < Math.abs(contextual.from - start))) contextual = range;
    }
    return contextual ?? nearest;
  }

  const { exact, prefix = '', suffix = '', start } = place;
  if (start == null) {
    if (!exact?.trim()) return null;
    const from = occurrence(text, place);
    return from < 0 ? null : { from, to: from + exact.length };
  }

  if (!exact || !trimPlaceEnd(trimPlaceStart(exact))) return null;
  const found = locate(exact, prefix, suffix, start) ?? locate(exact, prefix, suffix, start, true);
  if (found) return found;
  if (!/[\r\n\v\f\u0085\u2028\u2029]/.test(exact)) return null;
  let longest;
  for (const line of exact.matchAll(/[^\r\n\v\f\u0085\u2028\u2029]+/g)) {
    const leadingTrimmed = trimPlaceStart(line[0]);
    const trimmed = trimPlaceEnd(leadingTrimmed);
    if (!trimmed || (longest && trimmed.length <= longest.text.length)) continue;
    longest = {
      text: trimmed,
      offset: line.index + line[0].length - leadingTrimmed.length,
      prefix: line.index === 0 ? prefix : '',
      suffix: line.index + line[0].length === exact.length ? suffix : '',
    };
  }
  if (!longest) return null;
  const args = [longest.text, longest.prefix, longest.suffix, start + longest.offset];
  return locate(...args) ?? locate(...args, true);
}

function decorateText(runs, from, to, attrs, out) {
  let end;
  for (const run of runs) {
    const start = run.pos + Math.max(0, from - run.offset);
    const stop = run.pos + Math.min(run.value.length, to - run.offset);
    if (stop > start) {
      out.push(Decoration.inline(start, stop, attrs));
      end = stop;
    }
  }
  return end;
}

function stripMarkdown(markdown, parse) {
  try {
    return plain(parse(markdown).doc).text || markdown;
  } catch {
    return markdown;
  }
}

function wordDiff(old, replacement) {
  const oldTokens = old.match(/\s+|\S+/g) ?? [];
  const newTokens = replacement.match(/\s+|\S+/g) ?? [];
  // Keep the shared edges out of the LCS table.
  let start = 0, oldEnd = oldTokens.length, newEnd = newTokens.length;
  while (start < oldEnd && oldTokens[start] === newTokens[start]) start++;
  while (oldEnd > start && newEnd > start && oldTokens[oldEnd - 1] === newTokens[newEnd - 1]) {
    oldEnd--;
    newEnd--;
  }
  const before = oldTokens.slice(start, oldEnd);
  const after = newTokens.slice(start, newEnd);
  const lengths = Array.from({ length: before.length + 1 }, () => new Uint32Array(after.length + 1));
  for (let i = before.length - 1; i >= 0; i--) {
    for (let j = after.length - 1; j >= 0; j--) {
      lengths[i][j] = before[i] === after[j]
        ? lengths[i + 1][j + 1] + 1
        : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
    }
  }
  const ops = [];
  const append = (type, text) => {
    if (!text) return;
    const last = ops.at(-1);
    if (last?.type === type) last.text += text;
    else ops.push({ type, text });
  };
  append('equal', oldTokens.slice(0, start).join(''));
  let i = 0, j = 0;
  while (i < before.length || j < after.length) {
    if (i < before.length && before[i] === after[j]) {
      append('equal', before[i++]);
      j++;
    } else if (j === after.length || (i < before.length && lengths[i + 1][j] >= lengths[i][j + 1])) {
      append('delete', before[i++]);
    } else {
      append('insert', after[j++]);
    }
  }
  append('equal', oldTokens.slice(oldEnd).join(''));
  return ops;
}

function mapWordDiff(runs, offset, old, replacement) {
  const deleted = [], inserted = [];
  let cursor = offset, end;
  for (const { type, text } of wordDiff(old, replacement)) {
    if (type === 'insert') {
      const run = runs.find(run => run.offset <= cursor &&
        (cursor < run.offset + run.value.length ||
         (cursor > offset && cursor === run.offset + run.value.length)));
      if (!run) return null;
      end = run.pos + cursor - run.offset;
      inserted.push({ pos: end, text });
      continue;
    }
    if (type === 'delete') {
      const spans = [];
      end = decorateText(runs, cursor, cursor + text.length, { class: 'shaft-deleted' }, spans);
      if (spans.reduce((length, span) => length + span.to - span.from, 0) !== text.length) return null;
      deleted.push(...spans);
    }
    cursor += text.length;
  }
  // Markdown-only changes still need the whole-range preview.
  return end === undefined ? null : { deleted, inserted, end };
}

// Prefer retained nodes so an inserted duplicate does not hide the original
// block's position. Use structural equality at the ends of the remaining gaps.
function matchingBlocks(loaded, current) {
  const anchors = [[-1, -1]];
  const indices = new Map();
  loaded.forEach((node, _, i) => indices.set(node, i));
  current.forEach((node, _, i) => {
    const old = indices.get(node);
    if (old > anchors.at(-1)[0]) anchors.push([old, i]);
  });
  anchors.push([loaded.childCount, current.childCount]);

  const matches = [];
  for (let i = 1; i < anchors.length; i++) {
    const left = anchors[i - 1];
    let [old, next] = left.map(index => index + 1);
    let [oldEnd, newEnd] = anchors[i];
    matches.push(left);
    while (old < oldEnd && next < newEnd && loaded.child(old).eq(current.child(next))) {
      matches.push([old++, next++]);
    }
    const suffix = [];
    while (old < oldEnd && next < newEnd && loaded.child(oldEnd - 1).eq(current.child(newEnd - 1))) {
      suffix.push([--oldEnd, --newEnd]);
    }
    matches.push(...suffix.reverse());
  }
  matches.push(anchors.at(-1));
  return matches;
}

export function trackedSuggestions(loaded, current, original, saved, markdown, bodyOffset, parse) {
  if (!saved.ok) return saved;
  if (saved.markdown === markdown) return { ok: true, suggestions: [] };
  const error = message => ({ ok: false, error: message });
  const unplaced = 'These changes need a unique passage with visible text in the original Markdown.';
  const source = parse(saved.markdown.slice(bodyOffset)).source;
  if (!source?.blocks || source.blocks.length !== current.childCount) return error(unplaced);
  const oldBlocks = original.blocks, newBlocks = source.blocks;
  const matches = matchingBlocks(loaded, current);
  const before = (list, i) => list[i]?.to ?? 0;
  const after = (list, i, length) => list[i]?.from ?? length;
  const oldText = plain(loaded);
  const originalNodes = blocks(loaded);

  // Absorb the previous block for an insertion, or the next at the start.
  // Removing a shared boundary also merges edits that now use the same block.
  for (let i = 1; i < matches.length; i++) {
    const [left, newLeft] = matches[i - 1], [right, newRight] = matches[i];
    if (right === left + 1 && newRight > newLeft + 1 && matches.length > 2) {
      matches.splice(i > 1 ? i - 1 : i, 1);
      i--;
    }
  }

  for (;;) {
    const suggestions = [];
    let reproduced = '', tail = 0, expand;
    for (let i = 1; i < matches.length; i++) {
      const [left, newLeft] = matches[i - 1], [right, newRight] = matches[i];
      if (right === left + 1 && newRight === newLeft + 1) continue;
      let from = before(oldBlocks, left), to = after(oldBlocks, right, original.source.length);
      let newFrom = before(newBlocks, newLeft), newTo = after(newBlocks, newRight, source.source.length);
      const oldChanged = oldBlocks.slice(left + 1, right).filter(Boolean);
      const newChanged = newBlocks.slice(newLeft + 1, newRight).filter(Boolean);
      // Trim matching separators, keeping the complete source of each changed block.
      while (from < (oldChanged[0]?.from ?? to) && newFrom < (newChanged[0]?.from ?? newTo) &&
             original.source[from] === source.source[newFrom]) { from++; newFrom++; }
      while (to > (oldChanged.at(-1)?.to ?? from) && newTo > (newChanged.at(-1)?.to ?? newFrom) &&
             original.source[to - 1] === source.source[newTo - 1]) { to--; newTo--; }
      const at = from + bodyOffset;
      // The decision route removes a following LF for empty whole-line replacements.
      // Carry that shared LF on both sides when the editor kept it.
      if (newFrom === newTo && (at === 0 || markdown[at - 1] === '\n') &&
          original.source[to] === '\n' && source.source[newTo] === '\n') {
        to++;
        newTo++;
      }
      const old = original.source.slice(from, to), replacement = source.source.slice(newFrom, newTo);
      if (old === replacement) continue;
      const inside = replacement.indexOf(old);
      const alreadyApplied = inside >= 0 && at >= inside && markdown.startsWith(replacement, at - inside);
      const runs = oldText.runs.filter(run =>
        run.pos >= originalNodes[left + 1]?.pos && run.end <= originalNodes[right - 1]?.end);
      if (!old.trim() || markdown.indexOf(old) !== at || markdown.indexOf(old, at + 1) !== -1 ||
          alreadyApplied || !runs.length) {
        expand = i;
        break;
      }
      const first = runs[0], last = runs.at(-1);
      const length = Array.from(oldText.text.slice(first.offset, last.offset + last.value.length))
        .slice(0, 500).join('').length;
      const quote = anchor(oldText.text, first.offset, first.offset + length);
      suggestions.push({ old, new: replacement, anchor: quote });
      reproduced += markdown.slice(tail, at) + replacement;
      tail = to + bodyOffset;
    }
    if (expand === undefined) {
      return reproduced + markdown.slice(tail) === saved.markdown ? { ok: true, suggestions } : error(unplaced);
    }
    if (matches.length <= 2) return error(unplaced);
    matches.splice(expand < matches.length - 1 ? expand : expand - 1, 1);
  }
}

function widget(pos, render, out, side = -1) {
  out.push(Decoration.widget(pos, () => {
    const element = render();
    element.contentEditable = 'false';
    return element;
  }, { side, stopEvent: () => true, ignoreSelection: true }));
}

function suggestionWidget(pos, replacement, decide, out) {
  widget(pos, () => {
    const element = document.createElement('span');
    element.className = 'shaft-suggestion';
    if (replacement) {
      const text = document.createElement('ins');
      text.textContent = replacement;
      element.append(text);
    }
    if (decide) {
      for (const [action, label, glyph] of [['accept', 'Accept', '✓'], ['reject', 'Reject', '✗']]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.title = label;
        button.setAttribute('aria-label', label);
        button.textContent = glyph;
        button.addEventListener('click', () => decide(action));
        element.append(button);
      }
    }
    return element;
  }, out);
}

export function decorations(doc, loaded, source, annotations, mode, parse, onDecide) {
  if (mode !== 'suggest' && !annotations.threads?.length && !annotations.suggestions?.length) {
    return DecorationSet.empty;
  }
  const out = [];
  const { text, runs } = plain(doc);
  const threadsAt = new Map();
  for (const thread of annotations.threads ?? []) {
    const range = placedOccurrence(text, thread);
    if (!range) continue;
    for (const run of runs) {
      const from = Math.max(range.from, run.offset), to = Math.min(range.to, run.offset + run.value.length);
      if (from >= to) continue;
      for (const [pos, add] of [[from, true], [to, false]]) {
        if (!threadsAt.has(pos)) threadsAt.set(pos, []);
        threadsAt.get(pos).push([thread, add]);
      }
    }
  }
  const active = new Set();
  let last = 0;
  for (const at of [...threadsAt.keys()].sort((a, b) => a - b)) {
    if (active.size) decorateText(runs, last, at, {
      class: [...active].every(thread => thread.loose) ? 'shaft-thread-loose' : 'shaft-thread',
      'data-shaft-threads': JSON.stringify([...active].map(thread => thread.id)),
    }, out);
    for (const [thread, add] of threadsAt.get(at)) {
      if (add) active.add(thread);
      else active.delete(thread);
    }
    last = at;
  }

  const oldBlocks = blocks(loaded), currentBlocks = blocks(doc);
  const matches = matchingBlocks(loaded, doc);
  const positions = new Map(matches.slice(1, -1));
  // An equal-sized gap keeps its block positions. A split or merge can
  // remove that correspondence, so leave those suggestions in the host list.
  for (let i = 1; i < matches.length; i++) {
    const [left, newLeft] = matches[i - 1], [right, newRight] = matches[i];
    if (right - left !== newRight - newLeft) continue;
    for (let offset = 1; offset < right - left; offset++) positions.set(left + offset, newLeft + offset);
  }
  for (const item of annotations.suggestions ?? []) {
    if (!item.applies || !item.old || !source?.blocks) continue;
    const at = source.source.indexOf(item.old);
    if (at < 0 || source.source.indexOf(item.old, at + 1) !== -1) continue;
    const affected = source.blocks.flatMap((block, i) =>
      block && block.to > at && block.from < at + item.old.length ? [[block, positions.get(i)]] : []);
    if (!affected.length || affected.some(([, i], j) => i === undefined || (j > 0 && i !== affected[j - 1][1] + 1))) continue;
    const [[inBlock, firstIndex]] = affected;
    const first = currentBlocks[firstIndex], final = currentBlocks[affected.at(-1)[1]];
    const replacement = stripMarkdown(item.new, parse);
    const decide = action => onDecide?.(item.id, action);
    let end;
    if (first === final) {
      const content = plain(first.node, first.pos + 1);
      const old = stripMarkdown(item.old, parse);
      const relative = Math.max(0, at - inBlock.from);
      const expected = stripMarkdown(source.source.slice(inBlock.from, inBlock.from + relative), parse).length;
      const start = content.text.indexOf(old);
      if (old && start >= 0) {
        const near = content.text.indexOf(old, expected);
        const offset = near >= 0 ? near : start;
        const diff = mapWordDiff(content.runs, offset, old, replacement);
        if (diff) {
          out.push(...diff.deleted);
          const last = diff.inserted.at(-1);
          for (const insertion of diff.inserted) {
            suggestionWidget(insertion.pos, insertion.text,
              insertion === last && insertion.pos === diff.end ? decide : null, out);
          }
          if (last?.pos !== diff.end) suggestionWidget(diff.end, '', decide, out);
          continue;
        }
        end = decorateText(content.runs, offset, offset + old.length, { class: 'shaft-deleted' }, out);
      }
    }
    if (end === undefined) {
      for (const [, i] of affected) {
        const block = currentBlocks[i];
        out.push(Decoration.node(block.pos, block.end, { class: 'shaft-deleted' }));
      }
      end = final.end;
    }
    suggestionWidget(end, replacement, decide, out);
  }

  if (mode === 'suggest') {
    for (let i = 1; i < matches.length; i++) {
      const [left, newLeft] = matches[i - 1], [right, newRight] = matches[i];
      for (const block of currentBlocks.slice(newLeft + 1, newRight)) {
        out.push(Decoration.node(block.pos, block.end, { class: 'shaft-changed' }));
      }
      for (const [offset, block] of oldBlocks.slice(left + 1, right).entries()) {
        const pos = currentBlocks[Math.min(newLeft + 1 + offset, newRight)]?.pos ?? doc.content.size;
        widget(pos, () => {
          const element = document.createElement('del');
          element.className = 'shaft-original';
          element.textContent = plain(block.node).text;
          return element;
        }, out);
      }
    }
  }
  return DecorationSet.create(doc, out);
}

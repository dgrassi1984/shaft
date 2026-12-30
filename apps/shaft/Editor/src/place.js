// Where the reader is: the passages in sight and how high each stands. After the text or its marks change, the first
// of them that is still there says how far the page has to scroll for it to stand where it stood.

function passages(doc) {
  const found = [];
  doc.descendants((node, pos) => {
    if (node.isTextblock) found.push({ pos, text: node.textContent.trim() });
    return !node.isTextblock;
  });
  return found;
}

export function placeOf(view, top = 0) {
  const { doc } = view.state;
  const texts = passages(doc);
  const seen = [];
  // Blocks stand one under the other: halving finds the first in sight, where measuring each from the top would not do
  // for a document of thousands.
  const starts = [];
  doc.forEach((_, pos) => starts.push(pos));
  let low = 0, high = starts.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    const box = view.nodeDOM(starts[middle])?.getBoundingClientRect?.();
    if (box && box.bottom <= top) low = middle + 1;
    else high = middle;
  }
  for (const [index, { pos, text }] of texts.entries()) {
    if (pos < starts[low]) continue;
    const box = text && view.nodeDOM(pos)?.getBoundingClientRect?.();
    if (!box || box.bottom <= top) continue;
    if (seen.length && box.top >= window.innerHeight) break;
    seen.push({ index, top: box.top });
  }
  return seen.length ? { texts: texts.map(({ text }) => text), seen } : null;
}

const NEIGHBOURS = 8;

// The passage of `after` that `before[index]` is: the same text, and of several the one with the same text around it.
function match(before, after, places, index) {
  let best = -1, score = -1, far = 0;
  for (const at of places.get(before[index]) ?? []) {
    let around = 0;
    for (const step of [-1, 1]) {
      for (let n = 1; n <= NEIGHBOURS && before[index + n * step] !== undefined &&
           before[index + n * step] === after[at + n * step]; n++) around++;
    }
    const off = Math.min(Math.abs(at - index), Math.abs((after.length - at) - (before.length - index)));
    if (around > score || (around === score && off < far)) [best, score, far] = [at, around, off];
  }
  return best;
}

// How much further down the reader's passage stands now than it did in `place`.
export function movedFrom(view, place) {
  if (!place) return 0;
  const now = passages(view.state.doc);
  const after = now.map(({ text }) => text);
  const places = new Map();
  after.forEach((text, i) => {
    if (!text) return;
    if (!places.has(text)) places.set(text, []);
    places.get(text).push(i);
  });
  const shift = (index, top) => (view.nodeDOM(now[index].pos)?.getBoundingClientRect?.().top ?? top) - top;
  for (const { index, top } of place.seen) {
    const at = match(place.texts, after, places, index);
    if (at >= 0) return shift(at, top);
  }
  // All that was in sight has changed: it stands as far as before from the nearest passage above that has not.
  const { index, top } = place.seen[0];
  for (let above = index - 1; above >= 0; above--) {
    const at = match(place.texts, after, places, above);
    if (at >= 0) return shift(Math.min(at + index - above, now.length - 1), top);
  }
  return 0;
}

// Footnotes, kept in the Markdown as GFM writes them: `[^1]` in the text, `[^1]: The note` in a block of its own.
// A label only ties the two together. The number shown follows the order of the references in the text, so it stays
// right as notes come and go and no block the operator did not touch is rewritten. A bracketed number, `[3]`, is text.
//
// As in a word processor, a note goes when its last reference is deleted, and comes back with a reference that is cut
// and pasted. The notes stand in the order of their numbers.
import { footnoteDefinitionSchema } from '@milkdown/kit/preset/gfm';
import { Fragment, Slice } from '@milkdown/kit/prose/model';
import { isHistoryTransaction } from '@milkdown/kit/prose/history';
import { Plugin, TextSelection } from '@milkdown/kit/prose/state';
import { Decoration, DecorationSet } from '@milkdown/kit/prose/view';
import { $prose } from '@milkdown/kit/utils';

const REFERENCE = 'footnote_reference', NOTE = 'footnote_definition';
const key = node => node.attrs.label.toLowerCase();

const scans = new WeakMap();
/**
 * The document's references and notes in order, and each label's number. A label's note is the first one that stands at
 * the top of the document (`own`); a second one, or one inside a quote or a list, is text and is never touched.
 */
export function footnotes(doc) {
  if (scans.has(doc)) return scans.get(doc);
  const references = [], notes = [], owned = new Map(), inside = new Map([[null, []]]);
  let top = null;
  doc.descendants((node, pos, parent) => {
    if (node.type.name === NOTE) {
      const note = { node, pos, key: key(node), top: parent === doc };
      note.own = note.top && !owned.has(note.key);
      if (note.own) owned.set(note.key, note);
      if (note.top) top = note;
      notes.push(note);
    }
    if (node.type.name !== REFERENCE) return;
    const reference = { node, pos, key: key(node) };
    references.push(reference);
    const within = top && pos < top.pos + top.node.nodeSize ? top : null;
    if (within && !within.own) return;
    if (!inside.has(within)) inside.set(within, []);
    inside.get(within).push(reference);
  });
  const literal = new Set(notes.map(note => note.key).filter(label => !owned.has(label)));
  const numbers = new Map();
  const number = reference => {
    if (!numbers.has(reference.key) && !literal.has(reference.key)) numbers.set(reference.key, numbers.size + 1);
  };
  inside.get(null).forEach(number);
  // A Map visits what is added while it is walked: a note's own references come after every number of the text.
  for (const label of numbers.keys()) inside.get(owned.get(label) ?? undefined)?.forEach(number);
  const found = { references, notes, numbers };
  scans.set(doc, found);
  return found;
}
const numberOf = (note, numbers) => (note.own ? numbers.get(note.key) : undefined);

// `removed`: an editor's notes whose last reference was deleted, as JSON by label. A paste brings them back.
function freshLabel(doc, removed, more = []) {
  const { references, notes } = footnotes(doc);
  // `[^4]` typed as text has no note; a note labelled 4 would turn it into a reference.
  const typed = [...doc.textContent.matchAll(/\[\^(\d+)\]/g)].map(match => match[1]);
  const used = new Set([...references, ...notes].map(item => item.key).concat([...removed.keys()], typed, more));
  let next = [...used].reduce((most, label) => (/^\d{1,9}$/.test(label) ? Math.max(most, Number(label)) : most), 0) + 1;
  while (used.has(String(next))) next++;
  return String(next);
}

/** Where a new note goes: before the first note numbered after it, else after the last note, else at the end. */
function placeFor(doc, label) {
  const { notes, numbers } = footnotes(doc);
  const top = notes.filter(note => note.top && note.key !== label);
  const later = top.find(note => numberOf(note, numbers) > numbers.get(label));
  const last = top.at(-1);
  return later ? later.pos : last ? last.pos + last.node.nodeSize : doc.content.size;
}

// Notes that stand together, in the order of their numbers; one without a reference stays behind the others.
function sorted(run, numbers) {
  const rank = note => numberOf(note, numbers) ?? Infinity;
  return run.map((note, index) => ({ note, index }))
    .sort((a, b) => (rank(a.note) === rank(b.note) ? a.index - b.index : rank(a.note) - rank(b.note)))
    .map(({ note }) => note);
}
function runs({ notes }) {
  const found = [];
  for (const note of notes.filter(note => note.top)) {
    const last = found.at(-1)?.at(-1);
    if (last && last.pos + last.node.nodeSize === note.pos) found.at(-1).push(note);
    else found.push([note]);
  }
  return found;
}
const inOrder = scan => runs(scan).every(run => sorted(run, scan.numbers).every((note, index) => note === run[index]));

/** What a change to the references asks of the notes, as one transaction; null when there is nothing to do. */
function settle(before, state, removed) {
  const old = footnotes(before), now = footnotes(state.doc);
  if (!old.references.length && !now.references.length) return null;
  const had = new Set(old.references.map(reference => reference.key));
  const tr = state.tr;
  // A deleted note may have held the last reference to another one. A second note with its label is text, and stays.
  const deleted = new Set();
  for (let going = true; going;) {
    const { references, notes } = footnotes(tr.doc);
    const has = new Set(references.map(reference => reference.key));
    const gone = notes.filter(note => note.own && had.has(note.key) && !has.has(note.key) && !deleted.has(note.key));
    for (const note of gone.reverse()) {
      deleted.add(note.key);
      removed.set(note.key, note.node.toJSON());
      tr.delete(note.pos, note.pos + note.node.nodeSize);
    }
    going = gone.length > 0;
  }
  const left = footnotes(tr.doc);
  const noted = new Set(left.notes.map(note => note.key));
  const { schema } = state;
  for (const { key: label, node } of left.references) {
    if (noted.has(label)) continue;
    noted.add(label);
    const kept = !had.has(label) && removed.get(label);
    const note = kept ? schema.nodeFromJSON(kept)
      : schema.nodes[NOTE].create({ label: node.attrs.label }, schema.nodes.paragraph.create());
    tr.insert(placeFor(tr.doc, label), note);
  }
  // References moved: their notes follow. Notes that were out of order before the change are left as they stand.
  if (inOrder(old)) {
    const scan = footnotes(tr.doc);
    for (const run of runs(scan).reverse()) {
      const next = sorted(run, scan.numbers);
      if (next.every((note, index) => note === run[index])) continue;
      const last = run.at(-1);
      tr.replaceWith(run[0].pos, last.pos + last.node.nodeSize, next.map(note => note.node));
    }
  }
  return tr.docChanged ? tr : null;
}

/** Puts a footnote after the selection and the caret in its note. False where the text cannot hold one. */
export function insertFootnote(view, removed) {
  const { state } = view;
  const { $to } = state.selection;
  const type = state.schema.nodes[REFERENCE];
  if (!$to.parent.inlineContent || !$to.parent.type.contentMatch.matchType(type)) return false;
  for (let depth = $to.depth; depth > 0; depth--) if ($to.node(depth).type.name === NOTE) return false;
  // Never inside a link or inline code: it would be cut in two. The reference goes after it.
  let pos = $to.pos;
  const whole = node => node?.marks.filter(mark => ['link', 'inlineCode'].includes(mark.type.name)) ?? [];
  for (let $at = $to; whole($at.nodeBefore).some(mark => mark.isInSet($at.nodeAfter?.marks ?? []));) {
    pos += $at.nodeAfter.nodeSize;
    $at = state.doc.resolve(pos);
  }
  const label = freshLabel(state.doc, removed);
  const tr = state.tr.insert(pos, type.create({ label }));
  const at = placeFor(tr.doc, label);
  tr.insert(at, state.schema.nodes[NOTE].create({ label }, state.schema.nodes.paragraph.create()));
  view.dispatch(tr.setSelection(TextSelection.create(tr.doc, at + 2)).scrollIntoView());
  return true;
}

function noteAt($pos) {
  for (let depth = $pos.depth; depth > 0; depth--) {
    if ($pos.node(depth).type.name === NOTE) return { node: $pos.node(depth), pos: $pos.before(depth) };
  }
  return null;
}

function show(element) {
  element?.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
  element?.animate?.([{ backgroundColor: '#f5ad25' }, { backgroundColor: 'transparent' }], 850);
}

function toNote(view, label) {
  const note = footnotes(view.state.doc).notes.find(note => note.own && note.key === label);
  if (!note) return;
  if (view.editable) {
    const end = TextSelection.near(view.state.doc.resolve(note.pos + note.node.nodeSize - 1), -1);
    view.dispatch(view.state.tr.setSelection(end));
    view.focus();
  }
  show(view.nodeDOM(note.pos));
}

function toText(view, label) {
  const reference = footnotes(view.state.doc).references.find(reference => reference.key === label);
  if (!reference) return;
  if (view.editable) {
    view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, reference.pos + 1)));
    view.focus();
  }
  show(view.nodeDOM(reference.pos));
}

// The number comes with the node's decorations: it changes when another note does, and the node itself does not.
const numberIn = decorations => decorations.find(decoration => decoration.spec.footnote)?.spec;

function referenceView(node, view, _, decorations) {
  const dom = document.createElement('sup');
  dom.className = 'shaft-footnote-reference';
  dom.setAttribute('contenteditable', 'false');
  dom.setAttribute('role', 'link');
  const draw = decorations => {
    const { number = `[^${node.attrs.label}]`, text = '' } = numberIn(decorations) ?? {};
    dom.textContent = number;
    dom.title = text;
    dom.setAttribute('aria-label', `Footnote ${number}`);
  };
  draw(decorations);
  dom.addEventListener('click', () => toNote(view, key(node)));
  return {
    dom,
    update(next, decorations) {
      if (next.type !== node.type) return false;
      node = next;
      draw(decorations);
      return true;
    },
  };
}

function noteView(node, view, _, decorations) {
  const dom = document.createElement('div'), marker = document.createElement('button'), contentDOM = document.createElement('div');
  dom.className = 'shaft-footnote';
  marker.type = 'button';
  marker.setAttribute('contenteditable', 'false');
  dom.append(marker, contentDOM);
  const draw = decorations => {
    const number = numberIn(decorations)?.number;
    // A note nothing refers to has no number: it shows as the file has it.
    marker.textContent = number ? `${number}.` : `[^${node.attrs.label}]`;
    marker.disabled = !number;
    marker.title = number ? 'Back to the text' : '';
    marker.setAttribute('aria-label', number ? `Footnote ${number}: back to the text` : 'Footnote without a reference');
  };
  draw(decorations);
  marker.addEventListener('mousedown', event => event.preventDefault());
  marker.addEventListener('click', () => toText(view, key(node)));
  return {
    dom, contentDOM,
    update(next, decorations) {
      if (next.type !== node.type) return false;
      node = next;
      draw(decorations);
      return true;
    },
    stopEvent: event => marker.contains(event.target),
    ignoreMutation: mutation => mutation.type !== 'selection' && !contentDOM.contains(mutation.target),
  };
}

const handleKeyDown = removed => (view, event) => {
  if (!view.editable) return false;
  if ((event.metaKey || event.ctrlKey) && event.altKey && event.code === 'KeyF') {
    event.preventDefault();
    insertFootnote(view, removed);
    return true;
  }
  if (event.key !== 'Backspace' || !view.state.selection.empty) return false;
  const { $from } = view.state.selection;
  const note = noteAt($from);
  if (!note || $from.pos !== note.pos + 2) return false;
  // Backspace at the start of a note never pulls its text into the block above. In an empty one it deletes the footnote.
  if (note.node.childCount > 1 || note.node.firstChild.content.size) return note.node.firstChild.type.name === 'paragraph';
  const { references, notes } = footnotes(view.state.doc);
  if (!notes.some(({ pos, own }) => own && pos === note.pos)) return true;
  const own = references.filter(reference => reference.key === key(note.node));
  const tr = view.state.tr.delete(note.pos, note.pos + note.node.nodeSize);
  for (const { pos } of [...own].reverse()) tr.delete(tr.mapping.map(pos), tr.mapping.map(pos + 1));
  if (own.length) tr.setSelection(TextSelection.near(tr.doc.resolve(tr.mapping.map(own[0].pos)), -1)).scrollIntoView();
  view.dispatch(tr);
  return true;
};

// Text pasted together with its notes: a label the document already uses gets a new one, in the text and the note.
const transformPasted = removed => (slice, view) => {
  const taken = new Set(footnotes(view.state.doc).notes.map(note => note.key));
  const labels = new Map(), own = new Set(), pasted = new Set();
  slice.content.descendants(node => {
    if ([REFERENCE, NOTE].includes(node.type.name)) own.add(key(node));
    if (node.type.name === NOTE) pasted.add(key(node));
  });
  for (const label of pasted) {
    if (taken.has(label)) labels.set(label, freshLabel(view.state.doc, removed, [...own, ...labels.values()]));
  }
  if (!labels.size) return slice;
  const relabel = fragment => {
    const nodes = [];
    fragment.forEach(node => {
      const label = [REFERENCE, NOTE].includes(node.type.name) && labels.get(key(node));
      const copy = node.isText ? node : node.copy(relabel(node.content));
      nodes.push(label ? node.type.create({ ...node.attrs, label }, copy.content, node.marks) : copy);
    });
    return Fragment.fromArray(nodes);
  };
  return new Slice(relabel(slice.content), slice.openStart, slice.openEnd);
};

const drawn = new WeakMap();
function decorations({ doc }) {
  if (drawn.has(doc)) return drawn.get(doc);
  const { references, notes, numbers } = footnotes(doc);
  const texts = new Map(notes.filter(note => note.own).map(note => [note.key, note.node.textBetween(0, note.node.content.size, ' ').slice(0, 300)]));
  const draw = ({ node, pos }, number, text) =>
    Decoration.node(pos, pos + node.nodeSize, {}, { footnote: true, number: number && String(number), text });
  const set = references.length || notes.length ? DecorationSet.create(doc, [
    ...references.map(reference => draw(reference, numbers.get(reference.key), texts.get(reference.key))),
    ...notes.map(note => draw(note, numberOf(note, numbers))),
  ]) : DecorationSet.empty;
  drawn.set(doc, set);
  return set;
}

// A note is closed to the text around it: joining, lifting or splitting across its edge would lose or double a label.
const closedNote = footnoteDefinitionSchema.extendSchema(previous => ctx => ({ ...previous(ctx), isolating: true }));

/** On a transaction that puts back an earlier document: its notes are taken as they stand. */
export const asItStands = 'shaftNotesAsTheyStand';
const restores = transaction => isHistoryTransaction(transaction) || transaction.getMeta(asItStands);

const behaviour = removed => $prose(() => new Plugin({
  appendTransaction: (transactions, before, state) =>
    (transactions.some(transaction => transaction.docChanged) && !transactions.some(restores)
      ? settle(before.doc, state, removed) : null),
  props: {
    decorations, handleKeyDown: handleKeyDown(removed), transformPasted: transformPasted(removed),
    nodeViews: { [REFERENCE]: referenceView, [NOTE]: noteView },
  },
}));

export function withFootnotes(gfm, removed) {
  const replaced = new Set(footnoteDefinitionSchema);
  return [...gfm.flatMap(plugin => (replaced.has(plugin)
    ? (plugin === footnoteDefinitionSchema[1] ? [closedNote].flat() : []) : [plugin])), behaviour(removed)].flat();
}

/** The document's text where a caret is looked up again: a reference counts, so the caret keeps its side of it. */
export const caretLeaf = node => (node.type.name === REFERENCE ? '\ufffc' : node.type.spec.leafText?.(node) ?? '');

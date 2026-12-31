import {
  Editor, defaultValueCtx, documentSerializerCtx, editorViewCtx, editorViewOptionsCtx, markdownSourceKey,
  preserveSourceCtx, remarkStringifyOptionsCtx, rootCtx, sourceParserCtx,
} from '@milkdown/kit/core';
import {
  commonmark, createCodeBlockCommand, insertHrCommand, linkSchema, remarkInlineLinkPlugin,
  remarkPreserveEmptyLinePlugin, setLinkCommand,
  toggleBlockquoteCommand, toggleBulletListCommand, toggleEmphasisCommand,
  toggleInlineCodeCommand, toggleOrderedListCommand, toggleStrongCommand, wrapInHeadingCommand,
} from '@milkdown/kit/preset/commonmark';
import {
  gfm, insertTableCommand, taskCheckboxPlugin, toggleStrikethroughCommand, toggleTaskListCommand,
} from '@milkdown/kit/preset/gfm';
import { history, redoCommand, undoCommand } from '@milkdown/kit/plugin/history';
import { callCommand, $prose, $remark } from '@milkdown/kit/utils';
import { Fragment } from '@milkdown/kit/prose/model';
import { Plugin, TextSelection } from '@milkdown/kit/prose/state';
import { decorations, selectionAnchor, trackedSuggestions } from './annotations.js';
import { asItStands, caretLeaf, footnotes, insertFootnote, withFootnotes } from './footnotes.js';
import { movedFrom, placeOf } from './place.js';
import { tableNodeView, withTableWidths } from './tables.js';

// A reference link ([text][ref], [text][], [ref]) becomes an ordinary link when parsed (remark-inline-links), and an
// edited paragraph saved it back inline: its definition then lost its only use and the save was refused. The reference
// is remembered on the link (by its first child: the new link keeps the reference's children, though later transforms
// rebuild their arrays) and written back as a reference
// while the link still points where its definition does.
const references = new WeakMap();
const rememberReferences = $remark('shaftReferenceLinks', () => () => tree => {
  const defined = new Map();
  (function find(node) {
    if (node.type === 'definition') defined.set(node.identifier, node);
    node.children?.forEach(find);
  })(tree);
  (function mark(node) {
    if (node.type === 'linkReference' && node.children?.length && defined.has(node.identifier)) {
      const { url, title = null } = defined.get(node.identifier);
      references.set(node.children[0], {
        identifier: node.identifier, label: node.label ?? node.identifier,
        referenceType: node.referenceType, url, title,
      });
    }
    node.children?.forEach(mark);
  })(tree);
});
const referenceLink = linkSchema.extendSchema(previous => ctx => {
  const spec = previous(ctx);
  return {
    ...spec,
    attrs: { ...spec.attrs, reference: { default: null } },
    toDOM: mark => {
      const { reference, ...attrs } = mark.attrs;
      return spec.toDOM({ ...mark, attrs });
    },
    parseMarkdown: {
      match: node => node.type === 'link',
      runner: (state, node, markType) => {
        state.openMark(markType, { href: node.url, title: node.title, reference: (node.children?.[0] && references.get(node.children[0])) ?? null });
        state.next(node.children);
        state.closeMark(markType);
      },
    },
    toMarkdown: {
      match: mark => mark.type.name === 'link',
      runner: (state, mark) => {
        const { href, title, reference } = mark.attrs;
        if (reference && reference.url === href && (reference.title ?? null) === (title ?? null)) {
          const { identifier, label, referenceType } = reference;
          state.withMark(mark, 'linkReference', undefined, { identifier, label, referenceType });
        } else {
          state.withMark(mark, 'link', undefined, { title, url: href });
        }
      },
    },
  };
});
const replaced = new Set([...remarkPreserveEmptyLinePlugin, ...linkSchema]);
const documentCommonmark = commonmark.flatMap(plugin =>
  replaced.has(plugin) ? (plugin === linkSchema[1] ? [referenceLink].flat() : [])
    : plugin === remarkInlineLinkPlugin[0] ? [rememberReferences, plugin].flat() : [plugin]);

// What a button shows: a glyph, its name in the tooltip and to VoiceOver.
const glyphs = {
  undo: '↶', redo: '↷', paragraph: '¶', h1: 'H1', h2: 'H2', h3: 'H3', bold: 'B', italic: 'I', strike: 'S',
  code: '‹›', bullet: '•', ordered: '1.', task: '☑', quote: '❝', codeblock: '{ }', link: 'Link', footnote: 'x¹', table: '▦', hr: '—',
};

const commands = [
  [
    ['undo', 'Undo', undoCommand, undefined, '⌘Z'],
    ['redo', 'Redo', redoCommand, undefined, '⇧⌘Z'],
  ],
  [
    ['paragraph', 'Paragraph', wrapInHeadingCommand, 0],
    ['h1', 'H1', wrapInHeadingCommand, 1],
    ['h2', 'H2', wrapInHeadingCommand, 2],
    ['h3', 'H3', wrapInHeadingCommand, 3],
  ],
  [
    ['bold', 'Bold', toggleStrongCommand, undefined, '⌘B'],
    ['italic', 'Italic', toggleEmphasisCommand, undefined, '⌘I'],
    ['strike', 'Strikethrough', toggleStrikethroughCommand],
    ['code', 'Inline code', toggleInlineCodeCommand],
  ],
  [
    ['bullet', 'Bulleted list', toggleBulletListCommand],
    ['ordered', 'Numbered list', toggleOrderedListCommand],
    ['task', 'Task list', toggleTaskListCommand],
    ['quote', 'Quote', toggleBlockquoteCommand],
    ['codeblock', 'Code block', createCodeBlockCommand],
  ],
  [
    ['link', 'Link', setLinkCommand],
    ['footnote', 'Footnote', undefined, undefined, '⌥⌘F'],
    ['table', 'Table', insertTableCommand, { col: 3, row: 2 }],
    ['hr', 'Horizontal rule', insertHrCommand],
  ],
];
const byName = new Map(commands.flat().map(entry => [entry[0], entry]));
const refused = { ok: false, error: 'Saving here would rewrite parts of the document you did not change. Use Edit Markdown instead.' };

// The serializer escapes every [ it writes as text, so one edit turned each [3] of its paragraph into \[3] in the file.
// Brackets that open no link, reference, definition, footnote or task box are written as they read. `opens` tells the
// labels the document defines.
function plainBrackets(text, after, opens) {
  const all = text + after;
  return text.replace(/(?<!\\)((?:\\\\)*)\\\[(?=([^[\]\\\n]*)\])/g, (match, slashes, label, at) => {
    const rest = all.slice(at + match.length + label.length + 1);
    const second = /^\\?\[([^[\]\\\n]*)\]/.exec(rest)?.[1];
    return /^[ xX]?$/.test(label) || rest.startsWith('(') || (at === 0 && rest.startsWith(':') && (label.startsWith('^') || !/^:[ \t]*[^\s<]\S*[ \t]+[^\s"'(]/.test(rest))) ||
      opens(label) || (second && opens(second)) ? match : slashes + '[';
  });
}

function withoutEmptyParagraphs(doc) {
  const blocks = [];
  doc.forEach(node => {
    if (node.type.name !== 'paragraph' || node.content.size) blocks.push(node);
  });
  // Remark adds separators around empty paragraphs. Keep one only for an empty document.
  return blocks.length === doc.childCount || doc.childCount === 1
    ? doc : doc.copy(Fragment.fromArray(blocks.length ? blocks : [doc.firstChild]));
}

// The serializer keeps a reference definition only while an untouched block uses it; a reference written back in an
// edited block (referenceLink) still needs it. Put each such definition back where it stood, before the text that
// followed it; when that text is not where it was, nothing is put back and the save stays refused.
function keepDefinitions(output, doc, original) {
  const used = new Set();
  doc.descendants(node => {
    for (const mark of node.marks) if (mark.attrs.reference) used.add(mark.attrs.reference.identifier);
  });
  for (const piece of [...original.detached].reverse()) {
    const definition = original.source.slice(piece.from, piece.to);
    if (!used.has(piece.id) || output.includes(definition)) continue;
    const rest = original.source.slice(piece.to);
    if (!output.endsWith(rest)) continue;
    const gap = original.source.slice(0, piece.from).match(/\s*$/)[0];
    output = output.slice(0, output.length - rest.length).replace(/\s*$/, '') + gap + definition + rest;
  }
  return output;
}

function touchedSpan(loaded, current, source) {
  let first = 0, oldEnd = loaded.childCount, newEnd = current.childCount;
  while (first < Math.min(oldEnd, newEnd) && loaded.child(first).eq(current.child(first))) first++;
  while (oldEnd > first && newEnd > first && loaded.child(oldEnd - 1).eq(current.child(newEnd - 1))) {
    oldEnd--;
    newEnd--;
  }

  const { blocks, detached } = source;
  const before = blocks.slice(0, first).filter(Boolean).at(-1)?.to ?? 0;
  const after = blocks.slice(oldEnd).find(Boolean)?.from ?? source.source.length;
  // Separators can move on insertion or deletion. Definitions in them belong to the source.
  const changed = blocks.slice(first, oldEnd).filter(Boolean);
  const start = detached.filter(piece => piece.to <= (changed[0]?.from ?? after)).at(-1)?.to ?? 0;
  const end = detached.find(piece => piece.from >= (changed.at(-1)?.to ?? after))?.from ?? source.source.length;
  return { from: Math.max(before, start), to: Math.min(after, end), first, oldEnd, newEnd };
}

function preservesInterior(editor, original, loaded, current, output, span) {
  // A range can contain several edits with untouched blocks between them. Match those
  // by node identity, which ProseMirror retains for blocks outside each transaction.
  const existing = new Map();
  for (let i = span.first; i < span.oldEnd; i++) {
    if (original.blocks[i]) existing.set(loaded.child(i), original.blocks[i]);
  }
  const kept = [];
  for (let i = span.first; i < span.newEnd; i++) {
    const block = existing.get(current.child(i));
    if (block) kept.push([i, block]);
  }
  if (!kept.length && !original.detached.length) return true;
  const { source } = editor.action(ctx => ctx.get(sourceParserCtx)(output));
  if (!source?.blocks) return false;
  const text = (markdown, block) => markdown.slice(block.from, block.to);
  if (!kept.every(([i, block]) => source.blocks[i] &&
    text(output, source.blocks[i]) === text(original.source, block))) return false;
  return original.detached.length === source.detached.length &&
    original.detached.every((block, i) => text(original.source, block) === text(output, source.detached[i]));
}

function toolbar(parent, exec) {
  const bar = document.createElement('div');
  bar.className = 'shaft-editor-toolbar';
  bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', 'Document formatting');
  for (const entries of commands) {
    const group = document.createElement('div');
    for (const [name, label, , , shortcut] of entries) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = glyphs[name] ?? label;
      button.dataset.command = name;
      button.title = shortcut ? `${label} (${shortcut})` : label;
      button.setAttribute('aria-label', label);
      button.addEventListener('mousedown', event => event.preventDefault());
      button.addEventListener('click', () => exec(name));
      group.append(button);
    }
    bar.append(group);
  }
  parent.append(bar);
  return bar;
}

function sliceTail(text, limit) {
  let start = Math.max(0, text.length - limit);
  if (start > 0 && text.charCodeAt(start) >= 0xdc00 && text.charCodeAt(start) <= 0xdfff) start++;
  return text.slice(start);
}

function sliceHead(text, limit) {
  let end = Math.min(text.length, limit);
  if (end > 0 && end < text.length && text.charCodeAt(end - 1) >= 0xd800 && text.charCodeAt(end - 1) <= 0xdbff) end--;
  return text.slice(0, end);
}

function findContextOffset(text, context) {
  if (!context) return 0;
  const { before = '', after = '', offset = 0, length = 0 } = context;
  const expected = length > 0 ? Math.round((offset / length) * text.length) : Math.min(offset, text.length);

  function bestAfterBefore(needle) {
    if (!needle) return -1;
    let best = -1, bestScore = -1, bestDist = Infinity;
    for (let at = text.indexOf(needle); at >= 0; at = text.indexOf(needle, at + 1)) {
      const cand = at + needle.length;
      let score = 0;
      while (score < after.length && text[cand + score] === after[score]) score++;
      const dist = Math.abs(cand - expected);
      if (score > bestScore || (score === bestScore && dist < bestDist)) {
        best = cand;
        bestScore = score;
        bestDist = dist;
      }
    }
    return best;
  }

  function bestBeforeAfter(needle) {
    if (!needle) return -1;
    let best = -1, bestScore = -1, bestDist = Infinity;
    for (let at = text.indexOf(needle); at >= 0; at = text.indexOf(needle, at + 1)) {
      let score = 0;
      while (score < before.length && score < at && text[at - 1 - score] === before[before.length - 1 - score]) score++;
      const dist = Math.abs(at - expected);
      if (score > bestScore || (score === bestScore && dist < bestDist)) {
        best = at;
        bestScore = score;
        bestDist = dist;
      }
    }
    return best;
  }

  let found = bestAfterBefore(before);
  if (found >= 0) return found;
  found = bestBeforeAfter(after);
  if (found >= 0) return found;

  for (let piece = before; piece.length >= 8; ) {
    const nl = piece.indexOf('\n');
    piece = nl >= 0 && piece.length - nl - 1 >= 4 ? piece.slice(nl + 1) : piece.slice(Math.ceil(piece.length / 2));
    if (piece.length < 4) break;
    found = bestAfterBefore(piece);
    if (found >= 0) return found;
  }
  for (let piece = after; piece.length >= 8; ) {
    const nl = piece.lastIndexOf('\n');
    piece = nl >= 4 ? piece.slice(0, nl) : piece.slice(0, Math.floor(piece.length / 2));
    if (piece.length < 4) break;
    found = bestBeforeAfter(piece);
    if (found >= 0) return found;
  }
  return Math.max(0, Math.min(text.length, expected));
}

// Where the selected words stand now: of several, those with most of the same text on both sides, then the nearest. With
// neither side whole they may be the same words elsewhere, and are not taken.
function findSelected(text, words, anchor, head) {
  const [start, end] = anchor.offset <= head.offset ? [anchor, head] : [head, anchor];
  let best = -1, bestScore = -1, bestDist = Infinity;
  for (let at = words ? text.indexOf(words) : -1; at >= 0; at = text.indexOf(words, at + 1)) {
    const { before } = start, { after } = end;
    let left = 0, right = 0;
    while (left < before.length && left < at && text[at - 1 - left] === before[before.length - 1 - left]) left++;
    while (right < after.length && text[at + words.length + right] === after[right]) right++;
    if (left < before.length && right < after.length) continue;
    const dist = Math.abs(at - start.offset);
    if (left + right > bestScore || (left + right === bestScore && dist < bestDist)) {
      [best, bestScore, bestDist] = [at, left + right, dist];
    }
  }
  return best;
}

function offsetToPos(doc, target) {
  let offset = 0, first = true, found = null;
  doc.descendants((node, pos) => {
    if (found !== null) return false;
    const leaf = !node.isText && node.isLeaf ? caretLeaf(node) : '';
    if (node.isBlock && ((node.isLeaf && leaf) || node.isTextblock)) {
      if (first) first = false;
      else offset += 1;
      if (node.isTextblock && target <= offset) {
        found = pos + 1;
        return false;
      }
    }
    if (node.isText) {
      if (target <= offset + node.text.length) {
        found = pos + (target - offset);
        return false;
      }
      offset += node.text.length;
    } else if (leaf) {
      if (target <= offset + leaf.length) {
        found = pos + (target - offset > 0 ? node.nodeSize : 0);
        return false;
      }
      offset += leaf.length;
    }
  });
  return found ?? doc.content.size;
}

/** Where the selection ends on screen, [x, y, w, h] in the visible viewport's points; null when it cannot be told. */
export function selectionEnd(view) {
  try {
    const { to, from } = view.state.selection;
    const end = view.coordsAtPos(Math.max(from, to), -1);
    const viewport = window.visualViewport;
    const scale = viewport?.scale ?? 1, left = viewport?.offsetLeft ?? 0, top = viewport?.offsetTop ?? 0;
    const values = [(end.left - left) * scale, (end.top - top) * scale, 0, (end.bottom - end.top) * scale].map(Math.round);
    return values.every(Number.isFinite) ? values : null;
  } catch {
    return null;
  }
}

export async function create(container, {
  removedNotes = new Map(),                // kept by a reload of the same document: a cut reference is still pasted with its note
  markdown, onChange, readOnly = false, mode = 'edit', modePicker = false,
  threads, suggestions, onThreads, onDecide, onSelection,
}) {
  mode = readOnly ? 'view' : mode;
  let annotations = { threads, suggestions };
  // Front matter starts on the line after the opening ---; a blank line there makes it a thematic break, and what
  // follows is the document's own text, shown and edited.
  const frontMatter = markdown.match(/^---[ \t]*\r?\n(?![ \t]*\r?\n)(?:[^\n]*\n)*?---[ \t]*(?:\r?\n|$)/)?.[0] ?? '';
  const body = markdown.slice(frontMatter.length);
  const root = document.createElement('div');
  root.className = 'shaft-editor';
  root.dataset.mode = mode;
  const content = document.createElement('div');
  let notify, draw, frozen = false;
  const pickThreads = event => {
    const target = event.target.closest?.('[data-shaft-threads]');
    if (target) onThreads?.(JSON.parse(target.dataset.shaftThreads));
  };
  content.addEventListener('click', pickThreads);
  const changes = $prose(() => new Plugin({
    filterTransaction: transaction => !(frozen && transaction.docChanged),
    props: {
      decorations: state => draw?.(state.doc),
      nodeViews: {
        image(node) {
          const dom = document.createElement('span');
          dom.className = 'shaft-image';
          dom.setAttribute('contenteditable', 'false');
          dom.textContent = '🖼 ' + (node.attrs.alt.trim() ? node.attrs.alt : 'image');
          dom.title = node.attrs.src;
          return { dom };
        },
        table: tableNodeView(() => mode === 'edit'),
      },
    },
    view: view => {
      // A scroll or a zoom moves the selection on screen: its end is told again (the apps float 💬 Comment there).
      let moving = 0;
      const moved = () => {
        if (view.state.selection.empty || moving) return;
        moving = setTimeout(() => {
          moving = 0;
          if (!view.state.selection.empty) tellSelection(view);
        }, 50);
      };
      const viewport = window.visualViewport;
      // The page gets shorter under the text being typed (a phone's keyboard, the "Saved" line): the caret stays in sight.
      const visible = () => viewport?.height ?? window.innerHeight;
      let height = visible();
      const resized = () => {
        const before = height;
        height = visible();
        if (height >= before || !view.hasFocus()) return;
        try {
          const { bottom } = view.coordsAtPos(view.state.selection.head);
          if (bottom <= before && bottom > height) view.dispatch(view.state.tr.scrollIntoView());
        } catch { /* a caret with no place on screen */ }
      };
      window.addEventListener('resize', resized);
      viewport?.addEventListener('resize', resized);
      window.addEventListener('scroll', moved, { capture: true, passive: true });
      window.addEventListener('resize', moved);
      window.addEventListener('shaft-zoom', moved);
      viewport?.addEventListener('scroll', moved);
      viewport?.addEventListener('resize', moved);
      return {
        update(view, previous) {
          if (view.state.doc !== previous.doc) notify?.();
          if (!view.state.selection.eq(previous.selection)) tellSelection(view);
        },
        destroy() {
          clearTimeout(moving);
          window.removeEventListener('resize', resized);
          viewport?.removeEventListener('resize', resized);
          window.removeEventListener('scroll', moved, { capture: true });
          window.removeEventListener('resize', moved);
          window.removeEventListener('shaft-zoom', moved);
          viewport?.removeEventListener('scroll', moved);
          viewport?.removeEventListener('resize', moved);
        },
      };
    },
  }));
  // Scrolled under the toolbar, the selection's end is out of sight.
  function underBar(view) {
    try {
      const { from, to } = view.state.selection;
      return view.coordsAtPos(Math.max(from, to), -1).bottom < bar.getBoundingClientRect().bottom;
    } catch {
      return false;
    }
  }
  function tellSelection(view) {
    const anchor = selectionAnchor(view.state.doc, view.state.selection);
    onSelection?.(anchor, anchor && !underBar(view) ? selectionEnd(view) : null);
  }
  let defined = new Set();                 // the labels of the document's link definitions
  const opens = label => {
    const name = label.trim().replace(/\s+/g, ' ').toLowerCase();
    return name.startsWith('^') ? footnotes(view.state.doc).notes.some(note => note.key === name.slice(1)) : defined.has(name);
  };
  const editor = Editor.make().config(ctx => {
    ctx.set(rootCtx, content);
    ctx.set(defaultValueCtx, body);
    ctx.set(preserveSourceCtx, true);
    ctx.update(remarkStringifyOptionsCtx, options => ({
      ...options,
      handlers: {
        ...options.handlers,
        text: (node, parent, state, info) =>
          plainBrackets(options.handlers.text(node, parent, state, info), info.after ?? '', opens),
      },
    }));
    // The toolbar covers the top of the page while it scrolls: a caret brought into view stops below it.
    const covered = extra => ({ left: extra, right: extra, bottom: extra, get top() { return extra + bar.offsetHeight; } });
    ctx.set(editorViewOptionsCtx, {
      editable: () => mode !== 'view', attributes: { 'aria-label': 'Document' },
      scrollThreshold: covered(0), scrollMargin: covered(5),
    });
  }).use(documentCommonmark).use(withFootnotes(withTableWidths(gfm), removedNotes)).use(history).use(taskCheckboxPlugin).use(changes);

  const picker = modePicker ? document.createElement('select') : null;
  if (picker) {
    picker.className = 'shaft-editor-mode';
    picker.setAttribute('aria-label', 'Mode');
    for (const label of ['View', 'Edit', 'Suggest']) {
      const option = document.createElement('option');
      option.value = label.toLowerCase();
      option.textContent = label;
      picker.append(option);
    }
    picker.addEventListener('change', () => setMode(picker.value));
    root.append(picker);
  }
  const bar = toolbar(root, exec);
  bar.hidden = mode === 'view';
  // The table's own button stops below the toolbar, whose height follows the width of the page.
  const measured = typeof ResizeObserver === 'function'
    ? new ResizeObserver(() => root.style.setProperty('--shaft-editor-bar', `${bar.offsetHeight}px`)) : null;
  measured?.observe(bar);
  if (picker) picker.value = mode;
  root.append(content);
  container.append(root);
  try {
    await editor.create();
  } catch (error) {
    root.remove();
    await editor.destroy();
    throw error;
  }
  const view = editor.action(ctx => ctx.get(editorViewCtx));
  const loaded = view.state.doc;
  const original = markdownSourceKey.getState(view.state)?.current;
  const lossless = original?.blocks != null;
  defined = new Set((original?.detached ?? []).map(piece => String(piece.id).toLowerCase()));
  const parse = editor.action(ctx => ctx.get(sourceParserCtx));
  let drawnDoc, marks;
  draw = doc => {
    if (doc !== drawnDoc) {
      marks = decorations(doc, loaded, original, annotations, mode, parse, onDecide);
      drawnDoc = doc;
    }
    return marks;
  };
  view.updateState(view.state);
  let cachedDoc, cachedSource, result;
  function getMarkdown() {
    const current = view.state.doc;
    if (loaded.eq(current)) return { ok: true, markdown };
    const sources = markdownSourceKey.getState(view.state);
    const source = sources?.current;
    if (current === cachedDoc && source === cachedSource) return result;
    cachedDoc = current;
    cachedSource = source;
    result = refused;
    if (!lossless || source !== original) return result;
    try {
      const doc = withoutEmptyParagraphs(current);
      const span = touchedSpan(loaded, doc, original);
      const output = keepDefinitions(editor.action(ctx => ctx.get(documentSerializerCtx)(doc, sources)), doc, original);
      const prefix = body.slice(0, span.from), suffix = body.slice(span.to);
      if (span.from <= span.to && output.length >= prefix.length + suffix.length &&
          output.startsWith(prefix) && output.endsWith(suffix) &&
          preservesInterior(editor, original, loaded, doc, output, span)) {
        result = { ok: true, markdown: frontMatter + output };
      }
    } catch (error) {
      console.error(error);
    }
    return result;
  }

  function isDirty() {
    const current = getMarkdown();
    return !current.ok || current.markdown !== markdown;
  }

  function exec(name) {
    const entry = byName.get(name);
    if (!entry || mode === 'view') return false;
    const [, , command, argument] = entry;
    let payload = argument;
    if (name === 'link') {
      const href = window.prompt('Link URL')?.trim();
      if (!href || /[\s\u0000-\u001f\u007f-\u00a0\u200b-\u200d\\]/.test(href) ||
          (/^[a-z][a-z\d+.-]*:/i.test(href) && !/^(?:https?|mailto):/i.test(href))) return false;
      payload = { href };
    }
    view.focus();
    if (name === 'footnote') return insertFootnote(view, removedNotes);
    return editor.action(callCommand(command.key, payload));
  }

  function setMode(next) {
    if (!['view', 'edit', 'suggest'].includes(next) || mode === next) return;
    mode = next;
    root.dataset.mode = mode;
    bar.hidden = mode === 'view';
    if (picker) picker.value = mode;
    drawnDoc = undefined;
    view.updateState(view.state);
  }

  function caret(head = view.state.selection.head) {
    const doc = view.state.doc;
    const beforeAll = doc.textBetween(0, head, '\n', caretLeaf);
    const afterAll = doc.textBetween(head, doc.content.size, '\n', caretLeaf);
    return {
      before: sliceTail(beforeAll, 40),
      after: sliceHead(afterAll, 40),
      offset: beforeAll.length,
      length: beforeAll.length + afterAll.length,
    };
  }

  function positionOf(context) {
    const doc = view.state.doc;
    const text = doc.textBetween(0, doc.content.size, '\n', caretLeaf);
    const pos = offsetToPos(doc, findContextOffset(text, context));
    return TextSelection.near(doc.resolve(Math.min(pos, doc.content.size)), -1);
  }

  function placeCaret(context) {
    if (context) view.dispatch(view.state.tr.setSelection(positionOf(context)));
  }

  function selected() {
    const { empty, from, to, anchor, head } = view.state.selection;
    return { head: caret(head), ...(empty ? {} : {
      anchor: caret(anchor), text: view.state.doc.textBetween(from, to, '\n', caretLeaf),
    }) };
  }

  // The caret after the same words; a selection too, where the text it held still stands.
  function select({ head, anchor, text }) {
    placeCaret(head);
    if (!anchor) return;
    const doc = view.state.doc;
    const between = (from, to) => {
      const found = TextSelection.between(doc.resolve(from), doc.resolve(to));
      return doc.textBetween(found.from, found.to, '\n', caretLeaf) === text ? found : null;
    };
    const at = findSelected(doc.textBetween(0, doc.content.size, '\n', caretLeaf), text, anchor, head);
    const ends = [at, at + text.length].map(offset => offsetToPos(doc, offset));
    if (anchor.offset > head.offset) ends.reverse();
    const selection = (at >= 0 ? between(...ends) : null) ?? between(positionOf(anchor).head, positionOf(head).head);
    if (!selection) return;
    view.dispatch(view.state.tr.setSelection(selection));
    if (view.editable) return;                  // drawn when it takes the focus; text only read never does
    const [from, to] = [view.domAtPos(selection.anchor), view.domAtPos(selection.head)];
    window.getSelection()?.setBaseAndExtent(from.node, from.offset, to.node, to.offset);
  }

  notify = () => onChange?.(isDirty());
  return {
    lossless, isDirty, getMarkdown, exec,
    /// Whether the document is `text` and nothing else: no letter being composed, no new line just opened in Edit, which
    /// the Markdown does not tell until something is on it. Once Edit is left such a line is nothing to keep.
    holds(text) {
      const { doc, selection: { $head } } = view.state;
      if (loaded.eq(doc)) return markdown === text && !view.composing;
      const opened = !$head.parent.content.size && $head.parent.type.name === 'paragraph';
      if (view.composing || (opened && mode === 'edit')) return false;
      const current = getMarkdown();
      return current.ok && current.markdown === text;
    },
    focus: () => view.focus(),
    hasFocus: () => view.hasFocus(),
    caret,
    placeCaret,
    selected,
    select,
    freeze: () => { frozen = true; },
    place: () => placeOf(view, bar.hidden ? 0 : bar.getBoundingClientRect().bottom),
    moved: place => movedFrom(view, place),
    removedNotes,
    setMode,
    setAnnotations(next) {
      annotations = next;
      drawnDoc = undefined;
      view.updateState(view.state);
    },
    reveal(id) {
      const passages = [...content.querySelectorAll('[data-shaft-threads]')]
        .filter(element => JSON.parse(element.dataset.shaftThreads).includes(id));
      passages[0]?.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
      for (const passage of passages) {
        if (JSON.parse(passage.dataset.shaftLoose).includes(id)) continue;     // approximate: shown, not pointed at
        passage.animate?.([{ backgroundColor: '#f5ad25' }, { backgroundColor: 'transparent' }], 850);
      }
    },
    getSuggestions() {
      try {
        return trackedSuggestions(loaded, withoutEmptyParagraphs(view.state.doc), original, getMarkdown(), markdown,
          frontMatter.length, parse);
      } catch {
        return { ok: false, error: 'These changes could not be matched to the original Markdown.' };
      }
    },
    discardChanges() {
      if (!loaded.eq(view.state.doc)) {
        view.dispatch(view.state.tr.replaceWith(0, view.state.doc.content.size, loaded.content)
          .setMeta('addToHistory', false).setMeta(asItStands, true));
      }
    },
    destroy() {
      notify = undefined;
      root.remove();
      measured?.disconnect();
      return editor.destroy();
    },
  };
}

function nativeBridge(container) {
  const post = message => {
    const handler = window.webkit?.messageHandlers?.shaftEditor;
    if (handler) handler.postMessage(message);
    else console.log(message);
  };
  // `shown` stays on the page, and `editor` is none, while a newer version is made ready.
  let editor, shown, generation = 0, pendingMode, annotations, snapshotTimer = 0;
  const SNAPSHOT_DEBOUNCE_MS = 400;
  const decode = base64 => new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })
    .decode(Uint8Array.from(atob(base64), char => char.charCodeAt(0)));
  const report = error => post({ type: 'error', message: error.message || String(error) });
  function setZoom(zoom) {
    const value = Number(zoom);
    container.style.setProperty('--doc-zoom', Number.isFinite(value) && value > 0 ? value : 1);
    window.dispatchEvent(new Event('shaft-zoom'));       // the text moved: a selection is told where it ends now
  }
  function save(requested) {
    try {
      const result = editor?.lossless ? editor.getMarkdown() : refused;
      post({ type: 'markdown', ...result, ...(requested ? { requested } : {}) });
    } catch (error) { report(error); }
  }
  function cancelSnapshot() {
    if (snapshotTimer) {
      clearTimeout(snapshotTimer);
      snapshotTimer = 0;
    }
  }
  function snapshot() {
    cancelSnapshot();
    try {
      const result = editor?.lossless ? editor.getMarkdown() : refused;
      post({ type: 'snapshot', ...result });
    } catch (error) { report(error); }
  }
  function scheduleSnapshot() {
    cancelSnapshot();
    snapshotTimer = setTimeout(() => {
      snapshotTimer = 0;
      if (editor && (pendingMode ?? 'edit') === 'edit') snapshot();
    }, SNAPSHOT_DEBOUNCE_MS);
  }
  const scroller = () => document.scrollingElement ?? document.documentElement;
  // The passage being read stays where it is on screen when text above it comes or goes. At the very top there is
  // nothing above: what is added there is seen.
  const placed = () => (scroller()?.scrollTop > 0 ? shown?.place() : null);
  function hold(place, frames = 2) {
    if (!place) return;
    const by = editor.moved(place);
    if (Math.abs(by) >= 1) scroller().scrollTop += by;
    // A table is fitted a frame later, and may get higher or lower: once more, unless the reader has scrolled since.
    const held = editor, at = scroller().scrollTop;
    if (frames) requestAnimationFrame(() => {
      if (editor === held && scroller().scrollTop === at) hold(place, frames - 1);
    });
  }
  window.ShaftEditorHost = {
    /// Whether the document was put in. `load`: its number, said back once it is. With `read`, the text this version was
    /// made from, it is only while the page still holds that text: typed over since, the page stays as it is, and can be
    /// typed in all along.
    async load(base64Utf8Markdown, zoom, mode, keep, load, read) {
      const guarded = read !== undefined;
      const from = guarded ? decode(read) : undefined;
      if (guarded && !editor?.holds(from)) return false;
      const loading = ++generation;
      pendingMode = mode;
      const leave = () => {
        cancelSnapshot();
        annotations = undefined;
        editor = undefined;
      };
      if (!guarded) {
        leave();
        shown?.freeze();                        // what is typed into the version going away would go with it, unsaved
      }
      let previous, put = false;
      try {
        setZoom(zoom);
        const markdown = decode(base64Utf8Markdown);
        const mount = document.createElement('div');
        const next = await create(mount, {
          markdown, mode: pendingMode, removedNotes: keep ? shown?.removedNotes : undefined,
          onChange: dirty => {
            post({ type: 'changed', dirty });
            if ((pendingMode ?? 'edit') === 'edit') scheduleSnapshot();
          },
          onThreads: ids => post({ type: 'threads', ids }),
          onDecide: (id, action) => post({ type: 'decide', id, action }),
          onSelection: (anchor, rect) => post({ type: 'selection', anchor, rect }),
        });
        // From here to the swap nothing waits: no key can come between.
        if (loading !== generation || (guarded && !editor?.holds(from))) {
          await next.destroy();
          return false;
        }
        // Read only now: the reader may have scrolled meanwhile. An emptied page would have gone to its top.
        const kept = keep && shown ? {
          docScroll: scroller()?.scrollTop ?? 0,
          containerScroll: container.scrollTop,
          focused: shown.hasFocus(),
          selected: shown.selected(),
          place: placed(),
        } : null;
        if (guarded) leave();
        previous = shown;
        container.replaceChildren(mount);
        editor = shown = next;
        put = true;
        if (pendingMode) editor.setMode(pendingMode);
        if (annotations) editor.setAnnotations(annotations);
        if (kept) {
          editor.select(kept.selected);
          if (kept.focused) editor.focus();
          if (scroller()) scroller().scrollTop = kept.docScroll;
          if (container !== scroller()) container.scrollTop = kept.containerScroll;
          hold(kept.place);
          // The app may have been told of a selection made meanwhile in the version that is gone.
          if (!editor.selected().anchor) post({ type: 'selection', anchor: null, rect: null });
        }
        post({ type: 'loaded', lossless: editor.lossless, load });
      } catch (error) {
        if (loading !== generation) return put;
        report(error);
        if (!editor) {                          // the old version cannot be worked on any more
          previous = shown;
          shown = undefined;
        }
      } finally {
        const gone = (async () => previous?.destroy())().catch(report);
        // Not waited for with `read`: what is typed from the swap on is this version's, and is not to be told before the
        // version is said to be in.
        if (!guarded) await gone;
      }
      return put;                               // an error after the swap does not undo it
    },
    setZoom,
    setMode(mode) {
      if (!['view', 'edit', 'suggest'].includes(mode)) return;
      pendingMode = mode;
      if (mode !== 'edit') cancelSnapshot();
      editor?.setMode(mode);
    },
    /// The text as Edit leaves it, and from the same moment the page takes no more of it. Where it has none to give, it
    /// stays in Edit as it is.
    leaveEdit() {
      const result = editor?.getMarkdown() ?? refused;
      if (result.ok) window.ShaftEditorHost.setMode('view');
      return result;
    },
    setAnnotations(base64Json) {
      try {
        annotations = JSON.parse(decode(base64Json));
        if (!editor) return;
        const place = placed();
        editor.setAnnotations(annotations);
        hold(place);
      } catch (error) { report(error); }
    },
    reveal: id => editor?.reveal(id),
    suggestions() {
      const result = editor?.getSuggestions() ?? { ok: false, error: 'The document is still loading.' };
      post({ type: 'suggestions', ...result });
    },
    discard: () => editor?.discardChanges(),
    exec(name) {
      try { editor?.exec(name); } catch (error) { report(error); }
    },
    read: () => editor?.lossless ? editor.getMarkdown() : refused,
    flush: () => snapshot(),
  };
  window.addEventListener('pagehide', cancelSnapshot);
  window.addEventListener('unload', cancelSnapshot);
  document.addEventListener('keydown', event => {
    if (event.metaKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 's') {
      event.preventDefault();
      save('shortcut');
    }
  });
  post({ type: 'ready' });
}

const nativeContainer = document.querySelector('[data-shaft-native-editor]');
if (nativeContainer) nativeBridge(nativeContainer);

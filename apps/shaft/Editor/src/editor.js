import {
  Editor, defaultValueCtx, documentSerializerCtx, editorViewCtx, editorViewOptionsCtx, markdownSourceKey,
  preserveSourceCtx, rootCtx, sourceParserCtx,
} from '@milkdown/kit/core';
import {
  commonmark, createCodeBlockCommand, insertHrCommand, remarkPreserveEmptyLinePlugin, setLinkCommand,
  toggleBlockquoteCommand, toggleBulletListCommand, toggleEmphasisCommand,
  toggleInlineCodeCommand, toggleOrderedListCommand, toggleStrongCommand, wrapInHeadingCommand,
} from '@milkdown/kit/preset/commonmark';
import {
  gfm, insertTableCommand, taskCheckboxPlugin, toggleStrikethroughCommand, toggleTaskListCommand,
} from '@milkdown/kit/preset/gfm';
import { history, redoCommand, undoCommand } from '@milkdown/kit/plugin/history';
import { callCommand, $prose } from '@milkdown/kit/utils';
import { Fragment } from '@milkdown/kit/prose/model';
import { Plugin } from '@milkdown/kit/prose/state';
import { decorations, selectionAnchor, trackedSuggestions } from './annotations.js';

const documentCommonmark = commonmark.filter(plugin => !remarkPreserveEmptyLinePlugin.includes(plugin));

// What a button shows: a glyph, its name in the tooltip and to VoiceOver.
const glyphs = {
  undo: '↶', redo: '↷', paragraph: '¶', h1: 'H1', h2: 'H2', h3: 'H3', bold: 'B', italic: 'I', strike: 'S',
  code: '‹›', bullet: '•', ordered: '1.', task: '☑', quote: '❝', codeblock: '{ }', link: 'Link', table: '▦', hr: '—',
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
    ['table', 'Table', insertTableCommand, { col: 3, row: 2 }],
    ['hr', 'Horizontal rule', insertHrCommand],
  ],
];
const byName = new Map(commands.flat().map(entry => [entry[0], entry]));
const refused = { ok: false, error: 'Saving here would rewrite parts of the document you did not change. Use Edit Markdown instead.' };

function withoutEmptyParagraphs(doc) {
  const blocks = [];
  doc.forEach(node => {
    if (node.type.name !== 'paragraph' || node.content.size) blocks.push(node);
  });
  // Remark adds separators around empty paragraphs. Keep one only for an empty document.
  return blocks.length === doc.childCount || doc.childCount === 1
    ? doc : doc.copy(Fragment.fromArray(blocks.length ? blocks : [doc.firstChild]));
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

export async function create(container, {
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
  const content = document.createElement('div');
  let notify, draw;
  const pickThreads = event => {
    const target = event.target.closest?.('[data-shaft-threads]');
    if (target) onThreads?.(JSON.parse(target.dataset.shaftThreads));
  };
  content.addEventListener('click', pickThreads);
  const changes = $prose(() => new Plugin({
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
      },
    },
    view: () => ({
      update(view, previous) {
        if (view.state.doc !== previous.doc) notify?.();
        if (!view.state.selection.eq(previous.selection)) {
          onSelection?.(selectionAnchor(view.state.doc, view.state.selection));
        }
      },
    }),
  }));
  const editor = Editor.make().config(ctx => {
    ctx.set(rootCtx, content);
    ctx.set(defaultValueCtx, body);
    ctx.set(preserveSourceCtx, true);
    ctx.set(editorViewOptionsCtx, { editable: () => mode !== 'view', attributes: { 'aria-label': 'Document' } });
  }).use(documentCommonmark).use(gfm).use(history).use(taskCheckboxPlugin).use(changes);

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
      const output = editor.action(ctx => ctx.get(documentSerializerCtx)(doc, sources));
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
    return editor.action(callCommand(command.key, payload));
  }

  function setMode(next) {
    if (!['view', 'edit', 'suggest'].includes(next) || mode === next) return;
    mode = next;
    bar.hidden = mode === 'view';
    if (picker) picker.value = mode;
    drawnDoc = undefined;
    view.updateState(view.state);
  }

  notify = () => onChange?.(isDirty());
  return {
    lossless, isDirty, getMarkdown, exec,
    focus: () => view.focus(),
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
          .setMeta('addToHistory', false));
      }
    },
    destroy() {
      notify = undefined;
      root.remove();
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
  let editor, generation = 0, pendingMode, annotations;
  const decode = base64 => new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })
    .decode(Uint8Array.from(atob(base64), char => char.charCodeAt(0)));
  const report = error => post({ type: 'error', message: error.message || String(error) });
  function setZoom(zoom) {
    const value = Number(zoom);
    container.style.setProperty('--doc-zoom', Number.isFinite(value) && value > 0 ? value : 1);
  }
  function save(requested) {
    try {
      const result = editor?.lossless ? editor.getMarkdown() : refused;
      post({ type: 'markdown', ...result, ...(requested ? { requested } : {}) });
    } catch (error) { report(error); }
  }
  window.ShaftEditorHost = {
    async load(base64Utf8Markdown, zoom, mode) {
      const loading = ++generation;
      pendingMode = mode;
      annotations = undefined;
      const previous = editor;
      editor = undefined;
      try {
        await previous?.destroy();
        if (loading !== generation) return;
        setZoom(zoom);
        const markdown = decode(base64Utf8Markdown);
        const mount = document.createElement('div');
        const next = await create(mount, {
          markdown, mode: pendingMode,
          onChange: dirty => post({ type: 'changed', dirty }),
          onThreads: ids => post({ type: 'threads', ids }),
          onDecide: (id, action) => post({ type: 'decide', id, action }),
          onSelection: anchor => post({ type: 'selection', anchor }),
        });
        if (loading !== generation) { await next.destroy(); return; }
        container.replaceChildren(mount);
        editor = next;
        if (pendingMode) editor.setMode(pendingMode);
        if (annotations) editor.setAnnotations(annotations);
        post({ type: 'loaded', lossless: editor.lossless });
      } catch (error) {
        if (loading === generation) report(error);
      }
    },
    setZoom,
    setMode(mode) {
      pendingMode = mode;
      editor?.setMode(mode);
    },
    setAnnotations(base64Json) {
      try {
        annotations = JSON.parse(decode(base64Json));
        editor?.setAnnotations(annotations);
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
    save: () => save(),
  };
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

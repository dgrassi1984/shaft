// Table column widths: dragged in the editor, kept in the Markdown as an HTML comment on the line before the table,
//
//   <!-- columns: 30% 50% 20% -->
//   | a | b | c |
//   | --- | --- | --- |
//
// Other renderers (GitHub, Obsidian, pandoc, Python-Markdown) drop the comment and show the table as before. A width is
// a share of the text column; together they are at most 100%, and the table is as wide as their sum. A table without
// the comment keeps its natural width, and a comment that does not fit its table (another number of columns, a share
// of 0 or a sum above 100%) stays what it is: an HTML block shown in the document, so nothing is silently dropped.
import { tableSchema } from '@milkdown/kit/preset/gfm';
import { $prose, $remark } from '@milkdown/kit/utils';
import { Plugin } from '@milkdown/kit/prose/state';
import { Decoration, DecorationSet } from '@milkdown/kit/prose/view';

const COMMENT = /^<!--[ \t]*columns:((?:[ \t]*\d{1,3}(?:\.\d+)?%)+)[ \t]*-->$/;
const MIN = 5;                     // percent: a column never shrinks below it while dragged

/** The widths a comment gives a table of `columns` columns, or null when it is not a widths comment that fits. */
export function parseWidths(value, columns) {
  const found = COMMENT.exec(value?.trim() ?? '');
  if (!found) return null;
  const widths = found[1].trim().split(/[ \t]+/).map(part => Number(part.slice(0, -1)));
  const sum = widths.reduce((a, b) => a + b, 0);
  return widths.length === columns && widths.every(width => width > 0) && sum <= 100.5 ? widths : null;
}

export const widthsComment = widths => `<!-- columns: ${widths.map(width => `${width}%`).join(' ')} -->`;

function columnsOf(table) {
  return table.children?.[0]?.children?.length ?? 0;
}

// The comment and its table become one block: the table node starts where the comment did, so the editor's
// source-keeping still sees one Markdown block for one document block and writes both back untouched.
const remarkWidths = $remark('shaftTableWidths', () => function () {
  const data = this.data();
  const mine = {
    handlers: {
      table(node, parent, state, info) {
        const table = previousHandler(data.toMarkdownExtensions, mine)(node, parent, state, info);
        const widths = node.data?.shaftWidths;
        return widths ? widthsComment(widths) + '\n' + table : table;
      },
    },
  };
  (data.toMarkdownExtensions ??= []).push(mine);
  return tree => {
    (function absorb(node) {
      const children = node.children;
      if (!children) return;
      for (let i = 0; i < children.length; i++) {
        const [block, table] = [children[i], children[i + 1]];
        // Milkdown keeps HTML inline: by now a block of HTML is a paragraph holding it.
        const comment = block.type === 'paragraph' && block.children?.length === 1 ? block.children[0] : block;
        if (comment.type === 'html' && table?.type === 'table' && block.position && table.position) {
          const widths = parseWidths(comment.value, columnsOf(table));
          if (widths) {
            table.data = { ...table.data, shaftWidths: widths };
            table.position = { ...table.position, start: block.position.start };
            children.splice(i, 1);
          }
        }
        absorb(children[i]);
      }
    })(tree);
  };
});

// The table handler the GFM extension registered, found when first used (the extension list is filled after this
// plugin is attached, and the GFM extension nests its table handler one level down).
function previousHandler(extensions, mine) {
  const find = list => {
    let found;
    for (const extension of list ?? []) {
      if (extension === mine) break;
      found = find(extension.extensions) ?? extension.handlers?.table ?? found;
    }
    return found;
  };
  const handler = find(extensions);
  if (!handler) throw new Error('No GFM table handler to write a table with.');
  return handler;
}

const widthsTable = tableSchema.extendSchema(previous => ctx => {
  const spec = previous(ctx);
  return {
    ...spec,
    attrs: { ...spec.attrs, widths: { default: null } },
    toDOM: node => {
      const widths = node.attrs.widths;
      if (!widths) return ['table', ['tbody', 0]];
      const sum = widths.reduce((a, b) => a + b, 0);
      return ['table', { class: 'shaft-sized', style: `width: ${sum}%` },
        ['colgroup', ...widths.map(width => ['col', { style: `width: ${(width / sum) * 100}%` }])],
        ['tbody', 0]];
    },
    parseMarkdown: {
      match: node => node.type === 'table',
      runner: (state, node, type) => {
        const align = node.align;
        const children = node.children.map((row, i) => ({ ...row, align, isHeader: i === 0 }));
        state.openNode(type, { widths: node.data?.shaftWidths ?? null });
        state.next(children);
        state.closeNode();
      },
    },
    toMarkdown: {
      match: node => node.type.name === 'table',
      runner: (state, node) => {
        const firstLine = node.content.firstChild?.content;
        if (!firstLine) return;
        const align = [];
        firstLine.forEach(cell => align.push(cell.attrs.alignment));
        const widths = node.attrs.widths;
        const fits = widths?.length === firstLine.childCount;
        state.openNode('table', undefined, fits ? { align, data: { shaftWidths: widths } } : { align });
        state.next(node.content);
        state.closeNode();
      },
    },
  };
});

/** Splits the drag of the border after column `index` into new widths: the column grows or shrinks; past 100% in all
 * the next column gives way, down to MIN. */
export function dragged(start, index, delta) {
  const widths = [...start];
  const others = widths.reduce((a, b) => a + b, 0) - widths[index];
  let width = Math.max(MIN, widths[index] + delta);
  if (others + width > 100 && index + 1 < widths.length) {
    const room = Math.max(0, widths[index + 1] - MIN);
    const over = Math.min(others + width - 100, room);
    widths[index + 1] -= over;
    width = Math.min(width, 100 - (others - over));
  }
  widths[index] = Math.max(MIN, Math.min(width, 100 - (widths.reduce((a, b) => a + b, 0) - widths[index])));
  return widths;
}

/** Whole numbers for the Markdown, never above 100% in all. */
export function rounded(widths) {
  const whole = widths.map(width => Math.max(1, Math.round(width)));
  while (whole.reduce((a, b) => a + b, 0) > 100) whole[whole.indexOf(Math.max(...whole))]--;
  return whole;
}

class TableView {
  constructor(node, view, getPos, canResize) {
    this.node = node;
    this.view = view;
    this.getPos = getPos;
    this.canResize = canResize;
    this.dom = document.createElement('div');
    this.dom.className = 'shaft-table';
    this.handles = document.createElement('div');
    this.handles.className = 'shaft-table-handles';
    this.handles.setAttribute('contenteditable', 'false');
    this.render();
    this.dom.append(this.table, this.handles);
    this.observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => this.place()) : null;
    this.observer?.observe(this.table);
  }

  render() {
    const table = document.createElement('table');
    const colgroup = document.createElement('colgroup');
    const tbody = document.createElement('tbody');
    table.append(colgroup, tbody);
    if (this.table) {
      while (this.contentDOM.firstChild) tbody.append(this.contentDOM.firstChild);
      this.observer?.unobserve(this.table);
      this.table.replaceWith(table);
      this.observer?.observe(table);
    }
    this.table = table;
    this.colgroup = colgroup;
    this.contentDOM = tbody;
    this.paint(this.node.attrs.widths);
  }

  // The widths shown, as the node has them or as a drag has them so far.
  paint(widths) {
    const columns = this.node.firstChild?.childCount ?? 0;
    const fits = widths?.length === columns;
    const sum = fits ? widths.reduce((a, b) => a + b, 0) : 0;
    this.table.className = fits ? 'shaft-sized' : '';
    this.table.style.width = fits ? `${sum}%` : '';
    this.colgroup.replaceChildren(...(fits ? widths : []).map(width => {
      const col = document.createElement('col');
      col.style.width = `${(width / sum) * 100}%`;
      return col;
    }));
    this.place();
  }

  // One handle on the right border of every column, over the whole height of the table, placed once the rows are
  // drawn (and again whenever the table changes size).
  place() {
    const columns = this.node.firstChild?.childCount ?? 0;
    if (this.handles.childElementCount !== columns) {
      this.handles.replaceChildren(...Array.from({ length: columns }, (_, index) => {
        const handle = document.createElement('div');
        handle.className = 'shaft-table-handle';
        handle.title = 'Drag to resize the column, double-click for its natural width';
        handle.addEventListener('pointerdown', event => this.start(event, index));
        handle.addEventListener('dblclick', event => this.reset(event));
        return handle;
      }));
    }
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(() => {
      const cells = [...(this.table.rows?.[0]?.cells ?? [])];
      const left = this.dom.getBoundingClientRect().left - this.dom.scrollLeft;
      cells.forEach((cell, index) => {
        const handle = this.handles.children[index];
        if (!handle) return;
        handle.style.left = `${cell.getBoundingClientRect().right - left}px`;
        handle.style.height = `${this.table.offsetHeight}px`;
      });
    });
  }

  // The text column the shares are of: the editor's content box.
  column() {
    const style = getComputedStyle(this.view.dom);
    return this.view.dom.clientWidth - parseFloat(style.paddingLeft || 0) - parseFloat(style.paddingRight || 0);
  }

  start(event, index) {
    if (!this.canResize() || event.button > 0) return;
    event.preventDefault();
    const total = this.column();
    if (!(total > 0)) return;
    const cells = [...this.table.rows[0].cells];
    const fits = this.node.attrs.widths?.length === cells.length;
    const first = fits ? [...this.node.attrs.widths]
      : cells.map(cell => (cell.getBoundingClientRect().width / total) * 100);
    const scale = Math.min(1, 100 / first.reduce((a, b) => a + b, 0));
    const begin = first.map(width => width * scale);
    const x = event.clientX;
    let widths = begin;
    const handle = event.currentTarget;
    handle.setPointerCapture?.(event.pointerId);
    this.dom.classList.add('shaft-resizing');
    const move = moving => {
      widths = dragged(begin, index, ((moving.clientX - x) / total) * 100);
      this.paint(widths);
    };
    const end = () => {
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', end);
      handle.removeEventListener('pointercancel', end);
      this.dom.classList.remove('shaft-resizing');
      const next = rounded(widths);
      const now = this.node.attrs.widths;
      if (now && now.length === next.length && now.every((width, i) => width === next[i])) return this.paint(now);
      if (!now && widths === begin) return this.paint(now);
      this.save(next);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', end);
    handle.addEventListener('pointercancel', end);
  }

  reset(event) {
    event.preventDefault();
    if (this.canResize() && this.node.attrs.widths) this.save(null);
  }

  save(widths) {
    const pos = this.getPos();
    if (pos == null) return;
    this.view.dispatch(this.view.state.tr.setNodeAttribute(pos, 'widths', widths));
  }

  update(node) {
    if (node.type !== this.node.type) return false;
    const before = this.node.attrs.widths;
    this.node = node;
    if (before !== node.attrs.widths) this.paint(node.attrs.widths);
    else this.place();
    return true;
  }

  ignoreMutation(mutation) {
    return mutation.type !== 'selection' && (this.handles.contains(mutation.target) ||
      this.colgroup.contains(mutation.target) || mutation.target === this.table || mutation.target === this.dom);
  }

  stopEvent(event) {
    return this.handles.contains(event.target);
  }

  destroy() {
    cancelAnimationFrame(this.frame);
    this.observer?.disconnect();
  }
}

// The table the selection is in shows its handles (a touch screen has no hover to show them).
const activeTable = $prose(() => new Plugin({
  props: {
    decorations(state) {
      const { $from } = state.selection;
      for (let depth = $from.depth; depth > 0; depth--) {
        if ($from.node(depth).type.name === 'table') {
          const from = $from.before(depth);
          return DecorationSet.create(state.doc, [
            Decoration.node(from, from + $from.node(depth).nodeSize, { class: 'shaft-table-active' }),
          ]);
        }
      }
      return null;
    },
  },
}));

export const tableNodeView = canResize => (node, view, getPos) => new TableView(node, view, getPos, canResize);

/** The GFM preset with the table that keeps its widths. */
export function withTableWidths(gfm) {
  const replaced = new Set(tableSchema);
  return [...gfm.flatMap(plugin => replaced.has(plugin) ? (plugin === tableSchema[1] ? [widthsTable].flat() : []) : [plugin]),
    remarkWidths, activeTable].flat();
}

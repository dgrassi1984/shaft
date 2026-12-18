// Table column widths: dragged in the editor, kept in the Markdown as an HTML comment on the line before the table,
//
//   <!-- columns: 30% 50% 20% -->
//   | a | b | c |
//   | --- | --- | --- |
//
// Other renderers (GitHub, Obsidian, pandoc, Python-Markdown) drop the comment and show the table as before. A width is
// a share of the text column; together they are at most 100%, and the table is as wide as their sum. A table without
// the comment fits the page automatically, and a comment that does not fit its table (another number of columns, a share
// of 0 or a sum above 100%) stays what it is: an HTML block shown in the document, so nothing is silently dropped.
import { tableSchema } from '@milkdown/kit/preset/gfm';
import { $prose, $remark } from '@milkdown/kit/utils';
import { Plugin, TextSelection } from '@milkdown/kit/prose/state';
import {
  addColumnAfter, addColumnBefore, CellSelection, deleteColumn, deleteRow, deleteTable, isInTable, selectedRect,
} from '@milkdown/kit/prose/tables';
import { Decoration, DecorationSet } from '@milkdown/kit/prose/view';

const COMMENT = /^<!--[ \t]*columns:((?:[ \t]*\d{1,3}(?:\.\d+)?%)+)[ \t]*-->$/;
const MIN = 5;                     // percent: a column never shrinks below it while dragged

/** The widths a comment gives a table of `columns` columns, or null when it is not a widths comment that fits. */
export function parseWidths(value, columns) {
  const found = COMMENT.exec(value?.trim() ?? '');
  if (!found) return null;
  const widths = found[1].trim().split(/[ \t]+/).map(part => Number(part.slice(0, -1)));
  const sum = widths.reduce((a, b) => a + b, 0);
  return widths.length === columns && widths.every(width => width > 0) && sum <= 100 + 1e-9 ? widths : null;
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
        // A blank line between them: Obsidian and pandoc's own Markdown read a table only after one.
        return widths ? widthsComment(widths) + '\n\n' + table : table;
      },
    },
  };
  (data.toMarkdownExtensions ??= []).push(mine);
  return (tree, file) => {
    const source = String(file?.value ?? '');
    // Only blank space (and the quote or list margin) between comment and table, at most one blank line: a reference
    // definition there is gone from the tree already, and taking it into the table's block would drop it on a save.
    const adjacent = (from, to) => /^[ \t>]*\r?\n(?:[ \t>]*\r?\n)?[ \t>]*$/.test(source.slice(from, to));
    (function absorb(node) {
      const children = node.children;
      if (!children) return;
      for (let i = 0; i < children.length; i++) {
        const [block, table] = [children[i], children[i + 1]];
        // Milkdown keeps HTML inline: by now a block of HTML is a paragraph holding it.
        const comment = block.type === 'paragraph' && block.children?.length === 1 ? block.children[0] : block;
        if (comment.type === 'html' && table?.type === 'table' && block.position && table.position &&
            adjacent(block.position.end.offset, table.position.start.offset)) {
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
    // A table copied and pasted keeps its widths (data-widths, from toDOM).
    parseDOM: [{
      tag: 'table',
      getAttrs: dom => {
        const columns = dom.querySelector?.('tr')?.children.length ?? 0;
        const listed = dom.getAttribute?.('data-widths');
        return { widths: listed ? parseWidths(widthsComment(listed.split(' ').map(Number)), columns) : null };
      },
    }],
    toDOM: node => {
      const widths = node.attrs.widths;
      if (!widths) return ['table', ['tbody', 0]];
      const sum = widths.reduce((a, b) => a + b, 0);
      return ['table', { class: 'shaft-sized', 'data-widths': widths.join(' '), style: `width: ${sum}%` },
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
  // A column already narrower than MIN keeps its width as its floor: a drag never makes it grow against the pointer.
  const floor = i => Math.min(MIN, start[i]);
  let width = Math.max(floor(index), widths[index] + delta);
  if (others + width > 100 && index + 1 < widths.length) {
    const room = Math.max(0, widths[index + 1] - floor(index + 1));
    const over = Math.min(others + width - 100, room);
    widths[index + 1] -= over;
    width = Math.min(width, 100 - (others - over));
  }
  widths[index] = Math.max(floor(index), Math.min(width, 100 - (widths.reduce((a, b) => a + b, 0) - widths[index])));
  return widths;
}

/** Whole numbers for the Markdown, never above 100% in all; a column the drag did not change keeps its width as
 * written (`start`, when given). */
export function rounded(widths, start) {
  const moved = widths.map((width, i) => !start || width !== start[i]);
  const whole = widths.map((width, i) => moved[i] ? Math.max(1, Math.round(width)) : width);
  for (let guard = 0; whole.reduce((a, b) => a + b, 0) > 100 + 1e-9 && guard < 1000; guard++) {
    const candidates = whole.map((width, i) => moved[i] && width > 1 ? width : -Infinity);
    const at = candidates.indexOf(Math.max(...candidates));
    if (at < 0 || candidates[at] === -Infinity) break;
    whole[at]--;
  }
  return whole;
}

const sumOf = widths => widths.reduce((a, b) => a + b, 0);

// Give each column up to an equal share for its longest word, then share the rest by how much more text it has.
export function fitted(natural, least, width, floor) {
  const cap = Math.max(width / natural.length, floor);
  const base = natural.map((size, i) => Math.min(size, least[i], cap));
  const extra = natural.map((size, i) => size - base[i]);
  const room = width - sumOf(base);
  const total = sumOf(extra);
  return base.map((size, i) => size + room * (total ? extra[i] / total : 1 / natural.length));
}

function roundTo(widths, total) {
  // Whole shares need at least one point per column. A table over 100 columns needs fractions.
  if (widths.length > 100) return widths;
  const target = Math.max(widths.length, Math.round(total));
  const whole = rounded(widths);
  for (let sum = sumOf(whole); sum !== target;) {
    const step = Math.sign(target - sum);
    const errors = whole.map((width, i) => step < 0 && width === 1 ? -Infinity : step * (widths[i] - width));
    whole[errors.indexOf(Math.max(...errors))] += step;
    sum += step;
  }
  return whole;
}

// Milkdown's body row inherits the header's alignment, including when inserted just below the header.
function insertRow(state, rect, row) {
  const { table, tableStart, map } = rect;
  const cells = map.map.slice(0, map.width).map(pos =>
    state.schema.nodes.table_cell.createAndFill({ alignment: table.nodeAt(pos).attrs.alignment }));
  let at = tableStart;
  for (let i = 0; i < row; i++) at += table.child(i).nodeSize;
  return state.tr.insert(at, state.schema.nodes.table_row.create(null, cells));
}

class TableView {
  constructor(node, view, getPos, canResize) {
    this.node = node;
    this.view = view;
    this.getPos = getPos;
    this.canResize = canResize;
    this.dom = document.createElement('div');
    this.dom.className = 'shaft-table-block';
    this.scroll = document.createElement('div');
    this.scroll.className = 'shaft-table';
    this.handles = document.createElement('div');
    this.handles.className = 'shaft-table-handles';
    this.handles.setAttribute('contenteditable', 'false');
    this.render();
    this.scroll.append(this.table, this.handles);
    this.dom.append(this.scroll, this.makeTools());
    this.observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => this.place()) : null;
    this.observer?.observe(this.table);
    this.observer?.observe(this.scroll);
  }

  makeTools() {
    this.tools = document.createElement('div');
    this.tools.className = 'shaft-table-tools';
    this.tools.setAttribute('contenteditable', 'false');
    this.options = document.createElement('button');
    this.options.type = 'button';
    this.options.textContent = '⋯';
    this.options.setAttribute('contenteditable', 'false');
    this.options.setAttribute('aria-label', 'Table options');
    this.options.setAttribute('aria-haspopup', 'menu');
    this.options.setAttribute('aria-expanded', 'false');
    this.menu = document.createElement('div');
    this.menu.className = 'shaft-table-menu';
    this.menu.setAttribute('role', 'menu');
    this.menu.setAttribute('aria-label', 'Table options');
    this.menu.hidden = true;
    this.tools.append(this.options, this.menu);
    this.tools.addEventListener('mousedown', event => event.preventDefault());
    this.options.addEventListener('click', event => {
      if (this.menu.hidden) this.openMenu(event.detail === 0);
      else this.closeMenu();
    });
    this.outsideMenu = event => {
      if (!this.tools.contains(event.target)) this.closeMenu(false);
    };
    this.menuKeys = event => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        this.closeMenu();
      } else if (this.menu.contains(event.target) && ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const items = [...this.menu.querySelectorAll('button:not(:disabled)')];
        const index = items.indexOf(event.target);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next]?.focus();
      }
    };
    return this.tools;
  }

  menuState() {
    const { state } = this.view;
    const { selection } = state;
    const cellState = selection instanceof CellSelection
      ? state.apply(state.tr.setSelection(TextSelection.near(selection.$headCell, 1))) : state;
    if (!this.canResize() || !isInTable(cellState)) return null;
    const rect = selectedRect(cellState);
    return rect.tableStart - 1 === this.getPos() ? { state: cellState, rect } : null;
  }

  openMenu(keyboard) {
    const current = this.menuState();
    if (!current) return;
    this.menu.replaceChildren();
    this.actions(current).forEach((group, i) => {
      if (i) {
        const separator = document.createElement('div');
        separator.setAttribute('role', 'separator');
        this.menu.append(separator);
      }
      for (const [label, , disabled] of group) {
        const item = document.createElement('button');
        item.type = 'button';
        item.setAttribute('role', 'menuitem');
        item.tabIndex = -1;
        item.textContent = label;
        item.disabled = !!disabled;
        item.addEventListener('click', () => {
          const current = this.menuState();
          this.closeMenu();
          const action = current && this.actions(current).flat().find(([name]) => name === label);
          if (action && !action[2]) action[1]();
        });
        this.menu.append(item);
      }
    });
    this.menu.hidden = false;
    this.options.setAttribute('aria-expanded', 'true');
    const doc = this.dom.ownerDocument;
    doc.addEventListener('pointerdown', this.outsideMenu, true);
    doc.addEventListener('keydown', this.menuKeys, true);
    if (keyboard) this.menu.querySelector('button').focus();
  }

  closeMenu(restoreFocus = true) {
    if (this.menu.hidden) return;
    const doc = this.dom.ownerDocument;
    if (restoreFocus && this.menu.contains(doc.activeElement)) this.options.focus();
    this.menu.hidden = true;
    this.options.setAttribute('aria-expanded', 'false');
    doc.removeEventListener('pointerdown', this.outsideMenu, true);
    doc.removeEventListener('keydown', this.menuKeys, true);
  }

  actions({ state, rect }) {
    const { left, top, bottom, map, table } = rect;
    const widths = table.attrs.widths;
    const dispatch = tr => this.view.dispatch(tr);
    return [
      [['Fit to page width', () => this.fit(widths)], ['Automatic widths', () => this.save(null), !widths]],
      [
        ['Insert row above', () => dispatch(insertRow(state, rect, top)), top === 0],
        ['Insert row below', () => dispatch(insertRow(state, rect, bottom))],
        ['Delete row', () => deleteRow(state, dispatch), top === 0 || map.height <= 2],
      ],
      [
        ['Insert column left', () => this.changeColumn(state, rect, addColumnBefore)],
        ['Insert column right', () => this.changeColumn(state, rect, addColumnAfter)],
        ['Delete column', () => this.changeColumn(state, rect, deleteColumn), map.width <= 1],
      ],
      ['left', 'center', 'right'].map(alignment => [
        'Align ' + alignment, () => {
          const tr = state.tr;
          for (const pos of map.cellsInRect({ left, right: left + 1, top: 0, bottom: map.height })) {
            tr.setNodeAttribute(rect.tableStart + pos, 'alignment', alignment);
          }
          dispatch(tr);
        },
      ]),
      [['Delete table', () => deleteTable(state, dispatch)]],
    ];
  }

  fit(widths) {
    const basis = this.column();
    const shares = widths ?? [...this.table.rows[0].cells].map(cell => cell.getBoundingClientRect().width / basis);
    const sum = sumOf(shares);
    if (sum > 0 && Number.isFinite(sum)) this.save(roundTo(shares.map(width => width * 100 / sum), 100));
  }

  changeColumn(state, { left, right, tableStart, table }, command) {
    command(state, tr => {
      const widths = table.attrs.widths;
      if (widths) {
        const total = sumOf(widths);
        const next = [...widths];
        if (command === deleteColumn) {
          next.splice(left, right - left);
          const remaining = sumOf(next);
          next.forEach((width, i) => { next[i] = width * total / remaining; });
        } else {
          const index = command === addColumnBefore ? left : right - 1;
          next[index] /= 2;
          next.splice(index, 0, next[index]);
        }
        tr.setNodeAttribute(tableStart - 1, 'widths', roundTo(next, total));
      }
      this.view.dispatch(tr);
    });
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
    this.table.style.minWidth = '';
    this.measuredWidth = null;
    this.colgroup.replaceChildren(...(fits ? widths : []).map(width => {
      const col = document.createElement('col');
      col.style.width = `${(width / sum) * 100}%`;
      return col;
    }));
    this.place();
  }

  // Measure only when the node or available width changes. The observer also sees the fitted table's own resize.
  fitAutomatic(cells) {
    const width = this.column();
    if (this.drag || this.node.attrs.widths || !cells.length || !width || width === this.measuredWidth) return;
    this.measuredWidth = width;
    const left = this.scroll.scrollLeft;
    if (this.table.classList.contains('shaft-tight')) {
      this.table.className = '';
      this.table.style.minWidth = '';
      this.colgroup.replaceChildren();
    }
    // Handles can extend past the table's border; only the table itself needs fitting. Smaller type comes first: it
    // often keeps every word whole.
    const wide = () => this.scroll.scrollWidth > width && this.table.offsetWidth > width;
    if (wide()) this.table.className = 'shaft-tight';
    if (wide()) {
      // A pixel more than measured: a fixed layout rounds a column down, which broke a word's last letter off.
      const measure = () => cells.map(cell => Math.ceil(cell.getBoundingClientRect().width) + 1);
      const least = measure();
      const css = getComputedStyle(cells[0]);
      const floor = ['minWidth', 'paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth']
        .reduce((sum, key) => sum + parseFloat(css[key]), 0);
      this.table.style.width = 'max-content';
      this.table.style.maxWidth = 'none';
      const natural = measure();
      this.table.style.width = '';
      this.table.style.maxWidth = '';
      // Keep shares relative to the table so printing can lay it out at another width.
      const available = Math.max(width, floor * cells.length);
      this.table.style.minWidth = `${floor * cells.length / parseFloat(getComputedStyle(this.table).fontSize)}em`;
      this.table.className = 'shaft-tight shaft-fitted';
      this.colgroup.replaceChildren(...fitted(natural, least, available, floor).map(size => {
        const col = document.createElement('col');
        col.style.width = `${size / available * 100}%`;
        return col;
      }));
    }
    this.scroll.scrollLeft = left;
  }

  // One handle on the right border of every column, over the whole height of the table, placed once the rows are
  // drawn (and again whenever the table changes size).
  place() {
    const columns = this.node.firstChild?.childCount ?? 0;
    if (this.handles.childElementCount !== columns) {
      this.handles.replaceChildren(...Array.from({ length: columns }, (_, index) => {
        const handle = document.createElement('div');
        handle.className = 'shaft-table-handle';
        handle.title = 'Drag to resize the column, double-click for automatic widths';
        handle.addEventListener('pointerdown', event => this.start(event, index));
        handle.addEventListener('dblclick', event => this.reset(event));
        return handle;
      }));
    }
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(() => {
      const cells = [...(this.table.rows?.[0]?.cells ?? [])];
      this.fitAutomatic(cells);
      const left = this.scroll.getBoundingClientRect().left - this.scroll.scrollLeft;
      cells.forEach((cell, index) => {
        const handle = this.handles.children[index];
        if (!handle) return;
        handle.style.left = `${cell.getBoundingClientRect().right - left}px`;
        handle.style.height = `${this.table.offsetHeight}px`;
      });
    });
  }

  // What the shares are of: the table's own box, as wide as the text column it stands in (narrower in a list).
  column() {
    return this.scroll.clientWidth;
  }

  start(event, index) {
    if (!this.canResize() || event.button > 0 || this.drag) return;
    event.preventDefault();
    const total = this.column();
    if (!(total > 0)) return;
    const cells = [...this.table.rows[0].cells];
    const fits = this.node.attrs.widths?.length === cells.length;
    const first = fits ? [...this.node.attrs.widths]
      : cells.map(cell => (cell.getBoundingClientRect().width / total) * 100);
    const scale = Math.min(1, 100 / first.reduce((a, b) => a + b, 0));
    const begin = first.map(width => width * scale);
    const handle = event.currentTarget, pointer = event.pointerId, x = event.clientX, node = this.node;
    let widths = null;
    const mine = other => other.pointerId === pointer;
    const move = moving => {
      if (!mine(moving)) return;
      widths = dragged(begin, index, ((moving.clientX - x) / total) * 100);
      this.paint(widths);
    };
    // Up saves what was dragged; a cancel, a lost capture, a changed table or mode puts the widths back.
    const finish = keep => {
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', up);
      handle.removeEventListener('pointercancel', cancel);
      handle.removeEventListener('lostpointercapture', cancel);
      this.drag = null;
      this.dom.classList.remove('shaft-resizing');
      const shape = this.node.firstChild?.childCount === begin.length && this.node.attrs.widths === node.attrs.widths;
      if (!keep || !widths || !shape || !this.canResize()) return this.paint(this.node.attrs.widths);
      const next = rounded(widths, fits ? begin : null);
      const now = this.node.attrs.widths;
      if (now && now.every((width, i) => width === next[i])) return this.paint(now);
      this.save(next);
    };
    const up = ending => { if (mine(ending)) finish(true); };
    const cancel = ending => { if (mine(ending)) finish(false); };
    this.drag = { cancel: () => finish(false) };
    handle.setPointerCapture?.(pointer);
    this.dom.classList.add('shaft-resizing');
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
    handle.addEventListener('pointercancel', cancel);
    handle.addEventListener('lostpointercapture', cancel);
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
    if (node !== this.node) this.measuredWidth = null;
    this.node = node;
    if (this.drag && (node.firstChild?.childCount !== this.handles.childElementCount || !this.canResize())) this.drag.cancel();
    if (!this.menu.hidden && !this.menuState()) this.closeMenu(false);
    if (before !== node.attrs.widths) this.paint(node.attrs.widths);
    else this.place();
    return true;
  }

  ignoreMutation(mutation) {
    return mutation.type !== 'selection' && (this.handles.contains(mutation.target) || this.tools.contains(mutation.target) ||
      this.colgroup.contains(mutation.target) || [this.table, this.scroll, this.dom].includes(mutation.target));
  }

  stopEvent(event) {
    return this.handles.contains(event.target) || this.tools.contains(event.target);
  }

  destroy() {
    this.closeMenu(false);
    this.drag?.cancel();
    cancelAnimationFrame(this.frame);
    this.observer?.disconnect();
  }
}

// The table the selection is in shows its controls (a touch screen has no hover).
const activeTable = $prose(() => new Plugin({
  props: {
    decorations(state) {
      const { $headCell, $head } = state.selection;
      const at = $headCell ?? $head;
      for (let depth = at.depth; depth > 0; depth--) {
        if (at.node(depth).type.name === 'table') {
          const from = at.before(depth);
          return DecorationSet.create(state.doc, [
            Decoration.node(from, from + at.node(depth).nodeSize, { class: 'shaft-table-active' }),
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

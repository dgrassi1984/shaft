// What a suggestion changes: [{ type: 'equal' | 'delete' | 'insert', text }]. Words are marked one by one only in a
// sentence that changed little: at most two went and two came, or some only came, or only went, in one place. Any other
// changed sentence is shown whole, as it was and then as it is; and so is the whole text, when fewer than a quarter of
// its words stay. Words changed next to each other are one change: all that went, then all that came. The server
// (doc_comments.word_diff) and the apps (WordDiff.swift) have the same rule, held together by ../cases/word-diff.json.

const TOKEN = /\s+|[\p{L}\p{N}_\u0300-\u036f]+|[^\s\p{L}\p{N}_\u0300-\u036f]/gu;
const WORD = /[\p{L}\p{N}_\u0300-\u036f]+/gu;
const STOP = /[.!?…]+/g;
const CLOSE = /(?:[)\]"'»”’*_~`]|\[\^[^\]\s]{1,60}\])*\s+/y;
const OPENERS = '«“‘"\'([*_~`';
const SHORTENED = new Set(('art avv cap cfr dott dr es fig ing mr mrs ms nr pag pagg prof sig sigg st tab vol vs').split(' '));

const MOST_CELLS = 16_000_000;

// Where a line or a sentence starts. A full stop after an initial or a shortened word ends none, nor does any sign
// that a small letter follows.
function sentenceStarts(text) {
  const starts = new Set([0]);
  for (const found of text.matchAll(/\n\s*/g)) starts.add(found.index + found[0].length);
  for (const { 0: sign, index } of text.matchAll(STOP)) {
    CLOSE.lastIndex = index + sign.length;
    if (!CLOSE.test(text)) continue;
    const start = CLOSE.lastIndex;
    const word = text.slice(Math.max(0, index - 12), index).match(/[^\s.!?…]*$/)[0].replace(/[^\p{L}]/gu, '').toLowerCase();
    if (sign === '.' && (SHORTENED.has(word) || /^[a-z]$/.test(word))) continue;
    let at = start;
    while (at < text.length && OPENERS.includes(text[at])) at++;
    if (!/^\p{Lowercase}/u.test(text.slice(at, at + 2))) starts.add(start);
  }
  return starts;
}

// How many words stay, went and came, and in how many places, with words kept between them.
function counted(pieces) {
  const words = { equal: 0, delete: 0, insert: 0 };
  let places = 0, inside = false;
  for (const { type, text } of pieces) {
    const count = text.match(WORD)?.length ?? 0;
    if (!count) continue;
    words[type] += count;
    if (type !== 'equal' && !inside) places++;
    inside = type !== 'equal';
  }
  return { kept: words.equal, gone: words.delete, came: words.insert, places };
}

function replaced(pieces) {
  const { kept, gone, came } = counted(pieces);
  return gone > 0 && came > 0 && kept * 4 < kept + Math.min(gone, came);
}

function changedLittle(pieces) {
  const { gone, came, places } = counted(pieces);
  return (gone <= 2 && came <= 2) || ((!gone || !came) && places === 1);
}

const side = (pieces, without) => pieces.filter(({ type }) => type !== without).map(({ text }) => text).join('');

// Changes with only a space kept between them as one: what went, then what came, never in turns.
function joined(pieces) {
  const out = [];
  let run = [];
  const close = () => {
    let end = run.length;
    while (end && run[end - 1].type === 'equal') end--;
    const changes = run.slice(0, end);
    if (['delete', 'insert'].every(type => changes.some(piece => piece.type === type))) {
      out.push({ type: 'delete', text: side(changes, 'insert') }, { type: 'insert', text: side(changes, 'delete') });
    } else {
      out.push(...changes);
    }
    out.push(...run.slice(end));
    run = [];
  };
  for (const piece of pieces) {
    if (piece.type !== 'equal' || (run.length && !piece.text.trim())) {
      run.push(piece);
    } else {
      close();
      out.push(piece);
    }
  }
  close();
  return out;
}

// The text from `from` to `to`, cut where a sentence starts.
function sentences(text, starts, from, to) {
  const cuts = [...starts].filter(at => at > from && at < to).sort((a, b) => a - b);
  return [from, ...cuts].map((at, i) => text.slice(at, cuts[i] ?? to));
}

function bySentence(pieces) {
  let groups = [[]];
  const whole = replaced(pieces);
  if (whole) {
    groups = [pieces];
  } else {
    // A sentence of one version stands against one of the other where both start at once; one that was split or
    // joined stands with its parts.
    const old = side(pieces, 'insert'), replacement = side(pieces, 'delete');
    const before = sentenceStarts(old), after = sentenceStarts(replacement);
    let i = 0, j = 0, from = 0, start = 0;
    // As many sentences on both sides, though the words kept do not meet where they start: each against its own.
    const close = () => {
      const was = sentences(old, before, from, i), now = sentences(replacement, after, start, j);
      if (was.length > 1 && was.length === now.length && !changedLittle(groups.at(-1))) {
        groups.splice(-1, 1, ...was.map((text, k) => ({ compared: wordDiff(text, now[k]) })));
      }
      from = i;
      start = j;
    };
    for (const piece of pieces) {
      if (before.has(i) && after.has(j) && groups.at(-1).length) {
        close();
        groups.push([]);
      }
      groups.at(-1).push(piece);
      if (piece.type !== 'insert') i += piece.text.length;
      if (piece.type !== 'delete') j += piece.text.length;
    }
    close();
  }
  return groups.flatMap(group => {
    if (group.compared) return group.compared;
    if (!whole && changedLittle(group)) return joined(group);
    const old = side(group, 'insert'), replacement = side(group, 'delete');
    let space = old.slice(old.trimEnd().length);
    if (space !== replacement.slice(replacement.trimEnd().length)) space = '';
    return [
      { type: 'delete', text: old.slice(0, old.length - space.length) },
      { type: 'insert', text: replacement.slice(0, replacement.length - space.length) },
      { type: 'equal', text: space },
    ];
  });
}

export function wordDiff(old, replacement) {
  const oldTokens = old.match(TOKEN) ?? [];
  const newTokens = replacement.match(TOKEN) ?? [];
  // Keep the shared edges out of the LCS table.
  let start = 0, oldEnd = oldTokens.length, newEnd = newTokens.length;
  while (start < oldEnd && oldTokens[start] === newTokens[start]) start++;
  while (oldEnd > start && newEnd > start && oldTokens[oldEnd - 1] === newTokens[newEnd - 1]) {
    oldEnd--;
    newEnd--;
  }
  const before = oldTokens.slice(start, oldEnd);
  const after = newTokens.slice(start, newEnd);
  // A rewrite this long is read as one, and its table would take the page's memory.
  if (before.length * after.length > MOST_CELLS) {
    const text = tokens => tokens.join('');
    return [['equal', oldTokens.slice(0, start)], ['delete', before], ['insert', after], ['equal', oldTokens.slice(oldEnd)]]
      .map(([type, tokens]) => ({ type, text: text(tokens) })).filter(({ text }) => text);
  }
  const lengths = Array.from({ length: before.length + 1 }, () => new Uint32Array(after.length + 1));
  for (let i = before.length - 1; i >= 0; i--) {
    for (let j = after.length - 1; j >= 0; j--) {
      lengths[i][j] = before[i] === after[j]
        ? lengths[i + 1][j + 1] + 1
        : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
    }
  }
  const pieces = oldTokens.slice(0, start).map(text => ({ type: 'equal', text }));
  let i = 0, j = 0;
  while (i < before.length || j < after.length) {
    if (i < before.length && before[i] === after[j]) {
      pieces.push({ type: 'equal', text: before[i++] });
      j++;
    } else if (j === after.length || (i < before.length && lengths[i + 1][j] >= lengths[i][j + 1])) {
      pieces.push({ type: 'delete', text: before[i++] });
    } else {
      pieces.push({ type: 'insert', text: after[j++] });
    }
  }
  pieces.push(...oldTokens.slice(oldEnd).map(text => ({ type: 'equal', text })));
  const ops = [];
  for (const { type, text } of bySentence(pieces)) {
    if (!text) continue;
    if (ops.at(-1)?.type === type) ops.at(-1).text += text;
    else ops.push({ type, text });
  }
  return ops;
}

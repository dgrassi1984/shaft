"""Issues #26/#27: run shipped refresh code on a small DOM with replaceable nodes."""
import json
import subprocess
import unittest
from pathlib import Path

from supervisor import web_pages, web_views

from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node

JS = Path(__file__).resolve().parents[1] / "web_static" / "web.js"

HARNESS = r'''
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const handlers = {}, windowHandlers = {}, ids = {}, queries = {};
let childReads = 0;
const storage = new Map();
class Node {
  constructor(key, classes = '', version = '') {
    this.dataset = key ? {k: key} : {}; this.className = classes; this.version = version;
    this.nodes = []; this.parts = []; this.scrollTop = 0; this.open = false; this.isConnected = true;
    this.classList = {contains: c => this.className.split(' ').includes(c),
      add: c => this.className += ' ' + c, remove: c => this.className = this.className.split(' ').filter(x => x !== c).join(' '),
      toggle() {}};
  }
  get children() { childReads++; return this.nodes; }
  get firstElementChild() { return this.nodes[0] || null; }
  get nextElementSibling() { return this.parentNode?.nodes[this.parentNode.nodes.indexOf(this) + 1] || null; }
  get previousElementSibling() { return this.parentNode?.nodes[this.parentNode.nodes.indexOf(this) - 1] || null; }
  get outerHTML() { return JSON.stringify([this.dataset.k, this.className, this.version]); }
  get innerHTML() { return this.version; }
  set innerHTML(v) {
    this.version = v;
    if (this.rebuild) {
      if (this.contains(document.activeElement)) document.activeElement = document.body;
      this.rebuild();
    }
  }
  insertBefore(n, c) { n.remove(); const i = c ? this.nodes.indexOf(c) : this.nodes.length; this.nodes.splice(i, 0, n); n.parentNode = this; }
  appendChild(n) { this.insertBefore(n, null); if (n.id) ids[n.id] = n; }
  remove() {
    if (this.classList.contains('pinned-card') && this.contains(document.activeElement)) document.activeElement = document.body;
    if (this.parentNode) this.parentNode.nodes.splice(this.parentNode.nodes.indexOf(this), 1); this.parentNode = null; if (this.id) delete ids[this.id]; }
  replaceWith(n) { this.parentNode.insertBefore(n, this); this.remove(); }
  addEventListener() {}
  setAttribute(k, v) { this[k] = v; }
  getAttribute(k) { return this[k] || null; }
  hasAttribute(k) { return this[k] !== undefined; }
  contains(n) { return this.parts.includes(n) || this.nodes.some(child => child === n || child.contains(n)); }
  matches(s) { return s === 'img' ? this.tag === 'img' : s === '[data-scroll]' ? !!this.scrollBox
    : s === 'textarea.mail-header' ? this.tag === 'textarea' && this.className === 'mail-header'
    : s.startsWith('button, a[href], summary') ? this.kind === 'control' : false; }
  closest(s) {
    if (s === '[data-scroll]') return this.box || null;
    if (s === '[data-follow]') return this.feed || null;
    if (s === '.chat') return this.chat || null;
    for (let n = this; n; n = n.parentNode) {
      if (s === 'form[data-answer]' && n.kind === 'answer') return n;
      if (s === 'form[data-post]' && n.dataset?.post) return n;
      if (s === '[data-mail-resolve]' && (n.dataset?.mailResolve || n.getAttribute('data-mail-resolve'))) return n;
    }
    return null;
  }
  focus() { document.activeElement = this; }
  getClientRects() { return [1]; }
  getBoundingClientRect() { return {top: this.top || 0, bottom: 300}; }
  querySelectorAll(s) {
    if (s === '[data-card-slot]') return this.nodes.filter(n => n.hasAttribute('data-card-slot'));
    if (s === '[data-card-chat]') return this.nodes.filter(n => n.dataset.cardChat);
    if (s === '[data-card-chip]') return this.nodes.filter(n => n.dataset.cardChip);
    if (s === '[data-card-id]') return this.nodes.filter(n => n.dataset.cardId);
    if (s === '.card-dot') return this.nodes.filter(n => n.className === 'card-dot');
    if (s === 'form[data-answer]') return this.nodes.filter(n => n.kind === 'answer');
    if (s === '.question-draft') return this.nodes.flatMap(n => [
      ...(n.classList.contains('question-draft') ? [n] : []), ...n.querySelectorAll(s)]);
    if (s === '[data-mail-conflict]') return this.nodes.flatMap(n => [
      ...(n.dataset.mailConflict || n.getAttribute('data-mail-conflict') ? [n] : []), ...n.querySelectorAll(s)]);
    if (s === 'button[type=submit]') return this.nodes.flatMap(n => [
      ...(n.tag === 'button' && n.type === 'submit' ? [n] : []), ...n.querySelectorAll(s)]);
    const byName = /^\[name="([^"]+)"\]$|^input\[name=([A-Za-z0-9_]+)\]$/.exec(s);
    if (byName) {
      const want = byName[1] || byName[2];
      return this.nodes.flatMap(n => [...(n.name === want ? [n] : []), ...n.querySelectorAll(s)]);
    }
    if (s === 'textarea.mail-header') return this.nodes.flatMap(n => [
      ...(n.matches(s) ? [n] : []), ...n.querySelectorAll(s)]);
    if (s.startsWith('.mail-')) {
      const cls = s.slice(1);
      return this.nodes.flatMap(n => [...(n.classList.contains(cls) ? [n] : []), ...n.querySelectorAll(s)]);
    }
    if (s === '.turn[data-k]') return this.nodes.filter(n => n.dataset.k && n.classList.contains('turn'));
    if (s === '.sending') return this.nodes.filter(n => n.classList.contains('sending'));
    if (s.startsWith('details[data-key]')) return this.parts.filter(n => n.kind === 'details' && n.dataset.key &&
      (s.includes(':not') ? !n.open : s.includes('[open]') ? n.open : true));
    if (s === '[data-scroll-key]') return this.parts.filter(n => n.dataset.scrollKey);
    if (s === '.elapsed[data-since]') return this.parts.filter(n => n.dataset.since);
    if (s.startsWith('button, a[href], summary')) return [...this.parts.filter(n => n.kind === 'control'),
      ...this.nodes.flatMap(n => n.querySelectorAll(s))];
    if (s === '[data-poll]') return this.parts.filter(n => n.dataset.poll);
    return [];
  }
  querySelector(s) { return this.querySelectorAll(s)[0] || null; }
  dispatchEvent(e) { e.target = this; for (const f of handlers[e.type] || []) f(e); }
}
const document = {readyState: 'loading', visibilityState: 'visible', body: new Node(),
  addEventListener(t, f) { (handlers[t] ||= []).push(f); },
  querySelector: s => queries[s] || null,
  querySelectorAll: s => s === 'textarea.mail-header' ? document.body.querySelectorAll(s) : [],
  getElementById: id => ids[id] || null,
  createElement: () => new Node(), importNode: n => n};
const window = {addEventListener(t, f) { (windowHandlers[t] ||= []).push(f); },
  getSelection: () => null, innerHeight: 300, scrollY: 0, scrollTo() {}};
let response = {status: 200, body: 'new'}, error = null, parsed = [], uuidCount = 0, fetchCalls = 0;
const context = {document, window, navigator: {onLine: true}, console, URL, AbortController,
  FormData: class { constructor(form) { this.form = form; } },
  URLSearchParams: class { constructor(body) { this.body = body; } },
  Event: class { constructor(type) { this.type = type; } },
  crypto: { randomUUID: () => `uuid-${++uuidCount}` },
  CustomEvent: class {constructor(type, options) {this.type = type; Object.assign(this, options);}},
  localStorage: {getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v)},
  setTimeout: () => 1, clearTimeout() {}, setInterval() {},
  DOMParser: class {parseFromString() { return {body: {children: parsed, textContent: 'server error'}}; }},
  fetch: async () => { fetchCalls++; if (error) throw Error(error); return {status: response.status, ok: response.status === 200,
    headers: {get: () => ''}, text: async () => response.body};}};
let source = fs.readFileSync(process.argv[1], 'utf8');
source = source.replace(/\}\)\(\);\s*$/, 'window.test = {poll, morph, docSaved, toBottom}; })();');
vm.runInNewContext(source, context);
const {poll, morph, docSaved, toBottom} = window.test;
function panel() { const p = new Node(); p.dataset.poll = '/panel'; document.body.appendChild(p); return p; }
function part(kind, dataset) { const n = new Node(); n.kind = kind; n.dataset = dataset; return n; }
function turn(k, v) { const n = new Node(k, 'turn me', v); n.top = 500; return n; }
(async () => {
//CASE//
})().catch(e => {console.error(e); process.exitCode = 1;});
'''


@requires_node
class LiveRefreshTest(unittest.TestCase):
    def run_js(self, script):
        result = subprocess.run([NODE, "-e", HARNESS.replace("//CASE//", script), str(JS)],
                                capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_question_form_survives_polls_until_answered_or_closed(self):
        self.run_js(r'''
const feed = panel(), old = turn('sq', 'mid-one');
const form = part('answer', {}), other = part('input', {}), pick = part('input', {});
other.value = 'At noon'; pick.checked = true; form.mid = 'mid-one';
form.parts = [other, pick]; old.appendChild(form); feed.appendChild(old);
document.activeElement = other;
const next = turn('sq', 'mid-two'), replacement = part('answer', {}); next.appendChild(replacement);
parsed = [next]; assert.equal(morph(feed, 'poll'), true);
assert.equal(feed.children[0].querySelector('form[data-answer]'), form);
assert.equal(form.mid, 'mid-one'); assert.equal(other.value, 'At noon'); assert.equal(pick.checked, true);
assert.equal(document.activeElement, other);
parsed = [turn('sq', 'You answered: Now')]; morph(feed, 'answered');
assert.equal(feed.children[0].querySelector('form[data-answer]'), null);
assert.equal(feed.children[0].version, 'You answered: Now');
const closed = turn('sq', 'No longer waiting for an answer.'); parsed = [closed]; morph(feed, 'closed');
assert.equal(feed.children[0], closed);
''')

    def test_mail_draft_sync_conflict_resolution_and_mid_renewal(self):
        self.run_js(r'''
let charsPerLine = 20;
function mailCard(ver, fields) {
  const card = turn('sq', `${ver}-${JSON.stringify(fields)}`);
  const form = part('answer', {post: '/chat/wisp/answer', answer: '1'});
  const mid = new Node(); mid.name = 'mid'; mid.value = ''; form.appendChild(mid);
  const draft = new Node(null, 'question-draft question-mail');
  draft.dataset.mailDraft = '1';
  const v = new Node(); v.name = 'mail_version'; v.value = ver; v.defaultValue = ver; draft.appendChild(v);
  for (const [k, val] of Object.entries(fields)) {
    const f = new Node(null, k === 'text' ? '' : 'mail-header');
    f.tag = 'textarea'; f.name = 'mail_' + k; f.value = val; f.defaultValue = val; f.style = {};
    Object.defineProperty(f, 'scrollHeight', {get: () => 20 * Math.max(1, Math.ceil(f.value.length / charsPerLine))});
    draft.appendChild(f);
  }
  const link = new Node(null, 'mail-link', ver); link.textContent = ver; draft.appendChild(link);
  form.appendChild(draft);
  const btn = new Node(); btn.tag = 'button'; btn.type = 'submit'; btn.disabled = false; form.appendChild(btn);
  card.appendChild(form);
  return {card, form, draft, mid, btn};
}
const feed = panel();
const longList = Array(30).fill('a@example.com').join(', ');
const v1 = mailCard('v1', {to: longList, cc: '', bcc: '', subject: 'One', text: 'Body 1'});
const to = v1.form.querySelector('[name="mail_to"]');
parsed = [v1.card];
morph(feed, 'v1');
assert.equal(to.style.height, '462px', 'a newly inserted field grows past the viewport');
charsPerLine = 40;
for (const fn of windowHandlers.resize) fn();
assert.equal(to.style.height, '242px');

// Untouched form adopts incoming fields and version without conflict notice.
parsed = [mailCard('v2', {to: 'b@example.com', cc: 'c@example.com', bcc: '', subject: 'Two', text: 'Body 2'}).card];
morph(feed, 'v2');
assert.equal(v1.form.querySelector('[name="mail_version"]').value, 'v2');
assert.equal(v1.form.querySelector('[name="mail_to"]').value, 'b@example.com');
assert.equal(v1.form.querySelector('[name="mail_to"]').defaultValue, 'b@example.com');
assert.equal(to.style.height, '22px', 'Gmail sync shrinks a field');
assert.equal(v1.form.querySelector('[name="mail_subject"]').value, 'Two');
assert.equal(v1.form.querySelector('[name="mail_text"]').value, 'Body 2');
assert.equal(v1.form.querySelector('.mail-link').textContent, 'v2');
assert.equal(v1.form.querySelector('[data-mail-conflict]'), null);
assert.equal(v1.btn.disabled, false);

// Edited form keeps operator fields, shows conflict notice, and blocks Send until resolved.
v1.form.querySelector('[name="mail_subject"]').value = 'Mine';
parsed = [mailCard('v3', {to: 'g@example.com', cc: '', bcc: '', subject: 'Gmail 3', text: 'Body 3'}).card];
morph(feed, 'v3');
assert.equal(v1.form.querySelector('[name="mail_version"]').value, 'v2');
assert.equal(v1.form.querySelector('[name="mail_subject"]').value, 'Mine');
assert.equal(v1.form.querySelector('[name="mail_text"]').value, 'Body 2');
const notice = v1.form.querySelector('[data-mail-conflict]');
assert.ok(notice);
assert.equal(notice.nodes[0].textContent, 'This draft was changed in Gmail while you were editing.');
const buttons = notice.nodes[1].nodes;
assert.deepEqual(buttons.map(b => b.textContent), ["Use Gmail's version", "Keep mine"]);
assert.equal(v1.btn.disabled, true);
fetchCalls = 0;
for (const fn of handlers.submit) await fn({target: v1.form, preventDefault() {}});
assert.equal(fetchCalls, 0, 'Send is blocked while conflict is unresolved');

// "Keep mine" takes only the incoming version and unblocks Send.
for (const fn of handlers.click) await fn({target: buttons[1]});
assert.equal(v1.form.querySelector('[name="mail_version"]').value, 'v3');
assert.equal(v1.form.querySelector('[name="mail_subject"]').value, 'Mine');
assert.equal(v1.form.querySelector('[name="mail_to"]').value, 'b@example.com');
assert.equal(v1.form.querySelector('.mail-link').textContent, 'v3', "the files and link shown are the ones that go out");
assert.equal(v1.form.querySelector('[data-mail-conflict]'), null);
assert.equal(v1.btn.disabled, false);

// Another Gmail edit while still edited conflicts again; "Use Gmail's version" adopts incoming fields.
parsed = [mailCard('v4', {to: longList, cc: 'e@example.com', bcc: '', subject: 'Gmail 4', text: 'Body 4'}).card];
morph(feed, 'v4');
const notice2 = v1.form.querySelector('[data-mail-conflict]');
assert.ok(notice2);
assert.equal(v1.btn.disabled, true);
for (const fn of handlers.click) await fn({target: notice2.nodes[1].nodes[0]});
assert.equal(v1.form.querySelector('[name="mail_version"]').value, 'v4');
assert.equal(to.value, longList);
assert.equal(to.style.height, '242px', 'using Gmail’s version grows a field');
assert.equal(v1.form.querySelector('[name="mail_subject"]').value, 'Gmail 4');
assert.equal(v1.form.querySelector('[name="mail_subject"]').defaultValue, 'Gmail 4');
assert.equal(v1.form.querySelector('[name="mail_text"]').value, 'Body 4');
assert.equal(v1.form.querySelector('[data-mail-conflict]'), null);
assert.equal(v1.btn.disabled, false);

// Retry id (mid) stays the same across unchanged retries and renews when any mail field changes.
error = 'network';
for (const fn of handlers.submit) await fn({target: v1.form, preventDefault() {}});
assert.equal(v1.mid.value, 'uuid-1');
for (const fn of handlers.submit) await fn({target: v1.form, preventDefault() {}});
assert.equal(v1.mid.value, 'uuid-1');
const cc = v1.form.querySelector('[name="mail_cc"]');
cc.value = longList;
cc.dispatchEvent({type: 'input'});
assert.equal(cc.style.height, '242px', 'editing or dictating grows a field');
for (const fn of handlers.submit) await fn({target: v1.form, preventDefault() {}});
assert.equal(v1.mid.value, 'uuid-2');
''')

    def test_mail_retry_renews_mid_for_a_different_choice_or_other_text(self):
        self.run_js(r'''
const form = new Node();
form.dataset = {post: '/chat/wisp/answer', answer: '1'};
const mid = new Node(), version = new Node(), other = new Node(), picked = new Node();
mid.name = 'mid'; version.name = 'mail_version'; version.value = 'v1';
other.name = 'other'; other.value = ''; picked.value = '1';
for (const node of [mid, version, other]) form.appendChild(node);
const query = form.querySelector.bind(form);
form.querySelector = s => s === 'input[name=picked]:checked' ? picked : query(s);
error = 'network';
async function submit() {
  for (const fn of handlers.submit) await fn({target: form, preventDefault() {}});
  return mid.value;
}
assert.equal(await submit(), 'uuid-1');
assert.equal(await submit(), 'uuid-1');
picked.value = '0';
assert.equal(await submit(), 'uuid-2');
other.value = 'Please follow up.';
assert.equal(await submit(), 'uuid-3');
assert.equal(await submit(), 'uuid-3');
''')

    def test_mail_header_grow_clears_hidden_height_and_ignores_zero_viewport(self):
        self.run_js(r'''
const box = new Node(null, 'mail-header');
box.tag = 'textarea'; box.style = {height: '22px'}; box.scrollHeight = 0;
box.dispatchEvent({type: 'input'});
assert.equal(box.style.height, '');
window.innerHeight = 0; window.visualViewport = {height: 0};
box.scrollHeight = 40;
box.dispatchEvent({type: 'input'});
assert.equal(box.style.height, '42px');
''')

    def test_issue_26_each_failed_panel_must_recover(self):
        """Reverting #26 lets a successful rail poll clear a failed feed's stale state and warning."""
        self.run_js(r'''
const a = panel(), b = panel(); poll(a); poll(b);
error = 'offline'; await a._tick(); await b._tick();
error = null; response.status = 304; await b._tick();
assert.equal(a.classList.contains('stale'), true);
assert.equal(b.classList.contains('stale'), false);
assert.ok(ids.netnote, 'connection warning must remain');
assert.match(ids.netnote.textContent, /Cannot reach SHAFT/);
response.status = 500; await a._tick();
assert.ok(ids.netnote, 'connection warning must remain');
assert.match(ids.netnote.textContent, /Cannot reach SHAFT/);
response.status = 200; await a._tick();
assert.equal(a.classList.contains('stale'), false); assert.equal(ids.netnote, undefined);
''')

    def test_issue_26_newbelow_requires_a_new_turn_below_view(self):
        """Reverting #26 shows New below for activity edits, separators, or visible insertions."""
        self.run_js(r'''
const p = panel(), box = new Node(), nb = {hidden: true};
p.dataset.keyed = '1'; p.dataset.follow = '1'; p.box = box;
box.scrollHeight = 1000; box.clientHeight = 300; box.scrollTop = 0;
queries['[data-newbelow]'] = nb;
p.appendChild(turn('a1', 'old')); poll(p);
parsed = [turn('a1', 'changed')]; await p._tick(); assert.equal(nb.hidden, true);
response.body = 'separator'; parsed = [turn('a1', 'changed'), new Node('day', 'chat-day')];
await p._tick(); assert.equal(nb.hidden, true);
response.body = 'visible'; const visible = turn('a2', 'new'); visible.top = 100;
parsed = [turn('a1', 'changed'), visible]; await p._tick(); assert.equal(nb.hidden, true);
response.body = 'below'; parsed = [turn('a1', 'changed'), turn('a2', 'new'), turn('a3', 'new')];
await p._tick(); assert.equal(nb.hidden, false);
''')

    def test_issue_27_activity_scroll_details_clock_and_keyed_identity(self):
        """Reverting #27 resets activity scroll and clock text when a changed turn is replaced."""
        activity = str(web_views._activity(["one", "two"], "live", True))
        self.run_js('const activityHTML = ' + json.dumps(activity) + r''';
const scrollKey = /data-scroll-key="([^"]+)"/.exec(activityHTML)?.[1];
const p = panel(), old = turn('live', 'old'), stable = turn('a1', 'same');
const details = part('details', {key: 'live'}), scroll = part('scroll', {scrollKey}), clock = part('clock', {since: 'start'});
details.open = false; scroll.scrollTop = 123; clock.textContent = ' · 2:34';
old.parts = [details, scroll, clock]; old._src = old.outerHTML; stable._src = stable.outerHTML;
p.appendChild(old); p.appendChild(stable);
const next = turn('live', 'new'); next.parts = [part('details', {key: 'live'}), part('scroll', {scrollKey}), part('clock', {since: 'start'})];
next.parts[0].open = true; parsed = [turn('a1', 'same'), next]; morph(p, 'new');
assert.equal(next.parts[1].scrollTop, 123); assert.equal(next.parts[0].open, false);
assert.equal(p.children[0], stable); assert.equal(p.children[1], next);
assert.equal(next.parts[2].textContent, ' · 2:34');
// Count child-list scans on a synthetic long conversation; no production data is read.
const big = panel(); for (let i = 0; i < 1000; i++) {const t = turn('a' + i, 'same'); t._src = t.outerHTML; big.appendChild(t);}
parsed = big.nodes.map(n => turn(n.dataset.k, 'same')); childReads = 0; morph(big, 'unchanged');
assert.ok(childReads < 10, `child-list scans: ${childReads}`);
''')

    def test_w7_a_sending_copy_goes_once_its_turn_is_in_the_feed(self):
        """W7: a poll that landed between the server saving the turn and the send returning brought the turn while the
        copy was not "done" yet: kept, then every later refresh was a 304 — a "sending…" duplicate for good."""
        self.run_js(r'''
const p = panel(), mine = turn('u0', 'hi'), copy = new Node(null, 'turn me sending');
copy.dataset.mid = 'm-1'; mine._src = mine.outerHTML; p.appendChild(mine); p.appendChild(copy);
const other = new Node(null, 'turn me sending'); other.dataset.mid = 'm-2'; p.appendChild(other);
const saved = turn('u1', 'hello'); saved.dataset.mid = 'm-1';
parsed = [turn('u0', 'hi'), saved]; morph(p, 'with its turn');
assert.deepEqual(p.children.map(n => n.dataset.k || n.dataset.mid), ['u0', 'u1', 'm-2']);   // its own copy only
''')

    def test_w12_a_poll_inside_a_refreshed_part_starts_polling(self):
        """W12: the running reply's activity is a poll of its own inside the feed's live turn; one that arrives in a
        refresh (a new reply began) has to start, and one gone from the page has to stop."""
        self.run_js(r'''
const p = panel(); let inner;
p.rebuild = () => { inner = part('poll', {poll: '/fragment/chat/wisp/live', every: '1500'}); inner.isConnected = true;
  p.parts = [inner]; };
poll(p); await p._tick();
assert.equal(typeof inner._tick, 'function', 'the poll that came with the refresh runs');
inner.isConnected = false; await inner._tick();               // gone with the next refresh: stops, quietly
''')

    def test_w13_a_selection_in_the_feed_no_longer_stops_its_refresh(self):
        """W13: text left selected in the feed made busyIn() true, and the feed stopped refreshing for good, though the
        keyed morph can leave the selected message as it is and refresh the rest."""
        self.run_js(r'''
const p = panel(); p.dataset.keyed = '1';
const selected = turn('a1', 'old'), text = part('text', {}); selected.parts = [text]; p.appendChild(selected);
window.getSelection = () => ({isCollapsed: false, rangeCount: 1, getRangeAt: () => ({commonAncestorContainer: text})});
poll(p); response.body = 'new'; parsed = [turn('a1', 'changed'), turn('a2', 'new')];
await p._tick();
assert.equal(p.children[0], selected, 'the selected message stays as it is');
assert.equal(p.children[1].dataset.k, 'a2', 'the rest is refreshed');
assert.equal(p.dataset.last, undefined, 'and the next refresh brings it, once the selection lets go');
window.getSelection = () => null; parsed = [turn('a1', 'changed'), turn('a2', 'new')];
await p._tick();
assert.notEqual(p.children[0], selected); assert.equal(p.dataset.last, 'new');
''')

    def test_pinned_card_stays_open_during_a_feed_refresh(self):
        self.run_js(r'''
const feed = panel(), chat = new Node(), slot = new Node();
feed.chat = chat; feed.dataset.keyed = '1'; feed.dataset.follow = '1';
slot.setAttribute('data-card-slot', ''); chat.appendChild(slot); chat.appendChild(feed);
let wide = true;
window.matchMedia = () => ({matches: wide});
function fragment(rev, extra = false) {
  const pins = new Node(), row = new Node('pinned-chips', 'pinned-card-chips', rev);
  pins.setAttribute('data-card-slot', '');
  row.dataset.cardChat = 'web-example';
  pins.appendChild(row);
  function card(id) {
    const chip = new Node(), dot = new Node(null, 'card-dot');
    Object.assign(chip.dataset, {cardChip: id, cardRev: rev});
    chip.appendChild(dot); row.appendChild(chip);
    const card = new Node(id, 'pinned-card', rev);
    Object.assign(card.dataset, {cardId: id, cardRev: rev}); card.hidden = true;
    const body = part('scroll', {scrollKey:'card-body'}), selected = part('text', {}), control = part('control', {focus: 'reply-' + id});
    body.scrollLeft = 0; card.parts = [body, selected, control];
    pins.appendChild(card);
    return {card, body, selected, control, dot};
  }
  const main = card('first'), other = extra ? card('second') : null;
  parsed = [pins, turn('a1', rev)];
  return {main, other};
}
poll(feed);
const original = fragment('1').main;
await feed._tick();
assert.equal(original.card.hidden, false);
original.body.scrollTop = 90; original.body.scrollLeft = 12;
document.activeElement = original.control;
window.getSelection = () => ({isCollapsed: false, rangeCount: 1,
  getRangeAt: () => ({commonAncestorContainer: original.selected})});
response.body = 'new card and edit';
const {other} = fragment('2', true);
await feed._tick();
assert.equal(feed.children[0].version, '2');
assert.equal(slot.children[1], original.card);
assert.equal(original.card.hidden, false);
assert.equal(original.body.scrollTop, 90);
assert.equal(document.activeElement, original.control);
assert.equal(other.card.hidden, true);
assert.equal(other.dot.hidden, false);
assert.equal(feed.dataset.last, undefined);
window.getSelection = () => null;
const {main} = fragment('2', true);
await feed._tick();
assert.equal(slot.children[1], main.card);
assert.equal(main.card.hidden, false);
assert.equal(main.body.scrollTop, 90);
assert.equal(main.body.scrollLeft, 12);
assert.equal(document.activeElement, main.control);
assert.equal(slot.children[0].children[0].children[0].hidden, true);
// The browser restores the open card even on a narrow window.
const restored = new Node(); restored.setAttribute('data-card-slot', '');
slot.remove(); chat.insertBefore(restored, feed);
wide = false;
response.body = 'new page';
const again = fragment('2', true);
await feed._tick();
assert.equal(again.main.card.hidden, false);
assert.equal(again.other.card.hidden, true);
// A different chat opens folded on a narrow window.
response.body = 'different chat';
const newChat = fragment('1').main;
parsed[0].children[0].dataset.cardChat = 'web-other';
parsed[0].children[0].dataset.k = 'pinned-chips-other';
newChat.card.dataset.k = 'other-first';
await feed._tick();
assert.equal(newChat.card.hidden, true);
assert.equal(newChat.dot.hidden, false);
''')

    def test_the_live_activity_keeps_its_place_and_follows_its_end(self):
        """Grok review of 8735c62 (S2): the reply's activity, polled on its own, came back without a data-k, so morph
        replaced it whole each second and its log jumped to the top. Keyed, it keeps a reader who scrolled up where
        they are, and one at the end follows the new lines."""
        from supervisor import web_views
        chat = {"state": "replying", "reply": {"activity": ["one", "two"]}}
        html = str(web_views.live_activity(chat))
        self.assertRegex(html, r'^<details class="activity" data-k="[^"]+" data-key="live"')
        self.run_js(r'''
const p = panel(); p.dataset.keyed = '1';
function act(version, top, height) { const n = new Node('act', 'activity', version);
  const box = part('scroll', {scrollKey: 'live'}); box.scrollTop = top; box.clientHeight = 100; box.scrollHeight = height;
  n.parts = [box]; return [n, box]; }
const [first, up] = act('v1', 50, 400); first._src = first.outerHTML; p.appendChild(first);
let [next, box] = act('v2', 0, 420); parsed = [next]; morph(p, 'v2');
assert.equal(p.children[0], next); assert.equal(box.scrollTop, 50, 'scrolled up: stays');
box.scrollTop = 320; let [last, end] = act('v3', 0, 460); parsed = [last]; morph(p, 'v3');
assert.equal(end.scrollTop, 460, 'at the end: follows');
''')

    def test_the_end_of_a_reply_keeps_its_activity_and_brings_the_answer_at_once(self):
        """Grok review of 8735c62 (S3): once the reply ended, /live answered nothing while the feed still showed the
        live turn: its activity blanked for up to 1.5 s. It answers the finished reply's activity, marked ended, and
        that asks the feed for the answer at once."""
        from supervisor import web_views
        chat = {"state": "idle", "turns": [{"role": "user", "content": "q"},
                                            {"role": "assistant", "content": "a", "activity": ["one", "two"]}]}
        html = str(web_views.live_activity(chat))
        self.assertIn("<p>two</p>", html)
        self.assertIn("data-ended", html)
        self.assertEqual(str(web_views.live_activity({"state": "idle", "turns": []})), "")
        self.run_js(r'''
const feed = panel(); let asked = 0; feed._tick = () => { asked++; };
const live = panel(); live.feed = feed; let ended = false;
live.rebuild = () => { live.parts = ended ? [part('ended', {ended: ''})] : []; };
live.querySelector = s => s === '[data-ended]' ? live.parts.find(n => n.kind === 'ended') || null : null;
poll(live); response.body = 'running'; await live._tick(); assert.equal(asked, 0);
ended = true; response.body = 'ended'; await live._tick(); assert.equal(asked, 1);
''')

    def test_issue_27_manage_collapse_and_link_focus_survive(self):
        """Reverting #27's rendered Manage key reopens the collapsed menu during a rail refresh."""
        rail = str(web_pages.rail(["wisp"]))
        self.run_js('const railHTML = ' + json.dumps(rail) + r''';
const key = /<details class="manage"[^>]*data-key="([^"]+)"/.exec(railHTML)?.[1];
const p = panel(); let menu, link;
p.rebuild = () => {menu = part('details', {key}); menu.open = true;
  link = part('control', {}); link.href = '/i/wisp/chat'; p.parts = [menu, link];};
p.rebuild(); menu.open = false; link.focus(); poll(p); await p._tick();
assert.equal(p.innerHTML, 'new'); assert.equal(menu.open, false); assert.equal(document.activeElement, link);
''')

    def test_issue_27_save_focus_survives_document_refresh(self):
        """Reverting #27's Edit focus key loses focus when Save refreshes the document panel."""
        html = str(web_views.docs_panel("wisp", [], "note.md", "hello", "sha", set()))
        self.run_js('const docHTML = ' + json.dumps(html) + r''';
const key = /data-edit-doc data-focus="([^"]+)"/.exec(docHTML)?.[1];
const p = panel(); ids.docs = p; let edit;
p.rebuild = () => {edit = part('control', {focus: key}); p.parts = [edit];}; p.rebuild(); poll(p);
const view = new Node();
view.querySelector = s => s === '[data-edit-doc]' ? edit : s === 'textarea.raw' ? {value: ''} : {};
// the editor docSaved reads since #5/#22: the saved revision, the draft note, the box (unchanged during Save)
const fields = {'input[name=sha]': {value: 'old'}, '[data-doc-draft]': {textContent: ''},
  'textarea': {value: 'hello'}, 'input[name=path]': {value: 'note.md'}};
const form = {closest: () => view, dataset: {post: '/docs/wisp/save'}, querySelector: s => fields[s] || {}};
// Wait for the actual poll started by Save.
const tick = p._tick; let refreshed; p._tick = () => refreshed = tick();
docSaved(form, null, 'hello', 'new-sha'); await refreshed;
assert.equal(p.innerHTML, 'new'); assert.equal(document.activeElement, edit); assert.notEqual(document.activeElement, document.body);
''')

    def test_issue_27_images_follow_only_while_at_bottom(self):
        """Reverting #27 leaves the latest message out of view after a late image load."""
        self.run_js(r'''
const p = panel(), box = new Node(), img = new Node();
p.box = box; p.dataset.follow = '1'; img.tag = 'img'; img.feed = p;
box.scrollBox = true; box.clientHeight = 300; box.scrollHeight = 1000;
box.querySelector = () => p;
toBottom(p); box.scrollHeight = 1200;
for (const f of handlers.load || []) f({target: img}); assert.equal(box.scrollTop, 1200);
for (const f of handlers.wheel || []) f({target: {closest: () => box}});   // the reader scrolls up (I8: only that stops it)
box.scrollTop = 100;
for (const f of handlers.scroll || []) f({target: box});
box.scrollHeight = 1400;
for (const f of handlers.load || []) f({target: img}); assert.equal(box.scrollTop, 100);
''')

    def test_issue_27_both_thumbnail_sources_reserve_dimensions(self):
        """Reverting #27 removes the space reserved before chat and sent-message images load."""
        from html.parser import HTMLParser

        class Images(HTMLParser):
            def __init__(self):
                super().__init__()
                self.images = []

            def handle_starttag(self, tag, attrs):
                if tag == "img":
                    self.images.append(dict(attrs))

        chat = {"id": "c1", "state": "idle", "turns": [
            {"role": "user", "content": "photo", "ts": "2026-10-20T10:00", "attachments": [{"name": "a.png"}]}]}
        parser = Images()
        parser.feed(str(web_views.chat_feed("wisp", chat, [
            {"file": "f", "ts": "2026-10-20T10:01", "text": "photo", "attachments": [{"name": "b.png"}]}])))
        self.assertEqual([(i.get("width"), i.get("height")) for i in parser.images], [("192", "144"), ("192", "144")])


if __name__ == "__main__":
    unittest.main()

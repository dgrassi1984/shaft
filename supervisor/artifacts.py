"""An instance's artifacts: interactive HTML pages it writes under notes/artifacts/<slug>/ and keeps up to date, shown
to the operator in the web UI and the apps (docs/web-and-api.md, "Artifacts"). Stdlib only.

An artifact is a folder: index.html (the page: layout, script, style), an optional data.json (what it shows), and
optional .js and .css files beside them. A page of text alone can be an index.md instead, drawn here with a plain
style (`_text_page`); index.html, when there is one, is what shows. The instance writes them with write_file, the
supervisor only when a pinned card becomes one (`create`, pinned_cards.to_artifact), and
a scheduled plugin job can keep data.json current without a cycle (`"publishes": {"notes/artifacts/<slug>/data.json":
"data.json"}`, supervisor/jobs.py).

The operator can delete a page or deck. Deletion removes the folder from the listing in one rename and leaves an
instance notice in deck_history.

The page is untrusted code: an instance wrote it, perhaps from what it read on the web. So it never runs with
anything of the operator's. `assemble` makes one self-contained document of it — each `<script src="x.js">` and
`<link rel="stylesheet" href="x.css">` naming a file beside it inlined, data.json inlined as `window.SHAFT_DATA` — and
puts a Content-Security-Policy first in its <head> that lets it load nothing: no network, no forms, no frames, data:
and blob: images only. The web UI serves it with the same policy as a header plus `sandbox allow-scripts
allow-downloads` (PAGE_SANDBOX: a download link saves a file on a click), in a sandboxed frame: its origin is
opaque, so it reaches no cookie, no storage and no page of the web UI. The apps show it in a web view with no persistent storage, nothing it may load, one handler that only takes a selection report
(SELECTION_JS) and a null origin (the HTML is
loaded as a string, never from the server's address with the app's bearer). A page that names a file it does not have,
or anything on the network, is told so in `problems`: a dashboard that silently loses its chart library is a bug.

A page can keep what the operator does in it (a ticked box, a filter) with `SHAFT.state` (STATE_JS, put in every page
before its own scripts): `await SHAFT.state.set(key, value)`, `await SHAFT.state.get(key)` (or `get()` for all of it),
`await SHAFT.state.remove(key)`. The page names no artifact and reaches nothing itself: it asks the web UI's frame parent
or the app's one reply handler (shaftState), which knows which artifact it shows and asks the supervisor (`state`,
`set_state`). One JSON object per artifact, in its folder as state.json, read and written by the supervisor alone on the
page's behalf (STATE limits) and by the instance with its own file tools; it is not part of the page, so it changes
neither the version nor the time the artifact last changed. Every device sees the same state: nothing is kept in the
page.

A page can publish an iPhone widget summary with `await SHAFT.widget(summary)`. The reserved state key
`shaft.widget` writes or removes widget.json and leaves state.json alone. The instance can write widget.json with
its file tools. It has optional text and task items. The `views` key is reserved. The file is outside the page's
version and time. Without one, or when the page changed after it, the widget's server reads what the page shows
(`widget`, page_draw.py).

A page can propose a message to the instance with `await SHAFT.propose(text)` (PROPOSE_JS), from a button. It never
sends: the host shows the exact text in a sheet of its own, outside the page, and only the operator's Send delivers it
(page_message.py). The answer is true when he sent it, false when he closed the sheet.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import stat as stat_mod
import threading
import time
import unicodedata
import weakref
from collections import OrderedDict
from pathlib import Path

from . import display_names, order, wordfile
from .core import TooBig, UnsafePath, dir_beneath, instance_root, open_beneath, read_beneath

DIR = "notes/artifacts"
PAGE = "index.html"
TEXT = "index.md"                         # a Markdown page, when there is no index.html
DATA = "data.json"
STATE = "state.json"                      # what the page saved with SHAFT.state (never part of the page: `_files`)
WIDGET = "widget.json"
WIDGET_KEY = "shaft.widget"
MAX_WIDGET = 64 * 1024
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")                     # one folder name: what the URL carries
ASSET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.(js|css)$")    # a file beside index.html it may name
MAX_PAGE = 4 * 1024 * 1024                # index.html or index.md
MAX_DATA = 1024 * 1024                    # data.json (a job publishes at most jobs.MAX_FILE_BYTES of it)
MAX_ASSET = 8 * 1024 * 1024               # each .js or .css
MAX_TOTAL = 32 * 1024 * 1024              # the assembled document
MAX_ASSETS = 16
MAX_ARTIFACTS = 100                       # listed, the last changed first
TITLE_MAX = 120
MAX_STATE = 256 * 1024                    # state.json, as written
MAX_STATE_KEYS = 256
STATE_KEY_MAX = 128                       # code points

# The policy the document carries (in a <meta>, the apps' only way to give it one) and the web UI's header adds to.
POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
          "font-src data:; media-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'; "
          "object-src 'none'; frame-src 'none'; worker-src 'none'; manifest-src 'none'")
# The header: `sandbox` (an opaque origin even when opened on its own) and who may frame it, which a <meta> cannot say.
# allow-downloads lets a download link (`<a download href="data:…">`, an Excel export) save a file when the operator
# clicks it. Such a link may also name a web address, which the browser then fetches: no more than the frame could
# already show by following a link, and the page itself still loads and sends nothing (the apps take data: and blob:
# links alone).
PAGE_SANDBOX = "allow-scripts allow-downloads"
HEADER_POLICY = f"sandbox {PAGE_SANDBOX}; frame-ancestors 'self'; {POLICY}"
# A Markdown page holds no script of the instance's (web_md escapes all it is given), so its links may open a tab: only
# a tap follows one. The header says it by what is served, so an index.html written meanwhile never gets it.
TEXT_SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox"
TEXT_HEADER_POLICY = f"sandbox {TEXT_SANDBOX}; frame-ancestors 'self'; {POLICY}"
TEXT_CSS = (
    ":root{color-scheme:light dark}"
    "body{margin:0 auto;padding:1.25rem;max-width:46rem;font:1rem/1.6 -apple-system,system-ui,sans-serif;"
    "overflow-wrap:break-word;color:#1d1d1b;background:#fff}"
    "h2,h3,h4,h5,h6{line-height:1.25;margin:1.5em 0 .5em}h2{font-size:1.6rem}h3{font-size:1.3rem}h4{font-size:1.1rem}"
    "h5,h6{font-size:1rem}.md>:first-child{margin-top:0}a{color:#0b62c4}"
    ".tablewrap{overflow-x:auto;margin:1em 0}table{border-collapse:collapse;width:auto;max-width:100%}"
    "th,td{text-align:left;vertical-align:top;padding:.45rem .7rem;border-bottom:1px solid #8884;min-width:2.5rem}"
    "td a,th a,td code,th code{overflow-wrap:anywhere}"      # a path breaks, so the words beside it stay whole
    "@media (max-width:30rem){th,td{padding:.35rem .4rem;min-width:3.5rem;overflow-wrap:anywhere}}"
    ".al-c{text-align:center}.al-r{text-align:right}"
    "code,pre{font-family:ui-monospace,Menlo,monospace;font-size:.9em;background:#8882;border-radius:4px}"
    "code{padding:.1em .3em}pre{padding:.8em;overflow-x:auto}pre code{padding:0;background:none}"
    "blockquote{margin:1em 0;padding-left:1em;border-left:3px solid #8886}hr{border:0;border-top:1px solid #8884}"
    ".md sup.fnref{font-size:.75em;line-height:0;vertical-align:baseline;position:relative;top:-.45em}"
    ".md .footnotes{font-size:.9em}.md .fnback{margin-inline-start:.4em}"
    ".md .footnotes li:target,.md .fnref a:target{background:#8882}"
    "li.task-item{list-style:none;margin-left:-1.2em}"
    "@media screen and (prefers-color-scheme:dark){body{color:#ececea;background:#1c1c1b}a{color:#7ab4ff}}"
    "@media print{body{max-width:none;padding:0}.tablewrap{overflow:visible}}")

PRINT_CSS = (
    "@media print{"
    "*,*::before,*::after{-webkit-print-color-adjust:exact;print-color-adjust:exact}"
    "html,body,[data-shaft-print]{height:auto!important;max-height:none!important;overflow:visible!important}"
    "[data-shaft-print-block]{display:block!important}"
    '[data-shaft-print-block][style*="--shaft-print-gap"]>*+*{margin-top:var(--shaft-print-gap)}'
    "img,svg,canvas,video{max-width:100%}"
    ":where(img:not([height]),canvas){height:auto}"
    "tr,img,svg,canvas,figure,blockquote{break-inside:avoid}"
    "thead{display:table-header-group}"
    "h1,h2,h3,h4,h5,h6{break-after:avoid}"
    "pre{white-space:pre-wrap}"
    "}")

_SCRIPT_SRC = (r"<script\b(?P<attrs>[^>]*?)\bsrc\s*=\s*(?P<q>[\"']?)(?P<src>[^\"'\s>]+)(?P=q)(?P<rest>[^>]*)>"
               r"\s*</script\s*>")
_STYLE_LINK = r"<link\b(?P<lattrs>[^>]*)>"
# One pass over the page as written: an inlined file's text is never read again as HTML
_NAMED = re.compile(f"{_SCRIPT_SRC}|{_STYLE_LINK}", re.I)
_MEDIA = re.compile(r"\bmedia\s*=\s*(?P<q>[\"'])(?P<media>[^\"']*)(?P=q)", re.I)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_ELEMENT_SRC = re.compile(r"<(?:img|audio|video|source|track|iframe|embed|input|object)\b[^>]*?\b(?:src|data)\s*=\s*"
                          r"[\"']?(?P<src>[^\"'\s>]+)", re.I)
# url(…) as CSS says it, never the end of a script's name: URL.createObjectURL(new Blob(…)) loads nothing
_CSS_URL = re.compile(r"(?<![\w$.])url\(\s*[\"']?(?P<src>[^\"')\s]+)", re.I)
_HREF = re.compile(r"\bhref\s*=\s*(?P<q>[\"']?)(?P<href>[^\"'\s>]+)(?P=q)", re.I)
_STYLESHEET = re.compile(r"\brel\s*=\s*[\"']?stylesheet\b", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.I | re.S)
_DOCTYPE = re.compile(r"(?:\ufeff|\s)*<!doctype[^>]*>", re.I)


class Refused(Exception):
    pass


class Missing(Refused):
    pass


class Invalid(Refused):
    """What the page asked to keep cannot be kept (a bad key, too much): its fault, not the artifact's."""


# The supervisor's own script in every assembled page, before the page's: it tells the page around it what the operator
# selected (the text, at most 2000 characters, and up to 32 before and after it), so a comment can be on that text
# (doc_comments, as a document's). It sends nothing else and receives nothing: to the web UI's frame parent by
# postMessage (an opaque origin can only post, never read the parent), to the apps by the one script handler they add
# for it. The page can send the same message itself; the parent checks only its shape, so the worst it can do is
# propose a quote the operator sees in the comment before sending it.
SELECTION_JS = (
    "(function(){var t=null,last='';"
    # code points, never UTF-16 halves: a cut emoji is not text the server can keep (doc_comments._anchor)
    "function cp(s,a,b){return Array.from(s).slice(a,b).join('');}"
    "function around(r,before){var b=document.body,x=document.createRange();try{if(before){x.setStart(b,0);"
    "x.setEnd(r.startContainer,r.startOffset);return cp(String(x),-32);}"
    "x.setStart(r.endContainer,r.endOffset);x.setEnd(b,b.childNodes.length);return cp(String(x),0,32);}"
    "catch(e){return '';}}"
    # where the selection ends, in the visible viewport's points (x, y, w, h): the apps float 💬 Comment under it
    "function end(r){try{var l=r.getClientRects(),e=l.length?l[l.length-1]:r.getBoundingClientRect(),"
    "v=window.visualViewport,s=v?v.scale:1,ox=v?v.offsetLeft:0,oy=v?v.offsetTop:0;"
    "return [Math.round((e.left-ox)*s),Math.round((e.top-oy)*s),Math.round(e.width*s),Math.round(e.height*s)];}"
    "catch(e){return null;}}"
    "function send(){t=null;var g=window.getSelection&&getSelection(),m={shaft:'selection',exact:'',prefix:'',suffix:''};"
    "if(g&&g.rangeCount&&!g.isCollapsed&&document.body){var r=g.getRangeAt(0);m.exact=cp(String(g).trim(),0,2000);"
    "if(m.exact){m.prefix=around(r,true);m.suffix=around(r,false);m.rect=end(r);"
    # where it is in the text PLACES_JS reads, so that the comment can be followed when the page changes
    "try{var p=window.shaftPlaces&&shaftPlaces.anchor(r,m.exact);"
    "if(p){m.prefix=p.prefix;m.suffix=p.suffix;m.start=p.start;m.times=p.times;}}"
    "catch(e){}}}"
    "var k=JSON.stringify(m);if(k===last)return;last=k;"
    "try{if(window.parent!==window)window.parent.postMessage(m,'*');}catch(e){}"
    "try{var h=window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.shaftSelection;"
    "if(h)h.postMessage(m);}catch(e){}}"
    "function soon(d){if(t)clearTimeout(t);t=setTimeout(send,d);}"
    "document.addEventListener('selectionchange',function(){soon(250);});"
    # a scroll or a zoom moves the selection on screen: told again, sooner, while there is one
    "function moved(){if(last.indexOf('\"rect\"')>=0)soon(60);}"
    "window.addEventListener('scroll',moved,{capture:true,passive:true});window.addEventListener('resize',moved);"
    "if(window.visualViewport){visualViewport.addEventListener('scroll',moved);visualViewport.addEventListener('resize',moved);}"
    "})();")


# The supervisor's own script in every assembled page (not a deck), for the comments on its text. `read` gives the text
# the page shows now, with what each line is ([offset, kind], as web_md.anchor_text), which the app sends back so that a
# comment is followed when the page changes (page_places): much of a page is text only once its scripts have drawn it.
# `anchor` says where a selection is in that text, `there` whether any of some passages is in it, `show` marks the comments' places, `reveal` goes to one. Text of a
# closed tab counts too: whether it is on show is not a change. It sends nothing by itself. Offsets are UTF-16.
PLACES_JS = r"""(() => {
    const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'TEXTAREA', 'SELECT', 'TITLE', 'DESC', 'METADATA']);
    const BLOCK = new Set(('P DIV SECTION ARTICLE HEADER FOOTER MAIN NAV ASIDE UL OL LI DL DT DD H1 H2 H3 H4 H5 H6 PRE TR ' +
        'BLOCKQUOTE BR FIGURE FIGCAPTION TABLE CAPTION DETAILS SUMMARY HR FORM FIELDSET LEGEND BUTTON TEXT').split(' '));
    const CELLS = new Set(['TD', 'TH', 'THEAD', 'TBODY', 'TFOOT', 'BODY']);
    const LINES = /^(block|flex|grid|flow-root|list-item)$/;
    const MAX = 400000;                 // a request holds a megabyte
    const white = c => c === ' ' || c === '\n' || c === '\t' || c === '\r' || c === '\f';

    function walk() {
        const out = [], spans = [], marks = [];
        let size = 0, depth = 0, space = true, table = false, cell = false;
        const add = value => { out.push(value); size += value.length; };
        const line = kind => { marks.push([size, kind]); add('\n'); space = true; };
        function visit(node, pre) {
            if (node.nodeType === 3) {
                const span = {node, start: size, space, pre};
                let value = pre ? node.data : node.data.replace(/[ \t\n\r\f]+/g, ' ');
                if (!pre && space && value[0] === ' ') value = value.slice(1);
                if (!value) return;
                add(value);
                space = white(value[value.length - 1]);
                span.end = size;
                spans.push(span);
                return;
            }
            const tag = node.nodeType === 1 ? node.tagName.toUpperCase() : '';
            if (!tag || SKIP.has(tag)) return;
            // A span the page draws as a line of its own ends a word, as it does in the selection's text
            const block = BLOCK.has(tag) || (!CELLS.has(tag) && LINES.test(getComputedStyle(node).display)), list = tag === 'UL' || tag === 'OL';
            if (list) depth++;
            if (block) line(/^H[1-6]$/.test(tag) ? tag.toLowerCase() : tag === 'LI' ? 'li' + Math.max(1, depth)
                : tag === 'TR' ? (table ? 'table' : 'tr') : 'p');
            if (tag === 'TABLE' || tag === 'TR') { table = tag === 'TABLE'; cell = false; }
            if (tag === 'TD' || tag === 'TH') {
                if (cell) add('\t');
                cell = space = true;
            }
            for (const child of node.childNodes) visit(child, pre || tag === 'PRE');
            if (list) depth--;
            if (block && tag !== 'BR' && tag !== 'HR' && tag !== 'TR') line('p');
        }
        if (document.body) visit(document.body, false);
        return {text: out.join(''), spans, marks};
    }

    // A place in the text to one in its node, and back: runs of white space are one there
    function rawAt(span, k) {
        if (span.pre) return k;
        let n = 0, space = span.space;
        for (let i = 0; i < span.node.data.length; i++) {
            const w = white(span.node.data[i]);
            if (w && space) continue;
            if (n === k) return i;
            n++;
            space = w;
        }
        return span.node.data.length;
    }
    function shownAt(span, offset) {
        if (span.pre) return span.start + offset;
        let n = 0, space = span.space;
        for (let i = 0; i < offset; i++) {
            const w = white(span.node.data[i]);
            if (!(w && space)) n++;
            space = w;
        }
        return span.start + n;
    }
    function offsetOf(page, node, offset, end) {
        const own = page.spans.find(s => s.node === node);
        if (own) return shownAt(own, offset);
        const at = document.createRange();
        at.setStart(node, offset);
        at.collapse(true);
        if (end) {
            const last = page.spans.filter(s => at.comparePoint(s.node, s.node.length) <= 0).pop();
            return last ? last.end : 0;
        }
        const first = page.spans.find(s => at.comparePoint(s.node, 0) >= 0);
        return first ? first.start : page.text.length;
    }
    // `exact`: the selection's words as they are sent, cut when there are too many. `times`: how often they are there with
    // the same text around them, counted as page_places._passages does
    function anchor(range, exact) {
        const page = walk();
        let start = offsetOf(page, range.startContainer, range.startOffset, false);
        let end = offsetOf(page, range.endContainer, range.endOffset, true);
        while (start < end && /\s/.test(page.text[start])) start++;
        while (end > start && /\s/.test(page.text[end - 1])) end--;
        if (end <= start) return null;
        const letters = exact.replace(/\s/g, '').length;
        for (let i = start, n = 0; i < end; i++) if (!/\s/.test(page.text[i]) && ++n === letters) end = i + 1;
        const prefix = Array.from(page.text.slice(Math.max(0, start - 64), start)).slice(-32).join('');
        const suffix = Array.from(page.text.slice(end, end + 64)).slice(0, 32).join('');
        return {start, prefix, suffix, times: count(page, prefix + page.text.slice(start, end) + suffix)};
    }
    const plain = text => text.replace(/\s+/g, ' ').toLowerCase();
    function count(page, passage) {
        const text = plain(page.text), wanted = plain(passage);
        let n = 0;
        for (let at = text.indexOf(wanted); at >= 0 && n < 5000; at = text.indexOf(wanted, at + 1)) n++;
        return n;
    }
    const there = list => {
        const page = walk();
        return list.some(p => count(page, (p.prefix || '') + p.exact + (p.suffix || '')) > 0);
    };
    function read() {
        const page = walk();
        return page.text.length > MAX ? null : {text: page.text, marks: page.marks};
    }

    function locate(page, place) {
        const {exact, start} = place, prefix = place.prefix || '', suffix = place.suffix || '';
        if (!exact) return null;
        // With one of several equal passages gone since the place was told, another is not taken for it
        const were = told.get(start + exact);
        if (!place.loose && were > 1 && count(page, prefix + exact + suffix) !== were) return null;
        const fits = at => page.text.startsWith(exact, at) && page.text.slice(0, at).endsWith(prefix)
            && page.text.startsWith(suffix, at + exact.length);
        if (fits(start)) return [start, start + exact.length];
        const all = [];
        for (let at = page.text.indexOf(exact); at >= 0 && all.length < 5000; at = page.text.indexOf(exact, at + 1)) all.push(at);
        const near = all.filter(at => page.text.slice(Math.max(0, at - prefix.length), at) === prefix
            && page.text.startsWith(suffix, at + exact.length));
        const at = near.length === 1 ? near[0] : place.loose && (near.length ? near : all)
            .reduce((a, b) => a === null || Math.abs(b - start) < Math.abs(a - start) ? b : a, null);
        return typeof at === 'number' ? [at, at + exact.length] : null;
    }
    function ranges(page, [start, end]) {
        return page.spans.filter(s => s.start < end && s.end > start).map(s => {
            const r = document.createRange();
            r.setStart(s.node, rawAt(s, Math.max(0, start - s.start)));
            r.setEnd(s.node, end >= s.end ? s.node.length : rawAt(s, end - s.start - 1) + 1);
            return r;
        });
    }

    const drawn = () => typeof Highlight === 'function' && window.CSS && CSS.highlights;
    let places = [], told = new Map(), watch = null, waiting = 0, flashing = 0, cost = 0;
    function style() {
        if (document.getElementById('shaft-places')) return;
        const el = document.createElement('style');
        el.id = 'shaft-places';
        el.textContent = '@media screen{::highlight(shaft-comment){background-color:rgba(255,190,0,.3)}' +
            '::highlight(shaft-comment-near){text-decoration:underline dotted rgb(200,130,0);text-decoration-thickness:2px}' +
            '::highlight(shaft-comment-active){background-color:rgba(255,170,0,.6)}}';
        document.head.append(el);
    }
    function paint() {
        waiting = 0;
        if (!drawn()) return;
        const began = performance.now(), page = places.length ? walk() : null, sure = [], near = [];
        for (const place of places) {
            const at = locate(page, place);
            if (at) (place.loose ? near : sure).push(...ranges(page, at));
        }
        CSS.highlights.set('shaft-comment', new Highlight(...sure));
        CSS.highlights.set('shaft-comment-near', new Highlight(...near));
        cost = performance.now() - began;
    }
    function show(list) {
        places = list;
        const page = places.length ? walk() : null;
        told = new Map(places.map(p => [p.start + p.exact, count(page, (p.prefix || '') + p.exact + (p.suffix || ''))]));
        if (places.length) style();
        if (places.length && !watch && document.body) {           // a page that draws itself again loses its marks
            watch = new MutationObserver(() => {
                // not put off by the next change, for a page that never stops; and at most a twentieth of the time
                waiting = waiting || setTimeout(paint, Math.max(300, cost * 20));
            });
            watch.observe(document.body, {childList: true, characterData: true, subtree: true});
        } else if (!places.length && watch) {
            watch.disconnect();
            watch = null;
        }
        paint();
    }
    function reveal(place) {
        const page = walk(), at = locate(page, place), found = at ? ranges(page, at) : [];
        if (!found.length) return false;
        let el = found[0].startContainer.parentElement;
        for (let up = el; up; up = up.parentElement) if (up.tagName === 'DETAILS') up.open = true;
        while (el && !el.getClientRects().length) el = el.parentElement;       // in a closed tab: the nearest thing on show
        (el || document.body).scrollIntoView({block: 'center', inline: 'nearest'});
        if (drawn() && !place.loose) {                  // approximate: gone to, not pointed at
            style();
            CSS.highlights.set('shaft-comment-active', new Highlight(...found));
            clearTimeout(flashing);
            flashing = setTimeout(() => CSS.highlights.delete('shaft-comment-active'), 1800);
        }
        return true;
    }
    // The app calls it by this name: a page's own script cannot put another in its place
    Object.defineProperty(window, 'shaftPlaces', {value: Object.freeze({read, anchor, there, show, reveal})});
})();"""


# SHAFT.state, in every assembled page before the page's own scripts. The page names no artifact: what it asks goes to
# the web UI's frame parent ({shaft: 'state', id, op, key, json}, answered {shaft: 'state-reply', id, json | error}) or
# to the apps' one reply handler (shaftState: {json} or a refusal), and the host that shows the page adds which artifact
# it is. Values go as JSON text both ways, so no host converts them; every get asks again, so a change made on another
# device is what it answers.
STATE_JS = (
    "(function(){var seq=0,wait={};"
    "function ask(m){var h=window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.shaftState;"
    "if(h)return Promise.resolve(h.postMessage(m)).then(function(r){"
    "if(r&&typeof r.error==='string')throw new Error(r.error);return r&&r.json;});"
    "if(window.parent===window)return Promise.reject(new Error('SHAFT.state works only in a page SHAFT shows'));"
    "return new Promise(function(ok,no){var id=++seq;m.id=id;wait[id]=[ok,no];window.parent.postMessage(m,'*');});}"
    "window.addEventListener('message',function(ev){var d=ev.data;"
    "if(ev.source!==window.parent||!d||d.shaft!=='state-reply')return;var w=wait[d.id];if(!w)return;delete wait[d.id];"
    "if(typeof d.error==='string')w[1](new Error(d.error));else w[0](d.json);});"
    "function all(t){var s=typeof t==='string'?JSON.parse(t):null;return s&&typeof s==='object'?s:{};}"
    "function key(k){if(typeof k!=='string'||!k)throw new TypeError('SHAFT.state: a key is a non-empty string');return k;}"
    "var state=Object.freeze({"
    "get:function(k){if(k===undefined)return ask({shaft:'state',op:'get'}).then(all);"
    "try{key(k);}catch(e){return Promise.reject(e);}"
    "return ask({shaft:'state',op:'get'}).then(function(t){var s=all(t);"
    "return Object.prototype.hasOwnProperty.call(s,k)?s[k]:null;});},"
    "set:function(k,v){var j;try{key(k);"
    "if(v===undefined)throw new TypeError('SHAFT.state.set: give a value (remove deletes a key)');"
    "j=JSON.stringify(v);}catch(e){return Promise.reject(e);}"
    "return ask({shaft:'state',op:'set',key:k,json:j}).then(function(){});},"
    "remove:function(k){try{key(k);}catch(e){return Promise.reject(e);}"
    "return ask({shaft:'state',op:'remove',key:k}).then(function(){});}});"
    "var S=window.SHAFT&&typeof window.SHAFT==='object'?window.SHAFT:{};"
    "try{Object.defineProperty(S,'state',{value:state,enumerable:true});}catch(e){}"
    f"try{{Object.defineProperty(S,'widget',{{value:function(summary){{return state.set('{WIDGET_KEY}',summary);}},"
    "enumerable:true});}catch(e){}window.SHAFT=S;"
    "})();")

# SHAFT.propose: asks the app's reply handler (shaftPropose: {sent}) or the web UI's frame parent ({shaft: 'propose', id,
# text}, answered {shaft: 'propose-reply', id, sent | error}). The host checks everything: the page cannot be trusted to.
PROPOSE_JS = (
    "(function(){var seq=0,wait={};"
    "window.addEventListener('message',function(ev){var d=ev.data;"
    "if(ev.source!==window.parent||!d||d.shaft!=='propose-reply')return;var w=wait[d.id];if(!w)return;delete wait[d.id];"
    "if(typeof d.error==='string')w[1](new Error(d.error));else w[0](d.sent===true);});"
    "function propose(text){"
    "if(typeof text!=='string'||!text.trim())return Promise.reject(new TypeError('SHAFT.propose: give the message as text'));"
    "var hs=window.webkit&&window.webkit.messageHandlers,h=hs&&hs.shaftPropose;"
    "if(h)return Promise.resolve(h.postMessage({shaft:'propose',text:text})).then(function(r){return !!r&&r.sent===true;});"
    "if(hs||window.parent===window)return Promise.reject(new Error('This version of SHAFT cannot send a message from a page'));"
    "return new Promise(function(ok,no){var id=++seq;wait[id]=[ok,no];"
    "window.parent.postMessage({shaft:'propose',id:id,text:text},'*');});}"
    "var S=window.SHAFT&&typeof window.SHAFT==='object'?window.SHAFT:{};"
    "try{Object.defineProperty(S,'propose',{value:propose,enumerable:true});}catch(e){}window.SHAFT=S;"
    "})();")


PRINT_JS = r"""(() => {
    const mark = 'data-shaft-print', block = 'data-shaft-print-block';
    const scrolls = value => value === 'auto' || value === 'scroll';
    const clips = value => scrolls(value) || value === 'hidden';
    function prepare() {
        for (const el of document.querySelectorAll('[' + mark + ']')) el.removeAttribute(mark);
        for (const el of document.querySelectorAll('*')) {
            const css = getComputedStyle(el);
            const x = el.scrollWidth - el.clientWidth, y = el.scrollHeight - el.clientHeight;
            if (!(scrolls(css.overflowX) && x > 0) && !(scrolls(css.overflowY) && y > 0)) continue;
            el.setAttribute(mark, '');
            const rect = el.getBoundingClientRect();
            const right = rect.left + el.clientLeft + el.scrollWidth;
            const bottom = rect.top + el.clientTop + el.scrollHeight;
            for (let box = el.parentElement; box; box = box.parentElement) {
                const style = getComputedStyle(box), bounds = box.getBoundingClientRect();
                if ((clips(style.overflowX) && right > bounds.left + box.clientLeft + box.clientWidth) ||
                    (clips(style.overflowY) && bottom > bounds.top + box.clientTop + box.clientHeight))
                    box.setAttribute(mark, '');
            }
        }
        // WebKit cuts a line of text in two where a page ends inside a flex or grid box: a tall single column is printed
        // as plain blocks, its gap kept.
        for (const el of document.querySelectorAll('[' + block + ']')) el.removeAttribute(block);
        for (const el of document.querySelectorAll('body, body *')) {
            const css = getComputedStyle(el);
            const column = css.display === 'flex' ? css.flexDirection === 'column' && css.flexWrap === 'nowrap'
                : css.display === 'grid' && !css.gridTemplateColumns.includes(' ');
            if (!column || (el.scrollHeight < 900 && !el.querySelector('[' + mark + ']'))) continue;
            el.setAttribute(block, '');
            if (parseFloat(css.rowGap)) el.style.setProperty('--shaft-print-gap', css.rowGap);
        }
    }
    window.shaftPrint = prepare;

    function snapshot() {
        const root = document.documentElement.cloneNode(true);
        const selector = 'canvas, img, input, textarea, select, option';
        const originals = document.querySelectorAll(selector), copies = root.querySelectorAll(selector);
        for (const [i, el] of originals.entries()) {
            const copy = copies[i];
            if (el instanceof HTMLInputElement) {
                copy.setAttribute('value', el.value);
                copy.toggleAttribute('checked', el.checked);
            } else if (el instanceof HTMLTextAreaElement) {
                copy.textContent = el.value.startsWith('\n') ? '\n' + el.value : el.value;
            } else if (el instanceof HTMLSelectElement) {
                if (!el.multiple && el.selectedIndex === -1) {
                    const blank = document.createElement('option');
                    blank.hidden = blank.defaultSelected = true;
                    copy.prepend(blank);
                }
            } else if (el instanceof HTMLOptionElement) {
                copy.toggleAttribute('selected', el.selected);
            } else if (el instanceof HTMLCanvasElement || (el.currentSrc || el.src)?.startsWith('blob:')) {
                try {
                    let canvas = el;
                    if (el instanceof HTMLImageElement) {
                        canvas = document.createElement('canvas');
                        canvas.width = el.naturalWidth;
                        canvas.height = el.naturalHeight;
                        canvas.getContext('2d').drawImage(el, 0, 0);
                    }
                    const img = document.createElement('img');
                    for (const attr of copy.attributes)
                        if (!attr.name.startsWith('on') && attr.name !== 'src' && attr.name !== 'srcset')
                            img.setAttribute(attr.name, attr.value);
                    if (el === canvas) {
                        img.removeAttribute('width');
                        img.removeAttribute('height');
                    }
                    img.src = canvas.toDataURL();
                    const width = getComputedStyle(el).width;
                    if (width !== 'auto') img.style.width = width;
                    if (copy.parentElement?.localName === 'picture')
                        for (const source of copy.parentElement.querySelectorAll('source')) source.remove();
                    copy.replaceWith(img);
                } catch (e) { /* A canvas or image can be unreadable. Keep its original element. */ }
            }
        }
        for (const sheet of document.adoptedStyleSheets || []) {
            const style = document.createElement('style');
            style.textContent = Array.from(sheet.cssRules, rule => rule.cssText).join('\n').replace(/<\/style/gi, '<\\/style');
            root.querySelector('head').append(style);
        }
        for (const el of root.querySelectorAll('script, meta[http-equiv="content-security-policy" i]')) el.remove();
        return root.outerHTML;
    }

    if (window.parent !== window) window.addEventListener('keydown', ev => {
        if (!ev.isTrusted || ev.key?.toLowerCase() !== 'p' || ev.metaKey === ev.ctrlKey || ev.altKey || ev.shiftKey) return;
        ev.preventDefault();
        window.parent.postMessage({shaft: 'print-key'}, '*');
    }, true);

    window.addEventListener('message', ev => {
        if (window.parent === window || ev.source !== window.parent || ev.data?.shaft !== 'print') return;
        prepare();
        window.parent.postMessage({shaft: 'print', html: snapshot()}, '*');
    });
})();"""

_PRINT_HEAD = f"<style>{PRINT_CSS}</style><script>{PRINT_JS}</script>"


def slug(value: str) -> str:
    value = str(value or "").strip()
    if not SLUG.match(value):
        raise Refused(f"{value!r}: an artifact is a folder under {DIR}/ named with lowercase letters, digits, - and _ "
                      "(at most 64)")
    return value


def _dir_fd(name: str, s: str) -> int:
    """A descriptor for notes/artifacts/<s>/, no link followed on the way (core.open_beneath)."""
    return open_beneath(instance_root(name), Path(DIR, s).parts, os.O_RDONLY | os.O_DIRECTORY)


def _files(fd: int) -> dict[str, os.stat_result]:
    """The plain files in an artifact's folder that make the page. Skip links, folders, hidden files, saved state
    and the widget summary. Return each file's stat by name."""
    out = {}
    with os.scandir(fd) as scan:
        for e in scan:
            if e.name.startswith(".") or e.name in (STATE, WIDGET) or e.is_symlink():
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat_mod.S_ISREG(st.st_mode):
                out[e.name] = st
    return out


def _read(name: str, s: str, file: str, limit: int) -> bytes:
    return read_beneath(instance_root(name), Path(DIR, s, file).parts, limit)


def _kb(n: int) -> str:
    return f"{-(-n // 1024)} KB"


_cache: dict[tuple[str, str], tuple[tuple, dict]] = {}     # (instance, slug) -> (its files' stats, its summary)


# The listing reads the file's digest, never renders it. Pages and rendering refusals share a small LRU
# keyed by file name and content version, including renders before the artifact is created.
WORD_RENDERER_VERSION = b"1"
_word_lock = threading.RLock()
# Locks live only while a render or a waiter holds them.
_word_render_locks = weakref.WeakValueDictionary()
_word_pages: OrderedDict[tuple, tuple[bytes, str]] = OrderedDict()
WORD_CACHE_BYTES = 2 * MAX_TOTAL
WORD_CACHE_COUNT = 8


def _word_files(files: dict) -> list[str]:
    if PAGE in files or TEXT in files:
        return []
    return sorted(f for f in files if f.lower().endswith(".docx") and not f.startswith((".", "~$")))


def _word_version(raw: bytes) -> str:
    return hashlib.sha256(b"word\0" + WORD_RENDERER_VERSION + b"\0" + raw).hexdigest()[:16]


def _word_read(name: str, s: str, file: str) -> bytes:
    try:
        return _read(name, s, file, wordfile.MAX_FILE)
    except (TooBig, UnsafePath, OSError) as e:
        raise Refused(f"{DIR}/{s}/{file} cannot be read ({e})") from None


def _word_problems(words: list[str]) -> list[str]:
    return [f"Several Word files: showing {words[0]} (also present: {', '.join(words[1:])})"] if len(words) > 1 else []


def _word_render(raw: bytes, file: str) -> bytes:
    try:
        body = wordfile.render(raw)
    except wordfile.Refused as e:
        raise Refused(str(e) or "Word file cannot be rendered") from None
    title = Path(file).stem
    head = (f'<meta http-equiv="Content-Security-Policy" content="{POLICY}"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(title)}</title>{_PRINT_HEAD}<style>{wordfile.CSS}</style><script>{PLACES_JS}</script><script>{SELECTION_JS}</script>")
    doc = _insert_head(f"<body>{body}</body>", head).encode("utf-8", errors="replace")
    if len(doc) > MAX_TOTAL:
        raise Refused(f"{file} makes a page of {_kb(len(doc))}: at most {_kb(MAX_TOTAL)}")
    return doc


def _word_remember(key: tuple, doc: bytes, problem: str = "") -> None:
    _word_pages[key] = (doc, problem)
    _word_pages.move_to_end(key)
    while (len(_word_pages) > WORD_CACHE_COUNT or
           sum(len(data) + len(error.encode(errors="replace")) for data, error in _word_pages.values()) > WORD_CACHE_BYTES):
        _word_pages.popitem(last=False)


def _word_cached_render(key: tuple, raw: bytes, file: str) -> bytes:
    # Serialize the same render, while other files and listing readers can proceed.
    with _word_lock:
        lock = _word_render_locks.setdefault(key, threading.Lock())
    with lock:
        with _word_lock:
            cached = _word_pages.get(key)
            if cached is not None:
                _word_pages.move_to_end(key)
        if cached is not None:
            doc, problem = cached
            if problem:
                raise Refused(problem)
            return doc
        try:
            doc = _word_render(raw, file)
        except Refused as e:
            with _word_lock:
                _word_remember(key, b"", str(e))
            raise
        with _word_lock:
            _word_remember(key, doc)
        return doc


def _word_page(name: str, s: str, files: dict) -> tuple[bytes, str, str, list[str]]:
    words = _word_files(files)
    file = words[0]
    raw = _word_read(name, s, file)
    version = _word_version(raw)
    key = (file, version)
    try:
        doc = _word_cached_render(key, raw, file)
    except Refused:
        _word_summary(name, s, files, words)  # keep the reason in the listing even if the preview cache evicts it
        raise
    return doc, Path(file).stem, version, _word_problems(words)


def _word_summary(name: str, s: str, files: dict, words: list[str]) -> dict:
    file = words[0]
    stamp = _stamp(files)
    with _word_lock:
        hit = _cache.get((name, s))
        if hit and hit[0] == stamp and hit[1].get("word") == file:
            out = hit[1]
        else:
            problems = _word_problems(words)
            try:
                version = _word_version(_word_read(name, s, file))
            except Refused as e:
                version = "refused-" + hashlib.sha256(str(stamp).encode()).hexdigest()[:16]
                problems.append(str(e))
            out = {"slug": s, "title": Path(file).stem, "mtime": max(st.st_mtime for st in files.values()),
                   "bytes": files[file].st_size, "version": version, "problems": problems,
                   "kind": "page", "source": file, "word": file}
            _cache[(name, s)] = (stamp, out)
        if cached := _word_pages.get((file, out["version"])):
            _, problem = cached
            if problem and problem not in out["problems"]:
                out = {**out, "problems": out["problems"] + [problem]}
                _cache[(name, s)] = (stamp, out)
        return out


def word_name(name: str, s: str) -> str:
    """The selected Word file name, without reading its contents."""
    from . import deck
    try:
        fd = _dir_fd(name, slug(s))
    except (UnsafePath, OSError):
        raise Missing(f"{DIR}/{s}/ is not there (any more)") from None
    try:
        words = [] if deck.is_deck(fd) else _word_files(_files(fd))
    finally:
        os.close(fd)
    if not words:
        raise Missing(f"{DIR}/{s}/ has no Word artifact")
    return words[0]


def word_data(name: str, s: str) -> tuple[str, bytes]:
    """The selected Word file, through the same no-follow reader as the preview."""
    file = word_name(name, s)
    return file, _word_read(name, s, file)


def _stamp(files: dict[str, os.stat_result]) -> tuple:
    # ctime too: any write moves it, and no one can set it back (a same-size edit with its mtime restored)
    return tuple(sorted((n, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size) for n, st in files.items()))


def summary(name: str, s: str) -> dict | None:
    """One artifact: slug, title (the operator's name for it when given: `rename`), mtime (its newest file), bytes,
    version (changes whenever anything it shows does), problems; None when there is no such artifact (no index.html)."""
    found = _summary(name, s)
    return _named(name, found) if found else None


def _summary(name: str, s: str) -> dict | None:
    """`summary` with the instance's own title. Assembled again only when a file changed."""
    from . import deck
    s = slug(s)
    try:
        fd = _dir_fd(name, s)
    except (UnsafePath, OSError):
        return None
    try:
        files = _files(fd)
        is_deck = deck.is_deck(fd)
    finally:
        os.close(fd)
    if is_deck:
        try:
            return deck.summary(name, s)
        except deck.Missing:
            return None
        except (Refused, OSError) as e:
            return {"slug": s, "title": s, "mtime": max((st.st_mtime for st in files.values()), default=0),
                    "bytes": 0, "version": "refused", "problems": [str(e)], "kind": "deck"}
    if words := _word_files(files):
        return _word_summary(name, s, files, words)
    if PAGE not in files and TEXT not in files:
        return None
    stamp = _stamp(files)
    with _word_lock:
        hit = _cache.get((name, s))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        doc, title, version, problems = _assemble(name, s, files)
        size = len(doc)
    except Refused as e:
        title, version, problems, size = s, "refused-" + hashlib.sha256(str(stamp).encode()).hexdigest()[:16], [str(e)], 0
    except Exception as e:                      # noqa: BLE001 — one artifact's fault never empties the whole list
        title, version, problems, size = (s, "failed-" + hashlib.sha256(str(stamp).encode()).hexdigest()[:16],
                                          [f"cannot be shown: {type(e).__name__}: {e}"], 0)
    out = {"slug": s, "title": title, "mtime": max(st.st_mtime for st in files.values()), "bytes": size,
           "version": version, "problems": problems, "kind": "page", "source": PAGE if PAGE in files else TEXT}
    with _word_lock:
        _cache[(name, s)] = (stamp, out)
    return out


def delete(name: str, slug: str) -> dict:
    """Remove a live artifact and return its slug and title."""
    from . import deck_history, doc_comments, order, page_seen
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise Refused("Invalid artifact name: use one folder in notes/artifacts/.")
    target = f"{DIR}/{slug}/"
    page_seen.baseline(name)
    try:
        with deck_history.lock(name, slug):
            try:
                fd = open_beneath(instance_root(name), Path(DIR).parts, os.O_RDONLY | os.O_DIRECTORY)
            except FileNotFoundError:
                raise Missing(f"{target} is not there (any more).") from None
            try:
                try:
                    st = os.lstat(slug, dir_fd=fd)
                except FileNotFoundError:
                    raise Missing(f"{target} is not there (any more).") from None
                if not stat_mod.S_ISDIR(st.st_mode):
                    raise Refused(f"{target} is not a plain directory.")
                found = summary(name, slug)
                if found is None:
                    raise Missing(f"{target} is not there (any more).")
                title = found["title"]
                hidden = ".deleted-" + secrets.token_hex(16)
                os.rename(slug, hidden, src_dir_fd=fd, dst_dir_fd=fd)
                try:
                    shutil.rmtree(hidden, dir_fd=fd)
                except Exception as e:
                    deck_history.log_error(f"{name}: could not remove renamed {target}: {e}")
            finally:
                os.close(fd)
            # Before the notice: a message that carries it never asks for answers to the artifact's comments
            try:
                doc_comments.close_threads(name, target)
            except (Exception, SystemExit) as e:
                deck_history.log_error(f"{name}: could not close comments on {target}: {e}")
            try:
                deck_history.deleted(name, slug, title)
            except (Exception, SystemExit) as e:
                deck_history.log_error(f"{name}: could not leave a deletion notice for {target}: {e}")
    except (OSError, UnsafePath, SystemExit) as e:
        raise Refused(f"Cannot delete {target} ({e}).") from None
    try:
        order.set_pin(name, slug, False)
    except (Exception, SystemExit) as e:
        deck_history.log_error(f"{name}: could not forget the pin for {target}: {e}")
    try:
        page_seen.forget(name, "artifacts", slug)
    except (Exception, SystemExit) as e:
        deck_history.log_error(f"{name}: could not forget the page mark for {target}: {e}")
    try:
        display_names.set_title(order._pin_id(name, slug), "")
    except (Exception, SystemExit) as e:
        deck_history.log_error(f"{name}: could not forget the name of {target}: {e}")
    with _word_lock:
        _cache.pop((name, slug), None)
    from . import apns
    apns.refresh_widgets()
    deck_history.log_error(f"{name}: {target} deleted by the operator")
    return {"slug": slug, "title": title}


def _named(name: str, art: dict) -> dict:
    """`art` (a summary or a page) under the operator's name for it, when there is one; never changes `art` itself
    (a summary is cached)."""
    given = display_names.names().get(f"{name}/{art['slug']}")
    return {**art, "title": given} if given and given != art["title"] else art


def clean_title(value) -> str:
    """A title as the operator typed it: one line of at most TITLE_MAX characters, spaces run together ("" asks for
    the instance's own title again)."""
    if not isinstance(value, str):
        raise Refused("The title is text.")
    if any(ord(c) < 32 and c not in "\t" or ord(c) == 127 for c in value):
        raise Refused("The title is one line, without control characters.")
    title = " ".join(value.split())
    if len(title) > TITLE_MAX:
        raise Refused(f"The title is at most {TITLE_MAX} characters.")
    return title


def rename(name: str, s: str, value: str) -> dict:
    """Name an artifact as the operator wants it shown everywhere (list, sidebar pins, its page, pop outs); "" gives it
    back its own title. The instance hears of it with the next message or cycle. Returns {slug, title (shown now),
    old}."""
    from . import apns, deck_history
    s = slug(s)
    title = clean_title(value)
    with deck_history.lock(name, s):
        found = _summary(name, s)
        if found is None:
            raise Missing(f"{DIR}/{s}/ is not there (any more).")
        old = _named(name, found)["title"]
        display_names.set_title(order._pin_id(name, s), "" if title == found["title"] else title)
        now = title or found["title"]
        if now != old:
            try:
                deck_history.renamed(name, s, old, now)
            except (Exception, SystemExit) as e:
                deck_history.log_error(f"{name}: could not leave a rename notice for {DIR}/{s}/: {e}")
    if now != old:
        apns.refresh_widgets()
    return {"slug": s, "title": now, "old": old}


def listing(name: str) -> list[dict]:
    """Every artifact, the last changed first (at most MAX_ARTIFACTS folders, the last changed, are read). No folder yet
    is no artifact; one that cannot be read raises (an empty list would read as "none yet")."""
    try:
        fd = open_beneath(instance_root(name), Path(DIR).parts, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return []
    except UnsafePath as e:
        if "No such file" in str(e):
            return []
        raise
    try:
        with os.scandir(fd) as scan:
            dirs = [(e.stat(follow_symlinks=False).st_mtime, e.name) for e in scan
                    if SLUG.match(e.name) and not e.is_symlink() and e.is_dir(follow_symlinks=False)]
    finally:
        os.close(fd)
    slugs = [x for _, x in sorted(dirs, reverse=True)[:MAX_ARTIFACTS]]
    # a pinned artifact is listed even past the cap: its sidebar row opens it (order.sidebar), never "not there any more"
    from . import order
    present = {x for _, x in dirs}
    slugs += sorted(x for x in order.pinned(name) if x in present and x not in slugs)
    out = [a for x in slugs if (a := summary(name, x))]
    found = {(name, a["slug"]) for a in out}
    with _word_lock:
        for key in [k for k in _cache if k[0] == name and k not in found]:
            _cache.pop(key, None)
    return sorted(out, key=lambda a: a["mtime"], reverse=True)


def snapshot(name: str) -> dict[str, str]:
    """{slug: version} of every listed artifact: what a chat reply compares with when it ends (web_chat._before)."""
    return {a["slug"]: a["version"] for a in listing(name)}


def changed(before: dict[str, str], now: list[dict]) -> list[dict]:
    """The artifacts in `now` (a listing) created or changed since `before` (a snapshot): {slug, title, created}, in
    the listing's order (the last changed first). A removed one is not shown: there is nothing to open."""
    return [{"slug": a["slug"], "title": a["title"], "created": a["slug"] not in before}
            for a in now if before.get(a["slug"]) != a["version"]]


def page(name: str, s: str) -> dict:
    """The artifact as one document: {slug, title, version, problems, html}, titled as `summary` titles it. Refused
    when there is none or it cannot be shown (too big)."""
    return _named(name, _page(name, s))


class KindChanged(Refused):
    pass


def _page(name: str, s: str, expected_kind: str | None = None) -> dict:
    from . import deck
    s = slug(s)
    try:
        fd = _dir_fd(name, s)
    except (UnsafePath, OSError):
        raise Refused(f"{DIR}/{s}/ is not there (any more)") from None
    try:
        files = _files(fd)
        is_deck = deck.is_deck(fd)
    finally:
        os.close(fd)
    if expected_kind is not None and expected_kind != ("deck" if is_deck else "page"):
        raise KindChanged("The artifact changed kind.")
    if is_deck:
        return deck.page(name, s)
    words = _word_files(files)
    if PAGE not in files and TEXT not in files and not words:
        raise Refused(f"{DIR}/{s}/ has no {PAGE}")
    doc, title, version, problems = _assemble(name, s, files)
    return {"slug": s, "title": title, "version": version, "problems": problems, "html": doc.decode(), "kind": "page",
            "source": words[0] if words else PAGE if PAGE in files else TEXT,
            **({"word": words[0]} if words else {})}


def create(name: str, base: str, text: str) -> str:
    """A new Markdown artifact for the instance: its slug, `base` or the first of base-2, base-3, … not taken. Never
    writes into a folder that is there already."""
    data = text.encode()
    if len(data) > MAX_PAGE:
        raise Refused(f"the page would be {_kb(len(data))}: at most {_kb(MAX_PAGE)}")
    return _create(name, base, TEXT, data)[0]


def _reuse_word(fd: int, data: bytes) -> str | None:
    from . import deck
    # Scan all folders, including those past the listing cap.
    with os.scandir(fd) as scan:
        existing = sorted(e.name for e in scan if SLUG.fullmatch(e.name) and e.is_dir(follow_symlinks=False))
    for candidate in existing:
        try:
            own = os.open(candidate, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                files = _files(own)
                words = [] if deck.is_deck(own) else _word_files(files)
                if not words or files[words[0]].st_size != len(data):
                    continue
                with os.fdopen(os.open(words[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=own), "rb") as f:
                    st = os.fstat(f.fileno())
                    if not stat_mod.S_ISREG(st.st_mode) or st.st_size != len(data) or f.read(len(data) + 1) != data:
                        continue
                if os.path.samestat(os.fstat(own), os.lstat(candidate, dir_fd=fd)):
                    os.utime(own)
                    return candidate
            finally:
                os.close(own)
        except OSError:
            continue
    return None


def _create(name: str, base: str, file: str, data: bytes, *, word: bool = False) -> tuple[str, bool]:
    from . import page_seen
    try:
        version = _word_version(data) if word else ""
        if word:
            _word_cached_render((file, version), data, file)
        root = instance_root(name)
        fd = dir_beneath(root, Path(DIR).parts, make=True)
        try:
            if word:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if candidate := _reuse_word(fd, data):
                    return candidate, False
            for s in (slug(base), *(slug(f"{base}-{n}") for n in range(2, MAX_ARTIFACTS + 1))):
                try:
                    os.mkdir(s, dir_fd=fd)
                    break
                except FileExistsError:
                    continue
            else:
                raise Refused(f"{DIR}/ has too many artifacts named {base}")
            own = os.open(s, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            created = None
            try:
                out = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=own)
                created = os.fstat(out)
                with os.fdopen(out, "wb") as f:
                    if word:
                        # Record the version before a reply can observe the completed file.
                        page_seen.record_import(name, s, version)
                    f.write(data)
            except BaseException:
                if created is not None:
                    with contextlib.suppress(OSError):
                        if os.path.samestat(created, os.lstat(file, dir_fd=own)):
                            os.unlink(file, dir_fd=own)
                with contextlib.suppress(OSError):
                    if os.path.samestat(os.fstat(own), os.lstat(s, dir_fd=fd)):
                        os.rmdir(s, dir_fd=fd)             # only an empty one
                if word and created is not None:
                    page_seen.forget_import(name, s, version)
                raise
            finally:
                os.close(own)
        finally:
            os.close(fd)
    except (OSError, UnsafePath) as e:
        raise Refused(f"cannot make an artifact in {DIR}/ ({e})") from None
    return s, True


def create_word(name: str, file_name: str, data: bytes) -> str:
    """Open a Word attachment, reusing an existing identical Word artifact."""
    return _create_word(name, file_name, data)[0]


def _create_word(name: str, file_name: str, data: bytes) -> tuple[str, bool]:
    """The slug and whether this call created it."""
    if len(data) > wordfile.MAX_FILE:
        raise Refused(f"Word file is {_kb(len(data))}: at most {_kb(wordfile.MAX_FILE)}")
    stem = Path(file_name.replace("\\", "/")).stem
    stem = "".join(c for c in stem if not unicodedata.category(c).startswith("C")).strip(" .")
    if stem.startswith("~$"):
        stem = stem.lstrip("~$").strip(" .")
    stem = stem.encode("utf-8")[:195].decode("utf-8", errors="ignore").rstrip(" .") or "word"
    file = stem + ".docx"
    base = unicodedata.normalize("NFKD", stem).encode("ascii", errors="ignore").decode().lower()
    base = re.sub(r"[^a-z0-9_-]+", "-", base).strip("-_")[:60] or "word"
    return _create(name, base, file, data, word=True)


def _inline_text(text: str, closing: str) -> str:
    """A file's text safe inside <script> or <style>: it cannot close the element early."""
    return re.sub(rf"</({closing})", r"<\\/\1", text, flags=re.I)


def _text_page(name: str, s: str, files: dict[str, os.stat_result]) -> tuple[bytes, str, str, list[str]]:
    """index.md as `_assemble` gives index.html. Its title is its first level-1 heading; nothing in it can run."""
    from . import web_md
    try:
        raw = _read(name, s, TEXT, MAX_PAGE)
    except TooBig:
        raise Refused(f"{DIR}/{s}/{TEXT} is {_kb(files[TEXT].st_size)}: at most {_kb(MAX_PAGE)}") from None
    except (UnsafePath, OSError) as e:
        raise Refused(f"{DIR}/{s}/{TEXT} cannot be read ({e})") from None
    body = str(web_md.render(raw.decode("utf-8", errors="replace")))
    found = re.search(r"<h2[^>]*>(.*?)</h2>", body, re.S)          # web_md: "# " is the page's h2
    title = " ".join(html.unescape(re.sub(r"<[^>]*>", "", found[1])).split())[:TITLE_MAX] if found else ""
    version = hashlib.sha256(TEXT.encode() + b"\0" + raw).hexdigest()[:16]    # never an index.html's of the same bytes
    head = (f'<meta http-equiv="Content-Security-Policy" content="{POLICY}"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(title or s)}</title>{_PRINT_HEAD}<style>{TEXT_CSS}</style><script>{PLACES_JS}</script><script>{SELECTION_JS}</script>")
    doc = _insert_head(f"<body>{body}</body>", head).encode("utf-8", errors="replace")
    if len(doc) > MAX_TOTAL:
        raise Refused(f"{DIR}/{s}/ makes a page of {_kb(len(doc))}: at most {_kb(MAX_TOTAL)}")
    return doc, title or s, version, []


def _assemble(name: str, s: str, files: dict[str, os.stat_result]) -> tuple[bytes, str, str, list[str]]:
    """(the document, its title, its version, problems). Refused when index.html or the result is too big."""
    if _word_files(files):
        return _word_page(name, s, files)
    if PAGE not in files:
        return _text_page(name, s, files)
    problems: list[str] = []
    try:
        raw = _read(name, s, PAGE, MAX_PAGE)
    except TooBig:
        raise Refused(f"{DIR}/{s}/{PAGE} is {_kb(files[PAGE].st_size)}: at most {_kb(MAX_PAGE)}") from None
    except (UnsafePath, OSError) as e:
        raise Refused(f"{DIR}/{s}/{PAGE} cannot be read ({e})") from None
    text = raw.decode("utf-8", errors="replace")
    digest = hashlib.sha256(raw)
    inlined: set[str] = set()
    size = [len(raw)]                             # what the page will be, kept under MAX_TOTAL as it is built

    def asset(file: str, kind: str) -> str | None:
        if not ASSET.match(file) or not file.endswith("." + kind):
            problems.append(f"{file}: a page loads nothing from the network or from other folders; put the {kind} "
                            f"file beside {PAGE} (a plain name ending .{kind}) and name it as it is called there")
            return None
        if file not in files:
            problems.append(f"{file} is named in {PAGE} but is not in {DIR}/{s}/")
            return None
        if file in inlined:
            problems.append(f"{file} is named more than once in {PAGE}: it is put in the page once, where first named")
            return ""
        if len(inlined) >= MAX_ASSETS:
            problems.append(f"{file}: at most {MAX_ASSETS} .js and .css files are put in a page")
            return None
        try:
            data = _read(name, s, file, MAX_ASSET)
        except TooBig:
            problems.append(f"{file} is {_kb(files[file].st_size)}: at most {_kb(MAX_ASSET)}")
            return None
        except (UnsafePath, OSError) as e:
            problems.append(f"{file} cannot be read ({e})")
            return None
        size[0] += len(data)
        if size[0] > MAX_TOTAL:
            raise Refused(f"{DIR}/{s}/ makes a page of more than {_kb(MAX_TOTAL)} with its files")
        inlined.add(file)
        digest.update(b"\0" + file.encode() + b"\0" + data)
        return data.decode("utf-8", errors="replace")

    def named(m: re.Match) -> str:
        if m["src"] is not None:                  # <script src="x.js"></script>
            attrs = (m["attrs"] + " " + m["rest"]).strip()
            if re.search(r"\b(?:async|defer)\b", attrs, re.I):
                problems.append(f"{m['src']} is marked async or defer: put in the page, it runs where its tag stands "
                                "(put the tag at the end of <body> to run it after the page)")
                attrs = re.sub(r"\b(?:async|defer)\b", "", attrs, flags=re.I).strip()
            body = asset(m["src"], "js")
            if body is None:
                return m[0]
            return f"<script{' ' + attrs if attrs else ''}>{_inline_text(body, 'script')}</script>" if body else ""
        if not _STYLESHEET.search(m["lattrs"]) or not (href := _HREF.search(m["lattrs"])):
            return m[0]
        body = asset(href["href"], "css")
        if body is None:
            return m[0]
        media = _MEDIA.search(m["lattrs"])
        return (f"<style{f' media={json.dumps(media[2])}' if media else ''}>{_inline_text(body, 'style')}</style>"
                if body else "")

    own = _COMMENT.sub("", _NAMED.sub("", text))      # the page's own words: what it names is said below
    found = _TITLE.search(own)
    title = html.unescape(re.sub(r"\s+", " ", found[1])).strip()[:TITLE_MAX] if found else ""
    elsewhere = sorted({m["src"] for rx in (_ELEMENT_SRC, _CSS_URL) for m in rx.finditer(own)
                        if not m["src"].lower().startswith(("data:", "blob:", "#"))})
    text = _NAMED.sub(named, text)
    if elsewhere:
        problems.append(f"{PAGE} loads {', '.join(elsewhere[:5])}{' …' if len(elsewhere) > 5 else ''}: a page loads "
                        "nothing from the network or from files (draw images as SVG or data: URLs; put scripts and "
                        "styles beside it)")

    data_js = "null"
    if DATA in files:
        try:
            data = _read(name, s, DATA, MAX_DATA)
            digest.update(b"\0" + DATA.encode() + b"\0" + data)
            # ASCII: any string JSON allows (a lone surrogate too) is written as an escape, never as bytes
            data_js = json.dumps(json.loads(data), ensure_ascii=True, separators=(",", ":"))
        except TooBig:
            problems.append(f"{DATA} is {_kb(files[DATA].st_size)}: at most {_kb(MAX_DATA)}")
        except ValueError as e:
            problems.append(f"{DATA} is not valid JSON: {e}")
        except (UnsafePath, OSError) as e:
            problems.append(f"{DATA} cannot be read ({e})")
    version = digest.hexdigest()[:16]
    meta = {"slug": s, "version": version, "problems": problems}
    head = (f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
            f'<script>window.SHAFT_DATA={_safe_js(data_js)};'
            f'window.SHAFT_ARTIFACT={_safe_js(json.dumps(meta, ensure_ascii=True))};</script>'
            f'<script>{PLACES_JS}</script><script>{SELECTION_JS}</script><script>{STATE_JS}</script>'
            f'<script>{PROPOSE_JS}</script>{_PRINT_HEAD}')
    doc = _insert_head(text, head).encode("utf-8", errors="replace")
    if len(doc) > MAX_TOTAL:
        raise Refused(f"{DIR}/{s}/ makes a page of {_kb(len(doc))} with its files: at most {_kb(MAX_TOTAL)}")
    return doc, title or s, version, problems


def _safe_js(js: str) -> str:
    """JSON inside a <script>: no "<" (so no "</script>" or "<!--") and no line separators a parser could stop at."""
    return js.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _insert_head(text: str, head: str) -> str:
    """`head` first in the document, after a doctype of the supervisor's own: a CSP <meta> governs only what follows
    it, and the parser puts a <meta> met before <html> in the <head> it opens. The page's own doctype goes, and with it
    anything before it (a no-break space there would start the body before the policy)."""
    if m := _DOCTYPE.match(text):
        text = text[m.end():]
    return "<!doctype html>" + head + text


def state_revision(name: str, s: str) -> str:
    """A cheap thumbnail revision, read separately from the cached page summary."""
    try:
        fd = _dir_fd(name, slug(s))
        try:
            st = os.stat(STATE, dir_fd=fd, follow_symlinks=False)
        finally:
            os.close(fd)
    except (UnsafePath, OSError):
        return ""
    if not stat_mod.S_ISREG(st.st_mode):
        return ""
    stamp = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    return hashlib.sha256(repr(stamp).encode()).hexdigest()[:16]


def _state_dir(name: str, s: str) -> int:
    """notes/artifacts/<s>/ of a page (index.html or index.md), opened as `_dir_fd`: a deck keeps its own state."""
    found = _summary(name, slug(s))
    if found is None:
        raise Missing(f"{DIR}/{s}/ is not there (any more)")
    if found.get("kind") != "page":
        raise Refused(f"{DIR}/{s}/ is a deck: SHAFT.state is for pages")
    if found.get("word"):
        raise Refused(f"{DIR}/{s}/ is a Word file: SHAFT.state is for pages")
    try:
        return _dir_fd(name, s)
    except (UnsafePath, OSError):
        raise Missing(f"{DIR}/{s}/ is not there (any more)") from None


def _load_state(fd: int, s: str) -> dict:
    """state.json of the folder `fd` as an object; {} when there is none. Refused when it is not one: the instance can
    write it too, and a state that cannot be read is never taken for an empty one (a write would lose it)."""
    where = f"{DIR}/{s}/{STATE}"
    try:
        f = os.open(STATE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return {}
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.EMLINK):
            raise Refused(f"{where} is a link: the supervisor does not follow links inside instances") from None
        raise Refused(f"{where} cannot be read ({e.strerror})") from None
    with os.fdopen(f, "rb") as fh:
        if not stat_mod.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise Refused(f"{where} is not a plain file")
        raw = fh.read(MAX_STATE + 1)
    if len(raw) > MAX_STATE:
        raise Refused(f"{where} is more than {_kb(MAX_STATE)}")
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw, parse_constant=_no_constant)
    except (ValueError, RecursionError) as e:
        raise Refused(f"{where} is not valid JSON: {e}") from None
    if not isinstance(value, dict):
        raise Refused(f"{where} must be a JSON object (one value per key)")
    try:
        text = _state_text(value)
    except Invalid as e:                  # NaN, 1e309, too deep: what Python reads but JSON cannot say
        raise Refused(f"{where} cannot be sent as JSON ({e})") from None
    if len(text.encode()) > MAX_STATE:
        raise Refused(f"{where} is more than {_kb(MAX_STATE)}")
    return value


def _state_text(value: dict) -> str:
    """The state as JSON text: plain UTF-8 to read; escaped when it holds a lone surrogate, which UTF-8 cannot carry."""
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except RecursionError:
        raise Invalid("the state is nested too deeply") from None
    except ValueError as e:
        raise Invalid(f"the state holds a number JSON cannot say ({e})") from None
    try:
        text.encode()
    except UnicodeEncodeError:
        text = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return text


def state(name: str, s: str) -> str:
    """What the page `s` saved with SHAFT.state, as the text of one JSON object ("{}" when nothing yet)."""
    fd = _state_dir(name, s)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        return _state_text(_load_state(fd, s))
    finally:
        os.close(fd)


def state_digest(text: str) -> str:
    """What the page saved, as `state` gives it, in one short word: a proposed message is sent only while it is the same."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _no_constant(token: str):
    raise ValueError(f"{token} is not JSON")


def _replace_json(fd: int, s: str, leaf: str, data: bytes, still=None) -> None:
    """`still`: called with the new file ready, just before it takes the old one's place; it raises to stop that."""
    tmp = f".{leaf}-{secrets.token_hex(8)}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd),
                       "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if still:
            still()
        os.replace(tmp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
    except BaseException as e:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=fd)
        if not isinstance(e, OSError):
            raise
        raise Refused(f"{DIR}/{s}/{leaf} cannot be written ({e.strerror})") from None


def _widget_line(value, limit: int, label: str) -> str:
    if not isinstance(value, str):
        raise Invalid(f"{label} must be a string")
    line = " ".join(value.split())
    if len(line) > limit:
        raise Invalid(f"{label} is more than {limit} characters")
    try:
        line.encode()
    except UnicodeEncodeError:
        raise Invalid(f"{label} must be valid UTF-8") from None
    return line


def _widget_summary(raw: str | bytes) -> dict:
    try:
        if len(raw.encode() if isinstance(raw, str) else raw) > MAX_WIDGET:
            raise Invalid(f"{WIDGET} is more than {_kb(MAX_WIDGET)}")
        value = json.loads(raw, parse_constant=_no_constant)
    except (ValueError, RecursionError) as e:
        raise Invalid(f"{WIDGET} is not valid JSON: {e}") from None
    return _checked_summary(value)


def _checked_summary(value) -> dict:
    if not isinstance(value, dict):
        raise Invalid(f"{WIDGET} must be a JSON object")
    summary = {}
    if "text" in value and (line := _widget_line(value["text"], 300, "text")):
        summary["text"] = line
    if "items" in value:
        if not isinstance(value["items"], list) or len(value["items"]) > 500:
            raise Invalid("items must be a list of at most 500 entries")
        items = []
        for item in value["items"]:
            if not isinstance(item, dict):
                raise Invalid("each item must be an object")
            line = _widget_line(item.get("text"), 200, "item text")
            done = item.get("done", False)
            if not line or not isinstance(done, bool):
                raise Invalid("each item needs non-empty text and a boolean done")
            row = {"text": line, "done": True} if done else {"text": line}
            reminder = item.get("reminder")
            if isinstance(reminder, str) and 8 <= len(reminder) <= 200 and not any(
                    unicodedata.category(c) in ("Cc", "Cs") for c in reminder):
                row["reminder"] = reminder
            items.append(row)
        summary["items"] = items
    return summary


def _widget_file(fd: int, leaf: str, limit: int) -> tuple[bytes | None, float | None, str]:
    try:
        f = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None, None, ""
    except OSError as e:
        return None, None, f"{leaf} cannot be opened ({e.strerror})"
    mtime = None
    try:
        with os.fdopen(f, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat_mod.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return None, None, f"{leaf} must be a plain file without links"
            mtime = st.st_mtime
            data = stream.read(limit + 1) if st.st_size <= limit else b""
            if st.st_size > limit or len(data) > limit:
                return None, mtime, f"{leaf} is more than {_kb(limit)}"
            return data, mtime, ""
    except OSError as e:
        return None, mtime, f"{leaf} cannot be read ({e.strerror})"


def _read_widget(fd: int) -> tuple[dict | None, float | None, str]:
    raw, mtime, problem = _widget_file(fd, WIDGET, MAX_WIDGET)
    if raw is None:
        return None, mtime, problem
    try:
        return _widget_summary(raw), mtime, ""
    except Invalid as e:
        return None, mtime, str(e)


# (instance, slug) -> (version, state digest, when, its summary or why it could not be read)
_drawn: OrderedDict[tuple[str, str], tuple[str, str, float, dict | str]] = OrderedDict()
_drawn_lock = threading.Lock()
DRAWN_COUNT = 32
DRAWN_S = 25 * 60                         # less than a widget's 30 minutes: a page may say "today"
FAILED_S = 5 * 60                         # a page that cannot be read costs seconds of the one browser


_ticks: dict[tuple[str, str], str] = {}      # the page version whose ticks were seen to be kept


def _widget_rev(version: str, digest: str) -> str:
    return f"{version}.{digest}"


def _remember_draw(name: str, s: str, version: str, digest: str, result: dict | str, *, untried: bool = False) -> None:
    """`untried`: there was no time to try a tick, so the page is read again after FAILED_S."""
    at = time.monotonic() - (DRAWN_S - FAILED_S if untried else 0)
    with _drawn_lock:
        _drawn[(name, s)] = (version, digest, at, result)
        _drawn.move_to_end((name, s))
        while len(_drawn) > DRAWN_COUNT:
            _drawn.popitem(last=False)


def _drawn_summary(found: dict, version: str, digest: str) -> dict:
    summary = None
    if found.get("published") is not None:
        with contextlib.suppress(Invalid):
            summary = _widget_summary(found["published"])
    if summary:
        return summary
    summary = _checked_summary({"items": found["items"]} if found.get("items") else {"text": found.get("text", "")})
    if found.get("tickable") and found.get("published") is None:
        summary.update(rev=_widget_rev(version, digest), tickable=found["tick_labels"])
    return summary


def _draw_widget(name: str, s: str, version: str) -> dict:
    """What the page shows, as a summary: its own (SHAFT.widget) when it gives one. Read again only when the page or its
    saved state changed, or after DRAWN_S (FAILED_S when it could not be read). Raise page_draw.NotDrawn."""
    from . import page_draw
    kept = state(name, s)
    rev = state_digest(kept)
    with _drawn_lock:
        if hit := _drawn.get((name, s)):
            _drawn.move_to_end((name, s))
    if hit and hit[:2] == (version, rev):
        failed, age = isinstance(hit[3], str), time.monotonic() - hit[2]
        if failed and age < FAILED_S:
            raise page_draw.NotDrawn(hit[3])
        if not failed and age < DRAWN_S:
            return hit[3]
    shown = page(name, s)

    try:
        found = page_draw.read(shown["html"], kept, _ticks.get((name, s)) == shown["version"])
        result = _drawn_summary(found, shown["version"], rev)
    except (page_draw.NoBrowser, page_draw.Busy):
        raise
    except page_draw.NotDrawn as e:
        _remember_draw(name, s, shown["version"], rev, str(e))
        raise
    except Invalid as e:
        _remember_draw(name, s, shown["version"], rev, str(e))
        raise page_draw.NotDrawn(str(e)) from None
    if shown.get("source") != PAGE:
        result.pop("rev", None)
        result.pop("tickable", None)
    if "rev" in result:
        _ticks[(name, s)] = shown["version"]
    _remember_draw(name, s, shown["version"], rev, result, untried=found.get("tickable", False) is None)
    return result


def widget_reads(name: str, s: str) -> bool:
    """Whether a widget shows what this page draws, so that a change of its saved state is worth a refresh."""
    with _drawn_lock:
        return (name, s) in _drawn


def widget(name: str, s: str, found: dict) -> tuple[dict, float | None, str, str]:
    """What the iPhone widget shows of the artifact `found` (`summary`): the summary, its time, a problem, and when there
    is nothing to show the reason (app API §10.8.1b). An index.html page without a published summary,
    or changed since it was published, is read as it shows itself (page_draw.py): a list from before the change must not
    pass for the current one. Raise page_draw.NotDrawn when it could not be read: the app then keeps what it had, with
    its time. Without a browser on the Mac the published summary stays, whatever its age."""
    from . import docs, page_draw, web_md
    source = found.get("source")
    try:
        fd = _dir_fd(name, slug(s))
    except (OSError, UnsafePath) as e:
        return {}, None, f"Cannot open the artifact folder ({e})", ""
    try:
        summary, mtime, problem = _read_widget(fd)
        if problem:
            return {}, mtime, problem, ""
        if source == TEXT and summary is None:
            raw, mtime, problem = _widget_file(fd, TEXT, docs.MAX_BYTES)     # as a document: rendered on each request
            if raw is not None:
                summary = web_md.widget_summary(raw.decode(errors="replace"))
        changed = found["mtime"]
        with contextlib.suppress(OSError):
            changed = max(changed, os.stat(STATE, dir_fd=fd, follow_symlinks=False).st_mtime)
    finally:
        os.close(fd)
    reason = ""
    if source == PAGE and (summary is None or mtime < changed):
        try:
            summary, mtime = _draw_widget(name, s, found["version"]), changed
        except page_draw.NoBrowser:
            reason = "no_browser"
    summary = summary or {}
    if problem or summary.get("text") or "items" in summary:
        return summary, mtime, problem, ""
    return summary, mtime, "", reason or ("empty" if source in (PAGE, TEXT) else "no_summary")


def set_widget(name: str, s: str, value_json=None, *, remove: bool = False) -> tuple[str, bool]:
    """Publish or remove the page's widget summary. Return the ordinary state and whether the file changed."""
    if not remove and not isinstance(value_json, str):
        raise Invalid("the value must come as JSON text")
    summary = None if remove else _widget_summary(value_json)
    fd = _state_dir(name, s)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        state = _state_text(_load_state(fd, s))
        if remove:
            try:
                os.unlink(WIDGET, dir_fd=fd)
            except FileNotFoundError:
                return state, False
            except OSError as e:
                raise Refused(f"{DIR}/{s}/{WIDGET} cannot be removed ({e.strerror})") from None
        else:
            current, _, _ = _read_widget(fd)
            if summary == current:
                return state, False
            data = json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode()
            _replace_json(fd, s, WIDGET, data)
        return state, True
    finally:
        os.close(fd)


def tick_widget(name: str, s: str, text: str, rev: str) -> tuple[str, dict, float]:
    """Keep a verified widget press if its page, saved state and source still match."""
    from . import page_draw

    def current(fd: int) -> tuple[dict, str]:
        found = summary(name, s)
        if not found or found.get("source") != PAGE:
            raise page_draw.Changed("The page changed.")
        try:
            kept = _state_text(_load_state(fd, s))
        except Refused:
            raise page_draw.Changed("The page's state changed.") from None
        if _widget_rev(found["version"], state_digest(kept)) != rev:
            raise page_draw.Changed("The page or its state changed.")
        changed = found["mtime"]
        with contextlib.suppress(FileNotFoundError):
            changed = max(changed, os.stat(STATE, dir_fd=fd, follow_symlinks=False).st_mtime)
        published, mtime, problem = _read_widget(fd)
        if problem or (published is not None and mtime >= changed):
            raise page_draw.Changed("The widget summary changed.")
        return found, kept

    try:
        fd = _dir_fd(name, s)
    except (OSError, UnsafePath):
        raise page_draw.Changed("The page changed.") from None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        found, kept = current(fd)
        fcntl.flock(fd, fcntl.LOCK_UN)
        try:
            shown = page(name, s)
        except Refused:
            raise page_draw.Changed("The page changed.") from None
        if shown.get("source") != PAGE or shown["version"] != found["version"]:
            raise page_draw.Changed("The page changed.")
        saved, drawn = page_draw.tick(shown["html"], kept, text)
        digest = state_digest(saved)
        try:
            result = _drawn_summary(drawn, shown["version"], digest)
        except Invalid as e:
            raise page_draw.NotDrawn(str(e)) from None
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            live = _dir_fd(name, s)
        except (OSError, UnsafePath):
            raise page_draw.Changed("The page changed.") from None
        try:
            if not os.path.samestat(os.fstat(fd), os.fstat(live)):
                raise page_draw.Changed("The page folder changed.")
        finally:
            os.close(live)
        found, _ = current(fd)
        # The instance writes state.json without the lock: look once more when the new file is ready
        _replace_json(fd, s, STATE, saved.encode(), still=lambda: current(fd))
        updated = max(found["mtime"], time.time())
        with contextlib.suppress(OSError):
            updated = max(found["mtime"], os.stat(STATE, dir_fd=fd, follow_symlinks=False).st_mtime)
        _remember_draw(name, s, shown["version"], digest, result)
        return found["title"], result, updated
    finally:
        os.close(fd)


def _check_state_key(key) -> None:
    if not isinstance(key, str) or not key or len(key) > STATE_KEY_MAX or any(ord(c) < 32 for c in key):
        raise Invalid(f"a key is a string of 1 to {STATE_KEY_MAX} characters, no control characters")


def _state_value(value_json) -> object:
    if not isinstance(value_json, str):
        raise Invalid("the value must come as JSON text")
    try:
        if len(value_json.encode()) > MAX_STATE:
            raise Invalid(f"the value is more than {_kb(MAX_STATE)}: a page keeps at most that")
        return json.loads(value_json, parse_constant=_no_constant)
    except RecursionError:
        raise Invalid("the value is nested too deeply") from None
    except ValueError as e:
        raise Invalid(f"the value is not JSON: {e}") from None


def _limited_state(value: dict) -> str:
    if len(value) > MAX_STATE_KEYS:
        raise Invalid(f"a page keeps at most {MAX_STATE_KEYS} keys")
    text = _state_text(value)
    size = len(text.encode())
    if size > MAX_STATE:
        raise Invalid(f"the state would be {_kb(size)}: a page keeps at most {_kb(MAX_STATE)}")
    return text


def _pressed_state(kept: str, edits: list) -> str:
    """Apply just the press writes to the original state, keeping untouched JSON values intact."""
    state = json.loads(kept)
    for key, op, value_json in edits:
        _check_state_key(key)
        if key == WIDGET_KEY:
            raise Invalid("A tick cannot publish a widget summary.")
        if op == "remove":
            state.pop(key, None)
        else:
            value = _state_value(value_json)
            _state_text({key: value})
            state[key] = value
    return _limited_state(state)


def set_state(name: str, s: str, key, value_json=None, *, remove: bool = False) -> str:
    """Keep `value_json` (the JSON text of one value) under `key` in the page's state, or drop the key (`remove`);
    the whole state after it, as `state` gives it. One writer at a time (a lock on the folder), the file replaced whole:
    two devices setting different keys both keep theirs."""
    if key == WIDGET_KEY:
        return set_widget(name, s, value_json, remove=remove)[0]
    _check_state_key(key)
    value = None
    if not remove:
        value = _state_value(value_json)
        _state_text({key: value})         # 1e309 reads as infinity, which JSON cannot say back: refused here
    fd = _state_dir(name, s)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        now = _load_state(fd, s)
        if remove:
            if key not in now:
                return _state_text(now)
            now.pop(key)
        else:
            now[key] = value
        text = _limited_state(now)
        _replace_json(fd, s, STATE, text.encode())
        return text
    finally:
        os.close(fd)

(() => {
  "use strict";

  // Offsets are UTF-16, like DOM Range offsets. Synthetic separators have DOM boundary
  // points too; highlights split over the non-synthetic spans without changing HTML.
  function walk(root) {
    let text = "";
    const spans = [];
    const offsets = new WeakMap();
    function emit(value, node, from, to, synthetic = false) {
      const start = text.length;
      text += value;
      spans.push({ start, end: text.length, node, from, to, synthetic });
    }
    function visit(node) {
      if (node.nodeType === 3) {
        offsets.set(node, text.length);
        emit(node.data, node, 0, node.length);
        return;
      }
      // A control is the page's, not the document's: web.js puts a "Copy" button in each code block (Grok review)
      if (node.nodeType !== 1 || node.tagName === "BUTTON" ||
          (node.tagName === "SUP" && node.classList?.contains("fnref")) ||
          (node.tagName === "A" && node.classList?.contains("fnback"))) return;
      const parent = node.parentNode;
      const index = parent ? Array.prototype.indexOf.call(parent.childNodes, node) : 0;
      if (/^(P|H[1-6]|LI|PRE|TR|BLOCKQUOTE|BR)$/.test(node.tagName)) {
        emit("\n", parent || node, index, index, true);
      } else if (/^(TD|TH)$/.test(node.tagName) && node.previousElementSibling &&
                 /^(TD|TH)$/.test(node.previousElementSibling.tagName)) {
        emit("\t", parent, index, index, true);
      }
      const bounds = [text.length];
      for (const child of node.childNodes) {
        visit(child);
        bounds.push(text.length);
      }
      offsets.set(node, bounds);
    }
    visit(root);
    const map = {
      spans,
      offsetAt(node, offset) {
        const bounds = offsets.get(node);
        return typeof bounds === "number" ? bounds + offset : bounds && bounds[offset];
      },
      // At a shared boundary, start prefers the next text node; end prefers the previous.
      pointAt(offset, edge = "start") {
        const real = spans.filter(s => !s.synthetic && s.end > s.start);
        const span = edge === "end"
          ? real.findLast(s => s.start < offset && offset <= s.end) || real.findLast(s => s.end <= offset) || real[0]
          : real.find(s => s.start <= offset && offset < s.end) || real.find(s => s.start >= offset) || real[real.length - 1];
        return span ? { node: span.node, offset: Math.max(0, Math.min(span.to, offset - span.start)) } : null;
      },
    };
    return { text, map };
  }
  function locate(text, anchor) {
    return locateLiteral(text, anchor, false);
  }
  function locateLiteral(text, anchor, earlierOnTie) {
    const exact = anchor.exact;
    if (!exact) return { detached: true };
    const hits = [];
    for (let at = text.indexOf(exact); at !== -1; at = text.indexOf(exact, at + 1)) hits.push(at);
    if (!hits.length) return { detached: true };
    if (hits.length === 1) return { start: hits[0], end: hits[0] + exact.length };
    const prefix = anchor.prefix || "", suffix = anchor.suffix || "";
    const neighbours = hits.filter(at =>
      text.slice(Math.max(0, at - prefix.length), at) === prefix &&
      text.slice(at + exact.length, at + exact.length + suffix.length) === suffix);
    if (neighbours.length === 1) {
      return { start: neighbours[0], end: neighbours[0] + exact.length };
    }
    const candidates = neighbours.length ? neighbours : hits;
    if (!Number.isFinite(anchor.start) && !earlierOnTie) return { ambiguous: true };
    const start = Number.isFinite(anchor.start) ? anchor.start : 0;
    let best = null, distance = Infinity, tied = false;
    for (const at of candidates) {
      const delta = Math.abs(at - start);
      if (delta < distance) { best = at; distance = delta; tied = false; }
      else if (delta === distance) tied = true;
    }
    return tied && !earlierOnTie ? { ambiguous: true } : { start: best, end: best + exact.length };
  }
  const escapeRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  function flexPattern(s) {
    return escapeRe(s).replace(/\p{White_Space}+/gu, "\\p{White_Space}+");
  }
  const trimStart = s => s.replace(/^\p{White_Space}+/u, "");
  const trimEnd = s => s.replace(/\p{White_Space}+(?![\s\S])/u, "");
  function findPlace(text, target) {
    const exact = trimEnd(trimStart(target.exact));
    if (!exact) return { detached: true };
    const re = new RegExp(flexPattern(exact), "gu");
    const pre = trimStart(target.prefix || ""), post = trimEnd(target.suffix || "");
    const before = pre ? new RegExp(flexPattern(pre) + "(?![\\s\\S])", "u") : null;
    const after = post ? new RegExp("^" + flexPattern(post), "u") : null;
    const preWindow = pre.length * 4 + 64, postWindow = post.length * 4 + 64;
    const offset = Number.isFinite(target.start) ? target.start : 0;
    let best, fitting = 0, m;
    while ((m = re.exec(text)) !== null) {
      const start = m.index, end = start + m[0].length;
      re.lastIndex = start + (text.codePointAt(start) > 0xffff ? 2 : 1);
      const fits = (!before || before.test(text.slice(Math.max(0, start - preWindow), start))) &&
                   (!after || after.test(text.slice(end, end + postWindow)));
      if (fits) fitting++;
      const literal = m[0] === exact;
      const literalContext = fits && text.slice(Math.max(0, start - pre.length), start) === pre &&
                             text.startsWith(post, end);
      const rank = literal && literalContext ? 3 : fits ? 2 : literal ? 1 : 0;
      const distance = Math.abs(start - offset);
      if (!best || rank > best.rank || (rank === best.rank && distance < best.distance)) {
        best = { start, end, rank, distance };
      }
    }
    if (!best) return { detached: true };
    const { start, end, rank } = best;
    const sure = fitting === 1 ? "one" : rank === 3 && start === target.start ? "start" : null;
    return { start, end, sure };
  }
  function decodePlace(thread) {
    if (!thread || !Object.prototype.hasOwnProperty.call(thread, "place")) return { kind: "absent" };
    const p = thread.place;
    if (p === null) return { kind: "null" };
    if (p && typeof p === "object" && !Array.isArray(p) && typeof p.how === "string" && typeof p.exact === "string") {
      const how = p.how === "same" || p.how === "rewritten" || p.how === "removed" || p.how === "near" ? p.how : "near";
      return { kind: "place", place: p, how, loose: how === "removed" || how === "near" };
    }
    return { kind: "absent" };
  }
  function locatePlace(text, place) {
    const { exact, prefix, suffix, start } = place;
    const found = findPlace(text, place);
    if (!found.detached) return found;
    if (!/[\r\n\v\f\u0085\u2028\u2029]/.test(exact)) return found;
    let longest;
    for (const line of exact.matchAll(/[^\r\n\v\f\u0085\u2028\u2029]+/g)) {
      const leadingTrimmed = trimStart(line[0]);
      const trimmed = trimEnd(leadingTrimmed);
      if (!trimmed || (longest && trimmed.length <= longest.exact.length)) continue;
      const offset = line.index + line[0].length - leadingTrimmed.length;
      longest = {
        exact: trimmed,
        prefix: line.index === 0 ? prefix : "",
        suffix: line.index + line[0].length === exact.length ? suffix : "",
        start: Number.isFinite(start) ? start + offset : start,
      };
    }
    if (!longest) return found;
    const line = findPlace(text, longest);
    return line.detached ? line : { ...line, sure: null };
  }
  function locateThread(text, thread) {
    if (!thread || !thread.anchor) return { detached: true };
    const info = decodePlace(thread);
    if (info.kind === "absent") {
      const m = locate(text, thread.anchor);
      return m.detached || m.ambiguous ? m : { start: m.start, end: m.end, loose: false };
    }
    if (info.kind === "null") return { detached: true };
    const m = locatePlace(text, info.place);
    if (m.detached) return m;
    const loose = info.loose || m.sure === null;
    return { ...m, loose, how: loose && !info.loose ? "near" : info.how };
  }
  // An anchor on text[start, end): its exact text (at most 2000), and up to 32 around it. Offsets are UTF-16, so a
  // cut can fall inside a character an emoji is two of: half of one is not text — the anchor could not be stored
  // (W10, review 2026-10-24). Each cut moves to the character's edge, inward, within the limits.
  const splits = (s, at) => at > 0 && at < s.length && s.charCodeAt(at - 1) >= 0xD800 && s.charCodeAt(at - 1) <= 0xDBFF
    && s.charCodeAt(at) >= 0xDC00 && s.charCodeAt(at) <= 0xDFFF;
  function anchorOf(text, start, end) {
    const raw = text.slice(start, end);
    start += raw.length - raw.trimStart().length;
    let exact = raw.trim(), stop = Math.min(exact.length, 2000);
    if (splits(exact, stop)) stop -= 1;
    exact = exact.slice(0, stop).trimEnd();
    if (!exact) return null;
    let from = Math.max(0, start - 32), to = Math.min(text.length, start + exact.length + 32);
    if (splits(text, from)) from += 1;
    if (splits(text, to)) to -= 1;
    return { exact, prefix: text.slice(from, start), suffix: text.slice(start + exact.length, to), start };
  }
  window.shaftComments = { walk, locate, locateThread, anchorOf };
  // The text helpers also load in Node without a browser DOM.
  if (typeof document === "undefined") return;

  let highlighted = [];
  let lastActive = null;
  const hasHighlights = () => window.CSS && window.CSS.highlights && typeof window.Highlight === "function";
  function paintActive() {
    if (!hasHighlights()) return;
    const active = new window.Highlight();
    const looseActive = new window.Highlight();
    for (const entry of highlighted) {
      for (const match of entry.matches) {
        if (match.article && match.article.classList.contains("active")) {
          const target = match.loose ? looseActive : active;
          for (const range of match.ranges) target.add(range);
        }
      }
    }
    // Reinsert last so the active thread paints over the other open threads.
    window.CSS.highlights.delete("comment-active");
    window.CSS.highlights.set("comment-active", active);
    window.CSS.highlights.delete("comment-loose-active");
    window.CSS.highlights.set("comment-loose-active", looseActive);
  }
  function activate(article, view, { scrollCard = true } = {}) {
    view.querySelectorAll("article[data-thread]").forEach(a => a.classList.toggle("active", a === article));
    const panel = view.closest("#docs");
    lastActive = { id: article.dataset.thread, doc: view.dataset.doc, poll: panel && panel.dataset.poll };
    for (let p = article.parentElement; p && p !== panel; p = p.parentElement) {
      if (p.tagName === "DETAILS") p.open = true;
    }
    if (scrollCard) article.scrollIntoView({ block: "nearest" });
    paintActive();
  }
  function setQuoteButtons(article, enabled) {
    if (!article || !article.querySelectorAll) return;
    if (enabled) {
      for (const q of [...article.querySelectorAll("q")]) {
        if (q.closest?.(".post, button")) continue;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "thread-quote";
        btn.dataset.quoteGo = article.dataset.thread;
        btn.setAttribute?.("data-quote-go", article.dataset.thread);
        btn.title = "Go to this passage in the document";
        q.parentNode.insertBefore(btn, q);
        btn.appendChild(q);
      }
    } else {
      for (const btn of [...article.querySelectorAll("button[data-quote-go]")]) {
        const q = btn.querySelector?.("q");
        if (q && btn.parentNode) btn.parentNode.insertBefore(q, btn);
        btn.remove();
      }
    }
  }
  function rebuildHighlights() {
    const canHighlight = hasHighlights();
    if (canHighlight) {
      window.CSS.highlights.delete("comment-open");
      window.CSS.highlights.delete("comment-loose");
      window.CSS.highlights.delete("comment-active");
      window.CSS.highlights.delete("comment-loose-active");
    }
    highlighted = [];
    const all = canHighlight ? new window.Highlight() : null;
    const loose = canHighlight ? new window.Highlight() : null;
    const panel = document.getElementById("docs");
    for (const view of panel && panel.querySelectorAll ? panel.querySelectorAll(".docview[data-threads]") : []) {
      const md = view.querySelector(".docmd");
      if (!md) continue;
      const { text, map } = walk(md);
      const articles = new Map([...view.querySelectorAll("article[data-thread]")].map(a => [a.dataset.thread, a]));
      // The page opened on ?thread=c7 marks it active once: remember it, or the next refresh would drop it
      const marked = !lastActive && view.querySelector("article[data-thread].active");
      if (marked) lastActive = { id: marked.dataset.thread, doc: view.dataset.doc, poll: panel.dataset.poll };
      if (lastActive && lastActive.doc === view.dataset.doc) {
        const article = articles.get(lastActive.id);
        if (article) articles.forEach(a => a.classList.toggle("active", a === article));
      }
      const matches = [];
      const byThread = new Map();
      highlighted.push({ md, view, map, matches, byThread });
      for (const thread of JSON.parse(view.dataset.threads)) {
        if (!thread.anchor) continue;
        const info = decodePlace(thread);
        const match = locateThread(text, thread);
        const article = articles.get(thread.id);
        if (article && info.kind === "absent" && thread.state === "open") {
          article.classList.toggle("detached", !!match.detached);
          article.classList.toggle("ambiguous", !!match.ambiguous);
          const note = article.querySelector("p[data-detached-note]");
          if (note) {
            note.hidden = !(match.detached || match.ambiguous);
            note.textContent = match.ambiguous ? "text found more than once" : "text no longer in the document";
          }
        }
        if (info.kind === "place" && !info.loose) {
          const note = article?.querySelector("p[data-near]");
          if (note) {
            note.dataset.original ??= note.textContent;
            const near = match.how === "near";
            note.textContent = near ? note.dataset.near : note.dataset.original;
            note.hidden = !near && info.how === "same";
          }
        }
        if (match.detached || match.ambiguous) {
          setQuoteButtons(article, false);
          continue;
        }
        const start = map.pointAt(match.start, "start"), end = map.pointAt(match.end, "end");
        const ranges = [];
        if (start && end && document.createRange) {
          for (const span of map.spans) {
            if (span.synthetic || span.end <= match.start || span.start >= match.end || span.start === span.end) continue;
            const range = document.createRange();
            range.setStart(span.node, span.node === start.node ? start.offset : span.from);
            range.setEnd(span.node, span.node === end.node ? end.offset : span.to);
            ranges.push(range);
          }
        }
        if (!ranges.length) {
          setQuoteButtons(article, false);
          continue;
        }
        const entryMatch = { ...match, article, ranges };
        byThread.set(thread.id, entryMatch);
        setQuoteButtons(article, true);
        if (thread.state === "open") {
          if (canHighlight) {
            const bucket = match.loose ? loose : all;
            for (const range of ranges) bucket.add(range);
          }
          matches.push(entryMatch);
        }
      }
    }
    if (canHighlight) {
      window.CSS.highlights.set("comment-open", all);
      window.CSS.highlights.set("comment-loose", loose);
      paintActive();
    }
  }
  document.addEventListener("click", ev => {
    if (!highlighted.length || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const selection = window.getSelection();
    if (selection && !selection.isCollapsed) return;
    const entry = highlighted.find(item => item.md.contains(ev.target));
    if (!entry) return;
    let node, offset;
    if (document.caretPositionFromPoint) {
      const point = document.caretPositionFromPoint(ev.clientX, ev.clientY);
      if (!point) return;
      node = point.offsetNode; offset = point.offset;
    } else if (document.caretRangeFromPoint) {
      const range = document.caretRangeFromPoint(ev.clientX, ev.clientY);
      if (!range) return;
      node = range.startContainer; offset = range.startOffset;
    } else return;
    const at = entry.map.offsetAt(node, offset);
    let shortest = null;
    for (const match of entry.matches) {
      if (match.article && match.start <= at && at < match.end &&
          (!shortest || match.end - match.start < shortest.end - shortest.start)) shortest = match;
    }
    if (shortest) activate(shortest.article, entry.view);
  });

  function selection() {
    const s = window.getSelection();
    if (!s || s.isCollapsed || !s.rangeCount) return null;
    const range = s.getRangeAt(0);
    const host = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
    const md = host.closest(".docmd");
    if (!md || !md.contains(range.endContainer)) return null;
    const view = md.closest(".docview");
    if (!view || view.dataset.readOnly || view.classList?.contains("doc-history")) return null;
    return { range, md, view };
  }

  const button = document.createElement("button");
  button.id = "comment-sel";
  button.type = "button";
  button.textContent = "💬 Comment";
  button.hidden = true;
  document.body.appendChild(button);

  let dictateButton = null;
  if (window.SpeechRecognition || window.webkitSpeechRecognition) {
    dictateButton = document.createElement("button");
    dictateButton.id = "comment-dictate";
    dictateButton.type = "button";
    dictateButton.textContent = "🎙";
    dictateButton.setAttribute("aria-label", "Dictate a comment");
    dictateButton.title = "Comment on the selection by dictating";
    dictateButton.hidden = true;
    document.body.appendChild(dictateButton);
  }

  function place() {
    const q = selection();
    button.hidden = !q;
    if (dictateButton) dictateButton.hidden = !q;
    if (!q) return;
    const r = q.range.getBoundingClientRect();
    const reply = document.getElementById("quote-reply");
    const other = reply && !reply.hidden ? reply : null;
    const width = button.offsetWidth + (dictateButton ? dictateButton.offsetWidth + 6 : 0)
      + (other ? other.offsetWidth + 6 : 0);
    const height = Math.max(button.offsetHeight, dictateButton ? dictateButton.offsetHeight : 0,
      other ? other.offsetHeight : 0);
    const below = r.bottom + 6 + height <= window.innerHeight - 8;
    const top = below ? r.bottom + 6 : Math.max(8, r.top - height - 6);
    const left = Math.max(8, Math.min(r.left, window.innerWidth - width - 8));
    button.style.top = `${top}px`;
    button.style.left = `${left}px`;
    let nextLeft = left + button.offsetWidth + 6;
    if (dictateButton) {
      dictateButton.style.top = `${top}px`;
      dictateButton.style.left = `${nextLeft}px`;
      nextLeft += dictateButton.offsetWidth + 6;
    }
    if (other) {
      const replyTop = `${top}px`, replyLeft = `${nextLeft}px`;
      if (other.style.top !== replyTop) other.style.top = replyTop;
      if (other.style.left !== replyLeft) other.style.left = replyLeft;
    }
  }
  // Reply places itself on its own schedule. Observe that button so neither handler
  // can leave the pair overlapping, regardless of which selection callback ran last.
  new MutationObserver(records => {
    if (records.some(r => r.target.id === "quote-reply" ||
        [...r.addedNodes].some(n => n.id === "quote-reply"))) requestAnimationFrame(place);
  }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["style", "hidden"] });
  document.addEventListener("selectionchange", () => requestAnimationFrame(place));
  document.addEventListener("scroll", () => requestAnimationFrame(place), true);
  window.addEventListener("resize", () => requestAnimationFrame(place));

  let box = null;
  function close() {
    if (!box) return;
    const focus = box._returnFocus;
    box.remove();
    box = null;
    if (focus && focus.isConnected) focus.focus();
  }
  function instance() {
    const panel = document.getElementById("docs");
    const url = new URL(panel.dataset.poll, location.href);
    return decodeURIComponent(url.pathname.slice("/fragment/docs/".length));
  }
  function open(view, mode, value = {}) {
    close();
    const name = instance();
    const pid = "p-" + Array.from(crypto.getRandomValues(new Uint8Array(8)), n => n.toString(16).padStart(2, "0")).join("");
    const artifact = !!view.hasAttribute?.("data-art-comment");
    const fields = mode === "edit" ? { pid: value.pid } : mode === "reply" ? { pid, thread: value.thread }
      : { pid, doc: view.dataset.doc, sha: value.sha ?? view.dataset.sha,
          ...(artifact && !value.anchor ? {} : { anchor: JSON.stringify(value.anchor || null) }) };
    const draftKey = `shaft.draft.comment.${JSON.stringify([name, view.dataset.doc, mode,
      mode === "edit" ? value.pid : mode === "reply" ? value.thread : value.anchor || null])}`;
    const form = document.createElement("form");
    form.id = "comment-box";
    form.setAttribute("role", "dialog");
    form.setAttribute("aria-label", artifact ? "Artifact comment" : "Document comment");
    form._returnFocus = document.activeElement;
    form.innerHTML = '<p class="comment-quote"></p><div><label for="comment-text">Comment</label>' +
      '<div class="dictation-field"><textarea id="comment-text" name="text" rows="4" required></textarea></div></div>' +
      // When it goes: now (a chat message, answered now), in its next cycle (its inbox),
      // or not sent (no reply starts, but the instance's copy holds it: it can read it).
      '<fieldset class="comment-send"><legend></legend>' +
      '<label><input type="radio" name="when" value="now" checked> now</label>' +
      '<label><input type="radio" name="when" value="cycle"> in its next cycle</label>' +
      '<label><input type="radio" name="when" value="keep"> don&#39;t send</label></fieldset>' +
      '<p class="comment-result" role="status"></p><div class="comment-actions"><button type="submit">Save</button>' +
      '<button type="button" data-comment-cancel>Cancel</button>' +
      '<button type="button" data-comment-discard>Discard</button></div>';
    form.querySelector(".comment-quote").textContent = mode === "edit" ? "editing your note"
      : mode === "reply" ? `reply in ${value.thread}` : value.anchor ? (value.quote ?? value.anchor.exact)
        : artifact ? "the whole artifact" : "the whole document";
    const textarea = form.querySelector("textarea");
    textarea.value = value.text || "";
    const send = form.querySelector(".comment-send");
    const choices = [...send.querySelectorAll("input")];
    const when = () => (choices.find(c => c.checked) || choices[0]).value;
    const choose = (v) => choices.forEach(c => { c.checked = c.value === v; });
    const save = form.querySelector("button[type=submit]");
    let keptDraft;
    try {
      keptDraft = localStorage.getItem(draftKey);
      const draft = JSON.parse(keptDraft);
      // `send` (true/false): a draft kept before Next cycle existed
      const kept = ["now", "cycle", "keep"].includes(draft && draft.when) ? draft.when
        : typeof (draft && draft.send) === "boolean" ? (draft.send ? "now" : "keep") : null;
      if (draft && typeof draft.text === "string" && kept && /^p-[0-9a-f]{16}$/.test(draft.pid)) {
        textarea.value = draft.text;
        choose(kept);
        fields.pid = draft.pid;
        if (mode === "new" && typeof draft.sha === "string") fields.sha = draft.sha;
      }
    } catch (e) { /* no readable draft */ }
    function label() {
      save.textContent = mode === "edit" ? "Save note"
        : { now: "Send comment", cycle: "Send for its next cycle", keep: "Save without sending" }[when()];
    }
    function draftValue() {
      return JSON.stringify({ text: textarea.value, when: when(), pid: fields.pid, sha: fields.sha, revision: Math.random() });
    }
    function saveDraft(typing) {
      try {
        if (!typing && localStorage.getItem(draftKey) !== keptDraft) return;
        if (textarea.value) {
          keptDraft = draftValue();
          localStorage.setItem(draftKey, keptDraft);
        } else {
          keptDraft = null;
          localStorage.removeItem(draftKey);
        }
      } catch (e) { /* no storage: no draft kept */ }
    }
    function clearDraft(draft) {
      try {
        if (draft && localStorage.getItem(draftKey) === draft) localStorage.removeItem(draftKey);
      } catch (e) { /* none */ }
    }
    textarea.addEventListener("input", () => saveDraft(true));
    choices.forEach(c => c.addEventListener("change", () => { label(); saveDraft(); }));
    label();
    send.querySelector("legend").textContent = `Send to ${name}`;
    if (mode === "edit") send.remove();
    form.querySelector("[data-comment-cancel]").addEventListener("click", () => close());
    form.querySelector("[data-comment-discard]").addEventListener("click", () => {
      clearDraft(keptDraft);
      close();
    });
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (form.dataset.busy) return;
      const save = form.querySelector("button[type=submit]");
      const result = form.querySelector(".comment-result");
      const body = new URLSearchParams({ ...fields, text: textarea.value });
      if (mode !== "edit" && when() !== "keep") body.set("send", when() === "now" ? "1" : "cycle");
      // beside a thread's own page: sent now, it goes into that thread, not the current one
      const thread = window.shaftWeb && window.shaftWeb.cid && window.shaftWeb.cid();
      if (thread) body.set("cid", thread);
      const submittedDraft = keptDraft;
      form.dataset.busy = "1";
      save.disabled = true;
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), 30000);
      const api = window.shaftWeb;
      try {
        const r = await fetch(`/docs/${encodeURIComponent(name)}/comment${mode === "edit" ? "/edit" : ""}`, {
          method: "POST", credentials: "same-origin", signal: ctl.signal,
          headers: { "X-CSRF-Token": api.csrf(), "Content-Type": "application/x-www-form-urlencoded" }, body,
        });
        if (api.pairAgain(r)) return;
        const message = api.textOf(await r.text()) || (r.ok ? "done" : `HTTP ${r.status}`);
        if (!r.ok) { result.textContent = message; return; }
        clearDraft(submittedDraft);
        api.toast(message);
        if (box === form) {
          // Only the submitted snapshot was saved; keep any text typed while the request was in flight.
          if (textarea.value !== body.get("text")) {
            result.textContent = `The earlier version was ${body.has("send") ? "sent" : "saved"}. Your later text is still here.`;
          } else close();
        }
        // a sent artifact comment went to the artifact's own thread: the page goes there (web.js commentSaved)
        if (api.commentSaved) api.commentSaved(r, view.dataset.doc);
        else api.refreshDocs();
      } catch (e) {
        result.textContent = `No answer: ${e.message}. Submit again to retry safely.`;
      } finally {
        clearTimeout(timer);
        delete form.dataset.busy;
        save.disabled = false;
      }
    });
    box = form;
    document.body.appendChild(form);
    window.getSelection().removeAllRanges();
    button.hidden = true;
    if (dictateButton) dictateButton.hidden = true;
    textarea.focus();
    if (value.dictate) {
      const start = () => {
        if (box !== form) return false;
        const mic = form.querySelector("button.dictate");
        if (!mic || mic.hidden) return false;
        if (mic.getAttribute?.("aria-pressed") !== "true") mic.click();
        return true;
      };
      window.shaftWeb?.refreshDictation?.();
      if (!start()) requestAnimationFrame(() => {
        window.shaftWeb?.refreshDictation?.();
        start();
      });
    }
  }
  function selected(dictate = false) {
    const q = selection();
    if (!q || !q.view) return;
    const { text, map } = walk(q.md);
    const start = map.offsetAt(q.range.startContainer, q.range.startOffset);
    const end = map.offsetAt(q.range.endContainer, q.range.endOffset);
    if (start === undefined || end === undefined) return;
    const anchor = anchorOf(text, start, end);
    if (anchor) open(q.view, "new", dictate === true ? { anchor, dictate: true } : { anchor });
  }
  button.addEventListener("mousedown", ev => { ev.preventDefault(); selected(); });
  button.addEventListener("touchend", ev => { ev.preventDefault(); selected(); });
  button.addEventListener("click", () => selected());
  if (dictateButton) {
    dictateButton.addEventListener("mousedown", ev => { ev.preventDefault(); selected(true); });
    dictateButton.addEventListener("touchend", ev => { ev.preventDefault(); selected(true); });
    dictateButton.addEventListener("click", () => selected(true));
  }
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape" && box) { ev.preventDefault(); ev.stopImmediatePropagation(); close(); }
  }, true);

  let pendingThread = null;
  window.shaftComments.openDeck = (view, anchor, quote, sha) => open(view, "new", { anchor, quote, sha });
  window.shaftComments.revealDeck = (view, id) => {
    const article = document.getElementById("thread-" + id);
    if (article && view.contains(article)) activate(article, view);
  };
  function revealThread() {
    if (!pendingThread) return;
    const panel = document.getElementById("docs");
    const view = panel && panel.querySelector(".docview");
    if (!view || view.dataset.doc !== pendingThread.doc) return;
    const article = document.getElementById(`thread-${pendingThread.id}`);
    if (!article || !view.contains(article)) return;
    activate(article, view);
    pendingThread = null;
  }
  document.addEventListener("shaft:swapped", ev => {
    if (ev.target.id !== "docs") return;
    rebuildHighlights();
    const deck = ev.target.querySelector?.("[data-deck-threads]");
    if (deck && lastActive?.doc === deck.dataset.doc && lastActive.poll === ev.target.dataset.poll) {
      for (const article of deck.querySelectorAll("article[data-thread]"))
        article.classList.toggle("active", article.dataset.thread === lastActive.id);
    }
    revealThread();
  });
  function initComments() {
    rebuildHighlights();
    if (typeof location === "undefined" || !/[?&]art=/.test(location.search || "")) return;
    const params = new URL(location.href).searchParams;
    if (params.has("art") && params.has("thread")) {
      pendingThread = { doc: `notes/artifacts/${params.get("art")}/`, id: params.get("thread") };
      revealThread();
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initComments, { once: true });
  else initComments();
  document.addEventListener("click", ev => {
    const target = ev.target.closest && ev.target.closest("[data-comment-doc], [data-reply-thread], [data-edit-post], [data-chat-turn], [data-open-doc], [data-open-artifact], [data-deck-go], [data-quote-go]");
    if (!target || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    if (target.matches("[data-open-doc], [data-open-artifact]")) {
      const doc = target.dataset.openDoc ?? `notes/artifacts/${target.dataset.openArtifact}/`;
      pendingThread = target.dataset.openThread ? { doc, id: target.dataset.openThread } : null;
      requestAnimationFrame(revealThread);
      return; // web.js owns the document URL and the panel's visibility.
    }
    if (target.matches("[data-chat-turn]")) {
      const match = /#(\d+)$/.exec(target.dataset.chatTurn);
      const turn = match && document.querySelector(`.feed [data-k="a${Number(match[1])}"], .feed [data-k="u${Number(match[1])}"]`);
      if (turn) {
        ev.preventDefault();
        const closeDocs = document.querySelector("[data-close-docs]");
        if (closeDocs) closeDocs.click();
        turn.scrollIntoView({ block: "center" });
      }
      return;
    }
    const view = target.closest(".docview");
    if (!view) return;
    ev.preventDefault();
    if (target.matches("[data-quote-go]")) {
      const article = target.closest("article[data-thread]");
      const entry = highlighted.find(item => item.view === view);
      const located = article && entry && entry.byThread.get(article.dataset.thread);
      if (article) activate(article, view, { scrollCard: false });
      if (located && located.ranges.length && !entry.md.hidden) {
        const node = located.ranges[0].startContainer;
        const el = node.nodeType === 1 ? node : node.parentElement || node.parentNode;
        if (el && el.scrollIntoView) el.scrollIntoView({ block: "center" });
      }
      if (article && !ev.target.closest?.("q")) {
        view.querySelector("form.docedit")?._docEditor?.reveal?.(article.dataset.thread);
      }
    } else if (target.matches("[data-deck-go]")) {
      window.shaftWeb?.goDeck?.(view, JSON.parse(target.dataset.deckGo));
    } else if (target.matches("[data-reply-thread]")) open(view, "reply", { thread: target.dataset.replyThread });
    else if (target.matches("[data-edit-post]")) {
      const post = [...view.querySelectorAll(".post[data-pid]")].find(p => p.dataset.pid === target.dataset.editPost);
      if (post) open(view, "edit", { pid: target.dataset.editPost, text: post.dataset.text ?? post.textContent.trim() });
    } else {
      // On an artifact, "Comment on the selection" carries the text its page reported (web.js, artifacts.SELECTION_JS)
      let anchor = null;
      try { anchor = target.dataset.anchor ? JSON.parse(target.dataset.anchor) : null; } catch (e) { anchor = null; }
      open(view, "new", anchor ? { anchor } : {});
    }
  });
})();

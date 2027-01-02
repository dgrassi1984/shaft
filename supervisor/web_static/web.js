// SHAFT web UI behaviour. No inline script anywhere (the CSP forbids it): pages declare what they
// need with data- attributes, and this file binds it once.
//   data-poll="/fragment/…"  the element's content is refreshed from that URL every 2 s while the tab is visible
//   <form data-post="/…">    sent with fetch as a POST carrying the CSRF token; data-confirm asks first (data-confirm-type:
//                            the operator types that word instead of clicking OK), data-after="home" goes to / after,
//                            ="open-thread" opens the thread its answer names (data-cid), ="close" shuts its menu,
//                            ="thread-ended" leaves a thread's own page that can no longer write, ="cleared"
//                            closes the earlier messages a cleared conversation had open; data-reset
//                            clears it once sent, data-diff="/preview/…" shows the diff with Apply and Back (nothing
//                            is saved until Apply); data-timeout is seconds to wait, from the server's own limit;
//                            data-check names the page a lost answer tells you to look at. The composer (its
//                            input[name=mid]) can be sent again; data-guard asks before leaving with an unsaved edit,
//                            data-keep keeps its text in this browser until it is saved. The reply is a toast and
//                            the polled parts refresh
//   data-open-artifact       opens the chat drawer at ?art=<slug>, optionally with data-open-thread
//   data-art-picker          picks a sandboxed preview; data-art-catalog and option versions show server marks
//   data-art-frame           one independently polled preview; retain the live iframe if its artifact disappears
//   data-row                 a saved form replaces only its nearest row with the server's new value and token
// Listeners are delegated from the document, so content swapped in by a poll needs no re-binding.
(() => {
  "use strict";
  if (window.__shaftWeb) return;          // loaded once per page, whatever happens
  window.__shaftWeb = true;

  const csrf = () => (document.querySelector('meta[name="csrf"]') || {}).content || "";

  function pairAgain(r) {
    if ((r.status !== 401 && r.status !== 403) || r.headers.get("X-Shaft-Pair") !== "required") return false;
    location.assign("/");                         // the pairing form; local drafts stay until a successful send
    return true;
  }

  function fullText(html) {
    return new DOMParser().parseFromString(html, "text/html").body.textContent.trim();
  }

  function textOf(html) {                    // for a toast or a note: the first 300 characters
    return fullText(html).slice(0, 300);
  }

  // Live regions exist, empty, from the start: a region created already filled is not read out.
  function region(id, role) {
    let box = document.getElementById(id);
    if (!box) {
      box = document.createElement("div");
      box.id = id;
      box.setAttribute("role", role);
      box.setAttribute("aria-live", role === "alert" ? "assertive" : "polite");
      document.body.appendChild(box);
    }
    return box;
  }
  function announce(text) {                       // for VoiceOver only (visually hidden): a reply that arrived
    const box = region("announce", "status");
    box.textContent = "";
    clearTimeout(box._t);                         // two at once: the newer one is read, not whichever timer ran last
    box._t = setTimeout(() => { box.textContent = text; }, 50);
  }

  function toast(text, bad, undo) {
    const box = region("toast", "status");
    box.setAttribute("role", bad ? "alert" : "status");
    box.setAttribute("aria-live", bad ? "assertive" : "polite");
    box.textContent = text;
    box.className = bad ? "bad show" : "show";
    if (undo) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Undo";
      button.addEventListener("click", undo, { once: true });
      box.append(" · ", button);
    }
    clearTimeout(box._t);
    box._t = setTimeout(() => { box.className = ""; box.textContent = ""; }, undo ? 6000 : bad ? 10000 : 5000);
  }

  document.addEventListener("click", async (ev) => {
    const button = ev.target.closest("[data-changelog]");
    if (!button) return;
    const dialog = document.createElement("dialog");
    dialog.className = "changelog";
    dialog.setAttribute("aria-labelledby", "changelog-title");
    dialog.innerHTML = '<header><h1 id="changelog-title">What\'s new</h1>' +
      '<button type="button" data-close-changelog autofocus>Close</button></header>' +
      '<div class="changelog-body" aria-live="polite"><p>Loading…</p></div>';
    const body = dialog.querySelector(".changelog-body");
    dialog.querySelector("[data-close-changelog]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (e) => {
      if (e.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dialog.close();
    });
    dialog.addEventListener("keydown", (e) => e.stopPropagation());   // the rail's sheet must not trap Tab or Escape
    dialog.addEventListener("close", () => { dialog.remove(); syncSheets(); button.focus(); });
    document.body.appendChild(dialog);
    dialog.showModal();
    try {
      const r = await fetch("/fragment/changelog", { cache: "no-store" });
      if (pairAgain(r)) return;
      if (!r.ok) throw new Error("changelog unavailable");
      body.innerHTML = await r.text();
    } catch (_) {
      body.textContent = "Could not load release notes. Close and try again.";
    }
  });

  let reloading = false;
  const reloadFailure = "shaft.reload.failure";
  async function hardReload() {
    if (reloading) return;
    reloading = true;
    toast("Clearing the app's cache…");
    const failed = new Set();
    // The worker is updated, not unregistered: unregistering it would drop this device's push subscription
    // (notifications), which belongs to the registration. Pages come from the network anyway (sw.js).
    try {
      const registrations = await navigator.serviceWorker.getRegistrations();
      for (const reg of registrations) {
        try { await reg.update(); } catch (e) { failed.add("service worker update"); }
      }
    } catch (e) { failed.add("service worker update"); }
    try {
      const keys = await caches.keys();
      // An unchanged worker does not reinstall: its shell (especially /offline) must survive the reload.
      const active = "shaft-" + (document.querySelector('meta[name="static-version"]') || {}).content;
      for (const key of keys.filter(k => k.startsWith("shaft-") && k !== active)) {
        try { await caches.delete(key); } catch (e) { failed.add("app cache deletion"); }
      }
    } catch (e) { failed.add("app cache deletion"); }
    if (failed.size) {
      const message = `Reloaded, but failed: ${[...failed].join("; ")}.`;
      try { sessionStorage.setItem(reloadFailure, message); }
      catch (e) { toast(`${message} Could not save this notice for after reload.`, true); }
    }
    location.reload();
  }
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-hard-reload]");
    if (!b) return;
    ev.preventDefault();
    return hardReload();
  });

  // A failed refresh is said, above the content it would have replaced (which stays, marked stale): an empty or
  // frozen panel must never pass for "nothing to show".
  function stale(el, why) {
    let note = el.previousElementSibling;
    if (!note || !note.classList.contains("stale-note")) {
      note = document.createElement("p");
      note.className = "stale-note bad";
      note.setAttribute("role", "status");
      el.parentNode.insertBefore(note, el);
    }
    note.textContent = why;
    el.classList.add("stale");
  }

  function fresh(el) {
    const note = el.previousElementSibling;
    if (note && note.classList.contains("stale-note")) note.remove();
    el.classList.remove("stale");
  }

  // The server was updated while this page stayed open (a phone keeps an app's page for days): it says so, once.
  function checkVersion(r) {
    const mine = (document.querySelector('meta[name="static-version"]') || {}).content;
    const theirs = r.headers.get("X-Shaft-Static");
    if (!mine || !theirs || mine === theirs || document.getElementById("updated")) return;
    const bar = document.createElement("div");
    bar.id = "updated";
    bar.setAttribute("role", "status");
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = "SHAFT was updated — reload";
    b.setAttribute("data-hard-reload", "");
    bar.appendChild(b);
    document.body.appendChild(bar);
  }

  function toBottom(el) {
    el._atBottom = true;
    const box = el.closest("[data-scroll]");
    if (box) { box.scrollTop = box.scrollHeight; el._top = box.scrollTop; }
    else window.scrollTo(0, document.body.scrollHeight);
  }

  // What a refresh must not replace: text being selected (to quote it) — except in a keyed feed, whose morph leaves the
  // message holding the selection as it is (a selection left in the chat stopped its refresh for good) —, a document
  // being edited (Save's check says if it changed), a field being typed in (a new document's name).
  // An editor counts while it is on screen or holds unsaved text: one left open, unchanged, in a closed documents
  // sheet stopped the panel's refresh for the rest of the visit (no new-document badge, nothing opened on its own).
  let railGeneration = 0, railInteraction = null, railMoving = false;
  function busyIn(el) {
    // Keep the SHA that was shown alongside the restore action until the reader navigates.
    if (el.id === "docs" && el.dataset.shown === el.dataset.poll && el.querySelector?.("[data-doc-version]")) return true;
    if (el.querySelectorAll(".conversation-switcher:not([hidden])").length) return true;
    if (el.classList.contains("rail") && (railInteraction || railMoving || railMenu)) return true;
    if (selectingIn(el) && !el.dataset.keyed) return true;
    if ([...el.querySelectorAll(".editing")].some(v => v._docMode
      ? docDirty(v) || !!v.querySelector("form.docedit")?.dataset?.busy
      : v.getClientRects().length || editDirty(v))) return true;
    const typing = document.activeElement;
    return !!(typing && el.contains(typing) && typing.matches("input, textarea"));
  }
  function editDirty(view) {
    const box = view.querySelector("form.docedit textarea"), raw = view.querySelector("textarea.raw");
    // The WYSIWYG editor holds its text until a save asks: its own dirty flag counts too.
    return !!box && !!raw && (box.value !== raw.value || !!view.querySelector("form.docedit")?._docEditor?.isDirty?.());
  }

  // The network. A refresh sends the version it has (If-None-Match) and an unchanged one costs a 304;
  // it gives up after 15 s; a failure backs off (up to 30 s) and is said once, at the top, not under every panel;
  // the connection coming back or the app coming to the front refreshes at once.
  const POLL_LIMIT_MS = 15000;
  const net = { down: new Set() };
  function netNote(text) {
    let n = document.getElementById("netnote");
    if (!text) { if (n) n.remove(); return; }
    if (!n) {
      n = document.createElement("div");
      n.id = "netnote";
      n.setAttribute("role", "status");
      document.body.appendChild(n);
    }
    n.textContent = text;
  }

  // Replace a keyed feed's items one by one (data-k): what did not change stays in place, with its scroll, its open
  // strips and anything the page added to it (copy buttons); a turn being sent stays until its own turn arrives —
  // the one with its message id (data-mid): one whose turn came in a refresh before its send returned stayed beside
  // it, "sending…", for good. An item holding the selection is not replaced: false then, and the caller asks again.
  function morph(el, html) {
    const next = new DOMParser().parseFromString(`<!doctype html><body>${html}`, "text/html").body;
    // The pinned cards arrive with the feed and are mounted above its scroll box.
    const slot = el.dataset?.follow && el.closest?.(".chat")?.querySelector("[data-card-slot]");
    const nodes = [...next.children];
    let cardsComplete = true;
    if (slot) {
      const incoming = nodes[0]?.hasAttribute?.("data-card-slot") ? nodes.shift() : null;
      cardsComplete = morphChildren(slot, incoming ? [...incoming.children] : []);
      syncPinnedCards(slot);
    }
    return morphChildren(el, nodes) && cardsComplete;
  }

  const MAIL_FIELDS = ["mail_to", "mail_cc", "mail_bcc", "mail_subject", "mail_text"];
  const mailHeaders = "textarea.mail-header";
  const nativeMailSizing = window.CSS?.supports("field-sizing", "content");
  function sizeMailHeaders(root) {
    if (!nativeMailSizing) root.querySelectorAll(mailHeaders).forEach(box => grow(box, Infinity));
  }
  window.addEventListener("resize", () => sizeMailHeaders(document));
  function mailField(root, name) {
    return root.querySelector(`[name="${name}"]`);
  }
  function mailDirty(draft) {
    return MAIL_FIELDS.some(name => {
      const f = mailField(draft, name);
      return !!f && f.value !== f.defaultValue;
    });
  }
  function syncMailParts(draft, nextDraft) {
    for (const sel of [".mail-from", ".mail-formatted", ".mail-attachments", ".mail-link"]) {
      const cur = draft.querySelector(sel);
      const nxt = nextDraft.querySelector(sel);
      if (cur && nxt) cur.replaceWith(nxt);
      else if (cur) cur.remove();
      else if (nxt) {
        if (sel === ".mail-from") mailField(draft, "mail_version")?.after(nxt);
        else if (sel === ".mail-formatted") draft.querySelector('label[for^="mail-text-"]')?.before(nxt);
        else draft.appendChild(nxt);
      }
    }
  }
  function applyMailIncoming(answer, incoming, keepMine) {
    const draft = answer.querySelector(".question-draft");
    if (!draft || !incoming) return;
    const ver = mailField(draft, "mail_version");
    const nextVer = mailField(incoming, "mail_version");
    if (!keepMine) {
      for (const name of MAIL_FIELDS) {
        const cur = mailField(draft, name);
        const nxt = mailField(incoming, name);
        if (cur && nxt) {
          cur.defaultValue = nxt.value;
          cur.value = nxt.value;
        }
      }
    }
    syncMailParts(draft, incoming);       // the files and formatting are Gmail's in both cases: no field here edits them
    if (ver && nextVer) {
      ver.defaultValue = nextVer.value;
      ver.value = nextVer.value;
    }
    delete answer._mailIncoming;
    const notice = answer.querySelector("[data-mail-conflict]");
    if (notice) notice.remove();
    if (!answer.dataset.busy) {
      answer.querySelectorAll("button[type=submit]").forEach(b => { b.disabled = false; });
    }
    sizeMailHeaders(draft);
  }
  function showMailConflict(answer, incoming) {
    answer._mailIncoming = incoming;
    let notice = answer.querySelector("[data-mail-conflict]");
    if (!notice) {
      notice = document.createElement("div");
      notice.className = "mail-conflict warn";
      notice.setAttribute("role", "status");
      notice.setAttribute("data-mail-conflict", "1");
      notice.dataset.mailConflict = "1";
      const p = document.createElement("p");
      p.textContent = "This draft was changed in Gmail while you were editing.";
      const actions = document.createElement("div");
      actions.className = "actions";
      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.className = "small";
      useBtn.setAttribute("data-mail-resolve", "theirs");
      useBtn.dataset.mailResolve = "theirs";
      useBtn.textContent = "Use Gmail's version";
      const keepBtn = document.createElement("button");
      keepBtn.type = "button";
      keepBtn.className = "small";
      keepBtn.setAttribute("data-mail-resolve", "mine");
      keepBtn.dataset.mailResolve = "mine";
      keepBtn.textContent = "Keep mine";
      actions.appendChild(useBtn);
      actions.appendChild(keepBtn);
      notice.appendChild(p);
      notice.appendChild(actions);
      const draft = answer.querySelector(".question-draft");
      if (draft) draft.appendChild(notice);
      else answer.appendChild(notice);
    }
    answer.querySelectorAll("button[type=submit]").forEach(b => { b.disabled = true; });
  }
  function syncMailDraft(answer, draft, nextDraft) {
    const ver = mailField(draft, "mail_version");
    const nextVer = mailField(nextDraft, "mail_version");
    if (!ver || !nextVer) return;
    if (ver.value === nextVer.value) {
      syncMailParts(draft, nextDraft);   // a file request can settle without changing the Gmail version
      return;
    }
    if (!mailDirty(draft) && !answer._mailIncoming) {
      applyMailIncoming(answer, nextDraft, false);
    } else {
      showMailConflict(answer, nextDraft);
    }
  }
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-mail-resolve]");
    if (!btn) return;
    const form = btn.closest("form[data-answer]");
    if (!form || !form._mailIncoming) return;
    const choice = btn.dataset?.mailResolve || btn.getAttribute("data-mail-resolve");
    applyMailIncoming(form, form._mailIncoming, choice === "mine");
  });

  function morphChildren(el, next) {
    const children = [...el.children];
    const arrived = new Set(next.map(n => n.dataset.mid).filter(Boolean));
    const sending = new Set(children.filter(c => c.classList.contains("sending") && !c.dataset.done
      && !arrived.has(c.dataset.mid)));
    const keyed = new Map(children.filter(c => !c.classList.contains("sending") && c.dataset.k)
      .map(c => [c.dataset.k, c]));
    const held = new Set(children.filter(c => selectingIn(c)));
    const kept = new Set();
    let complete = true;
    let cursor = el.firstElementChild;
    next.forEach(n => {
      const cur = keyed.get(n.dataset.k);
      // The stage has its own poll. Its key changes only when a different artifact is picked.
      const src = cur?.hasAttribute?.("data-art-stage") ? cur._src : n.outerHTML;
      let node = cur;
      if (cur && cur._src !== src && held.has(cur)) complete = false;   // selected: left as it is until it lets go
      else if (!cur || cur._src !== src) {
        node = document.importNode(n, true);
        node._src = src;
        if (cur) {
          if (cur.dataset.cardId) node.hidden = cur.hidden;
          if (cur.dataset.cardChat) node._cardChipScroll = cur.scrollLeft;
          // Keep the live answer form, including picks, Other, the draft edit and the id used for a retry.
          const answer = cur.querySelector("form[data-answer]");
          const nextAnswer = node.querySelector("form[data-answer]");
          if (answer && nextAnswer) {
            const focused = answer.contains(document.activeElement) ? document.activeElement : null;
            // The draft can arrive just after its card, and its signature can change with the grant.
            const draft = answer.querySelector(".question-draft");
            const nextDraft = nextAnswer.querySelector(".question-draft");
            if (draft && nextDraft) {
              if (mailField(draft, "mail_version") && mailField(nextDraft, "mail_version")) {
                syncMailDraft(answer, draft, nextDraft);
              } else {
                const sig = draft.querySelector(".draft-signature");
                const nextSig = nextDraft.querySelector(".draft-signature");
                if (sig && nextSig) sig.replaceWith(nextSig);
              }
            } else if (nextDraft) {
              answer.querySelector("fieldset").before(nextDraft);
            } else if (draft) {
              draft.remove();
            }
            nextAnswer.replaceWith(answer);
            node._answerFocus = focused;
          }
          const details = new Map([...cur.querySelectorAll("details[data-key]")].map(d => [d.dataset.key, d.open]));
          node.querySelectorAll("details[data-key]").forEach(d => {
            if (details.has(d.dataset.key)) d.open = details.get(d.dataset.key);
          });
          // Where each scrolling part was, and whether at its end: one at the end follows what is added (a reply's
          // activity), one scrolled up stays where its reader left it
          const scrolls = new Map([...cur.querySelectorAll("[data-scroll-key]")].map(d => [d.dataset.scrollKey,
            { top: d.scrollTop, left: d.scrollLeft, end: !cur.dataset.cardId && d.scrollTop + d.clientHeight >= d.scrollHeight - 4 }]));
          // Restore after insertion: detached elements have no scrollable layout.
          node._scrolls = scrolls;
          const clocks = new Map([...cur.querySelectorAll(".elapsed[data-since]")].map(d => [d.dataset.since, d.textContent]));
          node.querySelectorAll(".elapsed[data-since]").forEach(d => {
            if (clocks.has(d.dataset.since)) d.textContent = clocks.get(d.dataset.since);
          });
        } else if (node.classList.contains("turn") && node.classList.contains("it") && !node.classList.contains("live")) {
          const who = (node.querySelector(".who") || {}).firstChild;
          const name = who ? who.textContent.trim() : "It";
          const text = node.querySelector(".md p, .md li, .md h2, .md h3");
          const warn = node.querySelector("p.warn");   // a failed or stopped reply: not "replied" (2026-10-29)
          announce(text || !warn ? `${name} replied: ${((text || {}).textContent || "").slice(0, 200)}`
                                 : `${name}'s reply did not finish: ${warn.textContent.slice(0, 200)}`);
        }
      }
      if (node !== cursor) el.insertBefore(node, cursor);
      // What it replaces goes at once: left in place, the next item kept would be moved over it, and moving an
      // artifact's frame reloads it (a deck saved by hand went back to its first slide).
      if (cur && cur !== node) cur.remove();
      if (node !== cur) sizeMailHeaders(node);
      cursor = node.nextElementSibling;
      kept.add(node);
      if (node._cardChipScroll !== undefined) {
        node.scrollLeft = node._cardChipScroll;
        delete node._cardChipScroll;
      }
      if (node._answerFocus) {
        node._answerFocus.focus({preventScroll: true});
        delete node._answerFocus;
      }
      if (node._scrolls) {
        node.querySelectorAll("[data-scroll-key]").forEach(d => {
          const was = node._scrolls.get(d.dataset.scrollKey);
          if (was) {
            d.scrollTop = was.end ? d.scrollHeight : was.top;
            d.scrollLeft = was.left;
          }
        });
        delete node._scrolls;
      }
    });
    children.forEach(c => {
      if (kept.has(c) || sending.has(c)) return;
      if (held.has(c)) { complete = false; return; }  // gone from the chat, but selected: it goes once let go
      c.remove();
    });
    sending.forEach(c => el.appendChild(c));          // kept last, until the server's turn replaces it
    return complete;
  }

  const pinnedStateKey = "shaft.pinned-cards";
  function pinnedHistory() {
    try {
      const data = JSON.parse(localStorage.getItem(pinnedStateKey));
      if (Array.isArray(data)) return data.filter(item => Array.isArray(item) && typeof item[0] === "string")
        .slice(-64);
    } catch (e) { /* storage disabled or invalid */ }
    return [];
  }
  function syncPinnedCards(slot, toggle) {
    const row = slot.querySelector("[data-card-chat]");
    if (!row) return;
    const chat = row.dataset.cardChat;
    const history = pinnedHistory();
    if (slot._cardChat !== chat) {
      const saved = history.find(([cid]) => cid === chat)?.[1];
      slot._cardChat = chat;
      slot._cardOpen = typeof saved?.open === "string" ? saved.open : null;
      slot._cardSeen = new Map(Array.isArray(saved?.seen) ? saved.seen.slice(-34)
        .filter(item => Array.isArray(item) && typeof item[0] === "string" && Number.isInteger(item[1])) : []);
    }
    const seen = slot._cardSeen;
    const chips = [...row.querySelectorAll("[data-card-chip]")];
    const panels = [...slot.querySelectorAll("[data-card-id]")];
    const fresh = chips.filter(chip => !seen.has(chip.dataset.cardChip));
    if (toggle) slot._cardOpen = slot._cardOpen === toggle ? null : toggle;
    if (!panels.some(panel => panel.dataset.cardId === slot._cardOpen)) {
      slot._cardOpen = window.matchMedia("(min-width: 768px)").matches ? fresh.at(-1)?.dataset.cardChip || null : null;
    }
    for (const panel of panels) {
      panel.hidden = panel.dataset.cardId !== slot._cardOpen;
      if (!panel.hidden) seen.set(panel.dataset.cardId, Number(panel.dataset.cardRev));
    }
    for (const chip of chips) {
      const id = chip.dataset.cardChip;
      const rev = seen.get(id) || 0;
      seen.delete(id);
      seen.set(id, rev);
      chip.setAttribute("aria-expanded", String(id === slot._cardOpen));
      chip.querySelector(".card-dot").hidden = rev === Number(chip.dataset.cardRev);
    }
    const saved = { open: slot._cardOpen, seen: [...seen].slice(-34) };
    slot._cardSeen = new Map(saved.seen);
    try {
      localStorage.setItem(pinnedStateKey, JSON.stringify([...history.filter(([cid]) => cid !== chat),
        [chat, saved]].slice(-64)));
    } catch (e) { /* state remains in the current page */ }
  }

  document.addEventListener("click", async ev => {
    const chip = ev.target.closest?.("[data-card-chip]");
    if (chip) syncPinnedCards(chip.closest("[data-card-slot]"), chip.dataset.cardChip);
    const button = ev.target.closest?.("[data-card-op]");
    if (!button || button.disabled) return;
    const { cardOp, cardUrl, cid, id } = button.dataset;
    const change = async op => {
      button.disabled = true;
      const ctl = new AbortController();
      const limit = setTimeout(() => ctl.abort(), POLL_LIMIT_MS);
      try {
        const response = await fetch(cardUrl, { method: "POST", credentials: "same-origin", signal: ctl.signal,
          headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ cid, id, op }) });
        if (pairAgain(response)) return;
        const message = textOf(await response.text());
        if (!response.ok) { toast(message, true); return; }
        if (op === "close") toast(message, false, () => change("reopen"));
        else toast(message);
        document.dispatchEvent(new Event("shaft:refresh"));
        if (op === "artifact") openArtifact(response.headers.get("X-Shaft-Artifact"), "", button);
      } catch (e) {
        toast(`Could not change the card: ${e.message}`, true);
      } finally {
        clearTimeout(limit);
        button.disabled = false;
      }
    };
    await change(cardOp);
  });

  function poll(el) {
    const every = Number(el.dataset.every || 2000);
    // again: an action asked for a refresh while one was on its way. That one may hold the state from before the
    // action, so it is not shown, and the next one goes at once. Without it the refresh the action asked for was
    // cancelled by the one in flight (its finally reschedules), and dismissed alerts stayed up to 2 s more (2026-10-20).
    let running = false, timer = null, fails = 0, again = false;
    if (el.dataset.keyed || el.id === "docs") Array.from(el.children || []).forEach(c => { c._src = c.outerHTML; });
    const later = (ms) => { clearTimeout(timer); timer = setTimeout(tick, ms); };
    async function tick() {
      const url = el.dataset.poll;                  // read each time: the documents panel changes what it shows
      if (!el.isConnected) { unbind(); return; }    // a poll inside one that replaced it (a reply's activity)
      if (running) { again = true; return; }
      const hidden = document.visibilityState !== "visible";
      // Slower, not stopped: a hidden tab (the rail keeps the unread marks and the badge), a panel not on screen
      // (the documents: an instance's first document must still make it appear).
      const slow = (hidden ? 5 : 1) * (el.dataset.lazy && !el.getClientRects().length ? 6 : 1);
      if ((hidden && !el.dataset.hidden) || (el.dataset.visible && !el.getClientRects().length) || busyIn(el)) {
        later(every); return;
      }
      running = true;
      const generation = railGeneration;
      const artifact = el.hasAttribute?.("data-art-frame") && el.querySelector(DECK_FRAME);
      const deckRevision = artifact && deckHost(artifact).revision;
      const ctl = new AbortController();
      const limit = setTimeout(() => ctl.abort(), POLL_LIMIT_MS);
      try {
        // The feed's poll says when the page sent it: one that arrives after the page said it went away is not
        // watching (web_chat.watching)
        const headers = { ...(el.dataset.etag && el.dataset.etagUrl === url ? { "If-None-Match": el.dataset.etag } : {}),
                          ...(el.dataset.follow ? { "X-Shaft-At": String(Date.now()), "X-Shaft-Watching": sheet ? "0" : "1" } : {}) };
        const r = await fetch(url, { credentials: "same-origin", cache: "no-store", signal: ctl.signal, headers });
        if (pairAgain(r)) return;
        checkVersion(r);
        if (r.status >= 502 && r.status <= 504) {      // the proxy answered, SHAFT did not (Tailscale's 503): unreachable
          throw new Error(`its web service is not answering, HTTP ${r.status}`);
        }
        if (r.status === 304) {
          if (!again && el.dataset.poll === url) { fails = 0; recovered(); settled(el, url); }
          return;
        }
        const body = await r.text();
        if (r.ok) {
          fails = 0;
          if (artifact && (deckHost(artifact).writing || deckHost(artifact).revision !== deckRevision)) return;
          // Asked again now: an edit or a selection begun while this refresh was on its way must survive it (Codex)
          if (busyIn(el) || el.dataset.poll !== url || again || (el.classList.contains("rail") && generation !== railGeneration)) return;
          el.dataset.etag = r.headers.get("ETag") || "";
          el.dataset.etagUrl = url;
          if (body !== el.dataset.last) {               // unchanged: nothing replaced, nothing collapsed
            const focused = document.activeElement;
            const controls = 'button, a[href], summary'
              + (el.dataset.docPopout ? ', select[data-doc-mode-picker]' : '')
              + (el.dataset.follow ? ', [data-card-scroll]' : '');
            const focusKey = n => n.dataset.focus || n.getAttribute("href")
              || (n.closest("form[data-post]") || { dataset: {} }).dataset.post;
            const focusScope = (el.dataset.follow && el.closest?.(".chat")) || el;
            const restoreFocus = focused && focusScope.contains(focused) && focused.matches(controls);
            const key = restoreFocus ? focusKey(focused) : null;
            const open = new Set([...el.querySelectorAll("details[data-key][open]")].map(d => d.dataset.key));
            const hover = new Set([...el.querySelectorAll("details[data-key][open]")].filter(d => d._hover).map(d => d.dataset.key));
            const shut = new Set([...el.querySelectorAll("details[data-key]:not([open])")].map(d => d.dataset.key));
            const box = el.closest("[data-scroll]");      // a feed that scrolls in its own box (the chat), else the page
            const atBottom = box && box.scrollHeight > box.clientHeight
              ? box.scrollTop + box.clientHeight >= box.scrollHeight - 40
              : window.innerHeight + window.scrollY >= document.body.scrollHeight - 40;
            const oldKeys = new Set([...el.querySelectorAll(".turn[data-k]")].map(n => n.dataset.k));
            // The feed this follows to its end: its own, or the one it sits in (the running reply's activity)
            const follower = el.dataset.follow ? el : el.closest && el.closest("[data-follow]");
            // A feed in its own box knows whether it is followed (the scroll listener): near the end is not enough —
            // a reader who scrolled up a little is reading, and was pulled back down.
            const following = follower && box && typeof follower._atBottom === "boolean" ? follower._atBottom : atBottom;
            if (follower) follower._atBottom = following;
            if (el.dataset.docPopout) {
              el.querySelectorAll(".docview form.docedit").forEach(closeDocEditor);
            }
            // The drawer on an artifact is morphed by key, so its stage (and the frame in it) stays; an artifact's own
            // polled frame part keeps the live iframe when its address stays the same (swapArtifactFrame).
            const whole = el.dataset.keyed ? morph(el, body) !== false
              : el.id === "docs" && /[?&]art=/.test(url) ? morph(el, body) !== false
              : el.hasAttribute?.("data-art-frame") ? swapArtifactFrame(el, body)
              : (el.innerHTML = body, true);
            if (whole) el.dataset.last = body;
            else { delete el.dataset.last; delete el.dataset.etag; }   // a selected item kept: the next one brings it
            el.querySelectorAll("[data-poll]").forEach(inner => { if (!inner._tick) poll(inner); });
            el.querySelectorAll("details[data-key]").forEach(d => {
              if (open.has(d.dataset.key)) d.open = true;
              if (hover.has(d.dataset.key)) d._hover = true;
              if (shut.has(d.dataset.key)) d.open = false;
            });
            if (restoreFocus) {
              const target = [...focusScope.querySelectorAll(controls)].find(n => key && focusKey(n) === key)
                || (focused.closest("[data-card-id], [data-card-chat]") ? focusScope.querySelector("[data-card-chip]")
                  || document.querySelector(".chatmenu summary") : el.querySelector('details[data-key] summary'));
              if (target) target.focus({ preventScroll: true });
            }
            if (following && follower) toBottom(follower);
            // A poll inside the feed (the reply's activity) that says the reply ended: the feed brings the answer now
            if (follower && follower !== el && follower._tick && el.querySelector("[data-ended]")) follower._tick();
            const newBelow = !!box && [...el.querySelectorAll(".turn[data-k]")].some(n =>
              !oldKeys.has(n.dataset.k) && n.getBoundingClientRect().top >= box.getBoundingClientRect().bottom);
            el.dispatchEvent(new CustomEvent("shaft:swapped", { bubbles: true, detail: { newBelow } }));
          }
          settled(el, url);
          recovered();
        } else {
          fails += 1;
          net.down.add(el);
          stale(el, `Not refreshed: HTTP ${r.status} — ${textOf(body) || "no reason given"}`);
        }
      } catch (e) {                                    // no answer at all: the network, not this panel
        fails += 1;
        net.down.add(el);
        el.classList.add("stale");
        netNote(navigator.onLine === false ? "Offline — it refreshes when the connection is back"
          : `Cannot reach SHAFT: ${e.name === "AbortError" ? "no answer in 15 s" : e.message} — retrying`);
      } finally {
        clearTimeout(limit);
        running = false;
        if (again) { again = false; later(0); }
        else if (every > 15000) later(every * slow);        // keep the schedule of slower panels
        else later(Math.min(every * slow * 2 ** Math.min(fails, 4), 15000 * slow));   // back within 15 s
      }
    }
    function settled(el, url) {               // the documents show the one asked for: loading is over (a 304 too)
      if (el.hasAttribute?.("data-art-frame")) {
        const frame = el.querySelector(DECK_FRAME);
        if (frame && !el.querySelector("[data-art-missing]")) refreshDeck(frame);
      }
      if (typeof syncArtifacts === "function") syncArtifacts();
      if (el.id !== "docs" || el.dataset.poll !== url) return;
      el.dataset.shown = url;
      el.classList.remove("loading");
      el.removeAttribute("aria-busy");
    }
    function recovered() {
      fresh(el);
      net.down.delete(el);
      for (const panel of net.down) { if (!panel.isConnected) net.down.delete(panel); }
      if (!net.down.size) netNote("");
    }
    el._tick = tick;
    later(el.dataset.now ? 0 : every);                 // a first render without live data (the rail): fill it now
    const onVisible = () => { if (document.visibilityState === "visible") tick(); };
    // Back from the back-forward cache only: the first pageshow is the load itself, whose page is the newest there is
    // (it fetched every panel again at once, the whole chat included — 310 KB for a long one).
    const onShow = (ev) => { if (ev && ev.persisted) tick(); };
    const onOnline = () => { fails = 0; tick(); };
    const onRefresh = () => { if (running) again = true; else later(300); };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("pageshow", onShow);
    window.addEventListener("online", onOnline);
    document.addEventListener("shaft:refresh", onRefresh);
    function unbind() {                                // gone from the page: nothing of it stays behind
      clearTimeout(timer);
      if (!document.removeEventListener) return;
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("pageshow", onShow);
      window.removeEventListener("online", onOnline);
      document.removeEventListener("shaft:refresh", onRefresh);
    }
  }


  function bindHeartbeat(panel) {
    const nav = panel.closest("nav");
    const rail = nav.querySelector(".rail");
    const detail = nav.querySelector("#heartbeat-detail");
    const buttons = () => [...panel.querySelectorAll("[data-heartbeat-name]")];
    const inCycle = () => new Set([...rail.querySelectorAll("[data-in-cycle]")].map(el => el.dataset.name));
    let active = inCycle(), selected = null;
    const trigger = () => buttons().find(b => b.dataset.heartbeatName === selected);
    const open = () => detail.matches(":popover-open");

    function rings() {
      const now = Date.now();
      for (const button of buttons()) {
        const { heartbeatName, lastCycle, interval } = button.dataset;
        const cycling = active.has(heartbeatName);
        const seconds = (now - Date.parse(lastCycle)) / 1000;
        const progress = cycling ? 1 : interval && seconds > 0 ? Math.min(1, seconds / Number(interval)) : 0;
        button.classList.toggle("in-cycle", cycling);
        button.querySelector(".heartbeat-arc").setAttribute("stroke-dasharray", `${progress} 1`);
      }
    }

    function position() {
      if (!open()) return;
      const button = trigger();
      if (!button?.getClientRects().length) { detail.hidePopover(); return; }
      const row = button.getBoundingClientRect();
      detail.style.maxHeight = `${Math.max(0, row.top - 14)}px`;
      detail.style.left = `${Math.max(8, Math.min(row.left, window.innerWidth - detail.offsetWidth - 8))}px`;
      detail.style.bottom = `${window.innerHeight - row.top + 6}px`;
    }

    function content(button) {
      detail.replaceChildren(button.nextElementSibling.content.cloneNode(true));
      detail.setAttribute("aria-label", button.dataset.heartbeatName);
      button.setAttribute("aria-expanded", "true");
    }

    panel.addEventListener("click", ev => {
      const button = ev.target.closest("[data-heartbeat-name]");
      if (!button) return;
      ev.preventDefault();                         // use the invoker's light dismissal, with our own content and focus
      if (open() && selected === button.dataset.heartbeatName) { detail.hidePopover(); return; }
      trigger()?.setAttribute("aria-expanded", "false");
      selected = button.dataset.heartbeatName;
      content(button);
      if (!open()) detail.showPopover();
      if (button.getBoundingClientRect().top < detail.offsetHeight + 14) button.scrollIntoView({ block: "end" });
      position();
      detail.focus({ preventScroll: true });
    });
    detail.addEventListener("toggle", () => {
      if (open()) return;
      const button = trigger();
      button?.setAttribute("aria-expanded", "false");
      if (button?.getClientRects().length) button.focus({ preventScroll: true });
      selected = null;
    });
    document.addEventListener("keydown", ev => {
      if (ev.key !== "Escape" || !open()) return;
      ev.preventDefault();
      ev.stopImmediatePropagation();
      detail.hidePopover();
    }, true);
    panel.addEventListener("shaft:swapped", () => {
      rings();
      const button = trigger();
      if (open() && button) content(button);
      position();
    });
    rail.addEventListener("shaft:swapped", ev => {
      if (ev.target !== rail) return;
      const current = inCycle();
      const ended = [...active].some(name => !current.has(name));
      active = current;
      rings();
      position();
      if (ended) panel._tick();
    });
    nav.addEventListener("scroll", position, { passive: true });
    window.addEventListener("resize", position);
    let visible = !!panel.getClientRects().length;
    new ResizeObserver(() => {
      const shown = !!panel.getClientRects().length;
      if (shown && !visible) panel._tick();
      if (!shown && open()) detail.hidePopover();
      visible = shown;
    }).observe(panel);
    setInterval(() => {
      if (visible && document.visibilityState === "visible") rings();
    }, 60000);
  }


  // data-timeout is seconds and comes from the server's own limit (plus a grace the page added). Without it, a
  // chat with files waits longer than a plain form.
  function waitMsFor(form) {
    const asked = Number(form.dataset.timeout);
    if (asked > 0) return asked * 1000;
    return form.dataset.multipart ? 180000 : 30000;
  }

  // A lost answer. Only a chat send (the composer) carries an id the server will not apply twice. Every other action
  // may have happened — Cancel on a queued message carries its id too, and still may have —: say so, and where to
  // look, and never that it was not sent.
  const chatSend = (form) => /^\/chat\/[^/]+\/send$/.test(form.dataset.post || "");
  function lostAnswer(form, err, waitMs) {
    if (chatSend(form) && form.querySelector("input[name=mid]")) {
      return err.name === "AbortError" ? "No answer: sending it again is safe (it is not sent twice)"
        : `Not sent: ${err.message} — sending it again is safe`;
    }
    const where = form.dataset.check || "this page";
    if (err.name === "AbortError") {
      return `No answer within ${Math.round(waitMs / 1000)}s: it may still have happened — check ${where} before trying again`;
    }
    return `No answer (${err.message}): it may still have happened — check ${where} before trying again`;
  }

  // What a refusal box shows: this server's own refusal fragment, as it wrote it (escaped) — or, for a whole page (a
  // 403's notice page, the proxy's error) or plain text (413), only its words: a whole page landed inside the
  // document view, its navigation and all (W15, review 2026-10-24).
  function refusalNodes(r, body) {
    const html = (r.headers.get("Content-Type") || "text/html").toLowerCase().startsWith("text/html");
    if (html && !/^\s*<!doctype|<html[\s>]/i.test(body)) {
      return [...new DOMParser().parseFromString(body, "text/html").body.childNodes];
    }
    const doc = html ? new DOMParser().parseFromString(body, "text/html") : null;
    const notice = doc && doc.querySelector ? doc.querySelector("section.notice") : null;
    const words = (notice ? [...notice.querySelectorAll("h1, p")].map(n => n.textContent).join(" — ")
      : doc ? doc.body.textContent : body).replace(/\s+/g, " ").replace(/ — Back to app$/, "").trim();
    const p = document.createElement("p");
    p.textContent = words.slice(0, 600) || `HTTP ${r.status}`;
    return [p];
  }

  function showDiff(form, text) {
    const out = form.querySelector("[data-diff-out]");
    if (out) out.textContent = text;
    const step = form.querySelector("[data-diff-step]");
    if (step) step.hidden = false;
    const ask = form.querySelector("[data-diff-ask]");
    if (ask) ask.hidden = true;
    const show = form.querySelector("[data-diff-ask] button");
    if (show) show.disabled = true;             // Enter now submits Apply; the diff stays the one just shown
  }

  function hideDiff(form) {                     // Back, or the text changed: the box is kept, nothing was saved
    if (!form) return;
    const step = form.querySelector("[data-diff-step]");
    if (step) step.hidden = true;
    const out = form.querySelector("[data-diff-out]");
    if (out) out.textContent = "";
    const ask = form.querySelector("[data-diff-ask]");
    if (ask) ask.hidden = false;
    const show = form.querySelector("[data-diff-ask] button");
    if (show) show.disabled = false;
  }

  document.addEventListener("click", (ev) => {
    const back = ev.target.closest && ev.target.closest("[data-diff-back]");
    if (!back) return;
    hideDiff(back.closest("form"));
  });

  document.addEventListener("submit", async (ev) => {
    const form = ev.target.closest("form[data-post]");
    if (!form) return;
    ev.preventDefault();
    const mode = form._docMode;
    if (mode && mode !== "edit") return;
    const applying = ev.submitter && ev.submitter.hasAttribute && ev.submitter.hasAttribute("data-diff-apply");
    if (form.dataset.diff && !applying) {       // the diff first; Apply is what saves. No confirm over it.
      try {
        const d = await fetch(form.dataset.diff, {
          method: "POST", credentials: "same-origin",
          headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams(new FormData(form)),
        });
        if (pairAgain(d)) return;
        const text = fullText(await d.text());        // the whole diff, never cut like a toast
        if (!d.ok) { toast(`No diff: HTTP ${d.status} — ${text}`, true); return; }
        if (text === "(no change)") { toast("Nothing to save: no change"); return; }
        showDiff(form, text);
      } catch (e) {
        toast(`No diff: ${e.message}`, true);
      }
      return;
    }
    if (form.dataset.busy) return;                  // one at a time: a second Enter sent it twice (Codex review)
    if (form._mailIncoming) return;
    if (form._docEditorLoading) return;
    const docResult = form._docEditor && syncDocEditor(form);
    if (docResult && !docResult.ok) {
      delete form._afterDocSave;
      toast(docResult.error, true);
      return;
    }
    const cycleQuote = form.dataset.cycleFeedback;
    const box = form.querySelector("textarea[name=text]");
    const exactDoc = form._docEditor || form._docMarkdown ? docMarkdown(form) : null;
    if (cycleQuote && !box.value.trim()) return;
    const tooBig = filesRefused(form);
    if (tooBig) { toast(tooBig, true); return; }      // before uploading it all to hear so (a phone's video)
    if (form.dataset.confirmType) {                 // a word to type, not a click (shaft delete): the server checks it too
      const typed = window.prompt(`${form.dataset.confirm || ""}\n\nType ${form.dataset.confirmType} to confirm:`);
      if (typed === null) return;
      if (typed.trim() !== form.dataset.confirmType) { toast(`Not done: you typed "${typed}", not ${form.dataset.confirmType}`, true); return; }
      form.querySelector("input[name=confirm]").value = typed.trim();
    } else if (form.dataset.confirm && !form.dataset.diff && !window.confirm(form.dataset.confirm)) return;
    const buttons = [...form.querySelectorAll("button[type=submit]")].filter(b => !b.disabled);
    const queue = form.querySelector("input[name=queue]");
    if (queue && ev.submitter?.dataset.queue !== undefined) queue.value = ev.submitter.dataset.queue;
    // Next cycle: to its inbox, read in its next cycle — only from its button; Enter and Cmd-Enter never send so
    const background = form.querySelector("input[name=background]");
    // From <instance>'s composer only ever sends for the next cycle (data-always)
    if (background) background.value = ev.submitter?.dataset.background || background.dataset.always || "";
    if (form.dataset.draft) takeQuote(form);
    buttons.forEach(b => { b.disabled = true; });
    form.dataset.busy = "1";
    const typed = exactDoc ?? (box ? box.value : null); // what this send carries
    const mid = chatSend(form) || form.dataset.answer ? form.querySelector("input[name=mid]") : null;
    const mailVer = form.querySelector('[name="mail_version"]');
    const draftText = form.querySelector(".question-draft textarea[name=text]");
    if (mailVer && mid) {
      const currentMail = JSON.stringify([
        ...["mail_version", ...MAIL_FIELDS, "other"].map(name => mailField(form, name)?.value ?? ""),
        form.querySelector("input[name=picked]:checked")?.value ?? "",
      ]);
      if (form._mailDraft !== currentMail) mid.value = "";
      form._mailDraft = currentMail;
    } else if (draftText && mid) {
      // The same for a Chat draft edited after such a send: a new id, so the server says what was really sent.
      if (form._draftText !== draftText.value) mid.value = "";
      form._draftText = draftText.value;
    }
    if (cycleQuote && mid) {
      // Edited words are a new message: under the id of a send whose answer was lost, the server keeps the old ones.
      if (form._cycleText !== typed.trim()) mid.value = "";
      form._cycleText = typed.trim();
    }
    if (mid && !mid.value) mid.value = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
    const sentMid = mid ? mid.value : "";
    const destination = form._pendingCid !== undefined ? form._pendingCid : pageCid() || "from";
    const payload = new FormData(form);
    if (exactDoc !== null) payload.set("text", exactDoc);
    addDeckLooking(form, payload);
    if (cycleQuote) {
      // The chat endpoint takes the same quote and answer text as the native app's server formatter.
      const quote = cycleQuote.trim().split(/\r?\n/).map(line => ("> " + line).trimEnd()).join("\n");
      payload.set("text", quote + "\n\n" + typed.trim());
    }
    if (form._pendingCid !== undefined) payload.set("cid", form._pendingCid);
    // A document saved, deleted or commented on beside a thread goes to that thread's next message, not the current one
    if (/^\/docs\//.test(form.dataset.post) && pageCid() && !payload.has("cid")) payload.set("cid", pageCid());
    const replyIdentity = form.querySelector("input[name=in_reply_to]");
    if (replyIdentity) replyIdentity.remove();
    if (queue) queue.value = "";              // the next send chooses its own mode
    const retryOf = form.querySelector("input[name=retry_of]");
    if (retryOf) retryOf.value = "";           // only the Retry that set it
    if (background) background.value = "";
    const sentFiles = [...(form.querySelector("input[type=file]") || { files: [] }).files];
    if (form.dataset.draft && mid) {
      try {
        localStorage.setItem(draftKey(form), typed);
        // Keep pasted text bytes; other files need to be attached again after a reload.
        localStorage.setItem(pendingKey(form), JSON.stringify({ mid: sentMid, text: typed, cid: destination,
                                                                ...(replyIdentity ? {in_reply_to: replyIdentity.value} : {}),
                                                                files: sentFiles.filter(f => !pastedTexts.has(f)).map(f => f.name),
                                                                pasted: pastedRecords(sentFiles) }));
      } catch (e) { /* no storage: retry still works in this page */ }
    }
    // In-flight pasted text belongs to the pending attempt, not to the next draft.
    form._inflight = new Set(sentFiles);
    savePasted(form);
    const shown = form.dataset.draft ? pending(form, sentMid) : null;
    // The field empties as the "sending…" bubble appears: for a second the text was in both (iPad review P8). Its draft
    // and the attempt stay saved; a send that fails puts the text back (unsent()).
    if (shown && box) { box.value = ""; grow(box); }
    const unsent = () => {
      if (replyIdentity && !form.querySelector("input[name=in_reply_to]")) form.append(replyIdentity);
      if (!shown || !box || box.value === typed) return;
      box.value = box.value ? `${typed}\n\n${box.value}` : typed;   // what was typed meanwhile stays after it
      grow(box);
    };
    const multipart = !!form.dataset.multipart;          // files go with it: the browser sets the boundary
    const row = form.closest("[data-row]");
    const waitMs = waitMsFor(form);
    const ctl = new AbortController();
    const limit = setTimeout(() => ctl.abort(), waitMs);
    try {
      const r = await fetch(form.dataset.post, {
        method: "POST", credentials: "same-origin", signal: ctl.signal,
        headers: { "X-CSRF-Token": csrf(),
                   ...(!multipart ? { "Content-Type": "application/x-www-form-urlencoded" } : {}),
                   ...(row || form.dataset.addRow ? { "X-Row": "1" } : {}) },
        body: multipart ? payload : new URLSearchParams(payload),
      });
      if (pairAgain(r)) { if (shown) shown.remove(); unsent(); return; }
      const body = await r.text();
      // A message sent shows itself in the chat: its toast covered the header (iPad review P7). Anything else says so.
      if (!(r.ok && shown)) toast(textOf(body) || (r.ok ? "done" : `HTTP ${r.status}`), !r.ok);
      const refusal = form.querySelector("[data-refusal]") || (form.dataset.after === "doc-deleted"
                      ? form.closest(".docview").querySelector("[data-delete-refusal]") : null);
      if (refusal) refusal.replaceChildren(...(r.ok ? [] : refusalNodes(r, body)));
      const now = r.headers.get("X-Doc-Sha");         // refused as stale: Save again replaces it, knowingly
      if (!r.ok && now && form.querySelector("input[name=sha]")) form.querySelector("input[name=sha]").value = now;
      if (r.ok && r.headers.get("X-Row") === "1") {
        const next = new DOMParser().parseFromString(body, "text/html")
          .querySelector("template[data-saved-row]").content.firstElementChild;
        // rows the same save also changed (a model switch writes its base URL): swapped by id, after the first
        for (let more = next.nextElementSibling; more; more = more.nextElementSibling) {
          const shownNow = more.id && document.getElementById(more.id);
          if (shownNow) shownNow.replaceWith(more.cloneNode(true));
        }
        if (row) row.replaceWith(next);
        else if (form.dataset.addRow) {
          const existing = document.getElementById(next.id);   // Add can set a key already shown with its default
          if (existing) existing.replaceWith(next);
          else document.querySelector(form.dataset.addRow).appendChild(next);
        }
      }
      if (r.ok && form.dataset.after === "doc-saved") docSaved(form, decodeURIComponent(r.headers.get("X-Doc")), typed, now);
      if (r.ok && form.dataset.after === "doc-deleted") {   // back to the folder it was in
        if (document.getElementById("docs")?.dataset.docPopout) {
          const view = form.closest(".docview");
          if (view.classList.contains("editing")) editing(view, false);
          window.getSelection?.()?.removeAllRanges?.();
          refreshDocs();
        } else docsList(form.querySelector("input[name=path]").value.split("/").slice(0, -1).join("/"));
      }
      if (r.ok && form.dataset.after === "doc-restored") showDocHistory("", decodeURIComponent(r.headers.get("X-Doc")));
      if (r.ok && form.dataset.after === "artifact-deleted") artifactDeleted(form);
      if (r.ok && form.dataset.after === "comment-saved") commentSaved(r, form.closest("[data-art-comment]")?.dataset.doc);
      if (r.ok && mid && mid.value === sentMid) mid.value = "";               // sent: the next message gets an id of its own
      if (r.ok && shown) {                            // goes when the feed brings the turn as the server saved it —
        shown.dataset.done = "1";                     // now, if a refresh brought it while this was on its way
        if ([...document.querySelectorAll(".feed [data-mid]")].some(n => n !== shown && n.dataset.mid === sentMid)) {
          shown.remove();
        }
      }
      // what it holds now is what is saved (a data-reset form goes back to its defaults below instead)
      if (r.ok && form.dataset.guard !== undefined && !form.dataset.reset) markSaved(form);
      if (r.ok && form.dataset.keep) dropKept(form);   // saved: the copy kept in this browser goes
      if (r.ok && form.dataset.reset) {
        const later = box && box.value && box.value !== typed ? box.value : null;   // typed while it was sending: kept
        if (form.dataset.draft) {
          box.value = later === null ? "" : later;
          const input = form.querySelector("input[type=file]");
          setFiles(form, [...input.files].filter(f => !sentFiles.includes(f)));
        } else {
          form.reset();
          if (later !== null) box.value = later;
        }
        picked(form);
        if (form.dataset.draft && later === null) sent(form);
        else if (box) grow(box);
        if (box && form.dataset.draft && !touchOnly()) box.focus();   // write the next one (a phone keeps its keyboard down)
      }
      if (!r.ok && shown) { shown.remove(); unsent(); }
      if (r.ok && form.dataset.diff) hideDiff(form);   // saved: back to the text, which is kept
      if (r.ok && form.dataset.after === "reload") setTimeout(() => location.reload(), 800);   // Unpair this browser
      if (r.ok && form.dataset.after === "home") setTimeout(() => { location.href = "/"; }, 1500);   // it is gone
      if (r.ok && form.dataset.after === "open-thread") openThread(body);
      // a thread's own page cannot write to it once it ended: it shows it as the earlier chat it is (End). The plain
      // chat page follows the current thread by itself.
      if (r.ok && form.dataset.after === "thread-ended" && pageCid()) setTimeout(() => location.reload(), 300);
      // Clear conversation: the feed starts at the clear again, even when its earlier messages were open (all=1)
      if (r.ok && form.dataset.after === "cleared" && new URLSearchParams(location.search).has("all")) {
        const u = new URL(location.href); u.searchParams.delete("all"); location.href = u.pathname + u.search;
      }
      if (r.ok && form.dataset.after === "context-instructions") {
        const nextRev = r.headers.get("X-Group-Context-Rev");
        const revField = form.querySelector("input[name=rev]");
        if (nextRev !== null && revField) revField.value = nextRev;
        if (box) { box.defaultValue = typed; form.dataset.savedText = typed; }
      }
      if (r.ok && form.dataset.after === "context-refresh") refreshGroupContext();
      if (r.ok && form.dataset.after === "close") { const d = form.closest("details"); if (d) d.open = false; }
      document.dispatchEvent(new Event("shaft:refresh"));      // show what the action changed, now
    } catch (e) {                                  // the answer was lost. A chat id is safe to repeat; anything else may have happened
      if (shown) { shown.remove(); unsent(); }
      toast(lostAnswer(form, e, waitMs), true);
    } finally {
      delete form._inflight;
      savePasted(form);
      clearTimeout(limit);
      buttons.forEach(b => { if (!form._mailIncoming) b.disabled = false; });
      delete form.dataset.busy;
      delete form._afterDocSave;
    }
  });

  // The thread this page is on (a thread's own page: its composer names it), else "" (the plain chat page follows the
  // current thread; the server picks it).
  function pageCid() {
    const field = document.querySelector("form.composer input[name=cid]");
    return field ? field.value : document.getElementById?.("docs")?.dataset?.docPopout || "";
  }
  // A sent artifact comment goes to the artifact's own thread (web_chat.artifact_thread): the page follows it there,
  // with the artifact and the comment open; anything else refreshes the panel in place.
  function commentSaved(response, doc) {
    const artifact = /^notes\/artifacts\/([^/]+)\/$/.exec(doc || "");
    const chat = response.headers.get("X-Chat");
    // a pop-out window shows the artifact alone: it stays (the chat window follows the thread when next opened)
    const popout = document.getElementById("docs")?.dataset?.docPopout;
    if (artifact && chat && !popout && chat !== (pageCid() || "from")) {
      const url = new URL(location.href);
      url.search = new URLSearchParams({ id: chat, art: artifact[1], thread: response.headers.get("X-Thread") });
      leaveDeck(() => { location.href = url.href; });
    } else refreshDocs();
  }
  // New thread (POST /chat/<n>/new) answers a link to it: go there.
  function openThread(body) {
    const a = new DOMParser().parseFromString(body, "text/html").querySelector("[data-cid] a[href]");
    if (a) {
      try { sessionStorage.setItem("shaft.focus-composer", "1"); } catch (e) { /* storage refused */ }
      leaveDeck(() => { location.href = a.getAttribute("href"); });
    }
  }
  // Keep unsaved instructions intact while refreshing sources and decisions after a mutation on the context page.
  async function refreshGroupContext() {
    try {
      const r = await fetch(location.href, { credentials: "same-origin", cache: "no-store" });
      if (pairAgain(r)) return;
      if (!r.ok) throw new Error(String(r.status));
      const doc = new DOMParser().parseFromString(await r.text(), "text/html");
      for (const sel of ["[data-group-sources]", "[data-group-decisions]"]) {
        const cur = document.querySelector(sel), fresh = doc.querySelector(sel);
        if (cur && fresh) cur.replaceWith(fresh);
      }
      const curInstr = document.querySelector("form[data-after=context-instructions]");
      const freshInstr = doc.querySelector("form[data-after=context-instructions]");
      if (curInstr && freshInstr) {
        const curBox = curInstr.querySelector("textarea[name=text]");
        const freshBox = freshInstr.querySelector("textarea[name=text]");
        const curRev = curInstr.querySelector("input[name=rev]");
        const freshRev = freshInstr.querySelector("input[name=rev]");
        const saved = curInstr.dataset.savedText ?? curBox?.defaultValue ?? "";
        if (curBox && freshBox && curRev && freshRev) {
          if (curBox.value === saved) {
            curBox.value = freshBox.value;
            curBox.defaultValue = freshBox.value;
            curInstr.dataset.savedText = freshBox.value;
            curRev.value = freshRev.value;
            markSaved(curInstr);
          } else if (freshBox.value === saved) {
            // Instructions did not change remotely; adopt the bumped group rev so a later save is not falsely stale.
            curRev.value = freshRev.value;
          }
        }
      }
    } catch (e) { // No reload: instructions being typed would go with it.
      toast("Saved, but this page could not be refreshed. Reload it to see the change.", true); }
  }

  // A composer (form[data-files]): files picked, pasted or dropped — anywhere on its page — go with the message, each
  // shown as a chip (a thumbnail for an image) that × takes out again; Enter sends. Its draft is kept per instance, per
  // thread on a thread's own page, in this browser (data-draft), so a reload or a closed tab does not lose it; the
  // server's chat is the record.
  const composer = () => document.querySelector("form[data-files]");

  function touchOnly() {                         // a phone or tablet: its primary pointer is a finger (iPadOS says so
    return window.matchMedia("(hover: none) and (pointer: coarse)").matches;   // even with a keyboard and trackpad)
  }
  // The on-screen keyboard is up: it hides much of the page (measured 340 of 1078 px on an iPad, 153 of 537 on an
  // iPhone), a hardware keyboard's shortcut bar far less. null where the browser cannot tell (no visualViewport).
  function keyboardUp() {
    const vv = window.visualViewport;
    return vv ? vv.height < window.innerHeight - 120 : null;
  }

  function filesRefused(form) {                  // why the picked files cannot go, or ""
    const input = form.querySelector("input[type=file]");
    if (!input || !input.files.length) return "";
    const files = [...input.files];
    const mb = (n) => `${(n / 1048576).toFixed(0)} MB`;
    const each = Number(form.dataset.maxFile || 0), total = Number(form.dataset.maxTotal || 0);
    const count = Number(form.dataset.maxFiles || 0);
    const big = files.find(f => each && f.size > each);
    if (big) return `${big.name} is larger than ${mb(each)}: not sent`;
    if (total && files.reduce((a, f) => a + f.size, 0) > total) return `together larger than ${mb(total)}: not sent`;
    if (count && files.length > count) return `at most ${count} files at a time`;
    return "";
  }

  function picked(form) {
    const input = form.querySelector("input[type=file]");
    const box = form.querySelector("[data-picked]");
    if (!input || !box) return;
    box.querySelectorAll("img").forEach(img => URL.revokeObjectURL(img.src));
    box.textContent = "";
    [...input.files].forEach((f, k) => {
      const chip = document.createElement("span");
      chip.className = "chip";
      if (f.type.startsWith("image/")) {
        const img = document.createElement("img");
        img.src = URL.createObjectURL(f);
        img.alt = "";
        chip.appendChild(img);
      }
      const name = document.createElement("span");
      name.textContent = `${f.name} · ${f.size < 1024 * 1024 ? Math.ceil(f.size / 1024) + " KB" : (f.size / 1048576).toFixed(1) + " MB"}`;
      chip.appendChild(name);
      const x = document.createElement("button");
      x.type = "button";
      x.className = "unpick";
      x.title = `remove ${f.name}`;
      x.setAttribute("aria-label", `remove ${f.name}`);
      x.textContent = "×";
      x.dataset.unpick = String(k);
      chip.appendChild(x);
      if (Number(form.dataset.maxFile || 0) && f.size > Number(form.dataset.maxFile)) {
        chip.classList.add("over");
        chip.title = "too large to send";
      }
      box.appendChild(chip);
    });
  }

  function setFiles(form, files) {
    const input = form.querySelector("input[type=file]");
    if (!input) return;
    const all = new DataTransfer();
    for (const f of files) all.items.add(f);
    form._attachments = all;
    input.files = all.files;
    composerChanged(form);
    savePasted(form);
    picked(form);
  }

  function addFiles(form, files) {
    const input = form.querySelector("input[type=file]");
    if (!input || !files.length) return;
    setFiles(form, [...(form._attachments ? form._attachments.files : []), ...files]);
  }

  document.addEventListener("click", (ev) => {
    const x = ev.target.closest && ev.target.closest("[data-unpick]");
    if (!x) return;
    const form = x.closest("form[data-files]");
    const input = form.querySelector("input[type=file]");
    setFiles(form, [...input.files].filter((_, k) => k !== Number(x.dataset.unpick)));
  });
  document.addEventListener("change", (ev) => {
    const form = ev.target.closest("form[data-files]");
    if (form && ev.target.type === "file") addFiles(form, [...ev.target.files]);
  });
  // Twin of SHAFTKit/PastedText.swift. A trailing newline does not add a line.
  const PASTE_MAX_CHARS = 2000, PASTE_MAX_LINES = 20;
  const pastedTexts = new WeakMap();
  const pasteCharacters = new Intl.Segmenter(undefined, { granularity: "grapheme" });
  function pastedTextBelongsInFile(text) {
    if (/^\p{White_Space}*$/u.test(text)) return false;
    const lines = text.split("\n").length - (text.endsWith("\n") ? 1 : 0);
    if (lines > PASTE_MAX_LINES) return true;
    let characters = 0;
    for (const _ of pasteCharacters.segment(text)) {
      if (++characters > PASTE_MAX_CHARS) return true;
    }
    return false;
  }
  function pastedFile(text, name) {
    const file = new File([text], name, { type: "text/plain" });
    pastedTexts.set(file, text);
    return file;
  }
  function pastedName(date) {
    const two = n => String(n).padStart(2, "0");
    return `pasted-text-${date.getFullYear()}${two(date.getMonth() + 1)}${two(date.getDate())}-${two(date.getHours())}${two(date.getMinutes())}${two(date.getSeconds())}.txt`;
  }
  function pastedRecords(files) {
    return [...files].filter(f => pastedTexts.has(f)).map(f => ({ name: f.name, text: pastedTexts.get(f) }));
  }
  function savePasted(form) {
    if (!form.dataset.draft) return;
    const files = [...(form.querySelector("input[type=file]") || { files: [] }).files].filter(f => !form._inflight?.has(f));
    const records = pastedRecords(files);
    try {
      if (records.length) localStorage.setItem(pastedKey(form), JSON.stringify(records));
      else localStorage.removeItem(pastedKey(form));
    } catch (e) { /* no storage: attachments still work in this page */ }
  }
  function restorePasted(form, records) {
    if (!Array.isArray(records)) return;
    const input = form.querySelector("input[type=file]");
    if (!input) return;
    const all = new DataTransfer();
    for (const record of records) {
      if (typeof record.name === "string" && typeof record.text === "string") {
        all.items.add(pastedFile(record.text, record.name));
      }
    }
    form._attachments = all;
    input.files = all.files;
    savePasted(form);
    picked(form);
  }
  document.addEventListener("paste", (ev) => {
    const form = ev.target.closest && ev.target.closest("form[data-files]");
    if (!form) return;
    const files = [...(ev.clipboardData && ev.clipboardData.files || [])];
    if (files.length) { ev.preventDefault(); addFiles(form, files); return; }
    const text = ev.clipboardData?.getData("text/plain") || "";
    if (pastedTextBelongsInFile(text)) {
      ev.preventDefault();
      addFiles(form, [pastedFile(text, pastedName(new Date()))]);
    }
  });

  // Drop anywhere on a page with a composer: a file dropped beside it must attach, never open in the tab instead.
  let dragDepth = 0;
  const hasFiles = (ev) => ev.dataTransfer && [...ev.dataTransfer.types].includes("Files");
  function zone(show) {
    const z = document.querySelector("[data-dropzone]");
    if (z) z.hidden = !show;
  }
  document.addEventListener("dragenter", (ev) => {
    if (!composer() || !hasFiles(ev)) return;
    dragDepth += 1;
    zone(true);
  });
  document.addEventListener("dragleave", () => {
    if (!composer()) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) zone(false);
  });
  document.addEventListener("dragover", (ev) => {
    if (composer() && hasFiles(ev)) ev.preventDefault();
  });
  document.addEventListener("drop", (ev) => {
    const form = composer();
    if (!form || !hasFiles(ev)) return;
    ev.preventDefault();
    dragDepth = 0;
    zone(false);
    addFiles(form, [...ev.dataTransfer.files]);
    form.querySelector("textarea[name=text]").focus();
  });

  // The text box grows with what is written in it (up to a third of the window), and keeps its draft.
  function grow(box, part = 1 / 3) {           // at most `part` of the window
    box.style.height = "auto";
    const height = box.scrollHeight;
    if (!height) { box.style.height = ""; return; }
    const cap = part === Infinity ? Infinity : Math.round((window.visualViewport?.height || window.innerHeight) * part);
    box.style.height = `${Math.min(height + 2, box.className === "quoteanswer" ? 128 : Infinity, cap)}px`;
  }
  const draftKey = (form) => `shaft.draft.${form.dataset.draft}`;
  const pastedKey = (form) => `shaft.pasted.${form.dataset.draft}`;
  const pendingKey = (form) => `shaft.pending.${form.dataset.draft}`;
  function composerChanged(form) {
    delete form._pendingCid;
    const mid = form.querySelector("input[name=mid]");
    if (mid) mid.value = "";
    if (form.dataset.draft) {
      try { localStorage.removeItem(pendingKey(form)); } catch (e) { /* none */ }
    }
  }

  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const dictationLangKey = "shaft.dictation-lang";
  const dictationButtons = "button.dictate";
  const dictationFields = "textarea, input[type=text]";
  const composerMic = ".composer .cbox > button.dictate";
  let dictationLang, dictation, dictationInput;
  let refreshDictationFn = () => {};
  function refreshDictation() { refreshDictationFn(); }

  function showDictation(button, listening = false) {
    const [language, other] = dictationLang === "it-IT" ? ["Italiano", "English"] : ["English", "Italiano"];
    button.classList.toggle("listening", listening);
    button.setAttribute("aria-pressed", String(listening));
    button.setAttribute("aria-label", listening ? "Stop dictation" : "Dictate");
    button.title = listening ? "Stop dictation" : `Dictate (${language}) · right-click for ${other}`;
  }

  function stopDictation() {
    if (!dictation) return;
    const { button, recognition, switching } = dictation;
    dictation = null;
    showDictation(button);
    if (!switching) recognition?.abort();
  }

  function dictationAttached({ button, box, form }) {
    // The mic follows its field in the same form.
    return form.isConnected && button.form === form && button.previousElementSibling === box;
  }

  function dictationError(code) {
    if (code === "no-speech" || code === "aborted") return;
    stopDictation();
    const blocked = ["not-allowed", "service-not-allowed", "NotAllowedError"].includes(code);
    toast(blocked ? "Microphone or speech recognition is blocked for this site." : `Dictation failed (${code}).`, true);
  }

  function listen(session) {
    const { box, value, caret } = session;
    const before = value.slice(0, caret), after = value.slice(caret);
    const leadingSpace = before && !/\s$/.test(before) ? " " : "";
    const trailingSpace = /^\S/.test(after) ? " " : "";
    const recognition = new SpeechRecognition();
    session.recognition = recognition;
    recognition.lang = dictationLang;
    recognition.continuous = true;
    recognition.interimResults = true;
    const current = () => dictation === session && session.recognition === recognition;
    const canContinue = () => dictationAttached(session) && box.value === session.value;
    recognition.onresult = (ev) => {
      if (!current() || session.switching) return;
      if (!canContinue()) { stopDictation(); return; }
      if (ev.results.length) session.restarts = [];
      // Each result event includes this run's final results followed by its current interim results. Chrome starts
      // each later result with a space and Safari does not: trimmed and joined with one, words are never glued.
      const transcript = Array.from(ev.results, result => result[0].transcript.trim()).filter(Boolean).join(" ");
      const room = box.maxLength > 0 ? box.maxLength - value.length - leadingSpace.length - trailingSpace.length : Infinity;
      const words = transcript.slice(0, Math.max(0, room));
      const inserted = words ? leadingSpace + words + (/\s$/.test(words) ? "" : trailingSpace) : "";
      const next = before + inserted + after;
      if (next === box.value) return;
      box.value = session.value = next;
      session.caret = before.length + inserted.length;
      box.setSelectionRange(session.caret, session.caret);
      dictationInput = new Event("input", { bubbles: true });
      box.dispatchEvent(dictationInput);
      dictationInput = null;
    };
    recognition.onerror = (ev) => {
      if (current() && !session.switching) dictationError(ev.error);
    };
    recognition.onend = () => {
      if (!current()) return;
      session.recognition = null;
      if (!canContinue()) { stopDictation(); return; }
      if (session.switching) {
        session.switching = false;
        session.restarts = [];
      } else {
        const now = Date.now();
        session.restarts = session.restarts.filter(when => now - when < 10000);
        if (session.restarts.length >= 3) { stopDictation(); return; }
        session.restarts.push(now);
      }
      listen(session);
    };
    try { recognition.start(); }
    catch (e) { dictationError(e.name || "unknown"); }
  }

  function setupDictation() {
    if (!SpeechRecognition) return;
    const saved = stored(dictationLangKey);
    const defaultLang = /^it/i.test(navigator.language) ? "it-IT" : "en-US";
    dictationLang = saved === "it-IT" || saved === "en-US" ? saved : defaultLang;
    const refresh = () => {
      const replaced = dictation && !dictationAttached(dictation) ? dictation : null;
      if (replaced) stopDictation();
      const mic = document.getElementById("dictate-template")?.content.firstElementChild;
      if (mic) {
        document.querySelectorAll(".dictation-field").forEach(field => {
          if (field.lastElementChild?.matches(dictationFields)) field.append(mic.cloneNode(true));
        });
      }
      document.querySelectorAll(dictationButtons).forEach(button => {
        if (replaced?.main && button.matches(composerMic)) {
          const form = button.form;
          const box = button.previousElementSibling;
          if (box && box !== replaced.box && !box.value && form.dataset.draft === replaced.form.dataset.draft) {
            box.value = replaced.box.value;
            box.setSelectionRange(replaced.caret, replaced.caret);
            grow(box);
          }
        }
        if (!button.hidden) return;
        showDictation(button);
        button.hidden = false;
        button.addEventListener("click", () => {
          const wasListening = dictation?.button === button;
          stopDictation();
          if (wasListening) return;
          const form = button.form;
          const box = button.previousElementSibling;
          if (!form || !box?.matches(dictationFields) || box.disabled || box.readOnly) return;
          dictation = { button, form, box, main: button.matches(composerMic),
            value: box.value, caret: box.selectionStart, restarts: [] };
          showDictation(button, true);
          listen(dictation);
        });
        button.addEventListener("contextmenu", (ev) => {
          ev.preventDefault();
          dictationLang = dictationLang === "it-IT" ? "en-US" : "it-IT";
          store(dictationLangKey, dictationLang);
          document.querySelectorAll(dictationButtons).forEach(b => showDictation(b, b === dictation?.button));
          if (dictation && !dictation.switching) {
            dictation.switching = true;
            dictation.recognition?.abort();   // the end event starts the next run
          }
        });
      });
    };
    refreshDictationFn = refresh;
    refresh();
    new MutationObserver(refresh).observe(document.body, { childList: true, subtree: true });
    document.addEventListener("visibilitychange", () => { if (document.hidden) stopDictation(); });
    window.addEventListener("pagehide", stopDictation);
  }

  function stopForEdit(ev) {
    if (dictation?.box === ev.target && ev !== dictationInput) stopDictation();
  }
  document.addEventListener("submit", (ev) => {   // captured: before any form reads its payload
    if (dictation?.form === ev.target) stopDictation();
  }, true);
  document.addEventListener("input", stopForEdit, true);
  document.addEventListener("paste", stopForEdit, true);
  document.addEventListener("keydown", (ev) => {   // stop before a dialog can close on Escape
    if (ev.key !== "Escape" || !dictation) return;
    const { box, button, form } = dictation;
    const dialog = form.closest("dialog, [role=dialog]");
    if (!dialog && ev.target !== box && ev.target !== button) return;
    stopDictation();
    if (dialog) {
      ev.preventDefault();
      ev.stopImmediatePropagation();
    }
  }, true);

  window.addEventListener("beforeunload", (ev) => {
    const form = composer();
    if (!form || !form.querySelector("input[type=file]").files.length) return;
    ev.preventDefault();
    ev.returnValue = "";
  });
  // An edit of a page's own value (drive.md, a Config or Settings value): leaving with it unsaved asks first, and a
  // form with data-keep keeps its text in this browser until it is saved — an iOS back-swipe lost a long drive.md
  // edit (W14, review 2026-10-24). Unsaved is unlike what the page was drawn with (or the saved row it got since).
  function fieldDirty(f) {
    if (f.type === "hidden" || f.type === "file" || f.type === "submit" || f.disabled) return false;
    if (f.type === "checkbox" || f.type === "radio") return f.checked !== f.defaultChecked;
    if (f.tagName === "SELECT") return [...f.options].some(o => o.selected !== o.defaultSelected);
    return f.value !== f.defaultValue;
  }
  const guardDirty = (form) => [...form.querySelectorAll("input, textarea, select")].some(fieldDirty);
  // A save that went through: the form's values are its saved ones. A saved row usually replaces the form; when none
  // came back (or for a form that is not a row), the old values still read as unsaved: leaving warned, and the next
  // input kept the "draft" again (Grok review of 8735c62). A data-reset form (Add a key) clears itself instead.
  function markSaved(form) {
    for (const f of form.querySelectorAll("input, textarea, select")) {
      if (f.type === "checkbox" || f.type === "radio") f.defaultChecked = f.checked;
      else if (f.tagName === "SELECT") [...f.options].forEach(o => { o.defaultSelected = o.selected; });
      else if (f.type !== "file") f.defaultValue = f.value;
    }
  }
  window.addEventListener("beforeunload", (ev) => {
    if (![...document.querySelectorAll("form[data-guard]")].some(guardDirty)) return;
    document.querySelectorAll("form[data-keep]").forEach(keepText);
    ev.preventDefault();
    ev.returnValue = "";
  });
  const keptKey = (form) => `shaft.draft.${form.dataset.keep}`;
  function keepText(form) {
    const box = form.querySelector("textarea");
    try {
      if (box.value === box.defaultValue) localStorage.removeItem(keptKey(form));
      else localStorage.setItem(keptKey(form), JSON.stringify({ text: box.value,
        sha: form._keptSha || (form.querySelector("input[name=sha]") || {}).value || "" }));
    } catch (e) { /* no storage: the leave warning still asks */ }
  }
  function dropKept(form) {
    try { localStorage.removeItem(keptKey(form)); } catch (e) { /* none */ }
  }
  function restoreKept(form) {
    const box = form.querySelector("textarea"), sha = form.querySelector("input[name=sha]");
    let kept = null;
    try { kept = JSON.parse(localStorage.getItem(keptKey(form)) || "null"); } catch (e) { /* none kept */ }
    if (!box || !kept || typeof kept.text !== "string" || kept.text === box.value) return;
    box.value = kept.text;
    form._keptSha = typeof kept.sha === "string" ? kept.sha : "";
    // The page's sha stays: Apply is checked against what is there now, and its diff, shown first, says what changes
    const older = sha && form._keptSha && form._keptSha !== sha.value;
    const note = form.querySelector("[data-keep-note]");
    if (note) note.textContent = older ? "Unsaved edit restored — begun on an older version: check the diff before Apply"
      : "Unsaved edit restored";
  }
  document.addEventListener("input", (ev) => {
    if (!nativeMailSizing && ev.target.matches?.(mailHeaders)) grow(ev.target, Infinity);
    const reviewing = ev.target.closest && ev.target.closest("form[data-diff]");
    if (reviewing && ev.target.name === "text") hideDiff(reviewing);   // the shown diff is no longer this text
    const keeping = ev.target.closest && ev.target.closest("form[data-keep]");
    if (keeping && ev.target.tagName === "TEXTAREA") keepText(keeping);
    const docform = ev.target.closest && ev.target.closest("form.docedit");
    if (docform) {
      // The visual editor's text is not a box to size: capped, the document ran under its Save bar.
      if (!ev.target.isContentEditable) grow(ev.target, 0.7);
      keepDocDraft(docform);
      return;
    }
    const midf = ev.target.closest && ev.target.closest("form[data-files]");
    if (midf) composerChanged(midf);
    const form = ev.target.closest && ev.target.closest("form[data-draft]");
    if (!form || ev.target.tagName !== "TEXTAREA") return;
    grow(ev.target);
    if (ev.target.className === "quoteanswer") {
      form._quotes[Number(ev.target.dataset.quote)].a = ev.target.value;
      keepQuotes(form);
      return;
    }
    try { localStorage.setItem(draftKey(form), ev.target.value); } catch (e) { /* no storage: no draft kept */ }
  });
  // An attempt whose answer was lost: delivered if the chat has its id — the ids the page was drawn with
  // (data-sent-mids), or a turn the feed brought since (data-mid: the page's list is never refreshed by the poll).
  function delivered(form, mid) {
    return JSON.parse(form.dataset.sentMids || "[]").includes(mid)
      || [...document.querySelectorAll(".feed [data-mid]")].some(n => !n.classList.contains("sending") && n.dataset.mid === mid);
  }
  function migrateMainDraft(form) {
    const key = form.dataset.draft;
    if (!key.endsWith("/from")) return;
    const old = key.slice(0, -5), marker = `shaft.main-migrated.${old}`;
    try {
      if (localStorage.getItem(marker)) return;
      const kinds = ["draft", "quote", "pending", "pasted"];
      const legacy = kinds.map(kind => localStorage.getItem(`shaft.${kind}.${old}`));
      const occupied = kinds.some(kind => localStorage.getItem(`shaft.${kind}.${key}`) !== null);
      const pending = legacy[2] === null ? null : JSON.parse(legacy[2]);
      if (occupied && legacy.some(value => value !== null)) {
        toast("A separate older draft was kept because this conversation already has a draft.", true);
      } else if (pending && typeof pending.cid !== "string") {
        toast("An older pending send was kept separately because its conversation is unknown.", true);
      } else {
        kinds.forEach((kind, index) => {
          if (legacy[index] !== null) {
            localStorage.setItem(`shaft.${kind}.${key}`, legacy[index]);
            localStorage.removeItem(`shaft.${kind}.${old}`);
          }
        });
      }
      localStorage.setItem(marker, "1");
    } catch (e) { /* keep the originals if storage is unavailable */ }
  }
  function restoreDraft() {
    const form = document.querySelector("form[data-draft]");
    if (!form) return;
    const box = form.querySelector("textarea[name=text]");
    migrateMainDraft(form);
    form._quotes = keptQuotes(form);
    if (form._quotes.length) quoteChips(form);
    try {
      if (!box.value) box.value = localStorage.getItem(draftKey(form)) || "";
      const attempt = JSON.parse(localStorage.getItem(pendingKey(form)) || "null");
      restorePasted(form, JSON.parse(localStorage.getItem(pastedKey(form)) || "null")
                          ?? (attempt?.text === box.value ? attempt.pasted : []));
      if (attempt && attempt.text === box.value && typeof attempt.mid === "string") {
        if (delivered(form, attempt.mid)) {
          box.value = "";
          restorePasted(form, []);
          localStorage.removeItem(pastedKey(form));
          localStorage.removeItem(draftKey(form));
          localStorage.removeItem(pendingKey(form));
        } else {
          form.querySelector("input[name=mid]").value = attempt.mid;
          if (typeof attempt.cid === "string") form._pendingCid = attempt.cid;
          if (typeof attempt.in_reply_to === "string") {
            const field = document.createElement("input");
            field.type = "hidden"; field.name = "in_reply_to"; field.value = attempt.in_reply_to;
            form.append(field);
          }
          const files = Array.isArray(attempt.files) ? attempt.files.filter(f => typeof f === "string") : [];
          // Ordinary files cannot outlive a reload; pasted text was restored above.
          if (files.length) toast(`Not sent yet, and its files could not be kept: attach ${files.join(", ")} again`, true);
        }
      }
    } catch (e) { /* no usable saved attempt */ }
    grow(box);
  }
  // The feed brought the turn of an attempt still in the composer (its answer was lost, it landed after all): the
  // composer lets it go, as a successful send does, unless it was changed since.
  function reconcileSent() {
    const form = document.querySelector("form[data-draft]");
    const mid = form && form.querySelector("input[name=mid]");
    if (!mid || !mid.value || form.dataset.busy || !delivered(form, mid.value)) return;
    const box = form.querySelector("textarea[name=text]");
    let attempt = null;
    try { attempt = JSON.parse(localStorage.getItem(pendingKey(form)) || "null"); } catch (e) { /* none */ }
    if (attempt && attempt.mid === mid.value && attempt.text !== box.value) return;   // edited since: a new message
    box.value = "";
    if (form.querySelector("input[type=file]").files.length) setFiles(form, []);   // they went with it
    mid.value = "";
    sent(form);
  }
  function sent(form) {
    delete form._pendingCid;                          // the attempt went: neither its draft nor its retry id is kept
    form.querySelector("input[name=in_reply_to]")?.remove();
    try {
      localStorage.removeItem(draftKey(form));
      localStorage.removeItem(pastedKey(form));
      localStorage.removeItem(pendingKey(form));
    } catch (e) { /* none */ }
    savePasted(form);
    grow(form.querySelector("textarea[name=text]"));
  }

  // What you send shows in the feed at once, marked "sending", until the feed's next refresh replaces it with the
  // chat as the server saved it; if it fails, it goes and your text and files stay in the composer.
  function pending(form, mid) {
    const feed = document.querySelector(".feed[data-follow]");
    const text = (form.querySelector("textarea[name=text]") || {}).value || "";
    const files = [...(form.querySelector("input[type=file]") || { files: [] }).files].map(f => f.name);
    if (!feed || (!text.trim() && !files.length)) return null;
    const turn = document.createElement("div");
    turn.className = "turn me sending";
    if (mid) turn.dataset.mid = mid;                 // the server's turn carries the same: then this one goes
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = "you · sending…";
    const body = document.createElement("div");
    body.className = "wrap";
    body.textContent = text.trim() + (files.length ? `\n📎 ${files.join(", ")}` : "");
    turn.append(who, body);
    feed.appendChild(turn);
    toBottom(feed);
    return turn;
  }

  document.addEventListener("mouseover", (ev) => {
    const d = ev.target && ev.target.closest && ev.target.closest('details[data-key="busy-state"]');
    if (d && !d.open && !touchOnly()) { d.open = true; d._hover = true; }
  });
  document.addEventListener("mouseout", (ev) => {
    const d = ev.target && ev.target.closest && ev.target.closest('details[data-key="busy-state"]');
    if (d && d._hover && (!ev.relatedTarget || !d.contains || !d.contains(ev.relatedTarget))) {
      d.open = false;
      delete d._hover;
    }
  });
  document.addEventListener("click", (ev) => {
    const s = ev.target && ev.target.closest && ev.target.closest('details[data-key="busy-state"] > summary');
    const busy = s && s.closest('details[data-key="busy-state"]');
    if (busy) {
      ev.preventDefault();
      if (busy._hover) delete busy._hover;
      else busy.open = !busy.open;
    }
    document.querySelectorAll("details.menu[open]").forEach(d => {
      if (d !== busy && (!ev.target || !d.contains || !d.contains(ev.target))) {
        d.open = false;
        delete d._hover;
      }
    });
  });

  // A tap on Send (or its menu) must not take focus from the text: the keyboard closing first moved the button out from
  // under the finger, and the tap only closed the keyboard — nothing was sent (iPhone review I2, 3 of 3 in Safari).
  // mousedown: iOS sends it after the touch, where focus would move; the click still comes. The keyboard stays up, as
  // in Messages.
  document.addEventListener("mousedown", (ev) => {
    const b = ev.target.closest && ev.target.closest("form.composer button.send, form.composer .sendmenu button, "
      + "form.composer .sendmenu > summary");
    const box = document.activeElement;
    if (b && box && box.tagName === "TEXTAREA" && box.closest("form.composer") === b.closest("form.composer")) ev.preventDefault();
  });
  // Long-press the send arrow: the other ways to send (the ⌃ beside it opens the same menu). Pointer events, and the
  // finger must still be down when the time is up: with touch events a plain tap opened the menu after sending.
  let sendPress = null;
  document.addEventListener("pointerdown", (ev) => {
    const b = ev.pointerType === "touch" && ev.target.closest && ev.target.closest("form.composer button.send");
    if (!b) return;
    clearTimeout(sendPress && sendPress.timer);
    delete b._pressed;                         // a new press: an old one's "no send" must not eat this one's click
    sendPress = { id: ev.pointerId, timer: setTimeout(() => {
      if (!sendPress || sendPress.id !== ev.pointerId) return;
      sendPress = null;
      const menu = b.closest("form.composer").querySelector(".sendmenu");
      if (menu) { menu.open = true; b._pressed = ev.pointerId; }
    }, 500) };
  });
  for (const type of ["pointerup", "pointercancel", "pointerleave"]) {
    document.addEventListener(type, (ev) => {
      if (sendPress && sendPress.id === ev.pointerId) { clearTimeout(sendPress.timer); sendPress = null; }
      // cancelled after the menu opened (a drag away): no click comes to clear it, so it goes now
      if (type === "pointercancel") document.querySelectorAll("form.composer button.send").forEach(b => {
        if (b._pressed === ev.pointerId) delete b._pressed;
      });
    }, true);
  }
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("form.composer button.send");
    if (b && b._pressed !== undefined) { ev.preventDefault(); delete b._pressed; }   // the long press opened the menu: no send
  }, true);
  document.addEventListener("submit", (ev) => {        // chosen from the menu: it closes
    const menu = ev.target.querySelector && ev.target.querySelector(".sendmenu[open]");
    if (menu) menu.open = false;
  }, true);

  let hardwareKeys = false;                      // a hardware keyboard has typed in this page (M18, the keydown below)
  // The ⋯ menu opened from the keyboard: focus goes to its first item (a click leaves focus where it is)
  document.addEventListener("toggle", (ev) => {
    const d = ev.target;
    if (!d.matches || !d.matches("details.chatmenu") || !d.open || !d._byKey) return;
    delete d._byKey;
    const first = d.querySelector(".menubody a, .menubody button:not(:disabled)");
    if (first) first.focus();
  }, true);
  document.addEventListener("keydown", (ev) => {
    const s = (ev.key === "Enter" || ev.key === " ") && ev.target.closest && ev.target.closest("details.chatmenu > summary");
    if (s) s.parentElement._byKey = true;
  }, true);
  function sendComposer(form, queued) {
    const queue = form.querySelector("input[name=queue]");
    if (queue) queue.value = queued ? "1" : "";
    try { form.requestSubmit(); } finally { if (queue) queue.value = ""; }
  }
  document.addEventListener("beforeinput", (ev) => {      // the touch Return the keydown above marked: send, no new line
    const form = ev.target.closest && ev.target.closest("form[data-files]");
    if (!form || !form._returnSends || (ev.inputType !== "insertLineBreak" && ev.inputType !== "insertParagraph")) return;
    form._returnSends = false;
    ev.preventDefault();
    sendComposer(form, false);
  });

  document.addEventListener("keydown", (ev) => {
    const busySummary = ev.target && ev.target.closest && ev.target.closest('details[data-key="busy-state"] > summary');
    if (busySummary && (ev.key === "Enter" || ev.key === " ")) {
      ev.preventDefault();
      const d = busySummary.closest('details[data-key="busy-state"]');
      if (d) { delete d._hover; d.open = !d.open; }
      return;
    }
    const form = ev.target.closest && ev.target.closest("form[data-files]");
    const inBox = form && ev.target.tagName === "TEXTAREA";
    // A hardware keyboard proves itself: a key with a physical code (KeyA, Enter), or a modifier or arrow an on-screen
    // keyboard has not. A floating iPad keyboard leaves the page its height, so "no keyboard up" alone took it for a
    // hardware one and Return sent (review C6/M18). Until proven, Return on a touch device is a new line.
    if (inBox && touchOnly() && keyboardUp() === false && ((ev.code && ev.code !== "Unidentified")
        || ["Shift", "Meta", "Control", "Alt", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Escape"].includes(ev.key))) {
      hardwareKeys = true;
      document.body.classList.add("hwkbd");
    }
    // On a touch device Return sends only while no on-screen keyboard is up (a hardware keyboard is typing, as on an
    // iPad's), and then when its line break arrives (beforeinput below): iOS applies the Return's autocorrection after
    // this keydown, so sending here would send the uncorrected word. With the on-screen keyboard it stays a new line.
    if (inBox) form._returnSends = ev.key === "Enter" && !ev.isComposing && touchOnly() && !ev.metaKey && !ev.ctrlKey
      && !ev.altKey && !ev.shiftKey && keyboardUp() === false && hardwareKeys;
    // Cmd/Ctrl+Enter queues on hardware keyboards, touch devices too.
    if (inBox && ev.key === "Enter" && !ev.isComposing && (!touchOnly() || ev.metaKey || ev.ctrlKey)) {
      ev.preventDefault();
      if (ev.altKey || ev.shiftKey) {
        const box = ev.target, at = box.selectionStart;
        box.value = box.value.slice(0, at) + "\n" + box.value.slice(box.selectionEnd);
        box.setSelectionRange(at + 1, at + 1);
        box.dispatchEvent(new Event("input", { bubbles: true }));
      } else {
        sendComposer(form, ev.metaKey || ev.ctrlKey);
      }
      return;
    }
    if (sheet && sheet.kind !== "nav" && ev.key !== "Escape") return;       // covered chat shortcuts stay inactive
    // Shortcuts on a chat: / writes, Esc closes a menu, Alt-↑ / Alt-↓ go to the chat above or below in the rail.
    const typing = ev.target.closest && ev.target.closest("input, textarea, select, [contenteditable]");
    if (ev.key === "Escape") {
      document.querySelectorAll("details.menu[open]").forEach(d => {
        const inside = d.contains && d.contains(document.activeElement);
        d.open = false;
        delete d._hover;
        const summary = inside && d.querySelector("summary");   // focus back where it was opened (review C8/M13)
        if (summary) summary.focus();
      });
      return;
    }
    if (ev.key === "/" && !typing && composer()) {
      ev.preventDefault();
      composer().querySelector("textarea[name=text]").focus();
      return;
    }
    if ((ev.metaKey || ev.ctrlKey) && ev.shiftKey && ev.code === "KeyO") {
      const form = document.querySelector(".chathead form.newthread");
      if (form) { ev.preventDefault(); form.requestSubmit(); }
      return;
    }
    if (ev.altKey && (ev.key === "ArrowUp" || ev.key === "ArrowDown")) {
      if (ev.defaultPrevented || railInteraction) return;
      if (!ev.metaKey && !ev.ctrlKey && !ev.shiftKey && typing && ev.target.matches("form.composer textarea") && ev.target.value) return;
      const step = ev.key === "ArrowUp" ? -1 : 1;
      if (ev.metaKey || ev.ctrlKey) {            // ⌥⌘↑/↓ moves the open thread among the movable ones
        const activeRow = document.activeElement?.closest?.(".threadrow");
        const row = (activeRow?.querySelector(".thread.on") ? activeRow : null)
          || [...document.querySelectorAll("nav .rail .thread.on")].find(a => !a.closest("[hidden]"))?.closest(".threadrow");
        if (row?.dataset.movable === "1" && !railMoving) { ev.preventDefault(); railStep(row, step); }
        return;
      }
      const visible = [...document.querySelectorAll(ev.shiftKey ? "nav .rail a[data-inst]" :
        "nav .rail a[data-inst], nav .rail a[data-seen-key]")].filter(a => !a.closest("[hidden]"));
      const seen = new Set();
      const chats = visible.filter(a => !seen.has(a.href) && (seen.add(a.href), true));
      const selected = [...document.querySelectorAll("nav .rail [aria-current=page]")]
        .find(a => !a.closest("[hidden]")) || document.querySelector("nav .rail [aria-current=page]");
      const anchor = ev.shiftKey
        ? selected?.closest(".railinstance")?.querySelector("a[data-inst]")
        : chats.find(a => a.href === selected?.href);
      const at = chats.indexOf(anchor), to = chats[at + step];
      if (at >= 0 && to) { ev.preventDefault(); leaveDeck(() => { location.href = to.href; }); }
    }
  });

  // Copy an answer (as the Markdown it was written in) or a code block.
  const icons = Object.fromEntries(Object.entries({
    copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V3H4v13h4"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
  }).map(([name, path]) => [name, '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + path + '</svg>']));
  function copyByHand(text) {                   // where the Clipboard API is refused (a browser's site setting)
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.className = "sr";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  }
  async function copyText(text, button) {
    let why = "";
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      why = e.message;
      if (copyByHand(text)) why = "";
    }
    if (why) { toast(`Not copied: ${why}`, true); return; }
    if (button.hasAttribute?.("data-card-copy")) { toast("Copied"); return; }
    clearTimeout(button._copied);
    button.innerHTML = icons.check;
    button._copied = setTimeout(() => { button.innerHTML = icons.copy; }, 1200);
  }
  // A button that copies the text it carries (a command in a fix's steps).
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest?.("[data-copy-text]");
    if (!b) return;
    const byHand = () => { if (copyByHand(b.dataset.copyText)) toast("Copied"); else toast("Not copied", true); };
    try { navigator.clipboard.writeText(b.dataset.copyText).then(() => toast("Copied"), byHand); }
    catch { byHand(); }        // no Clipboard API (an http page): the selection copy
  });
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-copy]");
    if (!b) return;
    const pre = b.closest(".prewrap") ? b.closest(".prewrap").querySelector("pre") : b.closest("pre");
    copyText(pre ? pre.querySelector("code, span.code")?.textContent ?? pre.textContent
                 : (b.closest("[data-raw]") || {}).dataset?.raw || "", b);
  });
  // A copy button on each code block of an answer, a document or the operator's own message: beside the block, in a
  // wrapper, not inside it — the block scrolls sideways, and a button inside scrolled away with its first lines (W18,
  // review 2026-10-24).
  function decorate(root) {
    root.querySelectorAll(".turn.it pre, .turn.me pre.code, .docview pre").forEach(pre => {
      if (pre.parentElement && pre.parentElement.classList.contains("prewrap")) return;
      const wrap = document.createElement("div");
      wrap.className = "prewrap";
      pre.parentNode.insertBefore(wrap, pre);
      const b = document.createElement("button");
      b.type = "button";
      b.className = "copy small icon";
      b.dataset.copy = "";
      b.title = "Copy the code";
      b.setAttribute("aria-label", "Copy the code");
      b.innerHTML = icons.copy;
      wrap.append(pre, b);
    });
  }

  // How long the reply has been going, by the second.
  setInterval(() => {
    document.querySelectorAll(".elapsed[data-since]").forEach(e => {
      const t = Date.parse(e.dataset.since);
      if (Number.isNaN(t)) return;
      const s = Math.max(0, Math.round((Date.now() - t) / 1000));
      e.textContent = ` · ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    });
  }, 1000);

  // Scrolled up when something new arrives: say so, and one click goes down to it.
  document.addEventListener("shaft:swapped", (ev) => {
    const feed = ev.target;
    if (feed.querySelectorAll) decorate(feed);
    if (!feed.dataset || !feed.dataset.follow) return;
    syncQueue(feed);
    reconcileSent();
    const box = feed.closest("[data-scroll]");
    const nb = document.querySelector("[data-newbelow]");
    if (box && nb && ev.detail?.newBelow && !feed._atBottom) nb.hidden = false;
  });
  // Queue after reply is offered only while a reply runs: the feed shows it as its live turn (data-k="live").
  function syncQueue(feed) {
    const b = document.querySelector('form[data-files] button[data-queue="1"]');
    if (b && feed.querySelector) b.hidden = !feed.querySelector('[data-k="live"]');
  }
  // A scroll the reader made: a wheel, a finger, a scrollbar, a key. Only those stop the feed following: the keyboard
  // closing after Send also moves the box up, and your own message then waited under "New below" (iPhone review I8).
  // A finger or a scrollbar held down counts until it lifts: held, then dragged after 1.5 s, it did not count (Codex).
  let readerScrolled = 0, readerHolding = false;
  for (const type of ["wheel", "touchmove", "pointerdown", "keydown"]) {
    document.addEventListener(type, (ev) => {
      if (type === "keydown" && !["ArrowUp", "PageUp", "Home", " "].includes(ev.key)) return;
      if (ev.target && ev.target.closest && ev.target.closest("[data-scroll]")) {
        // a press only holds (a scrollbar dragged): a tap is not a scroll — Retry's tap, then the feed shortening,
        // stopped it following (found live, 2026-10-27)
        if (type === "pointerdown") readerHolding = true;
        else readerScrolled = Date.now();
      }
    }, { capture: true, passive: true });
  }
  for (const type of ["pointerup", "pointercancel"]) {
    document.addEventListener(type, () => { readerHolding = false; }, { capture: true, passive: true });
  }
  document.addEventListener("scroll", (ev) => {
    const box = ev.target;
    if (box.matches && box.matches("[data-scroll]")) {
      // Following stops when the reader scrolls up, however little, and only then: a box made shorter under it (the
      // composer growing with a restored draft) also leaves the end out of view, and that stopped the feed from
      // following (2026-10-26). A box made taller moves it up too, but leaves it exactly at the end.
      const feed = box.querySelector("[data-follow]");
      const gap = box.scrollHeight - box.clientHeight - box.scrollTop;
      if (feed && gap <= 1) feed._atBottom = true;
      else if (feed && !(box.scrollTop >= feed._top) && (readerHolding || Date.now() - readerScrolled < 1500)) feed._atBottom = false;
      else if (feed && gap <= 40) feed._atBottom = true;     // came back down to it
      if (feed) feed._top = box.scrollTop;
    }
    const nb = document.querySelector("[data-newbelow]");
    if (nb && box.matches && box.matches("[data-scroll]") && box.scrollTop + box.clientHeight >= box.scrollHeight - 40) {
      nb.hidden = true;
    }
  }, true);
  document.addEventListener("click", (ev) => {
    const nb = ev.target.closest && ev.target.closest("[data-newbelow]");
    if (!nb) return;
    const feed = document.querySelector(".feed[data-follow]");
    if (feed) toBottom(feed);
    nb.hidden = true;
  });

  document.addEventListener("load", (ev) => {
    if (!ev.target.matches || !ev.target.matches("img")) return;
    const feed = ev.target.closest("[data-follow]");
    if (feed && feed._atBottom) toBottom(feed);
  }, true);

  // Reply to part of a message: select text in the chat's feed and a "Reply" button appears by it; it puts the text,
  // quoted ("> "), in the composer, where the rest of the message is written.
  function selectingIn(el) {
    const s = window.getSelection?.();
    return !!s && !s.isCollapsed && s.rangeCount > 0 && el.contains(s.getRangeAt(0).commonAncestorContainer);
  }

  function quoteButton() {
    let b = document.getElementById("quote-reply");
    if (!b) {
      b = document.createElement("button");
      b.id = "quote-reply";
      b.type = "button";
      b.textContent = "↩ Reply";
      b.hidden = true;
      // mousedown, not click: a click would first clear the selection being quoted
      b.addEventListener("mousedown", (ev) => { ev.preventDefault(); quoteSelection(); });
      b.addEventListener("touchend", (ev) => { ev.preventDefault(); quoteSelection(); });
      b.addEventListener("click", () => quoteSelection());   // the keyboard (Enter, Space); a mouse's has gone above
      document.body.appendChild(b);
    }
    return b;
  }

  function quotable() {
    const s = window.getSelection();
    if (!s || s.isCollapsed || !s.rangeCount) return null;
    const range = s.getRangeAt(0);
    const node = range.commonAncestorContainer;
    const host = (node.nodeType === 1 ? node : node.parentElement);
    const feed = host && host.closest(".feed, .docview, .pinned-card");
    const composer = document.querySelector("form.composer textarea[name=text]");
    if (!feed || feed.dataset.readOnly || feed.classList?.contains("doc-history") || !s.toString().trim()) return null;
    const chat = !composer && feed.dataset.doc && document.getElementById?.("docs")?.dataset?.chatUrl;
    if (!composer && !chat) return null;
    const card = feed.dataset.cardId ? feed : null;
    if (card && (card.hidden || !card.querySelector("[data-card-reply]"))) return null;
    return {text: s.toString(), range, composer, chat, doc: feed.dataset.doc || "", card: card?.dataset,
      receipt: replyIdentity(host.closest(".turn[data-receipt-target]"))};
  }

  function placeQuoteButton() {
    const b = quoteButton();
    const q = quotable();
    if (!q) { b.hidden = true; return; }
    const r = q.range.getBoundingClientRect();
    const form = q.composer?.closest("form[data-draft]");
    b.textContent = form && (form._quotes || []).length ? "+ Quote" : "↩ Reply";   // one more piece for the same reply
    b.hidden = false;
    // In the window (position: fixed), below the selection — a phone shows its own copy/paste menu above it — and
    // kept inside the window when the selection runs to its bottom edge.
    const below = r.bottom + 6 + b.offsetHeight <= window.innerHeight - 8;
    b.style.top = `${below ? r.bottom + 6 : Math.max(8, r.top - b.offsetHeight - 6)}px`;
    b.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - b.offsetWidth - 8))}px`;
  }
  // The feed and the documents scroll in their own boxes: the button follows its selection when either moves.
  document.addEventListener("scroll", () => { if (!quoteButton().hidden) placeQuoteButton(); }, true);
  window.addEventListener("resize", () => { if (!quoteButton().hidden) placeQuoteButton(); });

  function quoteSelection() {
    const q = quotable();
    quoteButton().hidden = true;
    if (!q) return;
    if (q.chat) { replyFromPopout(q); return; }
    // From a document shown over the chat (the phone's sheet, full screen): the composer behind it is inert, and the
    // quote went there unseen with the sheet left open. Out of full screen first, then the sheet closes (W2).
    if (q.doc && sheet && sheet.kind === "docs") {
      const grid = document.querySelector(".chatgrid");
      if (grid && grid.classList.contains("docfullscreen")) fullscreenDoc(false);
      if (sheet && sheet.kind === "docs") showDocs(false);
    }
    // Not on a phone or tablet: its keyboard would cover half the chat just as the next piece to quote is looked for;
    // a tap on the field brings it.
    quoteText(q.text, q.composer, q.doc, !touchOnly(), q.receipt || null, q.card);
  }
  function receiveDocQuote(text, doc) {
    const box = document.querySelector("form.composer textarea[name=text]");
    if (!box || typeof text !== "string" || !text.trim() || typeof doc !== "string" || !doc) return false;
    if (sheet?.kind === "docs") showDocs(false);
    quoteText(text, box, doc, !touchOnly());
    return true;
  }
  function replyFromPopout(q) {
    const chat = new URL(q.chat, location.href);
    const opener = window.opener;
    let delivered = false;
    try {
      if (opener && !opener.closed) {
        const open = new URL(opener.location.href);
        delivered = open.origin === chat.origin && open.pathname === chat.pathname &&
          open.searchParams.get("id") === chat.searchParams.get("id") &&
          opener.shaftWeb?.receiveDocQuote(q.text, q.doc);
        if (delivered) opener.focus();
      }
    } catch (e) { /* the opener can close or move at any time */ }
    if (delivered) { toast("Quote added to the chat draft"); return; }
    chat.hash = new URLSearchParams({ docQuote: q.text, docPath: q.doc }).toString();
    // Open a normal tab. If the browser blocks it, carry the quote to chat in this window.
    const tab = window.open(chat.href, "_blank");
    if (tab) { tab.opener = null; tab.focus(); }
    else location.href = chat.href;
  }
  function loadDocQuote() {
    if (typeof location === "undefined" || !location.hash?.startsWith("#docQuote=")) return;
    const quote = new URLSearchParams(location.hash.slice(1));
    if (receiveDocQuote(quote.get("docQuote"), quote.get("docPath"))) {
      const url = new URL(location.href);
      url.hash = "";
      history.replaceState(null, "", url);
    } else toast("This chat is read only. The quote is still in the page address.", true);
  }
  // A quote waits above the field as a card, not as "> " lines typed into it (iPhone review I17), with its own answer
  // field: several quotes in one message could not each be answered (one shared field after all of them). A quote is
  // {q: its Markdown, a: its answer}, kept with the draft (shaft.quote.<name>). Sent, the blank lines between them keep
  // each quote its own (web_views._my_text shows each; messages.quoted_questions matches each open question).
  const quoteKey = (form) => `shaft.quote.${form.dataset.draft}`;
  function keptQuotes(form) {
    let kept = null;
    try { kept = localStorage.getItem(quoteKey(form)); } catch (e) { /* none kept */ }
    if (!kept) return [];
    try {
      const list = JSON.parse(kept);
      if (Array.isArray(list)) return list.map(q => typeof q === "string" ? {q, a: ""} : q)
        .filter(q => q && typeof q.q === "string" && q.q)
        .map(({q, a, in_reply_to}) => ({q, a: typeof a === "string" ? a : "",
          ...(typeof in_reply_to === "string" ? {in_reply_to} : {})}));
    } catch (e) { /* kept before several quotes: one quote's Markdown */ }
    return [{q: kept, a: ""}];
  }
  function keepQuotes(form) {
    const quotes = form._quotes || [];
    try { if (quotes.length) localStorage.setItem(quoteKey(form), JSON.stringify(quotes)); else localStorage.removeItem(quoteKey(form)); }
    catch (e) { /* no storage: the quotes live as long as the page */ }
  }
  function quoteChips(form) {
    const quotes = form._quotes || [];
    keepQuotes(form);
    const box = form.querySelector("textarea[name=text]");
    if (box._quotePlaceholder === undefined) box._quotePlaceholder = box.placeholder;
    box.placeholder = quotes.length ? "Anything else…" : box._quotePlaceholder;
    let chips = form.querySelector(".quotechips");
    if (!quotes.length) { if (chips) chips.remove(); return; }
    if (!chips) {
      chips = document.createElement("div");
      chips.className = "quotechips";
      form.insertBefore(chips, form.querySelector(".cbox") || box);
    }
    chips.replaceChildren(...quotes.map((quote, i) => {
      const chip = document.createElement("div");
      chip.className = "quotechip";
      const shown = document.createElement("button");
      shown.type = "button";
      shown.className = "quotetext";
      const display = quote.q.replace(/^> \((from the card «.*»), [a-z0-9-]+\)\n/, "$1\n");     // its id is for the instance
      shown.textContent = display.replace(/^> ?/gm, "").trim();
      shown.setAttribute("aria-expanded", "false");
      shown.addEventListener("click", () => {
        const expanded = shown.classList.toggle("expanded");
        shown.setAttribute("aria-expanded", String(expanded));
      });
      const x = document.createElement("button");
      x.type = "button";
      x.className = "unquote";
      x.setAttribute("aria-label", quotes.length > 1 ? `Remove quote ${i + 1} of ${quotes.length}` : "Remove the quote");
      x.textContent = "×";
      x.addEventListener("click", () => {
        form._quotes = (form._quotes || []).filter((_, j) => j !== i);
        quoteChips(form);
        composerChanged(form);                                    // another message: a new id
        if (!touchOnly()) box.focus();
      });
      const answer = document.createElement("textarea");
      answer.className = "quoteanswer";
      answer.dataset.quote = String(i);
      answer.rows = 1;
      answer.placeholder = "Your answer to this";
      answer.setAttribute("aria-label", quotes.length > 1 ? `Your answer to quote ${i + 1} of ${quotes.length}` : "Your answer to the quote");
      answer.value = quote.a;
      answer.addEventListener("focus", () => answer.scrollIntoView({block: "nearest"}));
      const field = document.createElement("div");
      field.className = "dictation-field";
      field.append(answer);
      chip.append(shown, x, field);
      return chip;
    }));
    chips.querySelectorAll("textarea.quoteanswer").forEach(answer => grow(answer));
  }
  function quoteText(text, box, doc = "", focus = true, inReplyTo = null, card = null) {
    const title = card?.cardTitle.replace(/[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+/g, " ");
    const from = card ? `> (from the card «${title}», ${card.cardId})\n` : doc ? `> (from notes/docs/${doc})\n` : "";     // a quote from a document names it
    const quoted = from + text.trim().split(/\r?\n/).map(l => `> ${l}`.trimEnd()).join("\n");
    const form = box.closest("form[data-draft]");
    const quotes = form._quotes || [];
    if (!quotes.some(q => q.q === quoted)) form._quotes = [...quotes, {q: quoted, a: "", ...(inReplyTo ? {in_reply_to: inReplyTo} : {})}];     // the same piece twice is one quote
    if (inReplyTo) form._quotes.find(q => q.q === quoted).in_reply_to = inReplyTo;
    quoteChips(form);
    window.getSelection().removeAllRanges();
    if (focus) {
      const i = form._quotes.findIndex(q => q.q === quoted);
      form.querySelectorAll("textarea.quoteanswer")[i].focus();
    }
    composerChanged(form);                                        // a new message: a new id
  }
  // At Send: each answer follows its quote. Text after the last answer would read as part of it (or, after a quote left
  // unanswered, as its answer), so once any quote is answered, anything else goes first; with none answered it goes
  // last, answering them all, as before per-quote answers.
  function takeQuote(form) {
    const box = form.querySelector("textarea[name=text]");
    if (!(form._quotes || []).length || !box) return;
    const target = [...form._quotes].reverse().find(q => q.in_reply_to)?.in_reply_to;
    if (target) {
      let field = form.querySelector("input[name=in_reply_to]");
      if (!field) { field = document.createElement("input"); field.type = "hidden"; field.name = "in_reply_to"; form.append(field); }
      field.value = target;
    }
    const pairs = form._quotes.map(({q, a}) => a.trim() ? `${q}\n\n${a.trim()}` : q);
    const rest = box.value.trim();
    const answered = form._quotes.some(({a}) => a.trim());
    box.value = (answered ? [rest, ...pairs] : [...pairs, rest]).filter(Boolean).join("\n\n");
    form._quotes = [];
    quoteChips(form);
  }
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-reply-message]");
    const box = document.querySelector("form.composer textarea[name=text]");
    const card = ev.target.closest?.("[data-card-reply]")?.closest("[data-card-id]");
    if (card && box) quoteText(card.dataset.raw, box, "", !touchOnly(), null, card.dataset);
    if (b && box) {   // one tap to answer it: the keyboard comes, on a phone too
      const raw = b.closest("[data-raw]").dataset.raw;
      const id = b.dataset?.replyMessage || replyIdentity(b.closest(".turn[data-receipt-target]"));
      quoteText(raw || (id ? "(a file)" : ""), box, "", true, id);
    }
  });
  // Retry sends the message that failed again, in one tap when the failed request cannot have run anything
  // (classify_reply: no tools ran); Retry then Send was two taps for one intent (iPhone review I14). When it may have
  // run something, Retry asks first (data-retry-confirm) and sends a new message, the failed try kept (no retry_of).
  // A draft in the composer is not replaced without asking.
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-retry]");
    if (!b) return;
    const box = document.querySelector("form.composer textarea[name=text]");
    if (!box) return;
    const text = b.dataset.retry;
    if (!text) return;
    const form = box.closest("form");
    if (b.dataset.retryConfirm && !confirm(b.dataset.retryConfirm)) return;
    // A quote waiting in the composer is part of the draft: it is asked about and dropped, never sent with the failed
    // message (Codex review of the branch). The composer's busy guard and the message id keep a second tap from a
    // second send; Retry is not disabled, so a resend that failed can be tried again.
    if ((box.value && box.value !== text) || (form._quotes || []).length) {
      if (!confirm("Replace your draft with the failed message?")) return;
      if ((form._quotes || []).length) { form._quotes = []; quoteChips(form); }
    }
    if (box.value !== text) {                  // a second click must not append a copy
      box.value = text;
      box.dispatchEvent(new Event("input", { bubbles: true }));   // a draft, and a new message id
    }
    const of = form.querySelector("input[name=retry_of]");
    if (of) of.value = b.dataset.retryOf || "";   // in place: the failed try folds into one line (iPad review P9)
    sendComposer(form, false);
  });

  // Feedback stays in the supervisor. Only an explicit Send delivers it.
  const feedbackPending = new Set();
  async function keepFeedback(group, thumb, reason, clear, send = false, about = "") {
    const target = group.dataset.feedbackTarget;
    const name = group.dataset.feedbackName;
    const pending = name + ":" + target;
    if (feedbackPending.has(pending)) return false;
    feedbackPending.add(pending);
    const buttons = [...group.querySelectorAll("button")];
    buttons.forEach(b => { b.disabled = true; });
    try {
      const post = async op => {
        const body = new URLSearchParams(JSON.parse(target));
        body.set("op", op);
        body.set("id", group.dataset.feedbackId || "");
        body.set("thumb", thumb);
        body.set("reason", reason);
        if (about) body.set("about", about);
        return fetch("/feedback/" + encodeURIComponent(name), {
          method: "POST", credentials: "same-origin", body, headers: { "X-CSRF-Token": csrf() }
        });
      };
      // A new rating must exist before Send can name its current id.
      if (send && (group.dataset.feedbackThumb !== thumb || (group.dataset.feedbackAbout || "") !== about)) {
        const kept = await post("rate");
        if (pairAgain(kept)) return false;
        if (!kept.ok) { toast(textOf(await kept.text()), true); return false; }
        group.dataset.feedbackId = kept.headers.get("X-Feedback-Id");
        group.dataset.feedbackThumb = thumb;
        group.dataset.feedbackReason = reason;
        group.dataset.feedbackAbout = about;
      }
      const r = await post(clear ? "clear" : send ? "send" : "rate");
      if (pairAgain(r)) return false;
      toast(textOf(await r.text()) || `HTTP ${r.status}`, !r.ok);
      if (r.ok) {
        const feed = document.querySelector(".feed[data-poll]");
        if (feed) { if (feed._tick) feed._tick(); }
        else location.reload();
      }
      return r.ok;
    } catch (e) {
      toast(`Feedback could not be kept: ${e.message}`, true);
      return false;
    } finally {
      feedbackPending.delete(pending);
      buttons.forEach(b => { b.disabled = false; });
    }
  }
  function feedbackSheet(button, group, sending = false) {
    if (document.querySelector("dialog.feedback-sheet[open]")) return;   // one closing is removed on its close event
    const dialog = document.createElement("dialog");
    dialog.className = "feedback-sheet";
    dialog.setAttribute("aria-labelledby", "feedback-label");
    const thumb = sending ? group.dataset.feedbackThumb : "down";
    const about = sending ? group.dataset.feedbackAbout || "" : "";
    const notification = thumb === "down" && !about && ["chat", "message"].includes(JSON.parse(group.dataset.feedbackTarget).kind);
    const label = about ? "Feedback reason" : `What was ${thumb === "up" ? "good" : "wrong"}? (optional)`;
    dialog.innerHTML = '<form><label id="feedback-label" for="feedback-reason">' + label + '</label>' +
      '<div class="dictation-field"><textarea id="feedback-reason" name="reason" maxlength="2000" rows="4"></textarea></div>' +
      '<div class="feedback-actions"><button type="submit" class="primary" value="send">Send to ' +
      group.dataset.feedbackName + '</button>' +
      (sending ? '' : '<button type="submit" value="keep">Just keep it</button>') +
      (notification ? '<button type="button" data-feedback-delivery>Notification not needed</button>' : '') +
      '<button type="button" data-feedback-cancel>Cancel</button></div></form>';
    const form = dialog.querySelector("form");
    const reason = dialog.querySelector("textarea");
    reason.value = group.dataset.feedbackReason || "";
    reason.readOnly = !!about;
    const notificationButton = notification ? dialog.querySelector("[data-feedback-delivery]") : null;
    let saving = false;
    const submit = async (send, about) => {
      if (saving) return;
      saving = true;
      const save = form.querySelector("button[type=submit]");
      save.disabled = true;
      if (notificationButton) notificationButton.disabled = true;
      if (await keepFeedback(group, thumb, about ? "Notification not needed" : reason.value, false, send, about))
        dialog.close();
      saving = false;
      save.disabled = false;
      if (notificationButton) notificationButton.disabled = false;
    };
    form.addEventListener("submit", ev => {
      ev.preventDefault();
      // A submit with no known button just keeps the rating.
      return submit(!!ev.submitter && ev.submitter.value === "send", about);
    });
    if (notificationButton) notificationButton.addEventListener("click", () => submit(true, "delivery"));
    dialog.querySelector("[data-feedback-cancel]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("keydown", ev => ev.stopPropagation());
    dialog.addEventListener("close", () => {
      dialog.remove();
      syncSheets();
      if (button.isConnected) button.focus({ preventScroll: true });
    });
    document.body.appendChild(dialog);
    dialog.showModal();
    reason.focus();
  }
  document.addEventListener("click", ev => {
    const button = ev.target.closest && ev.target.closest("[data-thumb], [data-feedback-send]");
    if (!button || button.disabled) return;
    const group = button.closest("[data-feedback-target]");
    if (!group) return;
    if (button.dataset.feedbackSend !== undefined) feedbackSheet(button, group, true);
    else if (button.getAttribute("aria-pressed") === "true") keepFeedback(group, button.dataset.thumb, "", true);
    else if (button.dataset.thumb === "down") feedbackSheet(button, group);
    else keepFeedback(group, "up", "", false);
  });

  // A message's actions as a menu : long-press on touch, right-click or the context-menu key
  // on a computer, as in Messages or Slack. They are the message's own buttons (shown on hover and Tab, hidden on
  // touch): the menu presses them. On touch, "Select text" lets the text be selected, which a long press now is not.
  const selectIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '
    + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 4h4M7 4v16M5 20h4M13 8h7M13 12h7M13 16h5"/></svg>';
  function msgMenuBox() {
    let m = document.getElementById("msgmenu");
    if (!m) {
      m = document.createElement("div");
      m.id = "msgmenu";
      m.setAttribute("role", "menu");
      m.setAttribute("aria-label", "Message actions");
      m.hidden = true;
      m.addEventListener("keydown", (ev) => {
        const items = [...m.querySelectorAll("button")];
        const at = items.indexOf(document.activeElement);
        if (ev.key === "Escape" || ev.key === "Tab") { ev.preventDefault(); closeMsgMenu(true); }
        else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
          ev.preventDefault();
          items[(at + (ev.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
        }
      });
      document.body.appendChild(m);
    }
    return m;
  }
  function closeMsgMenu(back) {
    const m = document.getElementById("msgmenu");
    if (!m || m.hidden) return;
    m.hidden = true;
    const turn = m._turn;
    m._turn = null;
    if (!turn) return;
    turn.classList.remove("menuopen");
    const first = back && turn.querySelector(".msgactions button");
    if (first && first.getClientRects().length) first.focus({ preventScroll: true });
  }
  // The whole message: an answer is one .md; the operator's own is a run of parts (a quote, text, a code block).
  function selectText(turn) {
    const md = turn.querySelector(".md");
    const parts = md ? [md] : [...turn.querySelectorAll(".wrap, pre.code")].filter(e => !e.parentElement.closest(".wrap"));
    if (!parts.length) return;
    turn.classList.add("selecting");
    const range = document.createRange();
    range.setStartBefore(parts[0]);
    range.setEndAfter(parts[parts.length - 1]);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
  function selectedInTurn(turn) {
    const sel = window.getSelection?.();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return "";
    const range = sel.getRangeAt(0);
    const node = range.commonAncestorContainer;
    const el = node.nodeType === 1 ? node : node.parentElement;
    return el && turn.contains(el) ? sel.toString().trim() : "";
  }
  async function confirmDecision(btn) {
    const turn = btn.closest(".turn");
    if (!turn) return;
    const inst = btn.dataset.name, cid = btn.dataset.cid, gid = btn.dataset.groupId;
    if (!inst || !cid || !gid) return;
    const chosen = selectedInTurn(turn) || btn._decisionSelection || "";
    delete btn._decisionSelection;
    const initial = (chosen || (turn.dataset.raw || "").trim()).slice(0, 1000);
    const text = window.prompt("Confirm as decision", initial);
    if (text === null) return;
    const trimmed = text.trim();
    if (!trimmed) return;
    try {
      const r = await fetch(`/chat/${encodeURIComponent(inst)}/groups/${encodeURIComponent(gid)}/context/decision`, {
        method: "POST", credentials: "same-origin",
        headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ text: trimmed, cid }),
      });
      if (pairAgain(r)) return;
      const body = await r.text();
      toast(textOf(body) || (r.ok ? "Decision confirmed." : `HTTP ${r.status}`), !r.ok);
      if (r.ok) document.dispatchEvent(new Event("shaft:refresh"));
    } catch (e) {
      toast("Could not confirm the decision.", true);
    }
  }
  document.addEventListener("pointerdown", (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-confirm-decision]");
    const turn = btn?.closest?.(".turn");
    if (turn) btn._decisionSelection = selectedInTurn(turn);
  });
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-confirm-decision]");
    if (btn) confirmDecision(btn);
  });
  function openMsgMenu(turn, x, y, keyboard) {
    const acts = [...turn.querySelectorAll(".msgactions button, .who [data-reply-message], .who [data-thumb], .who [data-feedback-send], .sentactions button")];
    if (!acts.length) return false;
    const m = msgMenuBox();
    m.textContent = "";
    const items = acts.map(b => {
      if (b.dataset.markRead !== undefined) return ["Mark as read", "", () => b.click()];
      const d = b.dataset;
      const label = d.feedbackSend !== undefined ? "Send feedback…" : d.thumb
        ? (b.getAttribute("aria-pressed") === "true" ? "Clear thumbs " : "Thumbs ") + (d.thumb === "up" ? "up" : "down")
        : d.copy !== undefined ? "Copy" : d.confirmDecision !== undefined ? "Confirm as decision…" : "Reply";
      return [label, d.feedbackSend !== undefined ? "" : b.innerHTML, () => b.click()];
    });
    if (touchOnly()) items.push(["Select text", selectIcon, () => selectText(turn)]);
    for (const [label, svg, run] of items) {
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("role", "menuitem");
      b.innerHTML = svg;
      b.append(document.createTextNode(label));
      b.addEventListener("click", () => { closeMsgMenu(false); run(); });
      m.appendChild(b);
    }
    closeMsgMenu(false);
    m._turn = turn;
    turn.classList.add("menuopen");
    m.hidden = false;
    if (keyboard) {
      const r = turn.getBoundingClientRect();
      x = r.left + 12;
      y = Math.min(r.bottom, window.innerHeight - 8);
    }
    const w = m.offsetWidth, hgt = m.offsetHeight;
    m.style.left = `${Math.max(8, Math.min(x, window.innerWidth - w - 8))}px`;
    m.style.top = `${y + 8 + hgt <= window.innerHeight - 8 ? y + 8 : Math.max(8, y - hgt - 8)}px`;
    if (keyboard) m.querySelector("button").focus();
    return true;
  }
  // The message pressed, or null: a link, a button or the activity log keep their own touch (a boolean here was taken
  // for the message, and the long press threw before its timer started — Codex review of the branch)
  const pressable = (t) => !t || !t.closest || t.closest("a, button, summary, input, textarea, select, details.activity, #msgmenu")
    ? null : t.closest(".feed .turn");
  let press = null;                     // pointer events, and the finger still down when the time is up
  document.addEventListener("pointerdown", (ev) => {
    const turn = ev.pointerType === "touch" && pressable(ev.target);
    if (!turn || !ev.isPrimary || turn.classList.contains("selecting")) return;
    const x = ev.clientX, y = ev.clientY, id = ev.pointerId;
    if (press) clearTimeout(press.timer);
    press = { x, y, id, timer: setTimeout(() => {
      if (!press || press.id !== id) return;
      press = null;
      openMsgMenu(turn, x, y);
    }, 500) };
  });
  document.addEventListener("pointermove", (ev) => {
    if (press && press.id === ev.pointerId && Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > 10) {
      clearTimeout(press.timer);
      press = null;
    }
  }, true);
  for (const type of ["pointerup", "pointercancel"]) {
    document.addEventListener(type, (ev) => {
      if (press && press.id === ev.pointerId) { clearTimeout(press.timer); press = null; }
    }, true);
  }
  document.addEventListener("contextmenu", (ev) => {
    const turn = ev.target && ev.target.closest && ev.target.closest(".feed .turn");
    if (!turn || ev.target.closest("a, input, textarea")) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && turn.contains(sel.anchorNode)) return;   // the browser's own menu copies a selection
    const keyboard = !ev.clientX && !ev.clientY;                           // the context-menu key, Shift-F10
    if (openMsgMenu(turn, ev.clientX, ev.clientY, keyboard)) ev.preventDefault();
  });
  document.addEventListener("pointerdown", (ev) => {
    const m = document.getElementById("msgmenu");
    if (m && m._turn && !m.contains(ev.target)) closeMsgMenu(false);      // _turn: it is open
  }, true);
  document.addEventListener("scroll", () => closeMsgMenu(false), true);
  document.addEventListener("selectionchange", () => {      // Select text ends when the selection is let go
    const sel = window.getSelection();
    document.querySelectorAll(".feed .turn.selecting").forEach(t => {
      if (!sel || sel.isCollapsed || !t.contains(sel.anchorNode)) t.classList.remove("selecting");
    });
  });

  let quoteTimer = null;
  document.addEventListener("selectionchange", () => {
    clearTimeout(quoteTimer);
    quoteTimer = setTimeout(placeQuoteButton, 120);    // after the selection settles (a drag, a phone's handles)
  });

  function replyIdentity(item) {
    if (!item?.dataset?.receiptTarget) return null;
    const target = JSON.parse(item.dataset.receiptTarget);
    return target.file || `chat:${target.cid}:${target.k}`;
  }

  const receiptStorage = "shaft.receipts", shownReceipts = new Set();
  const receiptSelector = "[data-receipt-target]";
  let receiptMemory = [], receiptTimer, receiptSending = false, receiptVolatile = false;
  function queuedReceipts() {
    if (receiptVolatile) return receiptMemory;
    try {
      const rows = JSON.parse(localStorage.getItem(receiptStorage));
      return Array.isArray(rows) ? rows : [];
    } catch (e) { return receiptMemory; }
  }
  function saveReceipts(rows) {
    receiptMemory = rows;
    try {
      if (rows.length) localStorage.setItem(receiptStorage, JSON.stringify(rows));
      else localStorage.removeItem(receiptStorage);
    } catch (e) { receiptVolatile = true; }
  }
  function scheduleReceipts(delay = 150) {
    clearTimeout(receiptTimer);
    receiptTimer = setTimeout(flushReceipts, delay);
  }
  function queueReceipts(items, state) {
    const rows = queuedReceipts(), at = new Date().toISOString();
    const queued = new Set(rows.map(row => row.id));
    for (const item of items) {
      const inst = item.dataset.receiptInst, target = JSON.parse(item.dataset.receiptTarget);
      const id = JSON.stringify([inst, target, state]);
      if (state === "shown") shownReceipts.add(item.dataset.receiptInst + item.dataset.receiptTarget);
      if (queued.has(id)) continue;
      queued.add(id);
      rows.push({id, inst, event: {...target, at, state}});
    }
    saveReceipts(rows.slice(-200));
    scheduleReceipts();
  }
  async function flushReceipts() {
    if (receiptSending || navigator.onLine === false) return;
    receiptSending = true;
    let retry = false, refresh = false, reload = false, refused = true;
    try {
      const rows = queuedReceipts();
      for (const inst of new Set(rows.map(row => row.inst))) {
        const batch = rows.filter(row => row.inst === inst).slice(0, 100);
        const ids = new Set(batch.map(row => row.id));
        const ctl = new AbortController(), limit = setTimeout(() => ctl.abort(), POLL_LIMIT_MS);
        try {
          const r = await fetch(`/receipts/${encodeURIComponent(inst)}`, {method: "POST", credentials: "same-origin",
            signal: ctl.signal, headers: {"X-CSRF-Token": csrf(), "Content-Type": "application/json"},
            body: JSON.stringify({events: batch.map(row => row.event)})});
          pairAgain(r);
          // Kept for the next page, which may be paired again (401, 403), or for later (408, 429)
          if (r.status === 401 || r.status === 403) return;
          if (r.ok || (r.status >= 400 && r.status < 500 && r.status !== 408 && r.status !== 429)) {
            saveReceipts(queuedReceipts().filter(row => !ids.has(row.id)));
            if (r.ok && batch.some(row => row.event.state === "read")) {
              const detail = document.querySelector(".message-detail[data-receipt-target]");
              const id = detail && JSON.stringify([detail.dataset.receiptInst,
                JSON.parse(detail.dataset.receiptTarget), "read"]);
              if (ids.has(id)) reload = true;
              refresh = true;
            }
          } else retry = true;
        } catch (e) { retry = true; }
        finally { clearTimeout(limit); }
      }
      refused = false;
    } finally {
      receiptSending = false;
      if (reload) window.location.reload();
      else if (refresh) document.dispatchEvent(new Event("shaft:refresh"));
      if (!refused && queuedReceipts().length) scheduleReceipts(retry ? 5000 : 150);
    }
  }
  function visibleReceiptText(item) {
    if (item.closest("[inert]")) return false;
    const box = item.closest("[data-scroll]")?.getBoundingClientRect();
    const view = window.visualViewport;
    const left = Math.max(box?.left ?? 0, view?.offsetLeft ?? 0);
    const top = Math.max(box?.top ?? 0, view?.offsetTop ?? 0);
    const right = Math.min(box?.right ?? innerWidth, view ? view.offsetLeft + view.width : innerWidth);
    const bottom = Math.min(box?.bottom ?? innerHeight, view ? view.offsetTop + view.height : innerHeight);
    for (const body of item.querySelectorAll(".receipt-text")) {
      const rect = body.getBoundingClientRect();
      if (rect.left >= right || rect.right <= left || rect.top >= bottom || rect.bottom <= top) continue;
      const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT), range = document.createRange();
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (!node.textContent.trim() || node.parentElement.checkVisibility?.(
          {opacityProperty: true, visibilityProperty: true}) === false) continue;
        range.selectNodeContents(node);
        for (const r of range.getClientRects()) {
          const x1 = Math.max(r.left, left), x2 = Math.min(r.right, right);
          const y1 = Math.max(r.top, top), y2 = Math.min(r.bottom, bottom);
          if (x1 >= x2 || y1 >= y2) continue;
          for (const fraction of [.1, .5, .9]) {
            const hit = document.elementFromPoint(x1 + (x2 - x1) * fraction, (y1 + y2) / 2);
            if (hit && (hit === node.parentElement || node.parentElement.contains(hit))) return true;
          }
        }
      }
    }
    return false;
  }
  let receiptScan = null;
  function scanReceipts() {
    if (receiptScan) return;                       // at most one look every 200 ms while a chat scrolls
    receiptScan = setTimeout(() => {
      receiptScan = null;
      if (sheet || document.visibilityState !== "visible" || !document.hasFocus()) return;
      const visible = [...document.querySelectorAll(receiptSelector)].filter(item =>
        !shownReceipts.has(item.dataset.receiptInst + item.dataset.receiptTarget) && visibleReceiptText(item));
      if (visible.length) queueReceipts(visible, "shown");
    }, 200);
  }
  window.addEventListener("online", () => scheduleReceipts(0));
  window.addEventListener("focus", scanReceipts);
  window.addEventListener("resize", scanReceipts);
  window.visualViewport?.addEventListener("resize", scanReceipts);
  document.addEventListener("click", ev => {
    const button = ev.target.closest?.("[data-mark-read]");
    const item = button?.closest("[data-receipt-target]");
    if (item) queueReceipts([item], "read");
  });

  // Read marks belong to the operator. Browser storage is read only to migrate old marks.
  const seenSent = new Map(), seenPending = new Map(), seenInFlight = new Map();
  let seenPostTimer = null, seenMigrating = false;
  function queueSeen(inst, key, last, signature = last, count = 0) {
    const id = JSON.stringify([inst, key]);
    if (seenSent.get(id) === signature || seenInFlight.get(id) === signature) return;
    seenPending.set(id, {inst, key, last, signature, count});
    clearTimeout(seenPostTimer);
    seenPostTimer = setTimeout(flushSeen, 150);
  }
  async function sendSeen(mark) {
    const ctl = new AbortController(), limit = setTimeout(() => ctl.abort(), POLL_LIMIT_MS);
    try {
      const r = await fetch("/seen", {method: "POST", credentials: "same-origin", signal: ctl.signal,
        headers: {"X-CSRF-Token": csrf(), "Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({inst: mark.inst, key: mark.key, last: mark.last, count: mark.count || 0})});
      if (r.status === 404 && mark.migration) return true;  // an old instance or cleared thread
      if (pairAgain(r) || !r.ok) return false;
      const rail = document.querySelector("nav .rail");
      if (rail && rail._tick) rail._tick();
      return true;
    } catch (e) { return false; }
    finally { clearTimeout(limit); }
  }
  async function flushSeen() {
    const pending = [...seenPending.entries()];
    seenPending.clear();
    await Promise.all(pending.map(async ([id, mark]) => {
      seenInFlight.set(id, mark.signature);
      try { if (await sendSeen(mark)) seenSent.set(id, mark.signature); }
      finally { seenInFlight.delete(id); }
    }));
  }
  async function migrateSeen(rail) {
    const inventory = [...rail.querySelectorAll("a[data-inst]")];
    if (seenMigrating || !inventory.length || inventory.some(a => a.dataset.inventory !== "1")) return;
    let stored;
    try { stored = localStorage.getItem("shaft.seen"); } catch (e) { return; }
    if (!stored) return;
    let marks;
    try { marks = JSON.parse(stored); } catch (e) { return; }
    const known = {};
    rail.querySelectorAll("a[data-inst]").forEach(a => {
      try { if (a.dataset.lasts) known[a.dataset.inst] = Object.keys(JSON.parse(a.dataset.lasts)); } catch (e) { /* wait for rail */ }
    });
    const pending = new Map();
    for (const [inst, value] of Object.entries(marks)) {
      const entries = typeof value === "string" ? {"*": value} : value;
      for (const [key, last] of Object.entries(entries || {})) {
        if (!last) continue;
        if (key === "*" && !known[inst]) {
          if (!Object.keys(known).length) return;  // first render: wait for the existing rail poll
          continue;                             // an instance that no longer exists
        }
        for (const cid of key === "*" ? known[inst] : [key]) {
          const id = JSON.stringify([inst, cid]);
          if (!pending.has(id) || pending.get(id).last < last) pending.set(id, {inst, key: cid, last, migration: true});
        }
      }
    }
    seenMigrating = true;
    try {
      const results = await Promise.all([...pending.values()].map(sendSeen));
      if (results.every(Boolean)) localStorage.removeItem("shaft.seen");
    } finally { seenMigrating = false; }
  }
  // Seen: a reply, or a message it sent you (data-sent-at), whose start is inside the feed's visible box — or that
  // fills the box, longer than the screen. Rendered was
  // not enough: a reply below the fold was marked seen, and a message it sent never was (W8, review 2026-10-24).
  function onScreen(n) {
    if (!n.getClientRects().length) return false;   // not rendered (a hidden panel)
    const r = n.getBoundingClientRect();
    const box = n.closest && n.closest("[data-scroll]");
    const b = box ? box.getBoundingClientRect() : { top: 0, bottom: window.innerHeight };
    return (r.top >= b.top && r.top < b.bottom) || (r.top <= b.top && r.bottom >= b.bottom);   // its start, or it fills it
  }
  function seenFeed() {
    if (sheet || document.visibilityState !== "visible") return;  // a covering sheet hides the feed
    const visible = new Map();
    document.querySelectorAll(".feed [data-seen-reply], .feed [data-sent-at]").forEach(item => {
      const inst = item.dataset.seenInst, key = item.dataset.seenKey, last = item.dataset.seenReply || item.dataset.sentAt;
      if (!inst || !key || !last || !onScreen(item)) return;
      const id = JSON.stringify([inst, key]), mark = visible.get(id);
      if (!mark || last > mark.last) visible.set(id, {inst, key, last, count: 1});
      else if (last === mark.last) mark.count++;
    });
    visible.forEach(m => queueSeen(m.inst, m.key, m.last, `${m.last}:${m.count}`, m.count));
  }
  const railCollapsed = new Map(), groupCollapsed = new Map(), groupNavigationExpanded = new Set();
  let railNavigationExpanded = false, railEditing = false;
  function railDisclosure(rail) {
    rail.classList.toggle("rail-editing", railEditing);
    const edit = rail.querySelector("[data-rail-edit]");
    if (edit) { edit.setAttribute("aria-pressed", String(railEditing)); edit.textContent = railEditing ? "Done" : "Edit"; }
    rail.querySelectorAll(".railinstance").forEach(group => {
      const name = group.dataset.name, button = group.querySelector("[data-disclose]");
      if (!button) return;
      if (!railCollapsed.has(name)) {
        let closed = !group.classList.contains("selected-instance");
        try { const saved = localStorage.getItem(`shaft.rail.closed.${name}`); if (saved !== null) closed = saved === "1"; }
        catch (e) { /* no storage */ }
        railCollapsed.set(name, closed);
      }
      if (!railNavigationExpanded && group.classList.contains("selected-instance")) {
        railCollapsed.set(name, false);
        railNavigationExpanded = true;
      }
      const closed = railCollapsed.get(name);
      group.querySelector(".railthreads").hidden = closed;
      group.classList.toggle("collapsed", closed);
      button.setAttribute("aria-expanded", String(!closed));
    });
  }
  // The operator's groups, folded per device; the one holding the thread on screen opens once as it comes on screen.
  function railGroupDisclosure(rail) {
    rail.querySelectorAll(".railgroup").forEach(section => {
      const inst = section.dataset.name, gid = section.dataset.groupId, key = `${inst}/${gid}`;
      const button = section.querySelector("[data-group-disclose]"), rows = section.querySelector(".railgroup-rows");
      if (!button || !rows) return;
      if (!groupCollapsed.has(key)) {
        let closed = false;
        try { const saved = localStorage.getItem(`shaft.rail.group.closed.${inst}.${gid}`); if (saved !== null) closed = saved === "1"; }
        catch (e) { /* no storage */ }
        groupCollapsed.set(key, closed);
      }
      const hasCurrent = !!rows.querySelector('[aria-current="page"]');
      if (hasCurrent && !groupNavigationExpanded.has(key)) {
        groupCollapsed.set(key, false);
        groupNavigationExpanded.add(key);
      } else if (!hasCurrent) {
        groupNavigationExpanded.delete(key);
      }
      const closed = groupCollapsed.get(key);
      rows.hidden = closed;
      section.classList.toggle("collapsed", closed);
      button.setAttribute("aria-expanded", String(!closed));
    });
  }
  function manageState(root) {
    root.querySelectorAll('details.manage').forEach(details => {
      if (details._manageReady) return;
      try {
        const saved = localStorage.getItem("shaft.manage.open");
        if (saved !== null) details.open = saved === "1";
      } catch (e) { /* no storage */ }
      details._manageReady = true;
      details._manageOpen = details.open;
    });
  }
  document.addEventListener("toggle", ev => {
    const details = ev.target;
    if (!details.matches || !details.matches("details.manage") || !details._manageReady) return;
    if (details._manageOpen === details.open) return;
    details._manageOpen = details.open;
    try { localStorage.setItem("shaft.manage.open", details.open ? "1" : "0"); } catch (e) { /* no storage */ }
  }, true);
  document.addEventListener("shaft:swapped", ev => manageState(ev.target));

  function switchConversation(button, on) {
    const head = button.closest(".chathead"), menu = head.querySelector(".conversation-switcher");
    menu.hidden = !on;
    button.setAttribute("aria-expanded", String(on));
    if (on) menu.querySelector('[aria-current="page"], a, button').focus();
    else button.focus();
  }
  document.addEventListener("click", ev => {
    const button = ev.target.closest && ev.target.closest("[data-switch-conversation]");
    if (button) {
      switchConversation(button, button.getAttribute("aria-expanded") !== "true");
      return;
    }
    const menu = document.querySelector(".conversation-switcher:not([hidden])");
    if (!menu) return;
    const head = menu.closest(".chathead"), opener = head.querySelector("[data-switch-conversation]");
    if (ev.target.closest("[data-switch-new]")) {
      switchConversation(opener, false);
      head.querySelector("form.newthread").requestSubmit();
    } else if (ev.target.closest("[data-switch-rename]")) {
      switchConversation(opener, false);
      const rename = head.querySelector(".renamemenu"), more = head.querySelector(".chatmenu");
      if (rename) { more.open = true; rename.open = true; rename.querySelector('input[name="title"]').focus(); }
    } else if (!menu.contains(ev.target)) switchConversation(opener, false);
  });
  document.addEventListener("keydown", ev => {
    const menu = document.querySelector(".conversation-switcher:not([hidden])");
    if (!menu) return;
    if (ev.key === "Escape" || ev.key === "Tab") {
      if (ev.key === "Escape") ev.preventDefault();
      switchConversation(menu.closest(".chathead").querySelector("[data-switch-conversation]"), false);
    } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(ev.key)) {
      ev.preventDefault();
      const items = [...menu.querySelectorAll("a, button:not(:disabled)")];
      const at = items.indexOf(document.activeElement);
      items[ev.key === "Home" ? 0 : ev.key === "End" ? items.length - 1 :
        (at + (ev.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
    }
  });
  // The rows a row moves among: the instances, or an instance's movable threads (neither pinned nor of an upcoming
  // event, listed together below those)
  function railItems(row) {
    const thread = row.classList.contains("threadrow");
    return [...row.parentElement.children].filter(el => el.dataset.orderId !== undefined && (!thread || el.dataset.movable === "1"));
  }
  function railPlace(row, index) {
    const items = railItems(row).filter(el => el !== row);
    row.parentElement.insertBefore(row, items[Math.max(0, index)] || (items.at(-1)?.nextSibling || null));
  }
  function railAnnounce(row) {
    region("announce", "status").textContent = `Moved ${row.dataset.title} to ${railItems(row).indexOf(row) + 1} of ${railItems(row).length}`;
  }
  function railRefresh() {
    const rail = document.querySelector("nav .rail");
    if (rail) { delete rail.dataset.etag; delete rail.dataset.last; if (rail._tick) rail._tick(); }
  }
  async function railSave(row, original) {
    railMoving = true;
    railGeneration++;
    const items = railItems(row), at = items.indexOf(row), thread = row.classList.contains("threadrow");
    let after = at > 0 ? items[at - 1].dataset.orderId : "";
    // Inside a grouped container, index 0 still needs a global predecessor so the server places it before items[1]
    // without disturbing threads in other groups above items[1].
    if (thread && at === 0 && items.length > 1) {
      const raw = row.closest(".railthreads")?.dataset.orderIds;
      if (raw) {
        try {
          const globalIds = JSON.parse(raw).filter(id => id !== row.dataset.orderId);
          const nextIdx = globalIds.indexOf(items[1].dataset.orderId);
          after = nextIdx > 0 ? globalIds[nextIdx - 1] : "";
        } catch (e) { /* fall back to top */ }
      }
    }
    const body = new URLSearchParams({ [thread ? "id" : "name"]: row.dataset.orderId, after });
    try {
      const response = await fetch(thread ? `/chat/${encodeURIComponent(row.dataset.name)}/move` : "/instances/move", {
        method: "POST", credentials: "same-origin", headers: { "X-CSRF-Token": csrf(),
          "Content-Type": "application/x-www-form-urlencoded" }, body });
      if (!response.ok) { railPlace(row, original); toast(textOf(await response.text()) || "Could not move this row.", true); }
      else {
        const data = new DOMParser().parseFromString(await response.text(), "text/html").querySelector("[data-ids]");
        if (data) {
          const ids = JSON.parse(data.dataset.ids), rev = Number(data.dataset.rev), parent = row.parentElement;
          if (rev >= Number(parent.dataset.orderRev || 0)) {
            parent.dataset.orderRev = String(rev);
            const byId = new Map(railItems(row).map(el => [el.dataset.orderId, el]));
            ids.forEach((id, index) => { if (byId.has(id)) railPlace(byId.get(id), index); });
          }
        }
        railAnnounce(row);
      }
    } catch (e) {
      // The server may have moved it. Refetch rather than restore an order that may now be false.
      toast("Move could not be confirmed. Refreshing the order.", true);
    } finally { railMoving = false; railGeneration++; railRefresh(); }
  }
  function railStep(row, step) {
    if (railMoving) return;
    const original = railItems(row).indexOf(row), target = Math.max(0, Math.min(railItems(row).length - 1, original + step));
    if (target === original) return;                 // at the edge already: nothing to move or save
    railPlace(row, target);
    railSave(row, original);
  }
  function railCancel() {
    if (!railInteraction) return;
    const { row, original } = railInteraction;
    railPlace(row, original);
    railEnd();
    region("announce", "status").textContent = "Move cancelled";
  }
  function railEnd() {
    if (!railInteraction) return;
    const { row, grip, timer } = railInteraction;
    clearInterval(timer);
    row.classList.remove("rail-dragging"); grip.setAttribute("aria-pressed", "false");
    document.querySelectorAll(".rail-insert").forEach(el => el.classList.remove("rail-insert"));
    document.querySelectorAll(".rail-drop-target").forEach(el => el.classList.remove("rail-drop-target"));
    railInteraction = null;
    railGeneration++;
    grip.focus({ preventScroll: true });
  }
  function railLift(row, grip, pointer = null) {
    if (railMoving || railInteraction) return;
    railInteraction = { row, grip, original: railItems(row).indexOf(row), pointer, active: !pointer,
      dropGroup: null, x: pointer?.x ?? 0, y: pointer?.y ?? 0 };
    railGeneration++;
    grip.setAttribute("aria-pressed", "true");
    if (!pointer) { row.classList.add("rail-dragging"); region("announce", "status").textContent = `Lifted ${row.dataset.title}. Use arrow keys, Space to drop, Escape to cancel.`; }
  }
  document.addEventListener("keydown", ev => {
    const grip = ev.target.closest && ev.target.closest("[data-grip]");
    if (railInteraction && ev.key === "Escape") { ev.preventDefault(); railCancel(); return; }
    if (!grip) return;
    const row = grip.closest(".threadrow, .railinstance");
    if (ev.code === "Space" || ev.key === " ") {
      ev.preventDefault();
      if (!railInteraction) railLift(row, grip);
      else { const original = railInteraction.original; railEnd(); if (railItems(row).indexOf(row) !== original) railSave(row, original); }
    } else if (railInteraction && ["ArrowUp", "ArrowDown"].includes(ev.key)) {
      ev.preventDefault();
      railPlace(row, Math.max(0, Math.min(railItems(row).length - 1, railItems(row).indexOf(row) + (ev.key === "ArrowUp" ? -1 : 1))));
      railAnnounce(row);
    }
  });
  document.addEventListener("pointerdown", ev => {
    const grip = ev.target.closest && ev.target.closest("[data-grip]");
    if (!grip || ev.button !== 0) return;
    ev.preventDefault();
    railLift(grip.closest(".threadrow, .railinstance"), grip, { x: ev.clientX, y: ev.clientY, id: ev.pointerId });
    if (railInteraction) grip.setPointerCapture(ev.pointerId);
  });
  document.addEventListener("pointermove", ev => {
    const move = railInteraction;
    if (!move?.pointer || move.pointer.id !== ev.pointerId) return;
    move.x = ev.clientX; move.y = ev.clientY;
    if (!move.active && Math.hypot(ev.clientX - move.pointer.x, ev.clientY - move.pointer.y) < 4) return;
    ev.preventDefault(); move.active = true; move.row.classList.add("rail-dragging");
    const rail = document.querySelector("nav");
    const position = () => {
      const bounds = rail.getBoundingClientRect();
      const speed = move.y < bounds.top + 40 ? -12 : move.y > bounds.bottom - 40 ? 12 : 0;
      rail.scrollTop += speed;
      document.querySelectorAll(".rail-drop-target").forEach(el => el.classList.remove("rail-drop-target"));
      const inst = move.row.classList.contains("threadrow") ? move.row.closest(".railinstance") : null;
      const head = inst && [...inst.querySelectorAll(".railgroup-head")]
        .filter(h => !h.closest("[hidden]"))
        .find(h => {
          const r = h.getBoundingClientRect();
          return move.x >= r.left && move.x <= r.right && move.y >= r.top && move.y <= r.bottom;
        });
      if (head) {
        move.dropGroup = head.closest(".railgroup");
        head.classList.add("rail-drop-target");
        document.querySelectorAll(".rail-insert").forEach(el => el.classList.remove("rail-insert"));
        railPlace(move.row, move.original);
        return;
      }
      move.dropGroup = null;
      const items = railItems(move.row).filter(el => el !== move.row);
      const anchor = items.find(el => move.y < el.getBoundingClientRect().top + el.getBoundingClientRect().height / 2);
      move.row.parentElement.insertBefore(move.row, anchor || (items.at(-1)?.nextSibling || null));
      document.querySelectorAll(".rail-insert").forEach(el => el.classList.remove("rail-insert"));
      move.row.classList.add("rail-insert");
    };
    clearInterval(move.timer); position(); move.timer = setInterval(position, 40);
  });
  document.addEventListener("pointerup", ev => {
    const move = railInteraction;
    if (!move?.pointer || move.pointer.id !== ev.pointerId) return;
    const { row, original, active, dropGroup } = move;
    if (active && dropGroup) {
      railPlace(row, original);
      railEnd();
      const gid = dropGroup.dataset.groupId;
      if (row.dataset.groupId !== gid) railGroupAction(row.dataset.name, "assign", { cid: row.dataset.orderId, group_id: gid });
      return;
    }
    railEnd(); if (active && railItems(row).indexOf(row) !== original) railSave(row, original);
  });
  document.addEventListener("pointercancel", () => railCancel());
  document.addEventListener("click", ev => {
    const toggle = ev.target.closest && ev.target.closest("[data-disclose]");
    if (toggle) {
      const name = toggle.dataset.disclose;
      railCollapsed.set(name, toggle.getAttribute("aria-expanded") === "true");
      try { localStorage.setItem(`shaft.rail.closed.${name}`, railCollapsed.get(name) ? "1" : "0"); } catch (e) { /* no storage */ }
      railDisclosure(toggle.closest(".rail"));
    }
    const gtoggle = ev.target.closest && ev.target.closest("[data-group-disclose]");
    if (gtoggle) {
      const section = gtoggle.closest(".railgroup"), inst = section.dataset.name, gid = section.dataset.groupId;
      const key = `${inst}/${gid}`, closed = gtoggle.getAttribute("aria-expanded") === "true";
      groupCollapsed.set(key, closed);
      try { localStorage.setItem(`shaft.rail.group.closed.${inst}.${gid}`, closed ? "1" : "0"); } catch (e) { /* no storage */ }
      railGroupDisclosure(gtoggle.closest(".rail"));
    }
    const edit = ev.target.closest && ev.target.closest("[data-rail-edit]");
    if (edit) { const on = edit.getAttribute("aria-pressed") !== "true"; railEditing = on; edit.setAttribute("aria-pressed", String(on));
      edit.textContent = on ? "Done" : "Edit"; edit.closest(".rail").classList.toggle("rail-editing", on); }
  });
  let railMenu = null, railMenuOpener = null;
  function closeRailMenu() {
    if (railMenu) railMenu.remove();
    railMenu = null;
    if (railMenuOpener?.isConnected) railMenuOpener.focus();
  }
  async function railAction(row, action, fields = {}) {
    try {
      const url = action === "end" ? "/action/chat-end" : `/chat/${encodeURIComponent(row.dataset.name)}/${action}`;
      const response = await fetch(url, { method: "POST", credentials: "same-origin",
        headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ cid: row.dataset.orderId, ...fields }) });
      if (!response.ok) { toast(textOf(await response.text()), true); railRefresh(); return; }
      if (action === "end" && row.querySelector("[aria-current=page]")) location.href = `/i/${encodeURIComponent(row.dataset.name)}/chat`;
      document.dispatchEvent(new Event("shaft:refresh"));
    } catch (e) { toast("Could not confirm the action. Refreshing.", true); railRefresh(); }
  }
  async function railGroupAction(inst, op, fields = {}) {
    try {
      const response = await fetch(`/chat/${encodeURIComponent(inst)}/groups/${op}`, {
        method: "POST", credentials: "same-origin",
        headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams(fields),
      });
      if (pairAgain(response)) return;
      if (!response.ok) {
        toast(textOf(await response.text()) || "Could not update the group.", true);
        railRefresh();
        return;
      }
      if (op === "delete" && fields.id) {
        const key = `${inst}/${fields.id}`;
        groupCollapsed.delete(key);
        groupNavigationExpanded.delete(key);
        try { localStorage.removeItem(`shaft.rail.group.closed.${inst}.${fields.id}`); } catch (e) { /* no storage */ }
      }
      railRefresh();
      document.dispatchEvent(new Event("shaft:refresh"));
    } catch (e) { toast("Could not confirm the action. Refreshing.", true); railRefresh(); }
  }
  function openRailMenu(row, opener) {
    closeRailMenu(); railMenuOpener = opener;
    const menu = document.createElement("div"); menu.className = "railmenu"; menu.setAttribute("role", "menu");
    const title = document.createElement("p"); title.textContent = row.dataset.groupName || row.dataset.title; menu.appendChild(title);
    const add = (label, run, disabled = false) => {
      const button = document.createElement("button"); button.type = "button"; button.textContent = label;
      button.setAttribute("role", "menuitem"); button.disabled = disabled;
      button.addEventListener("click", () => { closeRailMenu(); run(); }); menu.appendChild(button);
    };
    const addRadio = (label, checked, run) => {
      const button = document.createElement("button"); button.type = "button";
      button.setAttribute("role", "menuitemradio"); button.setAttribute("aria-checked", String(checked));
      const mark = document.createElement("span"); mark.className = "railmenu-check"; mark.setAttribute("aria-hidden", "true");
      mark.textContent = checked ? "✓" : "";
      const text = document.createElement("span"); text.className = "railmenu-text"; text.textContent = label;
      button.append(mark, text);
      button.addEventListener("click", () => { closeRailMenu(); run(); }); menu.appendChild(button);
    };
    const addSep = () => { const hr = document.createElement("hr"); hr.setAttribute("role", "separator"); menu.appendChild(hr); };
    // A pinned artifact: its one action is Unpin, by the row's own form (its answer and refresh are a form's), found
    // again at the click: a rail refresh may have replaced the row since the menu opened
    const pin = row.classList.contains("pinrow") ? row.querySelector("a[data-pin]")?.dataset.pin : null;
    if (pin) add("Unpin", () => {
      const live = [...document.querySelectorAll("nav .pinrow a[data-pin]")].find(a => a.dataset.pin === pin);
      const form = live?.closest(".pinrow").querySelector("form.railunpin");
      if (form) form.requestSubmit ? form.requestSubmit() : form.querySelector("button").click();
    });
    else if (row.classList.contains("railgroup")) {
      const inst = row.dataset.name, gid = row.dataset.groupId, name = row.dataset.groupName;
      const groups = [...row.parentElement.querySelectorAll(":scope > .railgroup")];
      const at = groups.indexOf(row), last = groups.length - 1;
      add("Context…", () => {
        location.href = row.dataset.contextUrl || `/i/${encodeURIComponent(inst)}/group/${encodeURIComponent(gid)}`;
      });
      add("Rename…", () => {
        const next = window.prompt("Group name", name);
        if (next?.trim()) railGroupAction(inst, "rename", { id: gid, name: next.trim() });
      });
      add("Move up", () => railGroupAction(inst, "move", { id: gid, after: at > 1 ? groups[at - 2].dataset.groupId : "" }), at <= 0);
      add("Move down", () => railGroupAction(inst, "move", { id: gid, after: groups[at + 1].dataset.groupId }), at >= last);
      add("Delete…", () => {
        if (window.confirm(`Delete the group “${name}”? Its conversations stay available.`)) {
          railGroupAction(inst, "delete", { id: gid });
        }
      });
    } else if (row.classList.contains("threadrow")) {
      const inst = row.dataset.name, cid = row.dataset.orderId, currentGid = row.dataset.groupId || "";
      const pinned = row.dataset.pinned === "1";
      add(pinned ? "Unpin" : "Pin to top", () => railAction(row, "pin", { pinned: pinned ? "0" : "1" }));
      add("Rename…", () => {
        const title = window.prompt("Thread title", row.dataset.title);
        if (title?.trim()) railAction(row, "rename", { title: title.trim() });
      });
      if (row.dataset.movable === "1") {
        const at = railItems(row).indexOf(row), last = railItems(row).length - 1;
        add("Move to top", () => railStep(row, -at), at === 0 || railMoving);
        add("Move up", () => railStep(row, -1), at === 0 || railMoving);
        add("Move down", () => railStep(row, 1), at === last || railMoving);
      }
      if (row.closest(".railthreads")?.dataset.hand === "1") add("Sort by last update", () => railAction(row, "sort"));
      addSep();
      const label = document.createElement("div"); label.className = "railmenu-label"; label.textContent = "Move to group";
      menu.appendChild(label);
      const groups = [...(row.closest(".railinstance")?.querySelectorAll(".railgroup") || [])];
      groups.forEach(g => {
        const gid = g.dataset.groupId, gname = g.dataset.groupName;
        addRadio(gname, currentGid === gid, () => {
          if (currentGid !== gid) railGroupAction(inst, "assign", { cid, group_id: gid });
        });
      });
      add("New group…", () => {
        const name = window.prompt("Group name");
        if (name?.trim()) railGroupAction(inst, "create", { name: name.trim(), cid });
      });
      if (currentGid) add("Remove from group", () => railGroupAction(inst, "assign", { cid, group_id: "" }));
      addSep();
      add("Archive thread", () => railAction(row, "end"));
    } else {
      const inst = row.dataset.name;
      add("New group…", () => {
        const name = window.prompt("Group name");
        if (name?.trim()) railGroupAction(inst, "create", { name: name.trim() });
      });
      const at = railItems(row).indexOf(row), last = railItems(row).length - 1;
      add("Move to top", () => railStep(row, -at), at === 0 || railMoving);
      add("Move up", () => railStep(row, -1), at === 0 || railMoving);
      add("Move down", () => railStep(row, 1), at === last || railMoving);
    }
    (row.closest("nav") || document.body).appendChild(menu); railMenu = menu;
    const bounds = opener.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(bounds.left, window.innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(bounds.bottom, window.innerHeight - menu.offsetHeight - 8))}px`;
    menu.querySelector("button:not(:disabled)")?.focus();
  }
  document.addEventListener("click", ev => {
    const button = ev.target.closest && ev.target.closest("[data-row-menu]");
    const gbutton = ev.target.closest && ev.target.closest("[data-group-menu]");
    if (button) openRailMenu(button.closest(".threadrow, .railinstance"), button);
    else if (gbutton) openRailMenu(gbutton.closest(".railgroup"), gbutton);
    else if (railMenu && !railMenu.contains(ev.target)) closeRailMenu();
  });
  document.addEventListener("contextmenu", ev => {
    const link = ev.target.closest && ev.target.closest(".railrow a");
    if (link) { ev.preventDefault(); openRailMenu(link.closest(".threadrow, .railinstance, .pinrow"), link); return; }
    const gtoggle = ev.target.closest && ev.target.closest(".railgroup-toggle");
    if (gtoggle) { ev.preventDefault(); openRailMenu(gtoggle.closest(".railgroup"), gtoggle); }
  });
  let railPress = null;
  document.addEventListener("pointerdown", ev => {
    const link = ev.target.closest && ev.target.closest(".railrow a");
    if (!link || ev.pointerType !== "touch") return;
    if (railPress) clearTimeout(railPress.timer);
    railPress = { x: ev.clientX, y: ev.clientY, timer: setTimeout(() => { openRailMenu(link.closest(".threadrow, .railinstance, .pinrow"), link); railPress.open = true; }, 550) };
  });
  document.addEventListener("pointermove", ev => {
    if (railPress && Math.hypot(ev.clientX - railPress.x, ev.clientY - railPress.y) > 8) clearTimeout(railPress.timer);
  });
  document.addEventListener("pointerup", () => { if (railPress) { clearTimeout(railPress.timer); if (!railPress.open) railPress = null; } });
  document.addEventListener("pointercancel", () => { if (railPress) clearTimeout(railPress.timer); railPress = null; });
  document.addEventListener("click", ev => {
    if (railPress?.open) { ev.preventDefault(); ev.stopImmediatePropagation(); railPress = null; }
  }, true);
  document.addEventListener("keydown", ev => {
    if (!railMenu) return;
    if (ev.key === "Escape" || ev.key === "Tab") { if (ev.key === "Escape") { ev.preventDefault(); ev.stopImmediatePropagation(); } closeRailMenu(); return; }
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(ev.key)) {
      ev.preventDefault(); const buttons = [...railMenu.querySelectorAll("button:not(:disabled)")];
      const at = buttons.indexOf(document.activeElement);
      buttons[ev.key === "Home" ? 0 : ev.key === "End" ? buttons.length - 1 : (at + (ev.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length].focus();
    }
  });
  function markRail(rail) {
    railDisclosure(rail);
    railGroupDisclosure(rail);
    migrateSeen(rail);
    rail.querySelectorAll("a[data-seen-key]").forEach(a => {
      a.classList.toggle("unread", a.dataset.unread === "1");
    });
    rail.querySelectorAll("a[data-inst]").forEach(a => {
      a.classList.toggle("unread", a.dataset.unreadMain === "1");
    });
    const unread = [...rail.querySelectorAll("a[data-inst]")].filter(a => a.dataset.unread === "1").length;   // instances: the app badge counts them
    document.querySelectorAll("[data-toggle-nav]").forEach(b => b.classList.toggle("news", unread > 0));
    if (navigator.setAppBadge) {                    // the Home Screen icon's count: an app shows no tab title
      (unread ? navigator.setAppBadge(unread) : navigator.clearAppBadge()).catch(() => {});
    }
    document.title = document.title.replace(/^\(\d+\) /, "");
    if (unread) document.title = `(${unread}) ${document.title}`;
  }
  // Opening a chat lands on its last message (the operator's call, 2026-10-26: it used to open at the first unread one).
  // Then it stays there while you follow it: whatever grows the feed or shrinks its box after the jump (the draft
  // growing the composer, the documents sheet, an image, the phone's keyboard) scrolls it back to the end — unless you
  // scrolled up (_atBottom, kept by the scroll listener).
  function openFeed(feed) {
    toBottom(feed);
    const box = feed.closest("[data-scroll]");
    if (!box || typeof ResizeObserver === "undefined" || feed._pinned) return;
    feed._pinned = new ResizeObserver(() => {
      if (feed._atBottom) { box.scrollTop = box.scrollHeight; feed._top = box.scrollTop; }
    });
    feed._pinned.observe(box);
    feed._pinned.observe(feed);
  }
  function unreadState() {
    scanReceipts();
    seenFeed();                                    // only rendered current-chat replies carry these attributes
    const rail = document.querySelector("nav .rail");
    if (rail) markRail(rail);
  }
  // Notifications: Web Push, the only way a reply reaches a phone whose app is closed or locked (an
  // iPhone stops a page's scripts in the background). "On" means SHAFT has this device's subscription, not only the browser.
  const standalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const ios = () => /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  function keyBytes(b64) {
    const s = atob(b64.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((b64.length + 3) % 4));
    return Uint8Array.from(s, c => c.charCodeAt(0));
  }
  const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  // A renewal is tried again until it gets through: `refused` only stops one SHAFT turned down from being asked for
  // on every refresh of this page. One begun and not finished (the old subscription dropped for a new key, then
  // subscribe() failed) is remembered (shaft.push.renew): the next visit subscribes instead of reading "off".
  let renewing = false, refused = false;
  const store = (k, v) => { try { if (v) localStorage.setItem(k, v); else localStorage.removeItem(k); } catch (e) { /* none */ } };
  const stored = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  async function renew(reg, sub, key, again) {
    if (renewing || refused) return "incomplete";
    renewing = true;
    try {
      if (again) {
        store("shaft.push.renew", "1");
        if (sub) await sub.unsubscribe();
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
      }
      const r = await fetch("/push/subscribe", { method: "POST", credentials: "same-origin",
        body: JSON.stringify(sub), headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/json" } });
      if (!r.ok) { refused = true; return "incomplete"; }
      store("shaft.push.renew", "");
      return "on";
    } finally {
      renewing = false;
    }
  }
  async function pushState() {
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      return ios() && !standalone() ? "home" : "none";
    }
    if (Notification.permission === "denied") return "blocked";
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    const halfway = !!stored("shaft.push.renew") && !stored("shaft.push.off") && Notification.permission === "granted";
    if (!sub && !halfway) return "off";
    try {                                    // a later visit: SHAFT may have dropped this device since
      const r = await fetch("/push/status", { credentials: "same-origin", cache: "no-store" });
      if (!r.ok) return "incomplete";
      const held = await r.json();
      if (!sub) return held.key ? await renew(reg, null, held.key, true) : "incomplete";
      // W5 (review 2026-10-24): SHAFT dropped it (a push service refused it), holds another endpoint (the browser
      // rotated it), or it was made for another key: subscribed again, with the key pushes are signed with now.
      const theirs = sub.options && sub.options.applicationServerKey;
      const keyChanged = held.stale || (!!held.key && !!theirs && b64url(theirs) !== held.key);
      const off = !!stored("shaft.push.off");   // turned off here: a browser subscription left behind is not renewed
      if (Notification.permission === "granted" && !off && held.key
          && (!held.subscribed || held.endpoint !== sub.endpoint || keyChanged)) {
        return await renew(reg, sub, held.key, keyChanged);
      }
      return held.subscribed && held.endpoint === sub.endpoint && !keyChanged ? "on" : "incomplete";
    } catch (e) {
      return "incomplete";
    }
  }
  async function notifyButton() {
    const b = document.querySelector("[data-notify]");
    if (!b) return;
    const state = await pushState().catch(() => "none");
    b.dataset.state = state;
    b.hidden = state === "none";
    b.disabled = state === "blocked" || state === "home";
    b.textContent = { home: "For notifications, add SHAFT to your Home Screen (Share → Add to Home Screen)",
                      blocked: "Notifications are blocked for SHAFT in this browser's settings",
                      on: "Notifications on — turn off",
                      incomplete: "Notifications incomplete — retry",
                      off: "Notify me on this device" }[state] || "";
  }
  async function post(url, body, quiet = false) {
    const r = await fetch(url, { method: "POST", credentials: "same-origin", body,
                                 headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/json" } });
    if (pairAgain(r)) return false;
    if (quiet) {
      if (r.status >= 500) throw new Error(`HTTP ${r.status}`);
      return r.ok ? r.json() : null;
    }
    toast(textOf(await r.text()) || `HTTP ${r.status}`, !r.ok);
    return r.ok;
  }
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-notify]");
    if (!b || b.disabled) return;
    let sub = null;                          // set only while a browser subscription is not yet accepted by SHAFT
    try {
      const reg = await navigator.serviceWorker.ready;
      if (b.dataset.state === "on") {
        // the browser drops it only after SHAFT has: a failed unsubscribe must not read as off
        if (await post("/push/unsubscribe", "{}")) {
          store("shaft.push.off", "1");
          store("shaft.push.renew", "");
          sub = await reg.pushManager.getSubscription();
          if (sub) await sub.unsubscribe();
          sub = null;
        }
      } else {
        if (await Notification.requestPermission() !== "granted") { notifyButton(); return; }
        store("shaft.push.off", "");
        sub = await reg.pushManager.getSubscription();   // incomplete: send the one the browser already has
        if (!sub) {
          const r = await fetch("/push/key", { credentials: "same-origin" });
          if (pairAgain(r)) return;
          const { key, error } = await r.json();
          if (!key) throw new Error(error || "no key");
          sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
        }
        if (!await post("/push/subscribe", JSON.stringify(sub))) {
          try { await sub.unsubscribe(); } catch (e) { /* refused: the button must not say on */ }
        }
        sub = null;
      }
    } catch (e) {
      if (sub) { try { await sub.unsubscribe(); } catch (e2) { /* the button must not say on */ } }
      toast(`Notifications: ${e.message}`, true);
    }
    notifyButton();
  });
  document.addEventListener("shaft:swapped", (ev) => {
    if (ev.target.classList && (ev.target.classList.contains("rail") || ev.target.classList.contains("feed"))) unreadState();
  });
  document.addEventListener("visibilitychange", unreadState);
  // Hidden (the phone locked, the app went to the background, another tab) or left (pagehide, visible or not): SHAFT
  // is told at once, so a reply that ends in the next seconds is pushed to this device and not taken as seen on screen
  // here (W9, review 2026-10-24). Stamped, like the feed's polls, so one sent before it cannot undo it. A GET with
  // keepalive, not sendBeacon: a beacon is a POST, and a POST needs the page's token in a header it cannot carry.
  function away(ev) {
    const feed = document.querySelector(".feed[data-follow][data-poll]");
    if (!feed) return;                                // a thread's page (?id=) and From say which feed (W9, threads)
    if (ev && ev.type === "visibilitychange" && document.visibilityState !== "hidden") return;
    const url = feed.dataset.poll + (feed.dataset.poll.includes("?") ? "&" : "?") + `away=1&at=${Date.now()}`;
    try { fetch(url, { credentials: "same-origin", cache: "no-store", keepalive: true }).catch(() => {}); }
    catch (e) { /* the page is going: nothing to do */ }
  }
  document.addEventListener("visibilitychange", away);
  window.addEventListener("pagehide", away);
  let seenTimer = null;                            // scrolled down to a reply: it is seen now, not at the next refresh
  document.addEventListener("scroll", (ev) => {
    scanReceipts();
    if (!ev.target.matches || !ev.target.matches("[data-scroll]")) return;
    clearTimeout(seenTimer);
    seenTimer = setTimeout(unreadState, 250);
  }, true);
  window.addEventListener("storage", (ev) => {
    if (ev.key === "shaft.seen" || ev.key === null) {
      const rail = document.querySelector("nav .rail");
      if (rail && rail._tick) rail._tick();
    }
  });

  // The documents panel: a card in a reply or a name in its list opens that document in the
  // panel, which then refreshes it as the instance writes it; the address keeps ?doc= so a reload shows the same one.
  // What the panel polls for: one document (?doc=), or the list (?list=1: without it the server opens what this chat
  // last changed, so ← Documents would bounce straight back to it) of a folder (?dir=, none for notes/docs/ itself), or a
  // text file the instance sent (?att=).
  function docsPoll(panel, doc, thread = "", att = "", dir = "") {
    const poll = new URL(panel.dataset.poll, location.href);
    for (const k of ["art", "doc", "thread", "list", "att", "dir", "history"]) poll.searchParams.delete(k);
    if (att) poll.searchParams.set("att", att);
    else poll.searchParams.set(doc ? "doc" : "list", doc || "1");
    if (doc && thread) poll.searchParams.set("thread", thread);
    if (!doc && !att && dir) poll.searchParams.set("dir", dir);
    panel.dataset.poll = poll.pathname + poll.search;
  }
  function showDocHistory(version, doc) {
    const panel = document.getElementById("docs");
    if (!panel) return;
    const poll = new URL(panel.dataset.poll, location.href);
    const page = new URL(location.href);
    if (poll.searchParams.get("doc") !== doc) docsPoll(panel, doc);
    const next = new URL(panel.dataset.poll, location.href);
    if (!panel.dataset.docPopout) {
      for (const key of ["art", "att", "dir", "list"]) page.searchParams.delete(key);
      page.searchParams.set("doc", doc);
    }
    for (const url of [next, page]) {
      if (version) url.searchParams.set("history", version);
      else url.searchParams.delete("history");
    }
    panel.dataset.poll = next.pathname + next.search;
    panel._docHistoryFocus = version ? ".doc-history h2" : '[data-doc-history="list"]';
    history.replaceState(null, "", page);
    window.getSelection?.()?.removeAllRanges?.();
    refreshDocs();
  }
  document.addEventListener("click", ev => {
    const link = ev.target.closest?.("[data-doc-history]");
    if (!link || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    ev.preventDefault();
    const url = new URL(link.href, location.href);
    leaveDoc(() => showDocHistory(link.dataset.docHistory, url.searchParams.get("doc") || url.searchParams.get("path")));
  });
  function docDirty(view) {
    const form = view.querySelector("form.docedit");
    if (form._docMode === "suggest") return !!form._docEditor?.isDirty?.();
    if (form._docEditor && !form._docEditor.getMarkdown().ok) return true;
    const mount = form.querySelector?.("[data-doc-editor]");
    if (mount) return docMarkdown(form) !== JSON.parse(mount.dataset.docEditor);
    return view.querySelector("form.docedit textarea").value !== view.querySelector("textarea.raw").value;
  }
  function docDraftKey(form) {
    return `shaft.draft.doc.${form.dataset.post}.${form.querySelector("input[name=path]").value}`;
  }
  function clearDocDraft(form) {
    try {
      const key = docDraftKey(form);
      if (form._keptDraft && localStorage.getItem(key) === form._keptDraft) localStorage.removeItem(key);
      delete form._keptDraft;
    } catch (e) { /* no storage */ }
  }
  // Only typing replaces another window's draft. Saves and discard clear the revision they own.
  function keepDocDraft(form, rebase = false) {
    const view = form.closest(".docview");
    try {
      const key = docDraftKey(form);
      if (rebase && localStorage.getItem(key) !== form._keptDraft) return;
      if (!docDirty(view)) { localStorage.removeItem(key); delete form._keptDraft; return; }
      const draft = JSON.stringify({
        text: docMarkdown(form),
        sha: form._draftSha || form.querySelector("input[name=sha]").value,
        revision: Math.random(),
      });
      localStorage.setItem(key, draft);
      form._keptDraft = draft;
    } catch (e) { /* no storage: beforeunload still warns */ }
  }
  // What another open window is writing stays in that window: without this, a document redrawn here opened an editor on it
  // (the drawer, while its pop-out was being edited). A window opened or reloaded later does restore it.
  const elsewhere = new Map();
  window.addEventListener("storage", (ev) => {
    if (ev.key && ev.key.startsWith("shaft.draft.doc.")) elsewhere.set(ev.key, ev.newValue);
  });
  function restoreDocDraft(view) {
    const form = view.querySelector("form.docedit");
    if (!form || view.classList.contains("editing")) return;
    try {
      const kept = localStorage.getItem(docDraftKey(form));
      if (elsewhere.get(docDraftKey(form)) === kept) return;
      const draft = JSON.parse(kept);
      if (!draft || typeof draft.text !== "string" || typeof draft.sha !== "string") return;
      const sha = form.querySelector("input[name=sha]");
      const note = form.querySelector("[data-doc-draft]");
      note.textContent = draft.sha !== sha.value
        ? "Unsaved draft restored — started from an older version" : "Unsaved draft restored";
      if (form.querySelector("[data-doc-editor]")) setDocMarkdown(form, draft.text);
      else form.querySelector("textarea").value = draft.text;
      sha.value = draft.sha;
      form._draftSha = draft.sha;
      form._keptDraft = kept;
      return editing(view, true);
    } catch (e) { /* no usable draft */ }
  }
  window.addEventListener("beforeunload", (ev) => {
    const view = document.querySelector("#docs .docview.editing");
    if (!view || !docDirty(view)) return;
    ev.preventDefault();
    ev.returnValue = "";
  });
  function leaveDoc(next) {
    const view = document.querySelector("#docs .docview.editing");
    if (!view) { leaveDeck(next); return; }
    const form = view.querySelector("form.docedit");
    if (form.dataset.busy) return;
    if (!docDirty(view)) { editing(view, false); next(); return; }
    const old = form.querySelector("[data-doc-choice]");
    if (old) old.remove();
    const prompt = document.createElement("div");
    prompt.dataset.docChoice = "";
    prompt.setAttribute("role", "group");
    prompt.setAttribute("aria-label", "Unsaved changes");
    const suggesting = form._docMode === "suggest";
    prompt.textContent = suggesting ? "Send your suggestions? " : "Save your changes? ";
    for (const label of [suggesting ? "Send suggestions" : "Save", "Discard", "Stay"]) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.addEventListener("click", () => {
        if (form.dataset.busy) return;
        prompt.remove();
        if (label === "Save") { form._afterDocSave = next; form.requestSubmit(); }
        if (label === "Send suggestions") sendDocSuggestions(view, next);
        if (label === "Discard") { clearDocDraft(form); editing(view, false); next(); }
      });
      prompt.appendChild(button);
    }
    form.appendChild(prompt);
    prompt.lastElementChild.focus();
  }
  function docsList(dir = "", favorites = null) {
    const panel = document.getElementById("docs");
    if (!panel) return;
    const view = panel.querySelector(".docview.editing");
    if (view) editing(view, false);                 // polling resumes only after the editor lets go
    docsPoll(panel, "", "", "", dir);
    const u = new URL(location.href);
    u.searchParams.delete("art");
    u.searchParams.delete("doc");
    u.searchParams.delete("history");
    u.searchParams.delete("thread");
    u.searchParams.delete("att");
    if (dir) u.searchParams.set("dir", dir);
    else u.searchParams.delete("dir");
    if (favorites !== null) {
      const poll = new URL(panel.dataset.poll, location.href);
      for (const url of [u, poll]) {
        if (favorites) url.searchParams.set("fav", "1");
        else url.searchParams.delete("fav");
      }
      panel.dataset.poll = poll.pathname + poll.search;
    }
    history.replaceState(null, "", u);
    refreshDocs();
  }
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-back-docs]");
    if (!b) return;
    const view = document.querySelector("#docs .docview.editing");
    if (view && docDirty(view)
        && !window.confirm("Drop your changes?")) return;
    if (view) {
      if (view.querySelector("form.docedit").dataset.busy) return;
      clearDocDraft(view.querySelector("form.docedit"));
    }
    leaveDeck(() => docsList(b.dataset.dir || ""));                  // the open document's folder, or the folder above this one
  });
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("[data-doc-favorites]");
    if (!a || !document.getElementById("docs") || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    ev.preventDefault();
    docsList(a.dataset.dir, a.dataset.docFavorites === "1");
  });
  // A column head above the list sorts it. The order is this browser's (a cookie the server reads, so a reload, another
  // chat or another tab lists them the same way): a ?sort= left by a link followed without the script would outrank it.
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("[data-sort-docs]");
    const panel = document.getElementById("docs");
    if (!a || !panel || ev.metaKey || ev.ctrlKey) return;
    ev.preventDefault();
    document.cookie = `shaft_docsort=${a.dataset.sortDocs}; Path=/; Max-Age=${400 * 86400}; Secure; SameSite=Strict`;
    const poll = new URL(panel.dataset.poll, location.href);
    poll.searchParams.delete("sort");
    panel.dataset.poll = poll.pathname + poll.search;
    const u = new URL(location.href);
    if (u.searchParams.has("sort")) { u.searchParams.delete("sort"); history.replaceState(null, "", u); }
    refreshDocs();
  });
  // A folder in the list, or a step of its path above it, lists that folder.
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("[data-open-dir]");
    if (!a || !document.getElementById("docs") || ev.metaKey || ev.ctrlKey) return;
    ev.preventDefault();
    showDocs(true, a);
    leaveDeck(() => docsList(a.dataset.openDir));
  });
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("[data-open-doc]");
    const panel = document.getElementById("docs");
    if (!a || !panel || ev.metaKey || ev.ctrlKey) return;
    ev.preventDefault();
    const doc = a.dataset.openDoc;
    showDocs(true, a);                              // closed, or on a phone a sheet not yet open: open it
    const view = document.querySelector("#docs .docview.editing");
    if (view && view.dataset.doc === doc && docDirty(view) && !a.dataset.openThread) return;
    leaveDoc(() => {
      docsPoll(panel, doc, a.dataset.openThread);
      const u = new URL(location.href);
      u.searchParams.delete("art");
      u.searchParams.delete("att");
      u.searchParams.delete("dir");                 // its folder is in its path
      u.searchParams.delete("history");
      u.searchParams.set("doc", doc);
      if (a.dataset.openThread) u.searchParams.set("thread", a.dataset.openThread);
      else u.searchParams.delete("thread");
      history.replaceState(null, "", u);
      showDocs(true, a);
      refreshDocs();
    });
  });
  function artifactChoiceKey(url) {
    return `shaft.drawer.artifact.${url.pathname}?${url.searchParams.get("id") || ""}`;
  }

  function artifactDeleted(form) {
    const slug = form.querySelector("input[name=slug]").value;
    const url = new URL(location.href);
    const panel = document.getElementById("docs");
    if (!panel) {
      const frame = activeDeck();
      if (frame?.dataset.artSlug === slug) frame.remove();
      location.assign(url.pathname);
      return;
    }
    const chosen = url.searchParams.get("art");
    const showing = chosen === slug || chosen === "-";
    try {
      const key = artifactChoiceKey(url);
      if (showing || localStorage.getItem(key) === slug) localStorage.removeItem(key);
    } catch (e) { /* storage refused */ }
    if (!showing) return;
    // showDocs reads the picker before the refresh brings the next artifact.
    panel.querySelector(".artpickrow")?.remove();
    panel.querySelector("[data-art-comment]")?.remove();
    panel.querySelector("[data-art-stage]")?.remove();
    openArtifact("-", "", null);
  }

  function openArtifact(slug, thread, opener, slide = "") {
    const panel = document.getElementById("docs");
    if (!panel) return;
    leaveDoc(() => {
      const url = new URL(location.href);
      const poll = new URL(panel.dataset.poll, location.href);
      for (const u of [url, poll]) {
        u.searchParams.set("art", slug);
        if (thread) u.searchParams.set("thread", thread);
        else u.searchParams.delete("thread");
        if (u === url) {
          if (slide) u.searchParams.set("slide", slide);
          else u.searchParams.delete("slide");
        }
      }
      history.replaceState(null, "", url);
      panel.dataset.poll = poll.pathname + poll.search;
      panel.closest(".chatgrid").classList.remove("docfullscreen");
      showDocs(true, opener);
      const frame = panel.querySelector(DECK_FRAME);
      if (frame?.dataset.artSlug === slug) followDeckLink(frame, true);
      refreshDocs();
    });
  }

  document.addEventListener("click", ev => {
    const button = ev.target.closest?.("[data-open-artifact], [data-drawer-artifacts], [data-drawer-docs]");
    const panel = document.getElementById("docs");
    if (!button || !panel || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    ev.preventDefault();
    if (button.getAttribute("aria-pressed") === "true") return;
    if (button.hasAttribute("data-drawer-docs")) {
      leaveDeck(() => {
        const url = new URL(location.href);
        const p = url.searchParams;
        p.delete("art");
        p.delete("thread");
        docsPoll(panel, p.get("doc") || "", "", p.get("att") || "", p.get("dir") || "");
        history.replaceState(null, "", url);
        syncDeckLooking();
        refreshDocs();
      });
    } else {
      let slug = button.dataset.openArtifact;
      if (!slug) {
        try { slug = localStorage.getItem(artifactChoiceKey(new URL(location.href))); }
        catch (e) { /* the first artifact is still available */ }
      }
      openArtifact(slug || "-", button.dataset.openThread, button, button.dataset.openSlide);
    }
  });

  document.addEventListener("change", ev => {
    const picker = ev.target;
    if (!picker.matches?.("[data-art-picker]") || !picker.value) return;
    if (picker.closest("#docs")) openArtifact(picker.value, "", picker);
    else {
      const url = new URL(location.href);
      url.searchParams.set("a", picker.value);
      leaveDeck(() => location.assign(url));
    }
  });

  function swapArtifactFrame(part, body) {
    const next = document.createElement("template");
    next.innerHTML = body;
    const frame = part.querySelector("iframe.artifact");
    const incoming = next.content.querySelector("iframe.artifact");
    const missing = next.content.querySelector("[data-art-missing]");
    const keep = frame && (incoming && !frame._artifactKindChanged && incoming.getAttribute("src") === frame.getAttribute("src")
      || missing?.dataset.artMissing === frame.dataset.artSlug || (!incoming && !missing));
    if (!keep) {
      if (frame?.dataset.artKind === "deck" && deckHost(frame).dirty) return false;
      part.replaceChildren(next.content);
      return true;
    }
    if (missing) missing.querySelector("[data-art-last]").hidden = false;
    if (incoming) {
      frame.title = incoming.title;
      if (frame.dataset.artKind === "deck") {
        deckHost(frame);
        frame.dataset.artVersion = incoming.dataset.artVersion;
      }
      incoming.remove();
    }
    // Removing or moving the iframe itself would unload its document, even if its URL stayed the same.
    for (const child of [...part.childNodes]) if (child !== frame) child.remove();
    part.insertBefore(next.content, frame);
    return true;
  }

  const pageSeen = new Map(), pageSeeing = new Set();
  const DECK_FRAME = 'iframe.artifact[data-art-kind="deck"]';
  const deckHosts = new WeakMap();
  const deckKinds = new Set(["slide", "text", "image", "table", "chart", "drawing", "group"]);
  const deckModes = new Set(["edit", "grid", "present", "presenter"]);
  const deckSlide = s => typeof s === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(s);
  const deckElement = s => typeof s === "string" && s.length <= 400 && Array.from(s).length <= 200
    && /^(?:[^/\s\x00-\x1f\x7f\uD800-\uDFFF]+|[0-9]+(?:\/[0-9]+)+)$/u.test(s);
  const deckText = (s, max) => typeof s === "string" && s.length <= max * 2
    && !/[\uD800-\uDFFF]/u.test(s) && Array.from(s).length <= max;
  const deckPath = s => typeof s === "string" && s.length <= 512
    && /^images\/[^./\\\x00-\x1f\x7f\uD800-\uDFFF][^/\\\x00-\x1f\x7f\uD800-\uDFFF]*\.(?:png|jpe?g|gif|webp|svg)$/iu.test(s);
  const fieldsAre = (value, names) => value !== null && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).length === names.length && names.every(key => Object.hasOwn(value, key));
  const deckAnchor = a => fieldsAre(a, ["slide", "el", "kind", "exact"])
    && deckSlide(a.slide) && deckElement(a.el) && deckKinds.has(a.kind) && deckText(a.exact, 2000) && !!a.exact.trim();
  const deckThread = id => typeof id === "string" && /^c[1-9]\d{0,15}$/.test(id) && Number.isSafeInteger(Number(id.slice(1)));

  function deckHost(frame) {
    if (!deckHosts.has(frame)) deckHosts.set(frame, {
      version: frame.dataset.artVersion, ready: false, images: new Map(), revision: 0,
    });
    return deckHosts.get(frame);
  }

  function postDeck(frame, type, fields) {
    if (frame.isConnected) frame.contentWindow.postMessage({ shaft: "deck", type, ...fields }, "*");
  }

  function dirtyDeck(frame) {
    return frame && deckHost(frame).dirty;
  }

  function activeDeck() {
    return document.querySelector(DECK_FRAME + ":not([data-deck-preview])");
  }

  function leaveDeck(next, frame = activeDeck()) {
    if (!dirtyDeck(frame)) { next(); return; }
    const host = deckHost(frame);
    if (host.leaving) return;
    host.leaving = true;
    let timer, dialog;
    function cleanup() {
      if (host.settleLeave !== proceed) return;
      clearTimeout(timer);
      delete host.settleLeave;
      host.leaving = false;
    }
    function proceed() {
      cleanup();
      dialog?.close();
      next();
    }
    function ask() {
      const sheet = deckDialog(frame, "Deck edits are unsaved");
      if (!sheet) { cleanup(); return; }
      dialog = sheet.dialog;
      sheet.status.textContent = host.refused || "The deck has not finished saving.";
      sheet.content.append(deckButton("Stay", () => dialog.close()), deckButton("Discard", () => {
        deckHosts.delete(frame);
        frame.src = frame.getAttribute("src");
        proceed();
      }));
      dialog.addEventListener("close", cleanup);
    }
    host.settleLeave = proceed;
    postDeck(frame, "flush");
    timer = setTimeout(ask, 1200);
    if (host.refused) { clearTimeout(timer); ask(); }
  }

  window.addEventListener("beforeunload", ev => {
    const frame = activeDeck();
    if (!dirtyDeck(frame)) return;
    postDeck(frame, "flush");
    ev.preventDefault();
    ev.returnValue = "";
  });

  document.addEventListener("click", ev => {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const link = ev.target.closest?.('a[href]:not([download])');
    if (!link || link.target && link.target !== "_self") return;
    const frame = activeDeck();
    if (!dirtyDeck(frame)) return;
    const current = new URL(location.href), next = new URL(link.href, current);
    if (next.origin !== current.origin || next.pathname === current.pathname && next.search === current.search) return;
    ev.preventDefault();
    leaveDeck(() => location.assign(next), frame);
  });

  async function deckRequest(frame, action = "", { query = {}, body } = {}) {
    const slug = frame.dataset.artSlug;
    const params = new URLSearchParams({ slug, ...query });
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), action === "google" && body ? 120000 : POLL_LIMIT_MS);
    try {
      const instance = encodeURIComponent(frame.dataset.artInstance);
      const url = "/i/" + instance + "/deck" + (action ? "/" + action : "");
      const r = await fetch(body ? url : url + "?" + params, {
        credentials: "same-origin", cache: "no-store", signal: ctl.signal,
        ...(body ? { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
          body: JSON.stringify({ ...body, slug }) } : {}),
      });
      pairAgain(r);
      const result = await r.json().catch(() => null);
      if (!r.ok) {
        const error = new Error(result?.error?.message || `Deck request failed (HTTP ${r.status}).`);
        error.fix = result?.error?.fix;
        if (r.status === 409 && result?.error?.code === "changed") error.state = result.error.state;
        throw error;
      }
      return result;
    } finally { clearTimeout(timer); }
  }

  const deckStateFor = (frame, state) => state?.slug === frame.dataset.artSlug
    && typeof state.version === "string" && !!state.version;

  async function refreshDeck(frame) {
    const host = deckHost(frame);
    const version = frame.dataset.artVersion;
    const revision = host.revision;
    if (!host.ready || host.updating || host.writing || !frame.isConnected) return;
    const status = frame.closest(".artstage").querySelector("[data-deck-status]");
    if (host.version === version) {
      status.hidden = true;
      return;
    }
    host.updating = true;
    try {
      const state = await deckRequest(frame);
      if (!frame.isConnected || revision !== host.revision || version !== frame.dataset.artVersion) return;
      if (!deckStateFor(frame, state) || state.version !== version) throw new Error("Deck version changed");
      host.version = version;
      status.hidden = true;
      postDeck(frame, "state", { state });
      syncArtifacts();
    } catch (e) {
      if (frame.isConnected && revision === host.revision && version === frame.dataset.artVersion) {
        status.textContent = "Could not update the deck. Retrying on the next refresh.";
        status.hidden = false;
      }
    } finally {
      host.updating = false;
      if (version !== frame.dataset.artVersion) refreshDeck(frame);
    }
  }

  async function deckImages(frame, paths) {
    const host = deckHost(frame);
    for (const path of paths) {
      if (host.images.size >= 4096) break;
      if (!host.imageRequest || host.imageRequest.path !== path || host.imageRequest.version !== host.version)
        host.images.set(path, host.version);
    }
    if (host.imageRequest) return;
    for (const [path, version] of host.images) {
      host.images.delete(path);
      if (!frame.isConnected) continue;
      host.imageRequest = { path, version };
      try {
        const image = await deckRequest(frame, "image", { query: { path } });
        if (image?.path === path && typeof image.sha === "string"
            && /^[0-9a-f]{64}$/.test(image.sha) && typeof image.data === "string"
            && image.data.length <= Math.ceil(4 * 2 ** 20 / 3) * 4 + 32
            && /^data:image\/(?:png|jpeg|gif|webp|svg\+xml);base64,/.test(image.data)) {
          postDeck(frame, "image", { path, sha: image.sha, data: image.data });
        } else postDeck(frame, "image", { path, failed: true });
      } catch (e) { postDeck(frame, "image", { path, failed: true }); }
      finally { host.imageRequest = null; }
    }
  }

  const deckPresenter = frame => !frame.closest("#docs")
    && new URL(location.href).searchParams.get("presenter") === "1";
  const canEditDeck = frame => !frame.dataset.deckPreview && !deckPresenter(frame)
    && !frame.closest("[data-chat-archived]");

  function postDeckCapabilities(frame) {
    const preview = !!frame.dataset.deckPreview;
    const host = deckHost(frame);
    postDeck(frame, "can", { edit: canEditDeck(frame), history: !preview, google: !!host.google });
  }

  function acceptDeckWrite(frame, state) {
    if (!deckStateFor(frame, state)) return;
    const host = deckHost(frame);
    host.version = frame.dataset.artVersion = state.version;
    const status = frame.closest(".artstage")?.querySelector("[data-deck-status]");
    if (status) status.hidden = true;
    syncArtifacts();
  }

  async function writeDeck(frame, action, body) {
    const host = deckHost(frame);
    if (!canEditDeck(frame)) throw new Error("This deck is read-only here.");
    if (host.writing) throw new Error("A deck change is already being saved.");
    // Fragment and state requests that overlap a write may still hold the previous version.
    host.writing = true;
    host.revision++;
    try {
      const state = await deckRequest(frame, action, { body });
      if (!deckStateFor(frame, state)) throw new Error("The server did not return the saved deck.");
      acceptDeckWrite(frame, state);
      return state;
    } catch (error) {
      acceptDeckWrite(frame, error.state);
      throw error;
    } finally {
      host.writing = false;
      host.revision++;
    }
  }

  async function saveDeck(frame, id, edit) {
    try {
      const state = await writeDeck(frame, "", edit);
      deckHost(frame).refused = "";
      postDeck(frame, "saved", { id, state });
    } catch (error) {
      const state = error.state;
      const host = deckHost(frame);
      host.refused = error.message;
      postDeck(frame, "refused", { id, reason: error.message, ...(deckStateFor(frame, state) ? { state } : {}) });
    }
  }

  // A refusal's way out (the error's or an account's `fix`, docs/app-api.md §1.5) as steps the operator does right
  // here: Google Cloud's Data Access page for the account's project, the browser login (only with the server's Web
  // application client, and only for a known address), the login command to copy.
  // The fix's short words: what is wrong and what the steps below do (the server's message says it at length).
  function fixSummary(fix) {
    if (!fix || typeof fix !== "object" || typeof fix.alias !== "string") return "";
    return fix.kind === "google_scope"
      ? `Google account “${fix.alias}” lacks ${fix.scope}. Add it in Google Cloud (Data Access), then log in again.`
      : `Google account “${fix.alias}” needs to log in again.`;
  }

  function fixSteps(fix, instance) {
    const box = deckNode("p");
    box.className = "fixsteps";
    if (!fix || typeof fix !== "object") return box;
    if (typeof fix.console === "string" && fix.console.startsWith("https://console.cloud.google.com/")) {
      const link = deckNode("a", "Open Google Cloud (Data Access)");
      link.href = fix.console;
      link.target = "_blank";
      link.rel = "noopener";
      box.append(link, " ");
    }
    if (fix.web === true && fix.address && instance) {
      const link = deckNode("a", "Log in again");
      link.href = "/google/login?" + new URLSearchParams({ alias: fix.alias, name: instance });
      box.append(link, " ");
    }
    if (typeof fix.command === "string" && fix.command) {
      const copy = deckButton("Copy command", () => {});
      copy.dataset.copyText = fix.command;
      copy.title = fix.command;
      box.append(copy);
    }
    return box;
  }

  function deckNode(tag, text = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function deckButton(label, action) {
    const button = deckNode("button", label);
    button.type = "button";
    button.addEventListener("click", action);
    return button;
  }

  function deckDialog(frame, title) {
    return actionDialog(frame, frame.closest(".artstage"), title);
  }

  function actionDialog(opener, parent, title) {
    if (parent.querySelector("dialog.deck-dialog[open]")) return null;
    const dialog = deckNode("dialog");
    dialog.className = "deck-dialog";
    dialog.setAttribute("aria-label", title);
    dialog.addEventListener("keydown", ev => ev.stopPropagation());
    const status = deckNode("p");
    status.setAttribute("role", "status");
    const content = deckNode("div");
    dialog.append(deckNode("h2", title), status, content, deckButton("Close", () => dialog.close()));
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (opener.isConnected && !opener.hidden) opener.focus();
    });
    parent.append(dialog);
    dialog.showModal();
    return { dialog, status, content };
  }

  function previewDeckVersion(frame, version, time) {
    const host = deckHost(frame);
    const live = host.version;
    const stage = frame.closest(".artstage");
    const preview = frame.cloneNode(false);
    const url = new URL(frame.getAttribute("src"), location.href);
    url.searchParams.set("version", version);
    preview.src = url.href;
    preview.dataset.deckPreview = "1";
    preview.title = "Deck version from " + time;
    preview.dataset.artVersion = version;
    const previewHost = deckHost(preview);
    previewHost.google = host.google;
    previewHost.accounts = host.accounts;
    previewHost.go = host.view?.slide ? { slide: host.view.slide } : null;
    const bar = deckNode("div");
    bar.className = "deck-version-bar";
    const status = deckNode("p", "You are looking at the version of " + time + ".");
    status.setAttribute("role", "status");
    const endPreview = () => {
      preview.remove();
      bar.remove();
      frame.hidden = false;
      frame.focus();
      syncArtifacts();
      syncDeckLooking();
    };
    const back = deckButton("Back to now", endPreview);
    const restore = async (slideOnly) => {
      const slide = previewHost.view?.slide;
      if (slideOnly && !slide) return;
      if (!window.confirm(slideOnly ? "Restore this slide from " + time + "?" : "Restore the whole deck from " + time + "?")) return;
      const buttons = [...bar.querySelectorAll("button")];
      previewHost.restoring = true;
      buttons.forEach(button => { button.disabled = true; });
      status.textContent = "Restoring the version of " + time + "…";
      try {
        const now = await writeDeck(frame, "restore", { version, live, ...(slideOnly ? { slide } : {}) });
        postDeck(frame, "state", { state: now });
        endPreview();
      } catch (error) {
        if (deckStateFor(frame, error.state)) postDeck(frame, "state", { state: error.state });
        status.textContent = "You are looking at the version of " + time + ". " + error.message;
      } finally {
        previewHost.restoring = false;
        buttons.forEach(button => { button.disabled = false; });
        if (bar.isConnected) thisSlide.disabled = !previewHost.view?.slide;
      }
    };
    const thisSlide = deckButton("Restore this slide", () => restore(true));
    const wholeDeck = deckButton("Restore the whole deck", () => restore(false));
    thisSlide.disabled = wholeDeck.disabled = true;
    previewHost.restoreSlide = thisSlide;
    previewHost.restoreDeck = wholeDeck;
    bar.append(status);
    if (canEditDeck(frame)) bar.append(thisSlide, wholeDeck);
    bar.append(back);
    frame.hidden = true;
    stage.append(bar, preview);
    back.focus();
    syncDeckLooking();
  }

  async function showDeckHistory(frame) {
    if (frame.hidden) return;
    const sheet = deckDialog(frame, "Deck history");
    if (!sheet) return;
    const { dialog, status, content } = sheet;
    status.textContent = "Loading versions…";
    try {
      const { versions } = await deckRequest(frame, "versions");
      if (!dialog.open) return;
      status.textContent = versions.length ? "" : "No versions yet.";
      const list = deckNode("ol");
      content.append(list);
      for (const row of versions) {
        const time = new Date(row.at).toLocaleString();
        const item = deckNode("li");
        item.append(deckButton(time, () => {
          dialog.close();
          previewDeckVersion(frame, row.version, time);
        }), deckNode("span", " · " + row.by + " · " + (row.slides.join(", ") || "Shared deck files")));
        list.append(item);
      }
    } catch (error) { status.textContent = error.message; }
  }

  const deckPptx = "application/vnd.openxmlformats-officedocument.presentationml.presentation";
  const deckFileTypes = new Map([[deckPptx, "pptx"], ["text/html", "html"], ["image/png", "png"]]);
  const deckFileLimit = 100_000_000;

  function deckFileValid({ name, mime, data, to }) {
    const extension = deckFileTypes.get(mime);
    if (!extension || !["save", "google"].includes(to) || (to === "google" && mime !== deckPptx)
        || !deckText(name, 200) || /[\\/:*?"<>|\x00-\x1f\x7f]/.test(name) || !name.endsWith("." + extension)
        || typeof data !== "string" || !data.length || data.length % 4
        || data.length > Math.ceil(deckFileLimit / 3) * 4) return false;
    const padding = data.endsWith("==") ? 2 : data.endsWith("=") ? 1 : 0;
    return data.length * .75 - padding <= deckFileLimit && !/[^A-Za-z0-9+/]/.test(data.slice(0, data.length - padding));
  }

  async function deckGoogleAccounts(frame) {
    const { accounts } = await deckRequest(frame, "google");
    return accounts;
  }

  async function exportDeckToGoogle(frame, file) {
    const host = deckHost(frame);
    if (host.uploading) return;
    const sheet = deckDialog(frame, "Export to Google Slides");
    if (!sheet) return;
    const { dialog, status, content } = sheet;
    status.textContent = "Loading Google accounts…";
    const upload = async (account) => {
      if (host.uploading) return;
      host.uploading = true;
      content.replaceChildren();
      status.textContent = "Creating the Google presentation…";
      try {
        const { url } = await deckRequest(frame, "google", { body: {
          account, title: file.name.slice(0, -".pptx".length), data: file.data,
        } });
        if (typeof url !== "string" || !/^https:\/\/docs\.google\.com\/presentation\/d\/[A-Za-z0-9_-]+\/edit$/.test(url))
          throw new Error("The server did not return a Google Slides link.");
        const link = deckNode("a", "Open Google Slides");
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener";
        if (dialog.open) {
          status.textContent = "Presentation created.";
          content.append(link);
          link.focus();
        } else {
          const result = frame.closest(".artstage")?.querySelector("[data-deck-export-status]");
          if (result) {
            result.replaceChildren(link);
            result.hidden = false;
          }
        }
      } catch (error) {
        if (dialog.open) {
          status.textContent = fixSummary(error.fix) || error.message;
          if (error.fix) content.append(fixSteps(error.fix, frame.dataset.artInstance));
        } else toast(error.message, true);
      } finally { host.uploading = false; }
    };
    try {
      const accounts = await deckGoogleAccounts(frame);
      if (!dialog.open) return;
      status.textContent = accounts.length ? "Choose an account to upload this deck." : "No Google accounts. Log in on Access.";
      for (const { alias, email } of accounts)
        content.append(deckButton(email && email !== alias ? alias + " · " + email : alias, () => upload(alias)));
    } catch (error) { status.textContent = error.message; }
  }

  function downloadDeckFile({ name, mime, data }) {
    const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], { type: mime }));
    const link = deckNode("a");
    link.href = url;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  function deckLooking() {
    const frame = document.getElementById("docs")?.querySelector?.(DECK_FRAME);
    if (!frame || frame.hidden || !frame.getClientRects().length) return null;
    const slug = frame.dataset.artSlug;
    if (new URL(location.href).searchParams.get("art") !== slug) return null;
    const host = deckHost(frame);
    const view = host.view;
    if (!view?.slide || host.lookingRemoved) return null;
    return { slug, view, host };
  }

  function addDeckLooking(form, payload) {
    if (!chatSend(form)) return;
    const looking = deckLooking();
    if (looking) {
      const { slug, view: { slide, selected } } = looking;
      payload.set("looking", JSON.stringify({ slug, slide, selected }));
    }
  }

  function syncDeckLooking() {
    const chip = document.querySelector("[data-looking]");
    if (!chip) return;
    const looking = deckLooking();
    chip.hidden = !looking;
    if (!looking) return;
    const { index, slideTitle, selected } = looking.view;
    const label = ["Slide " + index, slideTitle, selected.length &&
      selected.length + (selected.length === 1 ? " object" : " objects")].filter(Boolean).join(" · ");
    const text = chip.querySelector("[data-looking-label]");
    if (text.textContent !== label) text.textContent = label;
  }

  document.addEventListener("click", ev => {
    if (!ev.target.closest?.("[data-remove-looking]")) return;
    const looking = deckLooking();
    if (!looking) return;
    looking.host.lookingRemoved = true;
    ev.target.closest("form")?.querySelector("textarea[name=text]")?.focus();
    syncDeckLooking();
  });

  function followDeckLink(frame, again = false) {
    const params = new URL(location.href).searchParams;
    const slide = params.get("slide");
    if (!deckSlide(slide) || (params.get("art") || params.get("a")) !== frame.dataset.artSlug) return;
    const host = deckHost(frame);
    if (!host.ready || (!again && host.linkSlide === slide)) return;
    host.linkSlide = slide;
    postDeck(frame, "go", { slide });
    if (again) frame.scrollIntoView({ block: "nearest" });
  }

  function deckCommentView(frame) {
    const panel = frame.closest("#docs");
    const view = panel?.querySelector("[data-deck-threads]");
    return view?.dataset.doc === "notes/artifacts/" + frame.dataset.artSlug + "/" ? view : null;
  }

  function postDeckThreads(frame) {
    if (!deckHost(frame).ready) return;
    const view = deckCommentView(frame);
    postDeck(frame, "threads", { threads: view ? JSON.parse(view.dataset.deckThreads) : [] });
  }

  function goDeck(view, anchor) {
    const frame = view.closest("#docs")?.querySelector(DECK_FRAME);
    if (!frame || deckCommentView(frame) !== view) return;
    const host = deckHost(frame);
    if (host.ready) postDeck(frame, "go", anchor);
    else host.go = anchor;
    frame.scrollIntoView({ block: "nearest" });
  }

  let deckChannel = null;
  function connectDeck(frame, presenter) {
    if (deckChannel?.frame === frame) return deckChannel;
    deckChannel?.channel.close();
    const { artInstance, artSlug } = frame.dataset;
    const channel = new BroadcastChannel("shaft-deck:" + artInstance + "/" + artSlug);
    const connection = { channel, frame, presenter, joining: presenter, following: [] };
    deckChannel = connection;
    const currentSlide = () => deckHost(frame).view?.slide;
    channel.onmessage = ({ data }) => {
      if (deckChannel !== connection || !frame.isConnected) return;
      if (data === "ready" && !presenter) {
        if (currentSlide()) channel.postMessage({ slide: currentSlide() });
        else connection.waiting = true;
      } else if (fieldsAre(data, ["slide"]) && deckSlide(data.slide)) {
        connection.joining = false;
        if (data.slide === (connection.following.at(-1) ?? currentSlide())) return;
        if (connection.following.length === 300) connection.following.shift();
        connection.following.push(data.slide);
        postDeck(frame, "go", { slide: data.slide });
      }
    };
    return connection;
  }

  function syncDeckSlide(frame, view, previous) {
    const connection = deckChannel;
    if (connection?.frame !== frame || (connection.presenter && view.mode !== "presenter")) return;
    const firstPresenterView = connection.presenter && !connection.started;
    connection.started = true;
    if (connection.joining) return;
    const followed = connection.following.indexOf(view.slide);
    if (followed !== -1) {
      connection.following.splice(0, followed + 1);
      return;
    }
    if (firstPresenterView) return;
    if (connection.waiting && view.slide) {
      connection.waiting = false;
      connection.channel.postMessage({ slide: view.slide });
      return;
    }
    if (view.slide && view.slide !== previous) connection.channel.postMessage({ slide: view.slide });
  }

  function openDeckNotes(frame) {
    const name = encodeURIComponent(frame.dataset.artInstance), slug = encodeURIComponent(frame.dataset.artSlug);
    if (typeof BroadcastChannel !== "undefined") connectDeck(frame, false);
    const popup = window.open("/i/" + name + "/artifacts?a=" + slug + "&presenter=1",
      "shaft-deck-notes-" + name + "/" + slug, "popup,width=1000,height=760");
    const status = frame.closest(".artstage").querySelector("[data-deck-notes-status]");
    status.hidden = !!popup;
    if (popup) popup.focus();
    else status.textContent = "The presenter window was blocked. Allow pop-ups and try again.";
  }

  function deckMessage(ev) {
    const m = ev.data;
    if (!ev.source || !m || m.shaft !== "deck") return;
    const frame = [...document.querySelectorAll(DECK_FRAME)].find(f => f.contentWindow === ev.source);
    if (!frame) return;
    const has = (...names) => fieldsAre(m, ["shaft", "type", ...names]);
    const host = deckHost(frame);
    const preview = !!frame.dataset.deckPreview;
    if (!host.ready && m.type !== "ready") return;
    switch (m.type) {
      case "ready": {
        if (!has() || host.ready) return;
        host.ready = true;
        postDeckCapabilities(frame);
        host.accounts ??= deckGoogleAccounts(frame);
        host.accounts.then(accounts => {
          if (host.google || !accounts.length) return;
          host.google = true;
          postDeckCapabilities(frame);
        }).catch(() => { /* Google export stays unavailable until the account list can be read. */ });
        if (preview) {
          host.restoreDeck.disabled = false;
          if (host.go) postDeck(frame, "go", host.go);
          frame.focus();
          break;
        }
        const stage = frame.closest(".artstage");
        const drawer = frame.closest("#docs");
        const bar = drawer && stage.querySelector(".artbar");
        if (bar && !bar.querySelector("[data-fullscreen]")) {
          // A polled HTML artifact can become a deck while its drawer stage stays mounted.
          const button = document.createElement("button");
          button.type = "button";
          button.dataset.fullscreen = stage.id;
          button.setAttribute("aria-pressed", "false");
          button.textContent = "Full screen";
          bar.prepend(button);
        }
        postDeckThreads(frame);
        refreshDeck(frame);
        if (deckPresenter(frame)) {
          postDeck(frame, "mode", { mode: "presenter" });
          if (typeof BroadcastChannel !== "undefined") connectDeck(frame, true).channel.postMessage("ready");
        } else if (stage === fullStage) {
          postDeck(frame, "mode", { mode: "present" });
        }
        if (host.go) { postDeck(frame, "go", host.go); delete host.go; }
        followDeckLink(frame);
        break;
      }
      case "view": {
        if (!has("mode", "slide", "index", "count", "title", "slideTitle", "selected") || !deckModes.has(m.mode)
            || !Number.isInteger(m.count) || m.count < 0 || m.count > 300 || !Number.isInteger(m.index)
            || !(m.index === 0 && m.slide === "" || m.index >= 1 && m.index <= m.count && deckSlide(m.slide))
            || !deckText(m.title, 120) || !deckText(m.slideTitle, 256 * 1024)
            || !Array.isArray(m.selected) || m.selected.length > 20
            || !Array.from(m.selected).every(s => fieldsAre(s, ["el", "kind", "label"]) && deckElement(s.el)
              && deckKinds.has(s.kind) && deckText(s.label, 100))) return;
        const previous = host.view;
        const selected = m.selected.map(({ el, kind, label }) => ({ el, kind, label }));
        const selection = JSON.stringify(selected.map(({ el, kind }) => JSON.stringify([el, kind])).sort());
        if (previous?.slide !== m.slide || previous.selection !== selection) host.lookingRemoved = false;
        const slideTitle = Array.from(m.slideTitle.slice(0, 240)).slice(0, 120).join("");
        host.view = { slide: m.slide, index: m.index, slideTitle, selected, selection };
        if (preview) {
          if (!host.restoring) host.restoreSlide.disabled = !m.slide;
        } else {
          syncDeckSlide(frame, m, previous?.slide);
          syncDeckLooking();
        }
        break;
      }
      case "dirty":
        if (!preview && has("on") && typeof m.on === "boolean") {
          host.dirty = m.on;
          if (!m.on) {
            host.refused = "";
            host.settleLeave?.();
          }
        }
        break;
      case "edit":
        if (has("id", "edit") && deckText(m.id, 100) && m.id && m.edit && typeof m.edit === "object"
            && !Array.isArray(m.edit) && m.edit.base && typeof m.edit.base === "object" && !Array.isArray(m.edit.base))
          saveDeck(frame, m.id, m.edit);
        break;
      case "history":
        if (has() && !preview) showDeckHistory(frame);
        break;
      case "file":
        if (!has("name", "mime", "data", "to")) return;
        if (!deckFileValid(m)) { toast("Invalid or oversized deck export.", true); return; }
        if (m.to === "google") {
          if (host.google) exportDeckToGoogle(frame, m);
        } else {
          try { downloadDeckFile(m); } catch (error) { toast(error.message, true); }
        }
        break;
      case "failed":
        if (has("what", "reason") && deckText(m.what, 100) && deckText(m.reason, 4000)) toast(m.reason, true);
        break;
      case "need":
        if (!preview && has("paths") && Array.isArray(m.paths) && m.paths.length > 0 && m.paths.length <= 4096
            && Array.from(m.paths).every(deckPath)) deckImages(frame, m.paths);
        break;
      case "comment": {
        if (preview || !has("anchor") || !deckAnchor(m.anchor)) return;
        const view = deckCommentView(frame);
        if (!view) {
          toast("Open this deck in the current chat’s Artifacts drawer to comment.");
          return;
        }
        const { slide, kind, exact } = m.anchor;
        const current = host.view?.slide === slide ? host.view : null;
        const label = slide[0].toUpperCase() + slide.slice(1).replace(/[-_]+/g, " ");
        const title = current?.slideTitle || label;
        const quote = [current ? "Slide " + current.index : "Slide " + slide, current && title, kind]
          .filter(Boolean).join(" · ") + "\n" + exact;
        window.shaftComments?.openDeck(view, m.anchor, quote, host.version);
        break;
      }
      case "thread": {
        if (preview || !has("id") || !deckThread(m.id)) return;
        const view = deckCommentView(frame);
        if (view) window.shaftComments?.revealDeck(view, m.id);
        break;
      }
      case "present":
        if (preview || !has("on", "notes") || typeof m.on !== "boolean" || typeof m.notes !== "boolean" || (!m.on && m.notes)) return;
        if (m.notes) openDeckNotes(frame);
        setStageFullscreen(frame.closest(".artstage"), m.on);
        break;
      case "link": {
        if (!has("href") || !deckText(m.href, 4096) || /[\x00-\x20\x7f]/.test(m.href)) return;
        let url;
        try { url = new URL(m.href); } catch (e) { return; }
        if (["http:", "https:", "mailto:"].includes(url.protocol) && window.confirm("Open this address?\n\n" + url.href))
          window.open(url.href, "_blank", "noopener");
        break;
      }
    }
  }
  window.addEventListener("message", deckMessage);

  function pageDot(kind, name, id, version, clear = false) {
    let found = false;
    for (const dot of document.querySelectorAll("[data-new-instance]")) {
      const d = dot.dataset;
      if (d.newKind === kind && d.newInstance === name && d.newId === id && d.newVersion === version) {
        if (!clear) return true;
        found = true;
        dot.remove();
      }
    }
    if (kind !== "artifacts") return found;
    for (const select of document.querySelectorAll("[data-art-picker]")) {
      if (select.dataset.artPicker !== name) continue;
      for (const option of select.querySelectorAll("[data-art-new]")) {
        if (option.value === id && option.dataset.artVersion === version) {
          if (!clear) return true;
          found = true;
          option.textContent = option.dataset.artTitle;
          delete option.dataset.artNew;
          option.removeAttribute("aria-label");
        }
      }
    }
    for (const dot of document.querySelectorAll("[data-art-catalog]")) {
      if (dot.dataset.artInstance !== name) continue;
      const catalog = JSON.parse(dot.dataset.artCatalog);
      if (catalog[id] !== version) continue;
      if (!clear) return true;
      found = true;
      delete catalog[id];
      dot.dataset.artCatalog = JSON.stringify(catalog);
      dot.hidden = !Object.keys(catalog).length;
    }
    return found;
  }

  async function markPageSeen(kind, name, id, version) {
    if (!version) return;
    const key = JSON.stringify([kind, name, id]), pending = JSON.stringify([key, version]);
    if (pageSeeing.has(pending) || (pageSeen.get(key) === version && !pageDot(kind, name, id, version))) return;
    pageSeeing.add(pending);
    try {
      const body = kind === "docs" ? {path: id, sha: version} : {slug: id, version};
      const result = await post(`/${kind}/${encodeURIComponent(name)}/seen`, JSON.stringify(body), true);
      if (result === null || typeof result?.seen === "boolean") {
        pageSeen.set(key, version);
        if (result?.seen) pageDot(kind, name, id, version, true);
      }
    } catch (e) { /* retry on the next poll */ }
    finally { pageSeeing.delete(pending); }
  }

  function pageOnScreen(el) {
    if (el.hidden || el.closest?.("[inert]") || !el.getClientRects?.().length) return false;
    const rect = el.getBoundingClientRect?.();
    return !rect || (rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth);
  }

  function syncArtifacts() {
    if (typeof document.querySelectorAll !== "function") return;     // a page without a DOM to mark (tests' fakes)
    const panel = document.getElementById("docs");
    const picker = typeof panel?.querySelector === "function" ? panel.querySelector("[data-art-picker]") : null;
    const selected = picker?.querySelector("option[selected]")?.value;
    const url = selected ? new URL(location.href) : null;
    if (selected && url.searchParams.has("art")) {
      if (url.searchParams.get("art") === "-") {
        const poll = new URL(panel.dataset.poll, location.href);
        poll.searchParams.set("art", selected);
        panel.dataset.poll = poll.pathname + poll.search;
        panel.dataset.shown = panel.dataset.poll;
        url.searchParams.set("art", selected);
        history.replaceState(null, "", url);
      }
      if (url.searchParams.get("art") === selected) {
        try { localStorage.setItem(artifactChoiceKey(url), selected); }
        catch (e) { /* the URL keeps the active artifact */ }
      }
    }
    if (document.visibilityState !== "visible") return;
    for (const frame of document.querySelectorAll("iframe.artifact[data-art-instance]")) {
      if (frame.dataset.deckPreview || !frame._artifactLoaded || !pageOnScreen(frame)) continue;
      const { artInstance: name, artSlug: slug } = frame.dataset;
      const version = frame.dataset.artKind === "deck" ? deckHost(frame).version : frame.dataset.artVersion;
      markPageSeen("artifacts", name, slug, version);
    }
    for (const view of document.querySelectorAll("[data-page-instance]")) {
      if (!pageOnScreen(view)) continue;
      const {pageInstance: name, pageId: id, pageVersion: version} = view.dataset;
      markPageSeen("docs", name, id, version);
    }
  }

  document.addEventListener("shaft:swapped", ev => {
    if (ev.target.id === "docs" || ev.target.closest?.(".artstage") || ev.target.querySelector?.("[data-art-picker]"))
      syncArtifacts();
    if (ev.target.id === "docs") {
      const frame = ev.target.querySelector?.(DECK_FRAME);
      if (frame?.dataset?.artKind === "deck") postDeckThreads(frame);
      if (deckChannel && !deckChannel.frame.isConnected) {
        deckChannel.channel.close();
        deckChannel = null;
      }
      if (fullStage && !fullStage.isConnected) stageShown(fullStage, false);
      syncDeckLooking();
    }
  });
  window.addEventListener("message", ev => {
    if (!ev.source || ev.data?.shaft !== "artifact-kind-changed") return;
    const frame = [...document.querySelectorAll("iframe.artifact")].find(node => node.contentWindow === ev.source);
    const part = frame?.closest("[data-art-frame]");
    if (!part || frame._artifactKindChanged) return;
    frame._artifactKindChanged = true;
    delete part.dataset.etag;
    delete part.dataset.last;
    part._tick?.();
  });

  let artifactPrint = null;
  function endArtifactPrint() {
    clearTimeout(artifactPrint.timer);
    if (artifactPrint.sent) document.title = artifactPrint.previousTitle;
    artifactPrint.shell.remove();
    artifactPrint = null;
  }
  function sendArtifactPrint(job) {
    if (artifactPrint !== job || !job.loaded || job.html === undefined) return;
    clearTimeout(job.timer);
    job.sent = true;
    job.previousTitle = document.title;
    document.title = job.title;
    job.shell.contentWindow.postMessage({ shaft: "print", html: job.html, title: job.title }, "*");
    delete job.html;
  }
  function printArtifact(stage, { pdf = false } = {}) {
    const frame = stage?.querySelector("iframe.artifact:not([hidden])");
    if (!frame) return false;
    if (artifactPrint && !artifactPrint.sent) return true;
    if (artifactPrint) endArtifactPrint();
    const status = stage.querySelector("[data-print-status]");
    const pdfStatus = stage.querySelector("[data-pdf-status]");
    status.hidden = true;
    pdfStatus.hidden = true;
    if (pdf) {
      pdfStatus.textContent = "In the print window, choose Save as PDF.";
      pdfStatus.hidden = false;
    }
    if (frame.dataset.artKind === "deck") {
      postDeck(frame, "export", { kind: "pdf", to: "save" });
      return true;
    }

    const shell = document.createElement("iframe");
    shell.className = "printframe";
    shell.setAttribute("aria-hidden", "true");
    shell.setAttribute("sandbox", "allow-scripts allow-modals");
    shell.tabIndex = -1;
    const url = new URL(frame.getAttribute("src"), location.href);
    url.search = "?print=1";
    shell.src = url.href;
    const job = artifactPrint = { frame, shell, title: frame.title };
    shell.addEventListener("load", () => {
      job.loaded = true;
      sendArtifactPrint(job);
    }, { once: true });
    document.body.append(shell);
    job.timer = setTimeout(() => {
      endArtifactPrint();
      pdfStatus.hidden = true;
      status.textContent = "Could not print this artifact. Reload the page and try again.";
      status.hidden = false;
    }, 5000);
    frame.contentWindow.postMessage({ shaft: "print" }, "*");
    return true;
  }
  window.addEventListener("message", ev => {
    const m = ev.data;
    if (!ev.source) return;
    if (m?.shaft === "print-key") {
      // Frames can forge this message, but a real key press also activates the parent.
      if (navigator.userActivation?.isActive === false) return;
      const frame = [...document.querySelectorAll("iframe.artifact")].find(node => node.contentWindow === ev.source);
      if (frame && frame.dataset.artKind !== "deck" && !frame.hidden && frame.getClientRects().length)
        printArtifact(frame.closest(".artstage"));
      return;
    }
    const job = artifactPrint;
    if (!job) return;
    if (m?.shaft === "printed" && job.sent && ev.source === job.shell.contentWindow) endArtifactPrint();
    if (m?.shaft !== "print" || typeof m.html !== "string" ||
        !job.frame?.isConnected || ev.source !== job.frame.contentWindow) return;
    delete job.frame;
    job.html = m.html;
    sendArtifactPrint(job);
  });
  document.addEventListener("click", ev => {
    const button = ev.target.closest?.("[data-print-artifact]");
    if (button) printArtifact(button.closest(".artstage"));
    const pdfButton = ev.target.closest?.("[data-pdf-artifact]");
    if (pdfButton) printArtifact(pdfButton.closest(".artstage"), { pdf: true });
  });
  document.addEventListener("keydown", ev => {
    if (ev.key?.toLowerCase() !== "p" || ev.metaKey === ev.ctrlKey || ev.altKey || ev.shiftKey ||
        !/^\/i\/[^/]+\/artifacts$/.test(new URL(location.href).pathname)) return;
    if (printArtifact(document.getElementById("artstage"))) ev.preventDefault();
  });

  document.addEventListener("load", ev => {
    if (!ev.target.matches?.("iframe.artifact")) return;
    ev.target._artifactLoaded = true;
    syncArtifacts();
  }, true);
  // A frame drawn with the page may finish before the deferred script attaches its load listener.
  window.addEventListener("load", () => {
    if (typeof document.querySelectorAll !== "function") return;
    for (const frame of document.querySelectorAll("iframe.artifact")) frame._artifactLoaded = true;
    syncArtifacts();
  }, { once: true });
  document.addEventListener("visibilitychange", syncArtifacts);
  document.addEventListener("scroll", syncArtifacts, true);
  // What the operator selected in an artifact's page, reported by the supervisor's script in it (artifacts.py
  // SELECTION_JS). Only from one of this page's artifact frames, and only its shape is trusted: three strings within
  // the anchor's limits. The page could send it too; at most it proposes a quote, which the comment box shows.
  window.addEventListener("message", ev => {
    const frame = [...document.querySelectorAll("iframe.artifact")].find(f => f.contentWindow === ev.source);
    const m = ev.data;
    if (!frame || frame.dataset.artKind === "deck" || !m || typeof m !== "object" || m.shaft !== "selection") return;
    const points = s => Array.from(s).length;          // code points, as the server counts an anchor
    const ok = ["exact", "prefix", "suffix"].every(k => typeof m[k] === "string")
      && m.exact.length <= 8000 && points(m.exact) <= 2000 && points(m.prefix) <= 32 && points(m.suffix) <= 32;
    if (!ok) return;
    const doc = `notes/artifacts/${frame.dataset.artSlug}/`;
    for (const view of document.querySelectorAll("[data-art-comment]")) {
      if (view.dataset.doc !== doc) continue;
      const button = view.querySelector("[data-comment-selection]");
      if (!button) continue;
      const exact = m.exact.trim();
      button.hidden = !exact;
      button.dataset.anchor = exact ? JSON.stringify({ exact, prefix: m.prefix, suffix: m.suffix,
        start: Number.isSafeInteger(m.start) && m.start >= 0 ? m.start : 0,
        times: Number.isSafeInteger(m.times) && m.times > 0 ? m.times : undefined }) : "";
      button.title = exact ? `Comment on “${exact.slice(0, 80)}${exact.length > 80 ? "…" : ""}”` : "";
    }
  });
  const pageStateWrites = new WeakMap();
  let pageMessage = null, pageMessageClosed = -Infinity;

  function postArtifact(instance, action, body, signal) {
    return fetch(`/artifacts/${encodeURIComponent(instance)}/${action}`, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/json" },
      body: JSON.stringify(body), signal,
    });
  }

  // SHAFT.state (artifacts.py STATE_JS): what a page keeps on the server. Only from one of this page's own non-deck
  // artifact frames; instance and slug come from that frame's dataset, never from the message.
  window.addEventListener("message", async ev => {
    const m = ev.data;
    if (!ev.source || !m || typeof m !== "object" || m.shaft !== "state") return;
    const frame = [...document.querySelectorAll("iframe.artifact")].find(f => f.contentWindow === ev.source);
    if (!frame || frame.dataset.artKind === "deck") return;
    const { artInstance: instance, artSlug: slug } = frame.dataset;
    if (!instance || !slug) return;
    const { id, op, key, json } = m;
    if (typeof id !== "number" || !Number.isFinite(id)) return;
    if (op !== "get" && op !== "set" && op !== "remove") return;
    if (op !== "get" && typeof key !== "string") return;
    if (op === "set" && typeof json !== "string") return;
    const target = ev.source, shown = frame.getAttribute("src");
    const reply = payload => {
      // a frame that has since loaded another page (another artifact, a new version) is not the one that asked
      if (frame.contentWindow !== target || frame.getAttribute("src") !== shown) return;
      try { frame.contentWindow.postMessage({ shaft: "state-reply", id, ...payload }, "*"); }
      catch (e) { /* the frame left meanwhile */ }
    };
    const body = op === "get" ? { slug, op } : op === "remove" ? { slug, op, key } : { slug, op, key, json };
    const writing = op !== "get";
    if (writing && pageMessage?.frame === frame) pageMessage.invalidate();
    try {
      const request = postArtifact(instance, "state", body);
      if (writing) {
        const writes = pageStateWrites.get(frame) || new Set();
        pageStateWrites.set(frame, writes);
        writes.add(request);
        const done = () => writes.delete(request);
        request.then(done, done);
      }
      const r = await request;
      if (pairAgain(r)) return;
      const data = await r.json().catch(() => null);
      if (!r.ok) {
        const msg = typeof data?.error === "string" && data.error
          ? data.error
          : `Could not ${op === "get" ? "read" : "save"} state (HTTP ${r.status}).`;
        reply({ error: msg });
        return;
      }
      if (typeof data?.json !== "string") {
        reply({ error: "Unexpected state response from the server." });
        return;
      }
      reply({ json: data.json });
    } catch (e) {
      reply({ error: e?.message || "Could not reach SHAFT." });
    }
  });

  function cleanPageMessage(text) {
    // Keep the blank characters and line breaks in step with page_message.clean.
    return text.replace(/\r\n?|[\u2028\u2029\u0085\v\f]/g, "\n")
      .replace(/[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\u{1bca0}-\u{1bca3}\u{1d173}-\u{1d17a}\u{e0000}-\u{e0fff}]/gu, "")
      .replace(/[\t\p{Zs}]/gu, " ")
      .replace(/\p{C}/gu, c => c === "\n" ? c : "")
      .replace(/ +/g, " ").replace(/ *\n */g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  }

  function pageMessageError(text) {
    if (!text) return "The message is empty.";
    if (Array.from(text).length > 4000) return "The message is longer than 4,000 characters.";
    return "";
  }

  function pageMessageSheet(frame, initial, reply, samePage) {
    const { artInstance: instance, artSlug: slug, artVersion: version } = frame.dataset;
    const title = frame.title;
    const dialog = document.createElement("dialog");
    dialog.className = "feedback-sheet";
    dialog.setAttribute("aria-labelledby", "page-message-heading");
    dialog.setAttribute("aria-describedby", "page-message-about");
    dialog.innerHTML = '<h2 id="page-message-heading" tabindex="-1" autofocus></h2><p id="page-message-about"></p>' +
      '<label for="page-message-text">Message</label><p id="page-message-overflow" role="note" hidden>' +
      '<span aria-hidden="true">↓</span> Long message: it continues below. Scroll to read all of it.</p>' +
      '<textarea id="page-message-text" rows="8"></textarea>' +
      '<p class="bad" role="status" hidden></p><div class="feedback-actions">' +
      '<button type="button" data-page-cancel>Cancel</button><button type="button" class="primary" disabled>Send</button></div>';
    const heading = dialog.querySelector("h2"), area = dialog.querySelector("textarea");
    const send = dialog.querySelector(".primary"), cancel = dialog.querySelector("[data-page-cancel]");
    const status = dialog.querySelector('[role="status"]'), overflow = dialog.querySelector("#page-message-overflow");
    heading.textContent = `Send to ${instance}?`;
    dialog.querySelector("#page-message-about").textContent =
      `This message was written by the page “${title}”. Read it, change it if you want, then send it.`;
    area.value = initial;
    const mid = crypto.randomUUID();                 // the same on a retry: sent once
    let rev, ready = false, sending = false, changed = false, closed = false, poll, delay, failure = "";
    let asking = null;                              // the request in flight; a dead connection ends in a retry
    const post = async (action, body) => {
      const ctl = asking = new AbortController(), limit = setTimeout(() => ctl.abort(), 30000);
      try {
        const r = await postArtifact(instance, action, body, ctl.signal);
        return [r, await r.json().catch(e => { if (ctl.signal.aborted) throw e; return null; })];
      } catch (e) {
        throw ctl.signal.aborted ? new Error("SHAFT did not answer. Try again.") : e;
      } finally { clearTimeout(limit); }
    };
    let cleaned = initial;
    const sizeArea = () => {
      area.style.height = "";
      if (area.scrollHeight > area.clientHeight)
        area.style.height = `${area.scrollHeight + area.offsetHeight - area.clientHeight}px`;
      overflow.hidden = !(area.scrollHeight > area.clientHeight);
    };
    const refresh = () => {
      const invalid = pageMessageError(cleaned);
      send.disabled = !ready || !rev || sending || !!invalid;
      cancel.disabled = area.readOnly = sending;
      status.textContent = invalid || failure || (sending ? "Sending…" : !rev ? "Reading the page’s state…" : "");
      status.hidden = !status.textContent;
    };
    const finish = (answer, stale = false) => {
      if (closed) return;
      closed = true;
      pageMessage = null;
      pageMessageClosed = performance.now();
      clearTimeout(poll);
      clearTimeout(delay);
      asking?.abort();
      observer.disconnect();
      dialog.close();
      dialog.remove();
      syncSheets();
      reply(answer);
      if (!stale) return;
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});       // it would hide what follows
      toast("The page changed, so its message was not sent. Press its button again.", true);
      if (area.value !== initial) {
        const copy = document.createElement("button");
        copy.type = "button";
        copy.textContent = "Copy edited message";
        copy.className = "toast-action";
        copy.dataset.copyText = area.value;
        region("toast", "status").append(" ", copy);
      }
    };
    const invalidate = () => {
      changed = true;
      if (!sending) finish({ sent: false }, true);
    };
    const current = () => samePage() && frame.dataset.artVersion === version;
    const observer = new MutationObserver(records => {
      if (!current() || records.some(record => (record.target === frame && record.type === "attributes"
        && record.oldValue !== frame.getAttribute(record.attributeName))
        || Array.from(record.removedNodes).some(node => node.contains(frame)))) invalidate();
    });
    const readRevision = async () => {
      if (closed) return;
      if (!current()) { invalidate(); return; }
      try {
        if (sending) return;
        const [r, data] = await post("state", { slug, op: "get" });
        if (closed || sending) return;
        if (pairAgain(r)) throw new Error("Pair this browser again to send a message.");
        if (rev && [400, 404, 409].includes(r.status)) { invalidate(); return; }      // deleted, or no longer a page
        if (!r.ok || typeof data?.rev !== "string" || !data.rev)
          throw new Error(data?.error || "Could not read the page’s state.");
        if (rev && rev !== data.rev) { invalidate(); return; }
        if (!rev) failure = "";
        rev = data.rev;
      } catch (e) {
        if (!rev) failure = e?.message || "Could not read the page’s state.";
      } finally {
        if (!closed) {
          refresh();
          poll = setTimeout(readRevision, 4000);
        }
      }
    };
    const submit = async () => {
      if (closed || send.disabled) return;
      if (!current()) { invalidate(); return; }
      sending = true;
      failure = "";
      refresh();
      let data;
      try {
        let r;
        [r, data] = await post("message", { slug, version, rev, text: cleaned, edited: area.value !== initial, mid });
        if (r.status !== 200) {
          if (data?.code === "stale") changed = true;
          if (pairAgain(r)) throw new Error("Pair this browser again to send a message.");
          throw new Error(data?.error || `Could not send (HTTP ${r.status}).`);
        }
      } catch (e) {
        sending = false;
        if (changed || !current()) { invalidate(); return; }
        failure = e?.message || "Could not reach SHAFT.";
        refresh();
        if (!dialog.open) {
          dialog.showModal();
          sizeArea();
        }
        return;
      }
      finish({ sent: true });
      if (!data?.chat) { toast("Sent."); return; }
      const link = document.createElement("a");
      link.href = `/i/${encodeURIComponent(instance)}/chat?id=${encodeURIComponent(data.chat)}`;
      link.className = "toast-action";
      link.textContent = `“${data.title}”`;
      toast(`Sent. ${instance} answers in `);
      region("toast", "status").append(link, ".");
    };
    area.addEventListener("input", () => { cleaned = cleanPageMessage(area.value); sizeArea(); refresh(); });
    send.addEventListener("click", submit);
    cancel.addEventListener("click", () => { if (!sending) finish({ sent: false }); });
    dialog.addEventListener("cancel", ev => {
      ev.preventDefault();
      if (!sending) finish({ sent: false });
    });
    // The browser closes a dialog on a second Escape whatever `cancel` says; while sending, the answer settles it.
    dialog.addEventListener("close", () => { if (!sending) finish({ sent: false }); });
    dialog.addEventListener("keydown", ev => {
      ev.stopPropagation();
      if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) {
        ev.preventDefault();
        return submit();
      }
    });
    refresh();
    document.body.appendChild(dialog);
    try { dialog.showModal(); }
    catch (e) { dialog.remove(); throw e; }
    sizeArea();
    pageMessage = { frame, invalidate };
    heading.focus();
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeOldValue: true,
      attributeFilter: ["src", "data-art-version"] });
    delay = setTimeout(() => { ready = true; refresh(); }, 600);
    Promise.allSettled(pageStateWrites.get(frame) || []).then(readRevision);
  }

  // SHAFT.propose (artifacts.py PROPOSE_JS): the sandbox can ask, but only the parent can review and send.
  window.addEventListener("message", ev => {
    const m = ev.data;
    if (!ev.source || !m || typeof m !== "object" || m.shaft !== "propose" || !Number.isFinite(m.id)) return;
    const frame = [...document.querySelectorAll("iframe.artifact")].find(f => f.contentWindow === ev.source);
    if (!frame || frame.dataset.artKind === "deck") return;
    const target = ev.source, src = frame.getAttribute("src");
    const samePage = () => frame.isConnected && frame.contentWindow === target && frame.getAttribute("src") === src;
    const reply = payload => {
      if (!samePage()) return;
      try { target.postMessage({ shaft: "propose-reply", id: m.id, ...payload }, "*"); }
      catch (e) { /* the frame left meanwhile */ }
    };
    const refuse = error => reply({ error });
    if (!navigator.userActivation?.isActive) return refuse("Press a button on the page first.");
    if (pageMessage) return refuse("A message is already open for review.");
    // The touch may have been elsewhere in the web UI: a page out of sight or under another dialog had none.
    if (!pageOnScreen(frame) || document.querySelector("dialog[open]")) return refuse("Press a button on the page first.");
    if (performance.now() - pageMessageClosed < 2000) return refuse("Wait a moment and press the page button again.");
    if (!frame.dataset.artInstance || !frame.dataset.artSlug || !frame.dataset.artVersion)
      return refuse("The page is not ready to send a message.");
    if (typeof m.text !== "string") return refuse("Give the message as text.");
    const text = cleanPageMessage(m.text);
    const error = pageMessageError(text);
    if (error) return refuse(error);
    try { pageMessageSheet(frame, text, reply, samePage); }
    catch (e) { refuse("Could not open the message for review."); }
  });

  // A text file the instance sent opens read-only in the same panel instead of downloading; ⌘/Ctrl-click still
  // follows the link (a download), and so does a page without the panel.
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest && ev.target.closest("[data-open-att]");
    const panel = document.getElementById("docs");
    if (!a || !panel || ev.metaKey || ev.ctrlKey) return;
    ev.preventDefault();
    const att = a.dataset.openAtt;
    showDocs(true, a);
    leaveDoc(() => {                                // an unsaved edit asks first, as opening another document does
      docsPoll(panel, "", "", att);
      const u = new URL(location.href);
      u.searchParams.delete("art");
      u.searchParams.delete("doc");
      u.searchParams.delete("history");
      u.searchParams.delete("thread");
      u.searchParams.delete("dir");
      u.searchParams.set("att", att);
      history.replaceState(null, "", u);
      showDocs(true, a);
      refreshDocs();
    });
  });
  let docEditorAssets;
  function loadDocEditor() {
    if (docEditorAssets) return docEditorAssets;
    if (window.ShaftDocEditor) return Promise.resolve(window.ShaftDocEditor);
    const version = document.querySelector('meta[name="static-version"]')?.content;
    const base = "/static/editor/doc-editor", suffix = version ? "?v=" + encodeURIComponent(version) : "";
    const stylesheet = document.createElement("link"), script = document.createElement("script");
    stylesheet.rel = "stylesheet";
    stylesheet.href = base + ".css" + suffix;
    script.src = base + ".js" + suffix;
    const load = element => new Promise((resolve, reject) => {
      element.onload = resolve;
      element.onerror = reject;
      document.head.appendChild(element);
    });
    docEditorAssets = Promise.all([load(stylesheet), load(script)]).then(() => window.ShaftDocEditor).catch(error => {
      stylesheet.remove();
      script.remove();
      window.ShaftDocEditor = undefined;
      docEditorAssets = undefined;
      throw error;
    });
    return docEditorAssets;
  }
  function docMarkdown(form) {
    const value = form.querySelector("textarea").value;
    const previous = form._docMarkdown;
    if (!previous) return value;
    if (previous.value === value) return previous.markdown;
    let markdown = value;
    if (previous.markdown.includes("\r")) {
      // The raw editor exposes LF. Retain the original bytes outside the edited range.
      let start = 0, oldEnd = previous.value.length, newEnd = value.length;
      while (start < Math.min(oldEnd, newEnd) && previous.value[start] === value[start]) start++;
      while (oldEnd > start && newEnd > start && previous.value[oldEnd - 1] === value[newEnd - 1]) {
        oldEnd--;
        newEnd--;
      }
      const offset = end => {
        let at = 0;
        for (let i = 0; i < end; i++, at++) {
          if (previous.markdown[at] === "\r" && previous.markdown[at + 1] === "\n") at++;
        }
        return at;
      };
      markdown = previous.markdown.slice(0, offset(start)) + value.slice(start, newEnd) +
        previous.markdown.slice(offset(oldEnd));
    }
    form._docMarkdown = { markdown, value };
    return markdown;
  }
  function setDocMarkdown(form, markdown) {
    const box = form.querySelector("textarea");
    box.value = markdown;
    // Textareas normalize line endings. Keep the exact string until the textarea itself is edited.
    form._docMarkdown = { markdown, value: box.value };
  }
  function syncDocEditor(form) {
    const result = form._docEditor.getMarkdown();
    if (result.ok) setDocMarkdown(form, result.markdown);
    return result;
  }
  function closeDocEditor(form) {
    const mount = form.querySelector?.("[data-doc-editor]");
    if (!mount) return;
    delete form._docEditorLoading;
    form._docEditor?.destroy();
    delete form._docEditor;
    mount.replaceChildren();
    mount.hidden = true;
    const label = form.querySelector("[data-doc-markdown]");
    const toggle = form.querySelector("[data-doc-editor-toggle]");
    if (label) label.hidden = false;
    if (toggle) toggle.textContent = "Visual editor";
  }
  function docEditorStatus(form, message) {
    const status = form.querySelector("[data-doc-editor-status]");
    if (!status) return;
    status.textContent = message;
    status.hidden = !message;
  }
  async function openDocEditor(form) {
    const mount = form.querySelector("[data-doc-editor]");
    const mode = form._docMode || "edit";
    const view = form.closest(".docview");
    const root = document.createElement("div");
    form._docEditorLoading = root;
    docEditorStatus(form, "Loading visual editor…");
    form.querySelector("[data-doc-markdown]").hidden = true;
    const toggle = form.querySelector("[data-doc-editor-toggle]");
    if (toggle) toggle.textContent = "Markdown";
    let message;
    try {
      const bundle = await loadDocEditor();
      if (form._docEditorLoading !== root) return;
      const editor = await bundle.create(root, {
        markdown: docMarkdown(form), mode, modePicker: !!form._docMode,
        ...JSON.parse(mount.dataset?.docAnnotations || "{}"),
        onThreads(ids) {
          window.shaftComments?.revealDeck(view, ids[0]);
        },
        onDecide(id, action) {
          const decision = [...(view.querySelectorAll?.("[data-doc-decision]") || [])].find(candidate =>
            candidate.dataset?.docDecision === id && candidate.dataset?.action === action);
          decision?.requestSubmit();
        },
        onSelection(anchor) {
          const button = view.querySelector?.("[data-comment-editor-selection]");
          if (!button) return;
          button.hidden = !anchor?.exact.trim();
          button._anchor = anchor && { ...anchor, exact: Array.from(anchor.exact).slice(0, 2000).join("") };
        },
        onChange() {
          if (mode === "edit" && form._docEditor && syncDocEditor(form).ok) keepDocDraft(form);
        },
      });
      if (form._docEditorLoading !== root || form.isConnected === false) { editor.destroy(); return; }
      if (editor.lossless || mode !== "edit") {
        delete form._docEditorLoading;
        form._docEditor = editor;
        const picker = view.querySelector("[data-doc-mode-picker]");
        const visualPicker = root.querySelector?.(".shaft-editor-mode");
        if (picker && visualPicker) {
          const focused = document.activeElement === picker;
          visualPicker.className = picker.className;
          Object.assign(visualPicker.dataset, picker.dataset);
          picker.replaceWith(visualPicker);
          if (focused && mode === "view") visualPicker.focus({ preventScroll: true });
        }
        mount.replaceChildren(root);
        mount.hidden = false;
        docEditorStatus(form, "");
        view.querySelector(".docmd").hidden = true;
        if (mode !== "view") editor.focus();
        const activeThread = view.querySelector("article[data-thread].active")?.dataset?.thread;
        if (activeThread) editor.reveal?.(activeThread);
        return;
      }
      editor.destroy();
      message = "This document needs the Markdown editor to save safely.";
    } catch (error) {
      if (form._docEditorLoading !== root) return;
      message = "The visual editor could not open. You can edit Markdown here.";
    }
    if (mode === "edit") showDocMarkdown(form, message);
    else {
      delete form._docEditorLoading;
      view.querySelector(".docmd").hidden = false;
      docEditorStatus(form, "The visual editor could not open.");
    }
  }
  function showDocMarkdown(form, message = "") {
    closeDocEditor(form);
    docEditorStatus(form, message);
    const box = form.querySelector("textarea");
    box.focus();
    grow(box, 0.7);
  }
  // Keep the panel stable from Edit through Save or Cancel; the original draft SHA
  // still decides whether Save can replace the version on disk.
  function editing(view, on) {
    if (view.querySelector("[data-doc-mode-picker]")?.dataset?.suggestUrl) {
      return setPopoutMode(view, on ? "edit" : "view", { restore: on, remember: !on });
    }
    view.classList.toggle("editing", on);
    view.querySelector(".docmd").hidden = on;
    const form = view.querySelector("form.docedit");
    form.hidden = !on;
    if (on) {
      if (!form._draftSha) form._draftSha = form.querySelector("input[name=sha]").value;
      const mount = form.querySelector("[data-doc-editor]");
      if (mount) {
        if (!form._docMarkdown) setDocMarkdown(form, JSON.parse(mount.dataset.docEditor));
        return openDocEditor(form);
      }
      const box = view.querySelector("form.docedit textarea");
      box.focus();
      grow(box, 0.7);
    } else closeDocEditor(form);
  }
  const docModeKey = "shaft.docMode";
  function initDocView(view) {
    const restoring = restoreDocDraft(view);
    if (view.classList?.contains("editing")) return restoring;
    if (view.querySelector?.("[data-doc-mode-picker]")?.dataset?.suggestUrl) {
      const mode = stored(docModeKey);
      return setPopoutMode(view, mode === "edit" || mode === "suggest" ? mode : "view");
    }
  }
  function setPopoutMode(view, mode, { restore = false, remember = false } = {}) {
    const picker = view.querySelector("[data-doc-mode-picker]");
    const form = view.querySelector("form.docedit");
    const mount = form.querySelector("[data-doc-editor]");
    closeDocEditor(form);
    const selection = view.querySelector("[data-comment-editor-selection]");
    if (selection) { selection.hidden = true; selection._anchor = null; }
    if (!restore || !form._docMarkdown) setDocMarkdown(form, JSON.parse(mount.dataset.docEditor));
    if (mode !== "edit") form.querySelector("[data-doc-markdown]").hidden = true;
    const edit = form.querySelector("[data-doc-edit-actions]");
    const suggest = form.querySelector("[data-doc-suggest-actions]");
    if (edit) edit.hidden = mode !== "edit";
    if (suggest) suggest.hidden = mode !== "suggest";
    if (!restore) {
      form.querySelector("input[name=sha]").value = view.dataset.sha;
      delete form._draftSha;
    }
    if (mode === "edit") form._draftSha ||= form.querySelector("input[name=sha]").value;
    picker.value = view._docMode = form._docMode = mode;
    if (remember) store(docModeKey, mode);
    view.classList.toggle("editing", mode !== "view");
    view.querySelector(".docmd").hidden = mode === "edit";
    form.hidden = false;
    return openDocEditor(form);
  }
  async function sendDocSuggestions(view, next) {
    const form = view.querySelector("form.docedit");
    const picker = view.querySelector("[data-doc-mode-picker]");
    if (form.dataset.busy || form._docMode !== "suggest" || !form._docEditor) return;
    const editor = form._docEditor;
    const result = editor.getSuggestions();
    if (!result.ok) { toast(result.error, true); return; }
    if (!result.suggestions.length) { toast("No suggestions to send"); return; }
    const button = form.querySelector("[data-send-suggestions]");
    form.dataset.busy = "1";
    if (button) button.disabled = true;
    picker.disabled = true;
    editor.setMode("view");
    picker.value = "suggest";
    const ctl = new AbortController();
    const limit = setTimeout(() => ctl.abort(), POLL_LIMIT_MS);
    try {
      const r = await fetch(picker.dataset.suggestUrl, {
        method: "POST", credentials: "same-origin", signal: ctl.signal,
        headers: { "X-CSRF-Token": csrf(), "Content-Type": "application/json" },
        body: JSON.stringify({
          path: form.querySelector("input[name=path]").value,
          sha: form.querySelector("input[name=sha]").value,
          suggestions: result.suggestions,
        }),
      });
      if (pairAgain(r)) return;
      if (!r.ok) {
        const response = await r.json().catch(() => null);
        throw new Error(response?.error?.message || response?.message || `HTTP ${r.status}`);
      }
      // Sent: the typed changes are suggestions now, not a draft to restore into Edit after the refresh.
      clearDocDraft(form);
      setPopoutMode(view, "view", { remember: true });
      if (next) next();
      else refreshDocs();
    } catch (error) {
      toast(error.message, true);
    } finally {
      clearTimeout(limit);
      if (form._docEditor === editor) editor.setMode("suggest");
      if (button) button.disabled = false;
      picker.disabled = false;
      delete form.dataset.busy;
    }
  }
  document.addEventListener("change", ev => {
    const picker = ev.target.closest?.("[data-doc-mode-picker]");
    if (!picker?.dataset?.suggestUrl) return;
    const view = picker.closest?.(".docview");
    if (!view) return;
    // Confirm and preserve the host's draft before the editor switches its mode.
    ev.stopPropagation?.();
    const form = view.querySelector("form.docedit");
    const current = form._docMode || "view";
    if (picker.value === current) return;
    if (form.dataset.busy || (current !== "view" && docDirty(view) && !window.confirm("Drop your changes?"))) {
      picker.value = current;
      return;
    }
    if (current === "edit") clearDocDraft(form);
    form.querySelector("[data-doc-choice]")?.remove();
    const note = form.querySelector("[data-doc-draft]");
    if (note) note.textContent = "";
    return setPopoutMode(view, picker.value, { remember: true });
  }, true);
  document.addEventListener("mousedown", ev => {
    if (ev.target.closest?.("[data-comment-editor-selection]")?._anchor) ev.preventDefault();
  });
  document.addEventListener("click", ev => {
    const send = ev.target.closest?.("[data-send-suggestions]");
    if (send) return sendDocSuggestions(send.closest(".docview"));
    const discard = ev.target.closest?.("[data-discard-suggestions]");
    if (discard) {
      const view = discard.closest(".docview");
      const form = view.querySelector("form.docedit");
      if (!form.dataset.busy) {
        clearDocDraft(form);
        return setPopoutMode(view, "view", { remember: true });
      }
    }
    const comment = ev.target.closest?.("[data-comment-editor-selection]");
    if (comment?._anchor) window.shaftComments?.openDeck(comment.closest(".docview"), comment._anchor);
    const quote = ev.target.closest?.("article[data-thread] q");
    if (quote) quote.closest(".docview")?.querySelector("form.docedit")?._docEditor?.reveal?.(
      quote.closest("article").dataset.thread);
  });
  // Another document asked for: the panel says it is loading until it arrives — on a phone's network the old one stayed
  // up, looking current and usable, with nothing to say the tap was taken (review C12).
  function refreshDocs() {
    const panel = document.getElementById("docs");
    if (!panel) return;
    delete panel.dataset.etag;
    if (panel.dataset.shown !== undefined && panel.dataset.poll !== panel.dataset.shown) {
      panel.classList.add("loading");
      panel.setAttribute("aria-busy", "true");
    }
    if (panel._tick) panel._tick();
  }
  // The separate comment composer shares the page's request and feedback conventions.
  window.shaftWeb = { csrf, toast, textOf, refreshDocs, refreshDictation, pairAgain, cid: pageCid, goDeck, receiveDocQuote, commentSaved };

  function docSaved(form, doc, typed, sha) {
    const panel = document.getElementById("docs");
    const owner = form.closest(".docview");
    const view = owner && form.querySelector("[data-doc-draft]") ? owner : null;
    if (view) {
      form.querySelector("input[name=sha]").value = sha;
      form._draftSha = sha;
      view.querySelector("textarea.raw").value = typed;
      const mount = form.querySelector("[data-doc-editor]");
      if (mount?.dataset) mount.dataset.docEditor = JSON.stringify(typed);
      form.querySelector("[data-doc-draft]").textContent = "";
      if ((form._docEditor && !syncDocEditor(form).ok) || docMarkdown(form) !== typed) {
        keepDocDraft(form, true);
        return;
      }
      clearDocDraft(form);
      editing(view, false);
      if (form._afterDocSave) { form._afterDocSave(); return; }
      const edit = view._docMode ? view.querySelector("[data-doc-mode-picker]") : view.querySelector("[data-edit-doc]");
      if (edit) edit.focus();                       // focus where the editor was, not lost on the page
    }
    if (panel && doc && !panel.dataset.docPopout) {
      docsPoll(panel, doc);
      if (!owner) {                                  // a new document: the address opens it, not the folder it is in
        const field = document.activeElement;       // its name, still focused, held the panel (busyIn): it never
        if (field && form.contains(field)) field.blur();   // showed the new document until you clicked elsewhere
        const u = new URL(location.href);
        u.searchParams.delete("dir");
        u.searchParams.delete("history");
        u.searchParams.set("doc", doc);
        history.replaceState(null, "", u);
      }
    }
    if (panel && panel._tick) panel._tick();
  }
  // Documents open when requested (.showdocs); on a phone the panel is a sheet.
  function docsOn() {
    const panel = document.getElementById("docs");
    return !!panel && panel.getClientRects().length > 0;
  }
  function docsAria() {                             // 📄 says whether the panel is on screen, however it got there
    document.querySelectorAll("[data-show-docs]").forEach(b => b.setAttribute("aria-expanded", String(docsOn())));
  }
  let sheet = null;
  const sheetOpeners = { docs: ["[data-show-docs]"], nav: [".chathead [data-toggle-nav]", ".pagebar [data-toggle-nav]"] };
  const openerOf = (kind) => sheetOpeners[kind].map(s => document.querySelector(s)).find(Boolean) || null;
  function sheetFocusables(root) {
    const selector = 'button, a[href], input, textarea, select, summary, [tabindex], [contenteditable]';
    const items = [...root.querySelectorAll(selector)];
    if (root.matches?.(selector)) items.unshift(root);
    return items.filter(el => !el.disabled && el.tabIndex >= 0 && !el.closest("[inert]") && el.getClientRects().length);
  }
  function sheetRoots() {
    // The comment composer and selection buttons live outside the drawer's polling element.
    const extra = sheet.kind === "docs" ? ["comment-box", "comment-sel", "comment-dictate", "quote-reply"] : [];
    return [sheet.panel, ...extra.map(id => document.getElementById(id)).filter(Boolean)];
  }
  function focusSheet() {
    const close = sheet.panel.querySelector(sheet.kind === "nav" ? ".closenav" : "[data-close-docs]");
    (close || sheetFocusables(sheet.panel)[0] || sheet.panel).focus();
  }
  function syncSheets(opener) {
    if (document.querySelector("dialog.changelog[open], dialog.feedback-sheet[open], dialog.deck-dialog[open]")) return;
    const grid = document.querySelector(".chatgrid");     // none on the other pages: only the rail's sheet there
    if (!grid && !document.querySelector(".pagebar")) return;
    const nav = document.querySelector("nav"), docs = grid ? document.getElementById("docs") : null;
    const fixed = el => el && el.getClientRects().length && getComputedStyle(el).position === "fixed";
    // Read the actual layout: Documents also becomes a sheet at the chat-area container breakpoint.
    const kind = document.body.classList.contains("navopen") && fixed(nav) ? "nav" : fixed(docs) ? "docs" : null;
    const panel = kind === "nav" ? nav : docs;
    if (sheet && (sheet.kind !== kind || sheet.panel !== panel)) {
      const old = sheet;
      old.inert.forEach(el => el.removeAttribute("inert"));
      old.attrs.forEach(([key, value]) => value === null ? old.panel.removeAttribute(key) : old.panel.setAttribute(key, value));
      sheet = null;
      const back = old.opener && old.opener.isConnected ? old.opener : openerOf(old.kind);
      if (back && back.getClientRects().length) back.focus();
      else if (old.panel.getClientRects().length) {
        const first = sheetFocusables(old.panel)[0];
        if (first) first.focus();                   // the phone opener is hidden beside the desktop rail
      }
    }
    if (kind && !sheet) {
      away();                                      // stop suppressing push as soon as the feed is covered
      sheet = { kind, panel, opener: opener || openerOf(kind), inert: [],
        attrs: ["role", "aria-modal", "aria-label", "tabindex", "aria-owns"].map(k => [k, panel.getAttribute(k)]) };
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-modal", "true");
      panel.setAttribute("aria-label", kind === "nav" ? "Chats and pages" : "Documents and artifacts");
      panel.setAttribute("tabindex", "-1");
      if (kind === "docs") panel.setAttribute("aria-owns", "comment-box comment-sel comment-dictate quote-reply");
      // Isolate siblings at each level, never an ancestor of the dialog. Leave live regions on body audible. A
      // document's selection buttons are the sheet's own: ↩ Reply made inert did nothing at all (W2).
      for (let branch = panel; branch !== document.body && branch.parentElement; branch = branch.parentElement) {
        for (const sibling of branch.parentElement.children) {
          const live = ["toast", "netnote", "announce"].includes(sibling.id);
          const comment = kind === "docs" && ["comment-box", "comment-sel", "comment-dictate", "quote-reply"].includes(sibling.id);
          if (sibling !== branch && !live && !comment && !sibling.hasAttribute("inert")) {
            sibling.setAttribute("inert", "");
            sheet.inert.push(sibling);
          }
        }
      }
      focusSheet();
    } else if (sheet && !sheetRoots().some(root => root.contains(document.activeElement))) {
      focusSheet();                               // a polled document replaced the focused control
    }
    const expanded = !!grid && grid.classList.contains("docfullscreen");
    if (docs) docs.querySelectorAll("[data-fullscreen-doc]").forEach(button => {
      button.title = expanded ? "Exit full screen" : "Full screen";   // the label stays: aria-pressed says which
      button.setAttribute("aria-pressed", String(expanded));
    });
    docsAria();
    document.querySelectorAll("[data-toggle-nav]").forEach(b => b.setAttribute("aria-expanded", String(kind === "nav")));
  }
  function fullscreenDoc(on, opener) {
    const grid = document.querySelector(".chatgrid");
    if (!grid) return;
    grid.classList.toggle("docfullscreen", on);
    syncSheets(opener);
  }
  document.addEventListener("click", (ev) => {
    const button = ev.target.closest && ev.target.closest("[data-fullscreen-doc]");
    if (button) fullscreenDoc(!document.querySelector(".chatgrid").classList.contains("docfullscreen"), button);
  });
  function showNav(on, opener) {
    document.body.classList.toggle("navopen", on);
    syncSheets(opener);
  }
  function closeDocs(opener) {
    leaveDeck(() => showDocs(false, opener));
  }
  function showDocs(on, opener) {
    const grid = document.querySelector(".chatgrid");
    if (!grid) return;
    if (!on) {
      grid.classList.remove("docfullscreen");
      // An editor with nothing changed closes with the panel; one with changes stays (its draft is kept), and the
      // panel keeps waiting for it (busyIn): left open unchanged, it froze the panel for good (W4)
      const view = document.querySelector("#docs .docview.editing");
      if (view && !editDirty(view)) editing(view, false);
    }
    grid.classList.toggle("showdocs", on);
    grid.classList.toggle("hidedocs", !on);
    try {
      if (on) { localStorage.removeItem("shaft.docs.closed"); localStorage.setItem("shaft.docs.open", "1"); }
      else { localStorage.setItem("shaft.docs.closed", "1"); localStorage.removeItem("shaft.docs.open"); }
    }
    catch (e) { /* no storage: it opens again on the next page */ }
    syncSheets(opener);
    if (typeof syncArtifacts === "function") syncArtifacts();    // a shown frame counts as seen (absent in tests' excerpts)
    if (typeof syncDeckLooking === "function") syncDeckLooking();
  }
  function autoDocs(grid) {
    let closed = grid.classList.contains("hidedocs"), opened = false;
    try {
      closed = closed || !!localStorage.getItem("shaft.docs.closed");
      opened = !!localStorage.getItem("shaft.docs.open");
    } catch (e) { /* use this page's state */ }
    const touched = grid.dataset.conversationDocs === "1" || !!grid.querySelector(".feed [data-open-doc]");
    if (closed) grid.classList.add("hidedocs");
    else if (opened || (touched && window.matchMedia("(min-width: 721px)").matches
      && grid.getBoundingClientRect().width >= 620)) grid.classList.add("showdocs");
  }
  function chatHeaderState(el) {
    if (!el.querySelector(".chathead")) return;
    notifyButton();
    syncSheets();
    const rail = document.querySelector("nav .rail");
    if (rail) markRail(rail);
  }

  const docZoomSteps = [75, 85, 100, 115, 130, 150, 175, 200];
  const docZoomKey = "shaft.docZoom", actualDocZoom = docZoomSteps.indexOf(100);
  let docZoom = actualDocZoom;
  function applyDocZoom(panel) {
    if (!panel?.dataset?.docPopout) return;
    const buttons = panel.querySelectorAll("[data-doc-zoom]");
    if (!buttons.length) return;
    panel.style.setProperty("--doc-zoom", docZoomSteps[docZoom] / 100);
    for (const button of buttons) {
      const step = Number(button.dataset.docZoom);
      if (step === 0) button.textContent = `${docZoomSteps[docZoom]}%`;
      else button.disabled = step < 0 ? docZoom === 0 : docZoom === docZoomSteps.length - 1;
    }
  }
  function changeDocZoom(panel, step) {
    docZoom = step === 0 ? actualDocZoom : Math.max(0, Math.min(docZoom + step, docZoomSteps.length - 1));
    store(docZoomKey, String(docZoomSteps[docZoom]));
    applyDocZoom(panel);
  }
  document.addEventListener("click", (ev) => {
    const button = ev.target.closest?.("[data-doc-zoom]");
    if (button && !button.disabled)
      changeDocZoom(button.closest("[data-doc-popout]"), Number(button.dataset.docZoom));
  });
  document.addEventListener("keydown", (ev) => {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey) return;
    const panel = document.getElementById("docs");
    if (!panel?.dataset?.docPopout) return;
    const step = {"+": 1, "=": 1, "-": -1, "0": 0}[ev.key];
    if (typeof step !== "number") return;
    ev.preventDefault();                         // the focused editor and dialogs share the pop-out's text zoom
    changeDocZoom(panel, step);
  }, true);

  document.addEventListener("shaft:swapped", (ev) => {   // keep the requested document panel and editor in step
    if (ev.target.id === "docs") {
      syncSheets();
      applyDocZoom(ev.target);                    // polling replaces the toolbar, so sync its new buttons before restoring drafts
      ev.target.querySelectorAll(".docview").forEach(initDocView);
      if (ev.target._docHistoryFocus) {
        ev.target.querySelector(ev.target._docHistoryFocus)?.focus();
        delete ev.target._docHistoryFocus;
      }
    }
    chatHeaderState(ev.target);
    if (ev.target.matches && ev.target.matches(".feed")) {
      const grid = ev.target.closest(".chatgrid");
      if (grid) { autoDocs(grid); syncSheets(); }
    }
  });
  document.addEventListener("click", (ev) => {           // 📄 Documents: open or close the panel
    const button = ev.target.closest && ev.target.closest("[data-show-docs]");
    if (!button) return;
    if (!document.getElementById("docs")) return;
    if (docsOn()) closeDocs(button);
    else showDocs(true, button);
  });
  document.addEventListener("click", (ev) => {
    const edit = ev.target.closest && ev.target.closest("[data-edit-doc]");
    const cancel = ev.target.closest && ev.target.closest("[data-cancel-edit]");
    const toggle = ev.target.closest?.("[data-doc-editor-toggle]");
    if (toggle) {
      const form = toggle.closest("form");
      if (form.dataset.busy) return;
      if (!form._docEditor && !form._docEditorLoading) return openDocEditor(form);
      const result = form._docEditor && syncDocEditor(form);
      if (result && !result.ok) { toast(result.error, true); return; }
      showDocMarkdown(form);
    }
    if (edit) {
      // Asked for here: what another window left unsaved is picked up, or the first letter typed here replaced it.
      const view = edit.closest(".docview");
      if (view.classList.contains("editing")) return;
      elsewhere.delete(docDraftKey(view.querySelector("form.docedit")));
      const restoring = restoreDocDraft(view);
      return view.classList.contains("editing") ? restoring : editing(view, true);
    }
    if (cancel) {
      const view = cancel.closest(".docview");
      const form = view.querySelector("form.docedit");
      if (form.dataset.busy) return;
      const box = view.querySelector("form.docedit textarea");
      if (docDirty(view) && !window.confirm("Drop your changes?")) return;
      clearDocDraft(form);
      const choice = form.querySelector("[data-doc-choice]");
      if (choice) choice.remove();
      form.querySelector("[data-doc-draft]").textContent = "";
      box.value = view.querySelector("textarea.raw").value;
      delete form._docMarkdown;
      delete form._afterDocSave;
      form.querySelector("input[name=sha]").value = view.dataset.sha;
      delete form._draftSha;
      editing(view, false);
    }
  });
  document.addEventListener("click", async ev => {
    const button = ev.target.closest?.("[data-doc-google]");
    if (!button) return;
    const sheet = actionDialog(button, document.body, "Export to Google Docs");
    if (!sheet) return;
    const { dialog, status, content } = sheet;
    const url = button.dataset.docGoogle;
    const instance = decodeURIComponent(url.match(/\/docs\/([^/]+)\/google$/)?.[1] || "");
    const request = async body => {
      const response = await fetch(url, {
        credentials: "same-origin", cache: "no-store",
        ...(body ? { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
          body: JSON.stringify(body) } : {}),
      });
      if (pairAgain(response)) throw new Error("Pair this browser again to export.");
      const result = await response.json().catch(() => null);
      if (!response.ok || !result) {
        throw Object.assign(new Error(result?.error?.message || `Google Docs export failed (HTTP ${response.status}).`),
                            { fix: result?.error?.fix });
      }
      return result;
    };
    const upload = async account => {
      const tab = window.open("about:blank", "_blank");
      if (tab) tab.opener = null;
      content.replaceChildren();
      status.textContent = "Creating the Google document…";
      try {
        const result = await request({ path: button.dataset.path, account });
        if (typeof result.url !== "string" ||
            !/^https:\/\/docs\.google\.com\/document\/d\/[A-Za-z0-9_-]+\/edit$/.test(result.url)) {
          throw new Error("The server did not return a Google Docs link.");
        }
        if (tab && !tab.closed) {
          tab.location.href = result.url;
          if (dialog.open) dialog.close();
        } else {
          const link = deckNode("a", "Open Google Docs");
          link.href = result.url;
          link.target = "_blank";
          link.rel = "noopener";
          status.textContent = "Document created.";
          content.append(link);
          link.focus();
        }
      } catch (error) {
        tab?.close();
        status.textContent = fixSummary(error.fix) || error.message;
        if (error.fix) content.append(fixSteps(error.fix, instance));
        else toast(error.message, true);
      }
    };
    status.textContent = "Loading Google accounts…";
    try {
      const { accounts } = await request();
      if (!dialog.open) return;
      const ready = accounts.filter(account => account.ready);
      status.textContent = ready.length ? "Choose an account for this document."
        : accounts.length ? "No Google account can export yet:" : "No Google accounts. Log in on Access.";
      for (const { alias, email } of ready) {
        content.append(deckButton(email && email !== alias ? alias + " · " + email : alias, () => upload(alias)));
      }
      // An account that cannot export yet says why, with its steps right there.
      for (const { alias, why, fix } of accounts.filter(account => !account.ready)) {
        content.append(deckNode("p", fixSummary(fix) || why || alias + " cannot export yet."), fixSteps(fix, instance));
      }
    } catch (error) {
      status.textContent = error.message;
      toast(error.message, true);
    }
  });
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-copy-doc]");
    if (!b) return;
    const raw = b.closest(".docview").querySelector("textarea.raw");
    copyText(raw ? raw.value : "", b.querySelector("[data-copy-icon]") || b);
  });

  // On a phone the chat is the whole screen: the rail is a sheet behind ☰, the documents a sheet over
  // the chat, and the page is as tall as what the keyboard leaves visible, so the composer sits right above it.
  document.addEventListener("click", (ev) => {
    const t = ev.target.closest && ev.target.closest("[data-toggle-nav], [data-close-docs], nav a");
    if (!t) return;
    if (t.matches("[data-close-docs]")) {
      closeDocs();
      return;
    }
    const open = t.matches("[data-toggle-nav]") ? !document.body.classList.contains("navopen") : false;
    showNav(open, open ? t : null);
  });
  document.addEventListener("keydown", (ev) => {
    if (!sheet || ev.defaultPrevented) return;
    if (ev.key === "Escape") {
      ev.preventDefault();
      if (sheet.kind === "nav") showNav(false);
      else if (document.querySelector(".chatgrid").classList.contains("docfullscreen")) fullscreenDoc(false);
      else closeDocs();
    } else if (ev.key === "Tab") {
      const items = sheetRoots().flatMap(sheetFocusables);
      const at = items.indexOf(document.activeElement);
      ev.preventDefault();
      if (!items.length) sheet.panel.focus();
      else items[at < 0 ? (ev.shiftKey ? items.length - 1 : 0) :
        (at + (ev.shiftKey ? -1 : 1) + items.length) % items.length].focus();
    }
  });
  function fitViewport() {
    const vv = window.visualViewport;
    if (!vv) return;
    // Pinched in to read: the visible part is smaller because it is magnified, not because of a keyboard. Resizing the
    // app to it shrank the layout under the reader's fingers and fought their panning (review C7).
    if (vv.scale > 1.01) return;
    const root = document.documentElement.style;
    root.setProperty("--vvh", `${Math.round(vv.height)}px`);
    // What the keyboard leaves visible, for the sheets fixed over the page (the documents, a comment): their bottom —
    // Save, Cancel — was under the keyboard (W3, review 2026-10-24). iOS may also pan the visible part (offsetTop).
    // Within a few px of the whole window and not panned: no keyboard — iOS can leave visualViewport a little off after
    // it closes, and the sheets kept a sliver of inset (Grok review of 8735c62). Never below 0.
    const whole = Math.abs(window.innerHeight - vv.height) <= 4 && Math.abs(vv.offsetTop) < 1;
    const top = whole ? 0 : Math.max(0, Math.round(vv.offsetTop));
    const bottom = whole ? 0 : Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
    root.setProperty("--vvtop", `${top}px`);
    root.setProperty("--vvbottom", `${bottom}px`);
    const box = document.querySelector("form.composer textarea[name=text]");
    if (box) grow(box);
    document.body.classList.toggle("kbd", keyboardUp());
    if (keyboardUp()) { document.body.classList.toggle("hwkbd", false); hardwareKeys = false; }   // the on-screen keyboard now: its shortcuts are not true
    // iOS scrolls the whole page to show a focused field; the page is already the visible height: put it back
    if (document.body.classList.contains("chatapp") && window.scrollY) window.scrollTo(0, 0);
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitViewport);
    window.visualViewport.addEventListener("scroll", fitViewport);
  }
  // iOS scrolls the page to show a focused field after the last visualViewport event: the whole chat went off screen,
  // the header and the feed above it and only the buttons left (iPhone review I1). The chat page never scrolls itself.
  window.addEventListener("scroll", () => {
    const vv = window.visualViewport;
    if (document.body.classList.contains("chatapp") && window.scrollY && !(vv && vv.scale > 1.01)) window.scrollTo(0, 0);
  }, { passive: true });
  document.addEventListener("focusin", (ev) => {
    if (ev.target.matches && ev.target.matches("form.composer textarea")) setTimeout(fitViewport, 350);
  });

  // A document table with set column widths (web_md: `<!-- columns: … -->` before it) carries them as data-widths,
  // shares of the text width: they become its colgroup's widths here, as the CSP refuses the style attributes.
  function sizeTables() {
    document.querySelectorAll?.("table.md > colgroup[data-widths]:not([data-sized])").forEach(group => {
      const widths = group.dataset.widths.split(" ").map(Number);
      const total = widths.reduce((a, b) => a + b, 0);
      group.dataset.sized = "";
      group.parentElement.style.width = `${total}%`;
      [...group.children].forEach((col, i) => { col.style.width = `${(widths[i] / total) * 100}%`; });
    });
  }

  function start() {
    sizeTables();
    sizeMailHeaders(document);
    if (typeof MutationObserver === "function" && document.body)
      new MutationObserver(sizeTables).observe(document.body, { childList: true, subtree: true });
    manageState(document);
    region("toast", "status");
    region("announce", "status");
    try {
      const message = sessionStorage.getItem(reloadFailure);
      if (message) {
        toast(message, true);
        sessionStorage.removeItem(reloadFailure);
      }
    } catch (e) { /* storage refused: the page still works */ }
    const docsPanel = document.getElementById("docs");
    if (docsPanel) {
      docsPanel.dataset.shown = docsPanel.dataset.poll;
      if (docsPanel.dataset?.docPopout) {
        const savedZoom = docZoomSteps.indexOf(Number(stored(docZoomKey)));
        if (savedZoom >= 0) docZoom = savedZoom;
        applyDocZoom(docsPanel);
      }
    }
    const grid = document.querySelector(".chatgrid");
    if (grid) {
      document.body.classList.add("chatapp");
      const asked = new URL(location.href).searchParams;
      if (asked.has("art") || asked.get("doc") || asked.get("att") || asked.get("dir")) showDocs(true);
      else {
        autoDocs(grid);
        syncSheets();
      }
      window.matchMedia("(max-width: 720px), (pointer: coarse) and (max-height: 520px)")
        .addEventListener("change", () => syncSheets());
      const observer = new ResizeObserver(() => syncSheets());
      observer.observe(grid.parentElement);        // main is the chat-area query container
      const chatPage = !nativeMailSizing && grid.querySelector(".chatpage");
      if (chatPage) new ResizeObserver(() => sizeMailHeaders(chatPage)).observe(chatPage);
    } else if (document.querySelector(".pagebar")) {   // another page: its rail is a sheet on a phone
      window.matchMedia("(max-width: 720px), (pointer: coarse) and (max-height: 520px)")
        .addEventListener("change", () => syncSheets());
      const on = document.querySelector(".tabs a.on");    // the strip of an instance's pages shows the one open
      if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest", inline: "center" });
    }
    fitViewport();
    document.querySelector("[data-reminder-target], [data-approval-target]")?.scrollIntoView({ block: "start" });
    if ("serviceWorker" in navigator) {             // the app's shell: offline page and cached static files
      navigator.serviceWorker.register("/sw.js").catch(() => { /* not over https, or refused: the page works */ });
    }
    syncArtifacts();
    document.querySelectorAll("[data-card-slot]").forEach(slot => {
      for (const card of slot.children) card._src = card.outerHTML;
      syncPinnedCards(slot);
    });
    document.querySelectorAll("[data-poll]").forEach(poll);
    const heartbeat = document.querySelector(".heartbeat[data-poll]");
    if (heartbeat) bindHeartbeat(heartbeat);
    document.querySelectorAll("[data-follow]").forEach(el => { decorate(el); openFeed(el); syncQueue(el); });
    if (queuedReceipts().length) scheduleReceipts(0);
    unreadState();                                  // after openFeed: what it scrolled past is now seen
    document.querySelectorAll(".docview").forEach(decorate);
    document.querySelectorAll(".docview").forEach(initDocView);
    restoreDraft();
    loadDocQuote();
    setupDictation();
    try {
      if (sessionStorage.getItem("shaft.focus-composer")) {
        sessionStorage.removeItem("shaft.focus-composer");
        composer()?.querySelector("textarea[name=text]")?.focus();
      }
    } catch (e) { /* no storage */ }
    document.querySelectorAll("form[data-keep]").forEach(restoreKept);
    notifyButton();
  }
  document.addEventListener("click", (ev) => {
    const link = ev.target.closest?.("[data-popout]");
    if (!link || ev.defaultPrevented || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    let name = link.dataset.popout;
    if (!name) {
      const url = new URL(link.href);
      const instance = url.pathname.split("/")[2];
      const slug = url.searchParams.get("a");
      name = `shaft-artifact-${instance}/${slug}`;
    }
    const popup = window.open(link.href, name, "popup,width=1000,height=760");
    if (!popup) return;
    ev.preventDefault();
    popup.focus();
  });

  // An artifact on the whole screen (web_views.artifacts_page): its stage, so a new version polled into it stays there.
  // The browser's full screen where it has one (Esc leaves it); else, as on the iPhone, the stage over the window,
  // left with the same button or Esc. Either way the frame inside keeps its sandbox: the page around it asks.
  let fullStage = null;
  function stageShown(stage, on) {
    fullStage = on ? stage : null;
    stage.classList.toggle("is-full", on);
    document.documentElement.classList.toggle("artfull", on);
    const b = stage.querySelector("[data-fullscreen]");
    if (b) { b.textContent = on ? "Exit full screen" : "Full screen"; b.setAttribute("aria-pressed", String(on)); }
    const frame = stage.querySelector(DECK_FRAME);
    if (frame) postDeck(frame, "mode", { mode: on ? "present" : "edit" });
  }
  function setStageFullscreen(stage, on) {
    if (!stage) return;
    if (!on) {
      stageShown(stage, false);
      if (document.fullscreenElement === stage) document.exitFullscreen();
      return;
    }
    if (fullStage === stage) return;
    stageShown(stage, true);
    if (stage.requestFullscreen && document.fullscreenEnabled) {
      stage.requestFullscreen().then(() => {
        if (fullStage !== stage && document.fullscreenElement === stage) document.exitFullscreen();
      }).catch(() => { /* The stage is already covering the window. */ });
    }
  }
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("[data-fullscreen]");
    if (!b) return;
    const stage = document.getElementById(b.dataset.fullscreen);
    if (stage) setStageFullscreen(stage, fullStage !== stage);
  });
  let nativeStage = null;
  document.addEventListener("fullscreenchange", () => {
    if (nativeStage === fullStage && nativeStage && document.fullscreenElement !== nativeStage) stageShown(nativeStage, false);
    nativeStage = document.fullscreenElement;
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" || !fullStage || document.fullscreenElement === fullStage
        || document.getElementById("comment-box") || ev.target.closest?.("dialog")) return;
    ev.preventDefault();
    setStageFullscreen(fullStage, false);
  }, true);

  const initialDeck = activeDeck();
  if (initialDeck && deckPresenter(initialDeck))
    document.documentElement.classList.toggle("deckpresenter", true);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

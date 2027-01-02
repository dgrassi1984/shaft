import { actRules, actionDigest, canonicalJSON, conceal, concealValue, cutFacts, inspectPage, localPatterns, ownSubmitAllowed, passwordAllowed, pressKeys, scopeSecrets, sellsSomething } from "./core.mjs";
import { changeGuard, changeSubmit, clearSubmitRules, refuseDuringAction } from "./rules.mjs";

export class TabError extends Error {
  constructor(code, message) {
    super(message ?? code);
    this.code = code;
  }
}

const refs = new Map();
const signals = new Map();
const submitTimers = new Map();
let refusalTimer;
let quietAt = 0;
const waiting = new Set();
const stopped = new Set();
const italian = chrome.i18n.getUILanguage().startsWith("it");
let current;
let queue = Promise.resolve();
let stoppedQueue = Promise.resolve();

const started = Promise.all([
  clearRules().catch(() => {}),   // the alarm that came before them tries again
  chrome.storage.session.get("stoppedRuns").then(({ stoppedRuns }) => {
    for (const run of stoppedRuns ?? []) stopped.add(run);
  }),
  chrome.storage.session.remove("acting"),
  chrome.action.setBadgeText({ text: "" }),
  // A worker that died in the middle of an action may still hold its tab. Another debugger's hold is not ours to end.
  chrome.debugger.getTargets().then(targets => Promise.all(targets.filter(target => target.attached && target.tabId)
    .map(target => letGo({ tabId: target.tabId })))),
]);

// The rules of an action outlive this worker, which the browser may stop before its timer clears them. An alarm wakes it
// again, and comes back until they are gone. 30 seconds is the shortest it may be.
const sweep = "clear-rules";
chrome.alarms.onAlarm.addListener(({ name }) => {
  if (name !== sweep) return;
  queue = queue.then(async () => {   // between actions, never in one
    await started;
    if (Date.now() < quietAt) return;
    await clearRules();
    await chrome.alarms.clear(sweep);
  }).catch(() => {});
});

async function clearRules() {
  await clearSubmitRules();
  const { lent } = await chrome.storage.session.get("lent");
  if (lent === undefined) return;
  await changeGuard(tabs => tabs.filter(id => id !== lent));
  await chrome.storage.session.remove("lent");
}

export function actingBusy() {
  return !!current || signals.size > 0;
}

export async function stoppedRuns() {
  await started;
  await stoppedQueue;
  return [...stopped];
}

export async function restoreStopped(runs) {
  await started;
  for (const run of runs ?? []) stopped.add(run);
  await chrome.storage.session.set({ stoppedRuns: [...stopped] });
}

function fail(code, message) {
  throw new TabError(code, message);
}

function concealResult(state, result) {
  const secret = state.args?.secret;
  if (!result || typeof result !== "object" || typeof secret !== "string" || secret === "") return result;
  const { digest, ...rest } = result;
  const hidden = concealValue(rest, secret);
  return digest === undefined ? hidden : { ...hidden, digest };
}

function bury(state, error) {
  if (error instanceof Error && typeof error.message === "string") {
    const message = conceal(error.message, state.args?.secret);
    if (message !== error.message) error.message = message;
  }
  return error;
}

function check(state, initial = false) {
  if (state.cancelled || stopped.has(state.args.run)) fail(state.dispatched ? "unknown" : "stopped");
  if (state.deadline <= Date.now()) fail(state.dispatched ? "unknown" : "failed", "The browser took too long.");
  if (state.args.expires - Date.now() < (initial ? 8000 : 1)) fail(state.dispatched ? "unknown" : "expired");
}

function raw(state, method, params = {}) {
  return chrome.debugger.sendCommand(state.target, method, params);
}

async function command(state, method, params = {}, dispatch = false) {
  check(state, dispatch && !state.dispatched);
  if (dispatch) state.dispatched = true;
  const result = await raw(state, method, params);
  check(state);
  return result;
}

async function letGo(target) {
  try {
    await chrome.debugger.detach(target);
    return true;
  } catch (error) {
    return /not attached|no tab with/i.test(error.message);
  }
}

// The browser is never left held: a detach that fails is tried again, first at once, then until it works.
async function release(target) {
  for (let tries = 0; tries < 3; tries += 1) {
    if (await letGo(target)) return true;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  const again = async () => {
    if (current?.target.tabId === target.tabId && current.attached || await letGo(target)) return;
    setTimeout(again, 2000);
  };
  setTimeout(again, 2000);
  return false;
}

async function detach(state) {
  if (!state.attached || state.detaching) return state.detaching;
  state.detaching = (async () => {
    state.attached = false;
    if (!await release(state.target)) state.detachFailed = true;
  })();
  await state.detaching;
}

async function stop() {
  const runs = new Set([...signals.values()].map(signal => signal.run));
  for (const state of waiting) runs.add(state.args.run);
  if (current) {
    runs.add(current.args.run);
    current.cancelled = true;
  }
  for (const run of runs) stopped.add(run);
  stoppedQueue = stoppedQueue.catch(() => {}).then(() =>
    chrome.storage.session.set({ stoppedRuns: [...stopped] }));
  const detaching = current ? detach(current) : Promise.resolve();
  await Promise.all([stoppedQueue, detaching, ...Array.from(signals.keys(), clearSignal)]);
}

chrome.debugger.onDetach.addListener((source) => {
  if (current?.target.tabId === source.tabId && (current.attached || current.attaching)) {
    current.attached = false;
    void stop().catch(() => {});
  }
});

chrome.debugger.onEvent.addListener((source, method, params) => {
  const state = current;
  if (!state?.attached || source.tabId !== state.target.tabId) return;
  if (method === "Page.javascriptDialogOpening") {
    state.dialog = params.message;
    // A dialog must be dismissed even if the request has been cancelled in the meantime.
    state.dismissal = raw(state, "Page.handleJavaScriptDialog", { accept: false })
      .catch(() => { state.dialogFailed = true; });
  }
  if (method === "Page.windowOpen") {
    state.windows += 1;
    claimOpened(state);
  }
  if (method === "Page.fileChooserOpened") state.blocked = true;
  // A file the page made itself has no response to refuse: it is reported, not blocked.
  if (method === "Page.downloadWillBegin") state.downloaded = true;
  if (method === "Network.loadingFailed" && params.errorText === "net::ERR_BLOCKED_BY_CLIENT" &&
      // While something is only filled in, a script's check of it is stopped too: no sign that a form was sent.
      (params.type === "Document" || state.args.destination !== "")) state.blocked = true;
});

// The browser names the selected tab as the opener, not the one that opened it, so the page's own word that it opens a
// window is what makes a new tab the action's. It comes up selected: the operator's tab goes back in front at once.
function claimOpened(state) {
  while (state.created.length && state.windows > state.opened.length) {
    const tab = state.created.shift();
    state.opened.push(tab.id);
    const before = state.selected.get(tab.windowId);
    if (tab.active && before !== undefined) void chrome.tabs.update(before, { active: true }).catch(() => {});
  }
}

chrome.tabs.onCreated.addListener(tab => {
  if (!current?.dispatched) return;
  current.created.push(tab);
  claimOpened(current);
});
chrome.tabs.onRemoved.addListener(tab => {
  refs.delete(tab);
  void clearSignal(tab);
  clearTimeout(submitTimers.get(tab)?.timer);
  submitTimers.delete(tab);
  void changeSubmit(tab, false).catch(() => {});
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.shaftStop !== true) return;
  const popup = sender.url === chrome.runtime.getURL("popup.html");
  if (!popup && (!sender.tab || signals.get(sender.tab.id)?.run !== message.run)) return;
  void stop().then(() => sendResponse(true), () => sendResponse(false));
  return true;
});

function drawStrip(who, run, italian) {
  globalThis.shaftStrip?.remove();
  if (!run) return;
  const host = document.createElement("div");
  globalThis.shaftStrip = host;
  host.id = "shaft-browser-signal";
  host.style.cssText = "all:initial!important;position:fixed!important;top:0!important;left:0!important;right:0!important;z-index:2147483647!important;pointer-events:none!important";
  const shadow = host.attachShadow({ mode: "closed" });
  const strip = document.createElement("div");
  host.addEventListener("mousedown", event => { event.preventDefault(); event.stopPropagation(); });
  strip.style.cssText = "font:14px system-ui;color:white;background:#202632;padding:6px 12px;display:flex;align-items:center;justify-content:center;gap:12px";
  strip.textContent = italian ? `SHAFT · ${who} sta usando questa scheda` : `SHAFT · ${who} is using this tab`;
  const button = document.createElement("button");
  button.style.cssText = "font:inherit;pointer-events:auto;cursor:pointer";
  button.textContent = italian ? "Ferma" : "Stop";
  button.addEventListener("click", event => {
    if (event.isTrusted) {
      event.stopPropagation();
      void chrome.runtime.sendMessage({ shaftStop: true, run });
    }
  });
  strip.append(button);
  shadow.append(strip);
  document.documentElement.append(host);
  setTimeout(() => host.remove(), 30_000);
}

async function updateBadge() {
  const acting = Array.from(signals, ([tab, signal]) => ({ tab, who: signal.who, title: signal.title }));
  await chrome.storage.session.set({ acting });
  await chrome.action.setBadgeText({ text: acting.length ? "ON" : "" });
}

async function clearSignal(tab) {
  const previous = signals.get(tab);
  if (!previous) return;
  clearTimeout(previous.timer);
  signals.delete(tab);
  await Promise.all([
    updateBadge(),
    chrome.scripting.executeScript({ target: { tabId: tab }, world: "ISOLATED", func: drawStrip, args: ["", "", italian] }).catch(() => {}),
  ]);
}

async function signal(state, tab) {
  check(state);
  const { who, run } = state.args;
  clearTimeout(signals.get(tab.id)?.timer);
  signals.set(tab.id, { who, run, title: tab.title, timer: setTimeout(() => void clearSignal(tab.id), 30_000) });
  await updateBadge();
  check(state);
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, world: "ISOLATED", func: drawStrip, args: [who, run, italian] });
  check(state);
}

async function world(state) {
  const { frameTree: { frame } } = await command(state, "Page.getFrameTree");
  if (!/^https?:/i.test(frame.url) || localPatterns.some(pattern => new RegExp(pattern, "i").test(frame.url))) fail("no-access");
  const { executionContextId } = await command(state, "Page.createIsolatedWorld", {
    frameId: frame.id, worldName: "SHAFT",
  });
  return { doc: frame.loaderId, context: executionContextId, frame: frame.id };
}

const inspection = `function(mode, arg) { return (${inspectPage.toString()}).call(this, mode, arg, undefined, ${sellsSomething.toString()}, ${canonicalJSON.toString()}, ${scopeSecrets.toString()}, ${conceal.toString()}, ${concealValue.toString()}); }`;

async function evaluate(state, page, expression, returnByValue = false) {
  const { result, exceptionDetails } = await command(state, "Runtime.evaluate", {
    expression, contextId: page.context, returnByValue,
  });
  if (exceptionDetails) fail("failed", conceal(`The page check failed: ${exceptionDetails.exception?.description ?? exceptionDetails.text}`, state.args.secret));
  return result;
}

async function call(state, objectId, fn, args, returnByValue = true, userGesture = false) {
  const { result, exceptionDetails } = await command(state, "Runtime.callFunctionOn", {
    objectId, functionDeclaration: fn, arguments: args, returnByValue, userGesture,
  });
  if (exceptionDetails) fail("failed", conceal(`The page check failed: ${exceptionDetails.exception?.description ?? exceptionDetails.text}`, state.args.secret));
  return result;
}

// Vivaldi may leave a tab opened in the background 0 by 0 until it is first shown: nothing in it can be hit. The size
// given here ends when the debugger lets go.
async function giveSize(state, page) {
  const empty = async () => (await evaluate(state, page, "!innerWidth || !innerHeight", true)).value;
  if (!await empty()) return;
  await command(state, "Emulation.setDeviceMetricsOverride", { width: 1280, height: 800, deviceScaleFactor: 0, mobile: false });
  for (let tries = 0; tries < 20 && await empty(); tries += 1) await new Promise(resolve => setTimeout(resolve, 50));
}

async function resolve(state, page, ref) {
  const result = await command(state, "DOM.resolveNode", { backendNodeId: ref, executionContextId: page.context })
    .catch(error => { check(state); throw new TabError("no-element", error.message); });
  if (!result.object.objectId) fail("no-element");
  return result.object.objectId;
}

async function look(state, page) {
  refs.delete(state.target.tabId);
  const root = await evaluate(state, page, "document");
  const object = await call(state, root.objectId, inspection, [
    { value: "look" }, { value: { secret: typeof state.args.secret === "string" ? state.args.secret : "" } },
  ], false);
  const data = (await call(state, object.objectId,
    "function() { const {nodes, ...data} = this; return data; }", [])).value;
  const nodes = await call(state, object.objectId, "function() { return this.nodes; }", [], false);
  const { result: properties } = await command(state, "Runtime.getProperties", { objectId: nodes.objectId, ownProperties: true });
  const handles = new Map(properties.filter(property => /^\d+$/.test(property.name))
    .map(property => [Number(property.name), property.value.objectId]));
  const valid = new Set();
  const rows = data.outline.filter(row => row.index !== undefined);
  for (let offset = 0; offset < rows.length; offset += 64) {
    await Promise.all(rows.slice(offset, offset + 64).map(async row => {
      const { node } = await command(state, "DOM.describeNode", { objectId: handles.get(row.index) });
      delete row.index;
      row.ref = node.backendNodeId;
      valid.add(row.ref);
    }));
  }
  const after = await world(state);
  if (after.doc !== page.doc) fail("changed");
  state.nextRefs = { doc: page.doc, valid };
  return { ...data, doc: page.doc };
}

const withRef = new Set(["click", "type", "press", "select", "password"]);
function validateAction(args) {
  if (!withRef.has(args.action) && !["scroll", "back", "show"].includes(args.action)) fail("not-allowed");
  if (args.action === "press" && !Object.hasOwn(pressKeys, args.key)) fail("not-allowed");
  if (args.action === "type" && typeof args.text !== "string") fail("not-allowed");
  if (args.action === "password" && (typeof args.secret !== "string" || args.secret === "")) fail("not-allowed");
  if (args.action === "select" && typeof args.option !== "string") fail("not-allowed");
}

async function targetObject(state, page) {
  const { args } = state;
  if (!withRef.has(args.action) && !args.ref) return (await evaluate(state, page, "document")).objectId;
  const last = refs.get(state.target.tabId);
  if (!last || !last.valid.has(args.ref) || last.doc !== page.doc) fail("no-element");
  const object = await resolve(state, page, args.ref);
  if (!(await call(state, object, inspection, [{ value: "connected" }, { value: null }])).value) fail("no-element");
  return object;
}

async function facts(state, page, object) {
  const data = (await call(state, object, inspection, [
    { value: "facts" }, { value: { ...state.args, doc: page.doc } },
  ])).value;
  if (state.args.action === "select" && !data.selectValid) fail("not-allowed");
  const digest = await actionDigest(data.facts, state.args, data.kept);
  return { args: { ...state.args, doc: page.doc }, expected: canonicalJSON([data.facts, data.kept]),
    facts: cutFacts(data.facts), digest };
}

function allowed(state, data) {
  const { facts } = data;
  const { args } = state;
  const submits = facts.submits || args.action === "press" && args.key === "Enter";
  const typing = args.action === "password" && passwordAllowed(facts);
  const ownSubmit = ownSubmitAllowed(facts, args);
  // Enter in the password field submits it. Every other action on a sensitive field stays refused; a card or a code always does.
  const onSensitive = facts.sensitive && !typing &&
    !(ownSubmit && args.action === "press" && args.key === "Enter" && facts.sensitive === "password");
  if (facts.disabled || onSensitive || facts.type === "file" || facts.download ||
      submits && facts.form?.files ||
      submits && facts.form?.sensitive && !ownSubmit ||
      facts.href && (!/^https?:/i.test(facts.href) || localPatterns.some(pattern => new RegExp(pattern, "i").test(facts.href)))) {
    fail("not-allowed");
  }
  if (args.action === "type" && !facts.editable) fail("not-allowed");
  if (args.action === "password" && !typing) fail("not-allowed");
  // Such a key changes the choice in these, which only the browser's own keyboard does: select is there for lists.
  if (args.action === "press" && /^(Arrow|Page|Home|End)/.test(args.key) && (facts.tag === "select" ||
      facts.tag === "input" && !["text", "search", "tel", "url", "email", ""].includes(facts.type))) fail("not-allowed");
}

async function hit(state, object) {
  const { point, seen } = (await call(state, object, inspection, [{ value: "hit" }, { value: null }])).value;
  if (!point) throw new TabError("covered", JSON.stringify(seen));
  return point;
}

// The page's own code runs inside this call: from here on the action may have happened. The page is held to what was
// approved at the start of the call, and again after its handlers and before the step that counts.
async function perform(state, object, mode, arg, data) {
  check(state, !state.dispatched);
  state.dispatched = true;
  const { value } = await call(state, object, inspection, [{ value: mode }, { value: { ...arg, ...(data &&
    { args: data.args, expected: data.expected }) } }], true, mode === "click" || mode === "press");   // as with real input
  if (value === "changed") {
    state.dispatched = false;
    fail("changed");
  }
  if (value !== "done") fail("unknown");
}

async function prepareSubmit(state) {
  const { args } = state;
  // Even focus emulation and drawing the strip can run page handlers.
  if (args.approved !== true) {
    clearTimeout(submitTimers.get(state.target.tabId)?.timer);
    await changeSubmit(state.target.tabId, true);
    state.submit = true;
  } else {
    const prior = submitTimers.get(state.target.tabId);
    if (prior) {
      await new Promise(resolve => setTimeout(resolve, Math.max(0, prior.until - Date.now())));
      check(state);
      clearTimeout(prior.timer);
      submitTimers.delete(state.target.tabId);
      await changeSubmit(state.target.tabId, false);
    }
  }
  check(state);
}

async function goBack(state) {
  const history = await command(state, "Page.getNavigationHistory");
  if (history.currentIndex > 0) await command(state, "Page.navigateToHistoryEntry", {
    entryId: history.entries[history.currentIndex - 1].id,
  }, true);
}

async function settled(state) {
  const end = Date.now() + 4000;
  // What the action sets off, or the browser refuses, comes a moment later, and later still on a busy Mac.
  await new Promise(resolve => setTimeout(resolve, 600));
  let tab, loading;
  do {
    await new Promise(resolve => setTimeout(resolve, 200));
    check(state);
    tab = await chrome.tabs.get(state.target.tabId);
    loading = tab.status !== "complete";
    for (const id of state.opened) loading ||= (await chrome.tabs.get(id).catch(() => null))?.status === "loading";
    check(state);
  } while (loading && Date.now() < end);
  return tab;
}

async function act(state, page, object) {
  const { args } = state;
  if (withRef.has(args.action)) {
    await command(state, "DOM.scrollIntoViewIfNeeded", { objectId: object });
    if (args.action !== "click") await command(state, "DOM.focus", { objectId: object });
  }
  const data = await facts(state, page, object);
  if (args.digest !== data.digest) fail("changed");
  allowed(state, data);
  if (withRef.has(args.action)) {
    const here = await world(state);
    if (here.doc !== page.doc) fail("changed");
  }
  switch (args.action) {
    case "click": {
      let point;
      for (let tries = 3; !point; tries -= 1) {   // a page still settling can cover it for a moment
        try {
          point = await hit(state, object);
        } catch (error) {
          if (error.code !== "covered" || tries <= 1) throw error;
          await new Promise(resolve => setTimeout(resolve, 250));
        }
      }
      await call(state, object, inspection, [{ value: "hover" }, { value: point }]);
      // Moving the pointer runs the page's code: what is under it must still be what was approved.
      const afterMove = await hit(state, object);
      if (point.x !== afterMove.x || point.y !== afterMove.y || (await facts(state, page, object)).digest !== args.digest) fail("changed");
      await perform(state, object, "click", { point }, data);
      break;
    }
    case "password":
    case "type": {
      if (!(await call(state, object, inspection, [{ value: "selectAll" }, { value: null }])).value ||
          !(await call(state, object, inspection, [{ value: "active" }, { value: null }])).value) fail("changed");
      const entered = args.action === "password" ? args.secret : args.text;
      const text = data.facts.tag === "input" ? entered.replace(/[\r\n]/g, "") : entered;
      await perform(state, object, "insert", { text }, data);
      state.differs = !(await call(state, object, inspection, [{ value: "holds" }, { value: text }])).value;
      break;
    }
    case "press":
      if (!(await call(state, object, inspection, [{ value: "active" }, { value: null }])).value) fail("changed");
      await perform(state, object, "press", { key: args.key, code: pressKeys[args.key] }, data);
      break;
    case "select": {
      // Not with the keyboard: on a Mac that opens a native menu over whatever the operator is using.
      await perform(state, object, "choose", { select: data.facts.select }, data);
      break;
    }
    case "scroll": {
      const direction = args.key || args.text || args.option;
      if (!["up", "down", "PageUp", "PageDown"].includes(direction)) fail("not-allowed");
      await perform(state, object, "scroll", { direction });
      break;
    }
    case "back":
      await goBack(state);
      break;
    case "show":
      check(state, true);
      state.dispatched = true;
      await chrome.tabs.update(state.target.tabId, { active: true });
      break;
  }
  let tab = await settled(state);
  if (state.blocked) {
    // A refused page leaves an error page in its place, where nothing works: return to the one it came from.
    const { frameTree: { frame } } = await command(state, "Page.getFrameTree");
    if (frame.unreachableUrl) {
      await goBack(state);
      tab = await settled(state);
    }
  }
  await state.dismissal;
  check(state);
  if (state.dialogFailed) fail("unknown");
  // The action is done: a page that cannot show the strip, such as an error page, does not undo it.
  if (/^https?:/i.test(tab.url)) await signal(state, tab).catch(() => {});
  check(state);
  const secret = args.secret;
  return { done: true, url: conceal(tab.url, secret), ...(state.dialog !== undefined ? { dialog: conceal(state.dialog, secret) } : {}),
    ...(state.blocked ? { blocked: true } : {}),
    ...(state.differs ? { differs: true } : {}), ...(state.downloaded ? { downloaded: true } : {}), ...(state.opened.length ? { opened: state.opened } : {}) };
}

async function operation(state, op, getTab) {
  check(state, true);
  const tab = await getTab(state.args.tab);
  check(state);
  if (tab.discarded || tab.frozen) fail("asleep");
  if (!/^https?:/i.test(tab.url) || localPatterns.some(pattern => new RegExp(pattern, "i").test(tab.url))) fail("no-access");
  current = state;
  let wasGuarded = false;
  try {
    await chrome.alarms.create(sweep, { delayInMinutes: 0.5, periodInMinutes: 0.5 });
    if (op === "act") {
      await prepareSubmit(state);
      const open = await chrome.tabs.query({});
      const others = open.map(tab => tab.id);
      state.selected = new Map(open.filter(tab => tab.active).map(tab => [tab.windowId, tab.id]));
      clearTimeout(refusalTimer);
      state.refusing = true;
      await refuseDuringAction(actRules(tab.id, tab.url, others, state.args.never ?? [], state.args.approved === true,
        state.args.account !== undefined ? String(state.args.destination ?? "") : state.args.destination,
        state.args.secret ?? state.args.hide));
    }
    wasGuarded = (await chrome.declarativeNetRequest.getSessionRules())
      .some(rule => rule.id < 100 && rule.condition.tabIds.includes(tab.id));
    if (!wasGuarded) {
      await chrome.storage.session.set({ lent: tab.id });
      await changeGuard(tabs => [...tabs, tab.id]);
    }
    state.guarded = true;
    check(state);
    state.attaching = true;
    await chrome.debugger.attach(state.target, "1.3");
    state.attaching = false;
    state.attached = true;
    check(state);
    await command(state, "Page.enable");
    if (op === "act") await command(state, "Emulation.setFocusEmulationEnabled", { enabled: true });
    await signal(state, tab);
    const page = await world(state);
    await giveSize(state, page);
    if (op === "look") {
      const result = await look(state, page);
      await signal(state, tab);
      return result;
    }
    validateAction(state.args);
    const object = await targetObject(state, page);
    if (op === "facts") {
      const data = await facts(state, page, object);
      await signal(state, tab);
      return { facts: data.facts, digest: data.digest };
    }
    await command(state, "Page.setInterceptFileChooserDialog", { enabled: true });
    await command(state, "Network.enable");
    return await act(state, page, object);
  } finally {
    await detach(state);
    if (state.guarded && !wasGuarded) {
      await changeGuard(tabs => tabs.filter(id => id !== tab.id))
        .then(() => chrome.storage.session.remove("lent"), () => { state.detachFailed = true; });
    }
    quietAt = Date.now() + 2000;
    if (state.refusing) refusalTimer = setTimeout(() => void refuseDuringAction().catch(() => {}), 2000);
    if (state.submit) {
      const until = Date.now() + 2000;
      const timer = setTimeout(() => {
        submitTimers.delete(tab.id);
        void changeSubmit(tab.id, false).catch(() => {});
      }, 2000);
      submitTimers.set(tab.id, { timer, until });
    }
    if (current === state) current = undefined;
  }
}

export function browserOperation(op, args, getTab) {
  const state = { args, target: { tabId: args?.tab }, deadline: Date.now() + 21_000, opened: [], created: [], windows: 0 };
  if (!args || typeof args.run !== "string" || typeof args.who !== "string" || !Number.isFinite(args.expires)) {
    return Promise.reject(new TabError("not-allowed"));
  }
  waiting.add(state);
  const work = queue.then(async () => {
    await started;
    try {
      const result = await operation(state, op, getTab);
      check(state);
      if (state.detachFailed) fail(state.dispatched ? "unknown" : "failed", "The browser did not let go of the tab.");
      if (state.nextRefs) refs.set(state.target.tabId, state.nextRefs);
      return concealResult(state, result);
    } catch (error) {
      try {
        check(state);
      } catch (later) {
        throw bury(state, later);
      }
      if (state.dispatched) fail("unknown");
      throw bury(state, error);
    } finally {
      waiting.delete(state);
    }
  });
  queue = work.catch(() => {});
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => {
      state.deadline = 0;
      void detach(state);
      reject(new TabError(state.dispatched ? "unknown" : "failed", "The browser took too long."));
    }, Math.max(0, state.deadline - Date.now()));
  });
  return Promise.race([work, timeout]).finally(() => clearTimeout(timer));
}

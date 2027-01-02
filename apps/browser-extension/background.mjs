import { codeVersion, googleExport, inspectPage, isHTML, textLimit, truncate } from "./core.mjs";
import { actingBusy, browserOperation, restoreStopped, stoppedRuns, TabError } from "./act.mjs";
import { changeGuard } from "./rules.mjs";

const allURLs = { origins: ["<all_urls>"] };
const allowedURL = /^(https?|file):/i;
const pdfLimit = 20 * 1024 * 1024;
const downloadTimeout = 25_000;
const loadTimeout = 25_000;
// Background tabs SHAFT opened and the operator has not used yet: beyond this many, the oldest is closed.
const openedLimit = 10;
// How often the running code is compared with the one the SHAFT app last installed.
const refreshEvery = 60_000;
const retryReload = 3_600_000;
const settleAfter = 3_000;
let answering = 0;
let answeredAt = 0;
let port;
let reconnectDelay = 250;

chrome.runtime.onInstalled.addListener(({ reason }) => {
  if (reason === "install") chrome.tabs.create({ url: chrome.runtime.getURL("first-run.html") });
});
chrome.permissions.onAdded.addListener(sendHello);
chrome.permissions.onRemoved.addListener(sendHello);
chrome.runtime.onStartup.addListener(connect);
// A tab the operator selects becomes his: SHAFT no longer counts it, so it never closes it.
chrome.tabs.onActivated.addListener(({ tabId }) => void forget(tabId));
chrome.tabs.onRemoved.addListener(tabId => void forget(tabId));
connect();
setInterval(() => void refresh(), refreshEvery);

// The SHAFT app updates these files in place, and the browser keeps running the old worker, even after a restart.
// The files are read from disk each time: when they are another version, the extension reloads itself. A reload that
// did not help is tried again after an hour, not every minute.
async function refresh() {
  const disk = await fetch(chrome.runtime.getURL("manifest.json"), { cache: "no-store" })
    .then(response => response.json()).then(manifest => manifest.version, () => null);
  if (!disk || disk === codeVersion || busy()) return;
  const { reloaded } = await chrome.storage.local.get("reloaded");
  if (reloaded?.version === disk && Date.now() - reloaded.at < retryReload) return;
  // A reload forgets the session: the next worker takes over the tabs SHAFT opened, and their guard.
  const [opened, rules, stopped] = await Promise.all([openedTabs(), chrome.declarativeNetRequest.getSessionRules(), stoppedRuns()]);
  const carried = { opened, guarded: rules.find(rule => rule.id < 100)?.condition.tabIds ?? [], stopped, at: Date.now() };
  await chrome.storage.local.set({ reloaded: { version: disk, at: Date.now() }, carried });
  if (busy()) {   // a request came in meanwhile: nothing was reloaded, so nothing is carried and the next look tries again
    await chrome.storage.local.remove(["reloaded", "carried"]);
    return;
  }
  chrome.runtime.reload();
}

// Answering, or so shortly after that the app may still be passing the answer on.
function busy() {
  return answering > 0 || actingBusy() || Date.now() - answeredAt < settleAfter;
}

async function takeOver() {
  const { carried } = await chrome.storage.local.get("carried");
  if (!carried) return;
  await chrome.storage.local.remove("carried");
  if (Date.now() - carried.at > 60_000) return;   // not from a reload just now: another run's tab ids mean nothing here
  await restoreStopped(carried.stopped);
  const open = await chrome.tabs.query({});
  await changeGuard(tabs => [...new Set([...open.map(tab => tab.id).filter(id => carried.guarded.includes(id)), ...tabs])]);
  await changeOpened(async tabs => {
    // Selected by the operator in the meantime: it is his.
    const unused = (await chrome.tabs.query({ active: false })).map(tab => tab.id);
    return [...new Set([...carried.opened.filter(id => unused.includes(id)), ...tabs])];
  });
}

function connect() {
  if (port) return;
  const native = chrome.runtime.connectNative("com.shaft.browser");
  port = native;
  native.onMessage.addListener(message => {
    if (["linked", "unpaired", "offline"].includes(message.state)) {
      reconnectDelay = 250;
      void chrome.storage.session.set({ linkState: message.state });
    } else if (typeof message.id === "string" && /^[a-f0-9]{32}$/i.test(message.id)) {
      void answer(native, message);
    }
  });
  native.onDisconnect.addListener(() => {
    // Reading lastError suppresses Chromium's unchecked error for an uninstalled host.
    void chrome.runtime.lastError;
    port = undefined;
    void chrome.storage.session.set({ linkState: "offline" });
    setTimeout(connect, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 20_000);
  });
  void sendHello();
}

async function sendHello() {
  const native = port;
  if (!native) return;
  const allSites = await chrome.permissions.contains(allURLs);
  if (port !== native) return;
  const userAgent = navigator.userAgent;
  const browser = /Vivaldi\//.test(userAgent) ? "Vivaldi" :
    /Edg\//.test(userAgent) ? "Edge" : navigator.brave ? "Brave" :
    /Chromium\//.test(userAgent) ? "Chromium" : "Chrome";
  native.postMessage({ hello: 1, browser, version: codeVersion, all_sites: allSites });
}

async function checkAccess() {
  if ((await chrome.storage.local.get("paused")).paused) {
    throw new TabError("no-access", "SHAFT browser access is paused.");
  }
  if (!await chrome.permissions.contains(allURLs)) {
    throw new TabError("no-access", "Allow access to all tabs in the SHAFT extension.");
  }
}

async function answer(native, { id, op, args }) {
  let response;
  answering += 1;
  try {
    await takenOver;
    if (!["look", "facts", "act"].includes(op)) await checkAccess();
    let result;
    switch (op) {
      case "tabs": result = await listTabs(); break;
      case "read": result = await readTab(await getTab(args?.tab)); break;
      case "image": result = await imageTab(await getTab(args?.tab)); break;
      case "open": result = await openPage(args?.url); break;
      case "close": result = await closeOpened(args?.tab); break;
      case "look": case "facts": case "act":
        result = await browserOperation(op, args, async tab => {
          await checkAccess();
          return getTab(tab);
        });
        break;
      default: throw new TabError("failed", "Unknown browser operation.");
    }
    try {
      await checkAccess();
    } catch (error) {
      if (op === "act") throw new TabError("unknown", "Browser access changed during the action.");
      throw error;
    }
    response = { id, ok: true, result };
  } catch (error) {
    response = error instanceof TabError
      ? { id, ok: false, error: error.code, message: error.message }
      : { id, ok: false, error: "failed", message: "The browser could not complete the request." };
  } finally {
    answering -= 1;
    answeredAt = Date.now();
  }
  if (port === native) native.postMessage(response);
}

async function listTabs() {
  const [tabs, focused, mine] = await Promise.all([
    chrome.tabs.query({}),
    chrome.windows.getLastFocused({ windowTypes: ["normal", "popup"] }).catch(() => null),
    openedTabs(),
  ]);
  return { tabs: tabs.filter(tab => !tab.incognito && allowedURL.test(tab.url ?? "")).map(tab => ({
    tab: tab.id, window: tab.windowId, title: tab.title ?? "", url: tab.url,
    active: tab.active, focused: tab.windowId === focused?.id,
    last_used: tab.lastAccessed ? Math.round(tab.lastAccessed) : null, asleep: tab.discarded || Boolean(tab.frozen),
    shaft: mine.includes(tab.id),
  })) };
}

async function openedTabs() {
  return (await chrome.storage.session.get("opened")).opened ?? [];
}

// Every change to the list of opened tabs runs one after another, so an open never writes back a stale list.
let openedQueue = Promise.resolve();
function changeOpened(change) {
  const next = openedQueue.then(async () => {
    const opened = await openedTabs();
    const changed = await change(opened);
    if (changed) await chrome.storage.session.set({ opened: changed });
  });
  openedQueue = next.catch(() => {});
  return next;
}

function forget(id) {
  return changeOpened(opened => {
    if (!opened.includes(id)) return null;
    void chrome.tabs.update(id, { autoDiscardable: true }).catch(() => {});
    return opened.filter(tab => tab !== id);
  });
}

// Closes a tab SHAFT opened, unless the operator has it selected: then it is his and stays.
async function closeIfUnused(id) {
  const tab = await chrome.tabs.get(id).catch(() => null);
  if (!tab) return true;
  if (tab.active) return false;
  await chrome.tabs.remove(id);
  return true;
}

// Opens a page in a new background tab of a window that is already open. It never creates or focuses a window and
// never selects the tab, so the browser stays behind whatever the operator is using. Before the page loads, the tab
// may not go to a local, private or tailnet address, through a redirect either.
async function openPage(url) {
  if (typeof url !== "string" || !/^https?:\/\//i.test(url)) {
    throw new TabError("failed", "Only http and https pages can be opened.");
  }
  const [last, windows] = await Promise.all([
    chrome.windows.getLastFocused({ windowTypes: ["normal"] }).catch(() => null),
    chrome.windows.getAll({ windowTypes: ["normal"] }),
  ]);
  // A minimized window could be brought back on screen: prefer one that is already showing.
  const usable = windows.filter(window => !window.incognito);
  const target = (last && !last.incognito && last.state !== "minimized" ? last : null) ??
    usable.find(window => window.state !== "minimized") ?? usable[0];
  if (!target) throw new TabError("no-window", "The browser has no open window.");
  const created = await chrome.tabs.create({ windowId: target.id, url: "about:blank", active: false });
  let evicted = [];
  await changeOpened(async opened => {
    // Selected by the operator before it was recorded: it is his.
    const now = await chrome.tabs.get(created.id).catch(() => null);
    const mine = now && !now.active ? [created.id] : [];
    const all = [...opened.filter(tab => tab !== created.id), ...mine];
    evicted = all.slice(0, -openedLimit);
    return all.slice(-openedLimit);
  });
  for (const old of evicted) await closeIfUnused(old).catch(() => {});
  try {
    await changeGuard(tabs => [...tabs, created.id]);
  } catch {
    await closeIfUnused(created.id).catch(() => {});
    throw new TabError("failed", "The browser could not guard the new tab.");
  }
  // Memory savers would put it to sleep before it is read.
  try {
    await chrome.tabs.update(created.id, { url, autoDiscardable: false });
  } catch {
    // Closed while it was being guarded: its removal came before the rule.
    await changeGuard(tabs => tabs.filter(id => id !== created.id)).catch(() => {});
    throw new TabError("no-tab", "The new tab was closed before the page loaded.");
  }
  const tab = await loaded(created.id);
  if (!tab) throw new TabError("no-tab", "The new tab was closed before the page loaded.");
  const landed = tab.url && tab.url !== "about:blank" ? tab.url : "";
  return { tab: tab.id, window: tab.windowId, url: landed || tab.pendingUrl || url, title: tab.title ?? "",
    loading: !ready(tab) };
}

chrome.tabs.onRemoved.addListener(tabId =>
  void changeGuard(tabs => tabs.includes(tabId) ? tabs.filter(id => id !== tabId) : tabs).catch(() => {}));

function ready(tab) {
  return tab.status === "complete" && Boolean(tab.url) && tab.url !== "about:blank" && !tab.pendingUrl;
}

function loaded(id) {
  return new Promise(resolve => {
    let finished = false;
    const timer = setTimeout(() => void finish(), loadTimeout);
    function updated(tabId, _change, tab) {
      if (tabId === id && ready(tab)) void finish();
    }
    function removed(tabId) {
      if (tabId === id) void finish();
    }
    async function finish() {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(updated);
      chrome.tabs.onRemoved.removeListener(removed);
      resolve(await chrome.tabs.get(id).catch(() => null));
    }
    chrome.tabs.onUpdated.addListener(updated);
    chrome.tabs.onRemoved.addListener(removed);
    chrome.tabs.get(id).then(tab => {
      if (ready(tab)) void finish();
    }, () => void finish());
  });
}

// Only a tab SHAFT opened and the operator never selected.
async function closeOpened(id) {
  if (!Number.isSafeInteger(id) || !(await openedTabs()).includes(id)) {
    throw new TabError("no-access", "SHAFT closes only the tabs it opened.");
  }
  if (!await closeIfUnused(id)) throw new TabError("no-access", "The operator has this tab selected.");
  await forget(id);
  return { closed: true };
}

async function getTab(id) {
  const tab = Number.isSafeInteger(id) && await chrome.tabs.get(id).catch(() => null);
  if (!tab) throw new TabError("no-tab", "That tab is no longer open.");
  if (tab.incognito || !allowedURL.test(tab.url ?? "") ||
      (tab.url.startsWith("file:") && !await chrome.extension.isAllowedFileSchemeAccess())) {
    throw new TabError("no-access", "SHAFT cannot access that tab.");
  }
  return tab;
}

async function unchanged(tab) {
  const current = await getTab(tab.id);
  // A Google editor rewrites its own address while the operator scrolls: the same file is the same tab.
  const same = googleExport(tab.url)?.url;
  if ((current.url !== tab.url && (!same || googleExport(current.url)?.url !== same)) || current.windowId !== tab.windowId) {
    throw new TabError("failed", "The tab changed during the request. Try again.");
  }
  return current;
}

// Runs in an isolated world. Read only the rendered document and DOM selection.
function readFrame(limit) {
  const text = document.body?.innerText ?? "";
  const selectingInput = document.activeElement?.matches("input, textarea");
  const selection = window === window.top && !selectingInput ? window.getSelection() : null;
  const pdfViewer = document.body?.children.length === 1 &&
    document.body.firstElementChild.matches('embed[type="application/pdf"]');
  return {
    text: text.slice(0, limit * 2 + 1),
    selection: selection?.rangeCount ? selection.getRangeAt(0).toString().slice(0, limit * 2 + 1) : "",
    pdf: document.contentType === "application/pdf" || pdfViewer,
    url: location.href,
  };
}

async function readTab(tab) {
  const metadata = { url: tab.url, title: tab.title ?? "" };
  const exportFile = googleExport(tab.url);
  let result;
  if (exportFile) {
    // Google answers, not the page: this also reads a tab the browser put to sleep.
    result = await download(exportFile.url, exportFile.kind);
  } else {
    if (tab.discarded || tab.frozen) throw new TabError("asleep", "That tab is asleep. Open it first.");
    let frames;
    try {
      frames = await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true }, func: readFrame, args: [textLimit],
      });
    } catch {
      // The built-in PDF viewer can make the document unavailable to scripting.
      frames = [];
    }
    const top = frames.find(frame => frame.frameId === 0)?.result;
    if (!top) {
      await unchanged(tab);
      result = await download(tab.url, "pdf", !/\.pdf$/i.test(new URL(tab.url).pathname));
    } else if (top.url !== tab.url) {
      throw new TabError("failed", "The tab changed during the request. Try again.");
    } else if (top.pdf) {
      result = await download(tab.url, "pdf");
    } else {
      // Each inner frame keeps its own address: the server leaves out the ones of a site the operator blocked.
      const inner = [];
      let room = 2 * textLimit - top.text.length;
      for (const frame of frames) {
        if (room <= 0) break;
        if (frame.frameId !== 0 && frame.result?.text) {
          const shortened = frame.result.text.slice(0, room);
          inner.push({ url: frame.result.url, text: shortened });
          room -= shortened.length;
        }
      }
      const page = truncate(top.text);
      const selection = truncate(top.selection);
      result = { kind: "page", ...page, frames: inner, selection: selection.text, truncated: page.truncated || selection.truncated };
    }
  }
  await unchanged(tab);
  return { ...metadata, ...result };
}

async function download(url, kind, probing = false) {
  const signal = AbortSignal.timeout(downloadTimeout);
  const redirect = kind === "pdf" ? "error" : "follow";
  const response = await fetch(url, { credentials: "include", redirect, signal }).catch(() => null);
  if (!response?.ok) {
    await response?.body?.cancel();
    throw new TabError(probing ? "no-access" : "blocked-download",
      probing ? "SHAFT cannot read that tab." : "The site refused the download.");
  }
  const contentType = response.headers.get("content-type") ?? "";
  const reader = response.body?.getReader();
  if (!reader) throw new TabError("blocked-download", "The site returned an empty download.");
  try {
    if (kind === "pdf") {
      const chunks = [];
      let size = 0;
      let header = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.length;
        if (size > pdfLimit) throw new TabError("too-large", "The PDF is larger than 20 MB.");
        chunks.push(value);
        if (header.length < 1024) {
          header += new TextDecoder().decode(value.subarray(0, 1024 - header.length));
          if (isHTML(contentType, header) || (header.length >= 1024 && !header.includes("%PDF-"))) break;
        }
      }
      if (!header.includes("%PDF-") || isHTML(contentType, header)) {
        throw new TabError(probing ? "no-access" : "blocked-download",
          probing ? "SHAFT cannot read that tab." : "The site did not return a PDF.");
      }
      const bytes = new Uint8Array(await new Blob(chunks).arrayBuffer());
      // A byte string via TextDecoder would corrupt bytes in the Windows-1252 range.
      const parts = [];
      for (let offset = 0; offset < bytes.length; offset += 0x8000) {
        parts.push(String.fromCharCode(...bytes.subarray(offset, offset + 0x8000)));
      }
      return { kind, data: btoa(parts.join("")) };
    }

    const decoder = new TextDecoder();
    let text = "";
    let hasMore = false;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      text += decoder.decode(value, { stream: true });
      if (text.length > 2 * textLimit) {
        hasMore = true;
        break;
      }
    }
    text += decoder.decode();
    if (isHTML(contentType, text)) {
      throw new TabError("blocked-download", "The site returned a sign-in or refusal page.");
    }
    const shortened = truncate(text);
    return { kind, ...shortened, selection: "", truncated: hasMore || shortened.truncated };
  } finally {
    await reader.cancel().catch(() => {});
  }
}

async function imageTab(tab) {
  let switched = false;
  let navigated = false;
  function activated(event) {
    if (event.windowId === tab.windowId && event.tabId !== tab.id) switched = true;
  }
  function updated(id, change) {
    if (id === tab.id && change.url && change.url !== tab.url) navigated = true;
  }
  chrome.tabs.onActivated.addListener(activated);
  chrome.tabs.onUpdated.addListener(updated);
  try {
    if (!tab.active || !(await unchanged(tab)).active || switched) {
      throw new TabError("not-visible", "That tab is not active in its window.");
    }
    const metadata = { url: tab.url, title: tab.title ?? "" };
    const before = await checkImageFrames(tab.id);
    if (before.some(frame => frame.password_visible)) return { ...metadata, password_visible: true };
    const jpeg = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg" });
    const after = await checkImageFrames(tab.id);
    if (!(await unchanged(tab)).active || switched) {
      throw new TabError("not-visible", "That tab was no longer active when captured.");
    }
    if (navigated) throw new TabError("failed", "The tab changed during the request. Try again.");
    if (after.some(frame => frame.password_visible)) return { ...metadata, password_visible: true };
    const data = jpeg.slice(jpeg.indexOf(",") + 1);
    if (data.length > 29_000_000) throw new TabError("too-large", "The tab image is too large.");
    // The server also refuses images of blocked frames.
    const frames = [...new Set([...before, ...after].map(frame => frame.url))];
    return { ...metadata, frames, jpeg: data };
  } finally {
    chrome.tabs.onActivated.removeListener(activated);
    chrome.tabs.onUpdated.removeListener(updated);
  }
}

async function checkImageFrames(tabId) {
  const found = await chrome.scripting.executeScript({
    target: { tabId, allFrames: true },
    world: "ISOLATED",
    func: inspectPage, args: ["password-visible"],
  }).catch(() => []);
  if (!found.some(frame => frame.frameId === 0) || found.some(frame => !frame.result)) {
    throw new TabError("failed", "The browser could not check the tab for visible passwords.");
  }
  return found.map(frame => frame.result);
}

// Last, once the queues above exist: the tabs of the worker before a reload, then the first look for an update.
// Requests wait for it.
const takenOver = takeOver().catch(() => {});
void takenOver.then(refresh);

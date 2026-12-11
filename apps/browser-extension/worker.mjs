import { googleExport, isHTML, textLimit, truncate } from "./core.mjs";

const allURLs = { origins: ["<all_urls>"] };
const allowedURL = /^(https?|file):/i;
const pdfLimit = 20 * 1024 * 1024;
const downloadTimeout = 25_000;
let port;
let reconnectDelay = 250;

chrome.runtime.onInstalled.addListener(({ reason }) => {
  if (reason === "install") chrome.tabs.create({ url: chrome.runtime.getURL("first-run.html") });
});
chrome.permissions.onAdded.addListener(sendHello);
chrome.permissions.onRemoved.addListener(sendHello);
chrome.runtime.onStartup.addListener(connect);
connect();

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
  native.postMessage({ hello: 1, browser, version: chrome.runtime.getManifest().version, all_sites: allSites });
}

class TabError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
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
  try {
    await checkAccess();
    let result;
    switch (op) {
      case "tabs": result = await listTabs(); break;
      case "read": result = await readTab(await getTab(args?.tab)); break;
      case "image": result = await imageTab(await getTab(args?.tab)); break;
      default: throw new TabError("failed", "Unknown browser operation.");
    }
    await checkAccess();
    response = { id, ok: true, result };
  } catch (error) {
    response = error instanceof TabError
      ? { id, ok: false, error: error.code, message: error.message }
      : { id, ok: false, error: "failed", message: "The browser could not complete the request." };
  }
  if (port === native) native.postMessage(response);
}

async function listTabs() {
  const [tabs, focused] = await Promise.all([
    chrome.tabs.query({}),
    chrome.windows.getLastFocused({ windowTypes: ["normal", "popup"] }).catch(() => null),
  ]);
  return { tabs: tabs.filter(tab => !tab.incognito && allowedURL.test(tab.url ?? "")).map(tab => ({
    tab: tab.id, window: tab.windowId, title: tab.title ?? "", url: tab.url,
    active: tab.active, focused: tab.windowId === focused?.id,
    last_used: tab.lastAccessed ? Math.round(tab.lastAccessed) : null, asleep: tab.discarded || Boolean(tab.frozen),
  })) };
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
    // The server refuses the picture when it shows a frame of a site the operator blocked.
    const frames = await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true }, func: () => location.href,
    }).then(found => found.map(frame => frame.result).filter(Boolean), () => []);
    const jpeg = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg" });
    if (!(await unchanged(tab)).active || switched) {
      throw new TabError("not-visible", "That tab was no longer active when captured.");
    }
    if (navigated) throw new TabError("failed", "The tab changed during the request. Try again.");
    const data = jpeg.slice(jpeg.indexOf(",") + 1);
    if (data.length > 29_000_000) throw new TabError("too-large", "The tab image is too large.");
    return { url: tab.url, title: tab.title ?? "", frames, jpeg: data };
  } finally {
    chrome.tabs.onActivated.removeListener(activated);
    chrome.tabs.onUpdated.removeListener(updated);
  }
}

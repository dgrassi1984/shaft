export const textLimit = 400_000;

export function googleExport(address) {
  const url = new URL(address);
  if (url.origin !== "https://docs.google.com") return null;
  const match = url.pathname.match(/^\/(document|spreadsheets|presentation)(\/u\/\d+)?\/d\/([\w-]+)(\/u\/\d+)?(?:\/|$)/);
  if (!match || match[3] === "e") return null;
  const [ , product, account = "", id, trailingAccount = ""] = match;
  const base = `${url.origin}/${product}${account}/d/${id}${trailingAccount}/export`;
  const authuser = url.searchParams.get("authuser");
  let kind, target;
  if (product === "document") {
    kind = "gdoc";
    target = new URL(base + "?format=md");
  } else if (product === "spreadsheets") {
    kind = "gsheet";
    const gid = new URLSearchParams(url.hash.slice(1)).get("gid") ?? url.searchParams.get("gid") ?? "0";
    target = new URL(base + "?format=csv");
    target.searchParams.set("gid", gid);
  } else {
    kind = "gslides";
    target = new URL(base + "/txt");
  }
  if (authuser !== null) target.searchParams.set("authuser", authuser);
  return { kind, url: target.href };
}

export function truncate(text, limit = textLimit) {
  let end = 0;
  let count = 0;
  for (const character of text) {
    if (count === limit) return { text: text.slice(0, end), truncated: true };
    end += character.length;
    count += 1;
  }
  return { text, truncated: false };
}

export function isHTML(contentType, text) {
  if (/^(text\/html|application\/xhtml\+xml)\b/i.test(contentType.trim())) return true;
  let start = text.trimStart();
  while (start.startsWith("<!--")) {
    const end = start.indexOf("-->", 4);
    if (end === -1) return false;
    start = start.slice(end + 3).trimStart();
  }
  return /^(?:<!doctype\s+html\b|<(?:html|head|body|title|meta|script|form)\b)/i.test(start);
}

// The version of the code that is running, sent to SHAFT. The manifest's own can be newer: after an app update the
// browser may show the new manifest and still run the old worker. Keep it equal to the manifest's (a test checks).
export const codeVersion = "0.3.0";

// Local, private and tailnet addresses, by spelling. The supervisor also checks what names resolve to.
// One pattern each: Chromium refuses a rule whose regex compiles to more than 2 KB, as all of them in one did.
export const localPatterns = [
  "(?:[^/?#:]*\\.)?(?:local|localhost|internal|lan|home|home\\.arpa|intranet|corp|ts\\.net)",
  "(?:127|10|0)\\.\\d+\\.\\d+\\.\\d+",
  "(?:192\\.168|169\\.254)\\.\\d+\\.\\d+",
  "172\\.(?:1[6-9]|2\\d|3[01])\\.\\d+\\.\\d+",
  "100\\.(?:6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\.\\d+\\.\\d+",
  "\\[[^\\]]*\\]",
  "\\d+",
].map(host => `^https?://(?:[^/?#@]*@)?${host}\\.?(?::\\d+)?(?:[/?#]|$)`);

// The session rules that keep these tabs away from local addresses.
export function guardRules(tabIds) {
  return tabIds.length ? localPatterns.map((regexFilter, index) => ({
    id: index + 1, priority: 1, action: { type: "block" },
    condition: { tabIds, regexFilter, isUrlFilterCaseSensitive: false, resourceTypes: ["main_frame", "sub_frame"] },
  })) : [];
}

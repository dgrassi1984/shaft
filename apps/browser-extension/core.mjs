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

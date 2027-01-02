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
export const codeVersion = "0.5.0";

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

export function submitRule(id, tabId) {
  return {
    id, priority: 1, action: { type: "block" },
    condition: {
      tabIds: [tabId], requestMethods: ["post", "put", "patch", "delete"],
      resourceTypes: ["main_frame", "sub_frame"],
    },
  };
}

const frames = ["main_frame", "sub_frame"];
const scripts = ["xmlhttprequest", "ping", "other"];
const files = ["stylesheet", "script", "image", "font", "object", "csp_report", "media", "websocket", "webtransport", "webbundle"];

// What may not load while an action runs, in its tab and in any tab the action opens: such a tab starts loading before
// anyone could add it to a rule, so its rules name every other tab instead. Local addresses in the tab itself are the
// guard's; form requests in it are the submit rule's.
// With a password filled in the page, `destination` is the one host that may get a form: the page's own code can change
// where it goes after the last look, and a redirect with 307 or 308 carries it on. Empty, the tab goes nowhere and no
// script may send anything: the action was only to fill something in. `secret` may be in no address at all.
// A form can also name a tab that was open before: there only forms are held, since the operator may be using that tab on
// the same site, and its scripts save what he does.
export function actRules(tabId, page, otherTabs, never, approved, destination, secret) {
  const here = { tabIds: [tabId] };
  const opened = { excludedTabIds: otherTabs, initiatorDomains: [new URL(page).hostname] };
  const conditions = [
    ...localPatterns.map(regexFilter => ({ ...opened, regexFilter, isUrlFilterCaseSensitive: false })),
    ...(approved ? [] : [{ ...opened, requestMethods: ["post", "put", "patch", "delete"] }]),
  ];
  const before = otherTabs.filter(id => id !== tabId);
  const named = { tabIds: before, initiatorDomains: opened.initiatorDomains };
  for (const where of [here, opened, ...(before.length && destination !== undefined ? [named] : [])]) {
    const sends = { ...where, requestMethods: ["post", "put", "patch", "delete"] };
    if (destination === "") {
      conditions.push(...(where === named ? [sends] :
        [where, { ...sends, resourceTypes: scripts }, { ...where, resourceTypes: ["websocket", "webtransport"] }]));
    } else if (destination !== undefined) {
      const name = destination.replace(/\./g, "\\.");
      conditions.push({ ...sends, excludedRequestDomains: [destination] },   // this leaves its subdomains
        { ...sends, regexFilter: `^[a-z]+://(?:[^/?#@]*@)?[^/?#@]+\\.${name}\\.?(?::\\d+)?(?:[/?#]|$)` },
        // The checked address has no port of its own (tabs.openable): another port is another server.
        { ...sends, regexFilter: `^[a-z]+://(?:[^/?#@]*@)?${name}\\.?:\\d+` }, { ...sends, regexFilter: "^http:" });
    }
    for (const urlFilter of inAddress(secret)) {
      conditions.push({ ...where, urlFilter, isUrlFilterCaseSensitive: false, resourceTypes: [...frames, ...scripts, ...files] });
    }
    if (never.length) conditions.push({ ...where, requestDomains: never });
    if (where === named) continue;
    // Extensions may not use the debugger's own download switch, so the response is refused by its headers.
    conditions.push({ ...where, responseHeaders: [
      { header: "content-disposition", values: ["attachment*"] },
      { header: "content-type", values: ["application/octet-stream*", "application/zip*", "application/x-*"] },
    ] });
  }
  return conditions.map((condition, index) => ({
    id: 200 + index, priority: 1, action: { type: "block" }, condition: { resourceTypes: frames, ...condition },
  }));
}

// A password as an address spells it: by a form, by a script, by a strict writer, and by the browser when it is put there
// as it is. Matched in any case, for %2b and %2B. In a filter `*` stands for anything and `|` for an end, so both are left to match anything.
export function inAddress(secret) {
  if (typeof secret !== "string" || secret === "") return [];
  const script = encodeURIComponent(secret.toWellFormed());
  const spelled = [new URLSearchParams([["", secret]]).toString().slice(1), script,
    script.replace(/[!'()*]/g, sign => "%" + sign.charCodeAt(0).toString(16).toUpperCase()),
    new URL("https://site.example/?" + secret.replace(/#/g, "%23")).search.slice(1)];
  return [...new Set(spelled.map(text => text.replace(/[|*]+/g, "*")))];
}

export function sensitiveField(type, autocomplete, name, label) {
  return inspectPage("classify-sensitive-field", [type, autocomplete, name, label]);
}

// Copied into the page as source, so each one stands alone: no calls out to this module.
export function conceal(text, secret) {
  const value = String(text ?? "");
  if (typeof secret !== "string" || secret === "" || !value.includes(secret)) return value;
  return value.split(secret).join("(hidden)");
}

export function concealValue(value, secret) {
  if (typeof value === "string") {
    if (typeof secret !== "string" || secret === "" || !value.includes(secret)) return value;
    return value.split(secret).join("(hidden)");
  }
  if (Array.isArray(value)) return value.map(item => concealValue(item, secret));
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, concealValue(item, secret)]));
  }
  return value;
}

// Rows are the form's controls, or the same wider set a form-less element is judged on. `own` is true only when a
// secret was given and every sensitive control is a password field holding that exact value. A card or a code, an
// empty password, or a different one makes it false.
export function scopeSecrets(rows, secret) {
  const given = typeof secret === "string" && secret !== "";
  const marked = rows.filter(row => row.sensitive);
  return {
    own: given && marked.length > 0 && marked.every(row =>
      row.type === "password" && row.sensitive === "password" && row.value === secret),
    passwords: rows.filter(row => row.type === "password").length,
    new_password: rows.some(row => /(?:^|\s)new-password(?:\s|$)/i.test(String(row.autocomplete ?? ""))),
  };
}

function securePage(url) {
  return /^https:/i.test(String(url ?? ""));
}

export function passwordAllowed(facts) {
  return !!facts && facts.tag === "input" && facts.type === "password" && facts.sensitive === "password" &&
    facts.editable === true && facts.disabled !== true && securePage(facts.url);
}

export function ownSubmitAllowed(facts, args) {
  const form = facts?.form;
  const submits = facts?.submits === true || args?.action === "press" && args?.key === "Enter";
  // On a page with no form its script sends what is filled in: then every filled password there must be this one.
  return !!submits && typeof args?.secret === "string" && args.secret !== "" &&
    typeof args?.account === "string" && args.account !== "" && (form ?? facts)?.own === true &&
    securePage(facts?.url) && (!form || securePage(form.action));
}

export function canonicalJSON(value) {
  if (Array.isArray(value)) return "[" + value.map(canonicalJSON).join(",") + "]";
  if (value !== null && typeof value === "object") {
    return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ":" + canonicalJSON(value[key])).join(",") + "}";
  }
  return JSON.stringify(value);
}

// `kept` is part of what is approved but never leaves the extension, such as the values of hidden fields.
// The account secret is not one of these keys: it must not be an input to the digest.
export function digestInput(facts, args, kept) {
  const action = { action: args.action };
  for (const key of ["ref", "text", "key", "option"]) {
    if (args[key] !== undefined) action[key] = args[key];
  }
  return { facts, kept, ...action };
}

export async function actionDigest(facts, args, kept) {
  const bytes = new TextEncoder().encode(canonicalJSON(digestInput(facts, args, kept)));
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join("");
}

export const pressKeys = {
  Enter: 13, Tab: 9, Escape: 27, Backspace: 8,
  ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40,
  PageUp: 33, PageDown: 34, Home: 36, End: 35,
};

// A cart, a price or a payment anywhere on the page: there even "Next" may be a step of buying.
export function sellsSomething(address, text) {
  const words = address.replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase().split(/[^\p{L}]+/u);
  const steps = ["cart", "basket", "checkout", "payment", "payments", "pay", "billing", "booking", "carrello", "cassa", "pagamento",
    "pagamenti", "prenotazione", "panier", "paiement", "warenkorb", "kasse", "carrito", "pago"];
  return words.some(word => steps.includes(word)) ||
    /[€$£¥]\s?\d|\d\s?[€$£¥]|(?<!\p{L})(?:eur|euro|usd|gbp|chf)\s?\d|\d\s?(?:eur|euro|usd|gbp|chf)(?!\p{L})/iu.test(text) ||
    /(?<!\p{L})(?:add to (?:cart|basket)|your cart|shopping cart|check ?out|carrello|panier|warenkorb|carrito)(?!\p{L})/iu.test(text);
}

// This function runs in an isolated world. Values are masked before crossing that boundary.
export function inspectPage(mode, arg, sensitiveField, sellsSomething, canonicalJSON, scopeSecrets, conceal, concealValue) {
  // Keep the classifier in the source injected into each frame.
  function classifySensitiveField(type, autocomplete, name, label) {
    const hint = `${name} ${label}`.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").toLowerCase();
    if (/(?:^|\s)cc-[\w-]+(?:\s|$)/i.test(autocomplete) ||
        /credit ?card|debit ?card|card ?(?:number|no|num|name|holder|exp|cvc|cvv|code)|\b(?:ccnum|cc ?number|cc ?exp|cvc|cvv|csc|pan)\b|numero (?:della |di )?carta|scadenza carta|\b(?:exp|expiry|expiration) ?(?:month|year|date)\b/.test(hint)) return "card";
    if (/\bone-time-code\b/i.test(autocomplete) ||
        [...name.split(" "), label].some(text => /^\W*(?:code|codice|passcode|token)\W*$/i.test(text)) ||
        /\b(?:otp|totp|mfa|2fa|pin)\b|(?:one ?time|verification|security|auth(?:entication)?|access|codice) ?(?:code|otp|passcode|token)|codice di (?:verifica|sicurezza)/.test(hint)) return "code";
    // Last: a masked card or one-time code is a password field too, and no account password goes there.
    if (type === "password" || /(?:^|\s)(?:current-password|new-password)(?:\s|$)/i.test(autocomplete) ||
        /password|passwort|mot de passe|contrase[ñn]a|\b(?:pwd|passwd|passphrase)\b/.test(hint)) return "password";
    return "";
  }
  if (mode === "classify-sensitive-field") return classifySensitiveField(...arg);
  sensitiveField ??= classifySensitiveField;

  const interactiveRoles = new Set(["button", "link", "textbox", "searchbox", "checkbox", "radio",
    "switch", "combobox", "listbox", "option", "tab", "menuitem", "menuitemcheckbox", "menuitemradio",
    "slider", "spinbutton", "treeitem"]);
  const attr = (el, name) => el?.getAttribute(name) ?? "";
  const bare = text => String(text ?? "").replace(/\s+/g, "").toLowerCase();
  const clean = text => String(text ?? "").replace(/\s+/g, " ").trim();
  const tag = el => el?.localName ?? "";
  // Web components: the parent as drawn, and everything below a node, both through open shadow roots.
  const parent = node => node.assignedSlot ?? node.parentElement ?? node.getRootNode().host ?? null;
  function above(el, selector) {
    for (let node = el; node; node = parent(node)) if (node.matches(selector)) return node;
    return null;
  }
  function below(root, selector) {
    const found = [];
    for (const node of root.querySelectorAll("*")) {
      if (node.matches(selector)) found.push(node);
      if (node.shadowRoot) found.push(...below(node.shadowRoot, selector));
    }
    return found;
  }
  const type = el => ["input", "button", "select"].includes(tag(el)) ? el.type : "";
  function role(el) {
    const explicit = attr(el, "role").split(/\s+/)[0];
    if (explicit) return explicit;
    if (tag(el) === "a" && el.hasAttribute("href")) return "link";
    if (["button", "summary"].includes(tag(el))) return "button";
    if (tag(el) === "select") return el.multiple || el.size > 1 ? "listbox" : "combobox";
    if (tag(el) === "option") return "option";
    if (tag(el) === "textarea" || el?.isContentEditable) return "textbox";
    if (tag(el) === "input") {
      if (["button", "submit", "reset", "image", "file"].includes(type(el))) return "button";
      if (["checkbox", "radio"].includes(type(el))) return type(el);
      if (type(el) === "search") return "searchbox";
      if (type(el) === "number") return "spinbutton";
      if (type(el) === "range") return "slider";
      if (type(el) !== "hidden") return "textbox";
    }
    return "";
  }
  function labelText(node) {
    if (!node) return "";
    if (node.nodeType === Node.TEXT_NODE) return node.nodeValue;
    if (node instanceof Element && node.matches('input, textarea, select, [contenteditable], [role="textbox"]')) return "";
    return Array.from(node.childNodes, labelText).join("");
  }
  function label(el) {
    if (!el) return "";
    const ids = attr(el, "aria-labelledby").split(/\s+/).filter(Boolean);
    return clean(ids.map(id => labelText(el.getRootNode().getElementById?.(id))).join(" ") ||
      attr(el, "aria-label") || Array.from(el.labels ?? [], labelText).join(" ") ||
      attr(el, "alt") || (["submit", "button", "reset"].includes(type(el)) && tag(el) === "input" ? el.value : "") ||
      (["button", "link", "tab", "menuitem", "option"].includes(role(el)) ? labelText(el) : "") ||
      attr(el, "title") || attr(el, "placeholder") || attr(el, "name") || el.id);
  }
  const nameId = el => clean([attr(el, "name"), el?.id].join(" "));
  const sensitive = el => el && (["input", "select", "textarea"].includes(tag(el)) ||
    el.isContentEditable || ["textbox", "searchbox", "combobox", "spinbutton"].includes(role(el))) ?
    sensitiveField(type(el), attr(el, "autocomplete"), nameId(el), label(el)) : "";
  const pagePassword = () => below(document, "input, textarea, [contenteditable]")
    .some(el => !!(el.value ?? el.textContent) && sensitive(el) === "password");
  if (mode === "page-password") return { url: location.href, page_password: pagePassword() };
  const editable = el => !!el && (el.isContentEditable || tag(el) === "textarea" ||
    tag(el) === "input" && !["hidden", "file", "submit", "button", "reset", "image", "checkbox", "radio", "range", "color"].includes(type(el))) &&
    !el.readOnly && attr(el, "aria-readonly") !== "true";
  const toggle = el => ["checkbox", "radio"].includes(type(el)) ||
    ["checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"].includes(role(el));
  const checked = el => el?.checked ?? (attr(el, "aria-checked") === "true");
  const disabled = el => !!el && (el.matches(":disabled") || !!above(el, '[aria-disabled="true"], [inert]'));
  const interactive = el => el instanceof Element && (interactiveRoles.has(role(el)) ||
    el.matches('button, input:not([type="hidden"]), textarea, select, summary, a[href]') ||
    el.hasAttribute("tabindex") || el.hasAttribute("onclick"));
  const value = el => sensitive(el) ? "(hidden)" : toggle(el) ? (el.value || "true") :
    tag(el) === "select" ? Array.from(el.selectedOptions, option => option.value).join(", ") :
    el.isContentEditable ? el.innerText : String(el.value ?? "");
  function visible(el) {
    const style = getComputedStyle(el);
    return style.display !== "none" && style.visibility === "visible" && !el.closest('[aria-hidden="true"]') &&
      (style.display === "contents" || el.getClientRects().length > 0);
  }
  const under = ({ x, y }) => {
    let top = document.elementFromPoint(x, y);
    for (let inner; (inner = top?.shadowRoot?.elementFromPoint(x, y)) && inner !== top;) top = inner;
    return top;
  };
  if (mode === "hit") {
    // The middle of its first box, and what is really there.
    const box = this.getClientRects()[0];
    const point = box && { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2) };
    const top = point && under(point);
    const seen = { point, top: tag(top), view: [innerWidth, innerHeight], scroll: [Math.round(scrollX), Math.round(scrollY)] };
    if (["iframe", "frame", "object", "embed"].includes(tag(top))) return { seen };
    for (let el = top; el; el = parent(el)) {
      if (el === this || tag(el) === "label" && el.control === this) return { point };
      if (interactive(el)) break;
    }
    return { seen };
  }
  if (mode === "active") return this.getRootNode().activeElement === this;
  if (mode === "connected") return this.isConnected && this.ownerDocument === document;
  const gather = arg => {
    const el = this instanceof Element ? this : null;
    const form = el?.form ?? (el ? above(el, "form") : null);
    const kind = type(el);
    const isSubmitter = field => tag(field) === "button" && type(field) === "submit" ||
      tag(field) === "input" && ["submit", "image"].includes(type(field));
    const submits = !!form && isSubmitter(el);
    // Named form controls can shadow the form's own properties.
    const formProperty = name => Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, name).get.call(form);
    const controlSelector = 'input, textarea, select, button, [contenteditable], [role]';
    const candidates = form ? below(document, controlSelector)
      .filter(field => (field.form ?? above(field, "form")) === form) :
      below((el && above(el, 'dialog, [role="dialog"]')) ?? document, controlSelector);
    const submitter = submits ? el : arg.action === "press" && arg.key === "Enter" ? candidates.find(field => field.form === form && isSubmitter(field)) : null;
    const override = name => submitter?.hasAttribute("form" + name) ?
      submitter["form" + name[0].toUpperCase() + name.slice(1)] : formProperty(name);
    const method = form ? override("method") : "";
    const destination = form ? override("action") : "";
    const target = tag(el) === "a" ? attr(el, "target") : form ? override("target") : attr(el, "target");
    const allFields = candidates.filter(field => editable(field) || tag(field) === "select" || toggle(field) ||
      type(field) !== "hidden" && !!sensitive(field));
    const fields = allFields.filter(field => toggle(field) ? checked(field) :
      tag(field) === "select" ? field.selectedOptions.length > 0 :
      sensitive(field) ? Boolean(field.value ?? field.innerText) : Boolean(value(field)))
      .map(field => ({ label: label(field), value: value(field), cut: false }));
    const matches = arg.action === "select" && tag(el) === "select" ?
      Array.from(el.options).filter(option => option.label === arg.option) : [];
    const selected = matches.length === 1 ? matches[0] : null;
    const raw = field => field.isContentEditable ? String(field.innerText ?? "") : String(field.value ?? "");
    // own is one of the approved facts, so the check immediately before a submit sees a password that no longer matches.
    const scope = scopeSecrets(candidates.map(field => ({
      type: type(field), sensitive: sensitive(field), value: raw(field), autocomplete: attr(field, "autocomplete"),
    })).filter(row => form || !row.sensitive || row.value), arg.secret);   // with no form, another form's empty field is not in it
    const facts = {
      url: location.href, doc: arg.doc, frame_url: location.href, title: document.title,
      tag: tag(el), type: kind, role: role(el), label: label(el),
      text: el && !editable(el) && tag(el) !== "select" ? clean(labelText(el)).slice(0, 300) : "",
      // Text in the element that nobody sees can name it as something else.
      hidden_mismatch: !!el && !["input", "select", "textarea"].includes(tag(el)) &&
        bare(labelText(el)) !== bare(el.innerText),
      href: tag(el) === "a" ? String(el.href?.baseVal ?? el.href ?? "") : "", download: !!el?.hasAttribute("download"), target,
      editable: editable(el), autocomplete: attr(el, "autocomplete"), name_id: nameId(el), disabled: disabled(el),
      submits, toggle: toggle(el), popup: !!el && (el.hasAttribute("aria-haspopup") || el.hasAttribute("aria-expanded")),
      search: kind === "search" || role(el) === "searchbox" || form && method === "get" &&
        !!form.closest('[role="search"]') || false,
      sensitive: sensitive(el), in_form: !!form, own: scope.own, passwords: scope.passwords, new_password: scope.new_password,
      form: form ? { method, action: destination, sensitive: candidates.some(field => !!sensitive(field)),
        files: candidates.some(field => type(field) === "file" && field.files.length > 0),
        own: scope.own, passwords: scope.passwords, new_password: scope.new_password } : null,
      fields, fields_more: fields.length > 40,
      hidden_fields: candidates.filter(field => type(field) === "hidden").length,
      shop: sellsSomething(`${location.pathname} ${location.search} ${document.title}`,
        [document.body?.innerText ?? "", ...below(document, "*").map(node => node.shadowRoot?.textContent ?? "")].join(" ")),
      // A script can send a filled password at any click or key, whatever the control is called.
      page_password: pagePassword(),
      page_sensitive_card: below(document, "input, textarea, select, [contenteditable]").some(field => sensitive(field) === "card"),
      select: selected ? { value: sensitive(el) ? "(hidden)" : selected.value, text: sensitive(el) ? "(hidden)" : selected.label } : null,
    };
    const kept = form ? [submitter ? [submitter.name, submitter.value] : null,
      ...Array.from(formProperty("elements"), field => [field.name, String(field.value ?? ""), !!field.checked])] : null;
    const secret = arg.secret;
    return { facts: concealValue(facts, secret), kept: concealValue(kept, secret), submitter,
      selectValid: !!selected && !selected.disabled && !selected.parentElement?.disabled };
  };
  // The page's own code runs at every event: what was approved must still be there at the next step.
  const same = () => { const { facts, kept } = gather(arg.args); return canonicalJSON(JSON.parse(JSON.stringify([facts, kept]))) === arg.expected; };
  const active = () => this.getRootNode().activeElement === this;
  if (arg?.expected && !same()) return "changed";
  // The action happens inside the page, never through the browser's own mouse and keyboard: Vivaldi gives a background
  // tab's keys to the tab the operator is in, and a click there takes their keyboard to the background tab.
  const fire = (Kind, node, name, more = {}) => node.dispatchEvent(new Kind(name, {
    bubbles: !/(enter|leave)$/.test(name), cancelable: !/(enter|leave)$/.test(name), composed: true, view: window, ...more }));
  const pointer = ({ x, y }) => ({ clientX: x, clientY: y, screenX: x, screenY: y, pointerId: 1, pointerType: "mouse", isPrimary: true });
  if (mode === "hover") {
    const top = under(arg);
    for (const [Kind, kind] of [[PointerEvent, "pointer"], [MouseEvent, "mouse"]]) {
      for (const name of ["over", "enter", "move"]) fire(Kind, top, kind + name, pointer(arg));
    }
    return true;
  }
  if (mode === "click") {
    const top = under(arg.point);
    const down = { ...pointer(arg.point), button: 0, buttons: 1, detail: 1 };
    const up = { ...down, buttons: 0 };
    const mouse = fire(PointerEvent, top, "pointerdown", down);
    if (mouse && fire(MouseEvent, top, "mousedown", down)) {
      const target = above(top, "a[href], button, input, select, textarea, summary, [tabindex], [contenteditable]");
      if (target) target.focus({ preventScroll: true });
      else document.activeElement?.blur();
    }
    fire(PointerEvent, top, "pointerup", up);
    if (mouse) fire(MouseEvent, top, "mouseup", up);
    if (!same()) return "altered";
    // A menu that opened at the press has the pointer now, as with a real mouse.
    if (under(arg.point) === top) fire(PointerEvent, top, "click", up);
    return "done";
  }
  if (mode === "insert") {
    // The browser does not ask the page first here, as it does for a key; an editor that writes the text itself says no.
    if (!fire(InputEvent, this, "beforeinput", { inputType: "insertText", data: arg.text })) return "done";
    if (!active() || !same()) return "altered";
    if (arg.text) document.execCommand("insertText", false, arg.text);
    else document.execCommand("delete");
    return "done";
  }
  if (mode === "press") {
    const { key } = arg;
    const keys = { key, code: key, keyCode: arg.code, which: arg.code };
    let go = fire(KeyboardEvent, this, "keydown", keys);
    if (go && key === "Enter") go = fire(KeyboardEvent, this, "keypress", { ...keys, charCode: 13 });
    if (go) {
      if (!active() || !same()) return "altered";
      const field = editable(this);
      const step = { ArrowLeft: ["backward", "character"], ArrowRight: ["forward", "character"], ArrowUp: ["backward", "line"],
        ArrowDown: ["forward", "line"], Home: ["backward", "lineboundary"], End: ["forward", "lineboundary"] }[key];
      if (key === "Enter") {
        const { submitter } = gather(arg.args);
        if (this.isContentEditable) document.execCommand("insertParagraph");
        else if (tag(this) === "textarea") { if (field) document.execCommand("insertLineBreak"); }
        else if (this.matches("a[href], button, summary") || ["submit", "button", "reset", "image"].includes(type(this))) this.click();
        else if (tag(this) === "input" && this.form && submitter) submitter.click();   // a disabled one does nothing
        else if (tag(this) === "input" && this.form && below(document, "input").filter(el => el.form === this.form &&
          ["text", "search", "tel", "url", "email", "password", "date", "month", "week", "time", "datetime-local", "number"]
            .includes(type(el))).length < 2) HTMLFormElement.prototype.requestSubmit.call(this.form);
      } else if (key === "Backspace") {
        if (field) document.execCommand("delete");
      } else if (key === "Escape") {
        above(this, "dialog[open]")?.requestClose?.();
      } else if (key === "Tab") {
        const order = el => el.tabIndex || Infinity;
        const stops = below(document, "a[href], button, input, select, textarea, summary, [tabindex], [contenteditable]")
          .filter(el => el === this || el.tabIndex >= 0 && !disabled(el) && visible(el))
          .sort((a, b) => order(a) === order(b) ? 0 : order(a) - order(b));
        stops[stops.indexOf(this) + 1]?.focus();
      } else if (field && step) {
        getSelection().modify("move", ...step);
      } else if (!["select", "input"].includes(tag(this))) {
        scrollFrom(this, key);
      }
    }
    let focused = document.activeElement;
    while (focused?.shadowRoot?.activeElement) focused = focused.shadowRoot.activeElement;
    fire(KeyboardEvent, focused ?? document.body ?? document.documentElement, "keyup", keys);
    return "done";
  }
  if (mode === "scroll") {
    const middle = under({ x: innerWidth / 2, y: innerHeight / 2 });
    const by = innerHeight * (["up", "PageUp"].includes(arg.direction) ? -1 : 1);
    if (fire(WheelEvent, middle ?? document.documentElement, "wheel", { deltaY: by })) scrollFrom(middle, arg.direction);
    return "done";
  }
  function scrollFrom(from, how) {
    const back = ["up", "PageUp", "ArrowUp", "ArrowLeft", "Home"].includes(how);
    const across = ["ArrowLeft", "ArrowRight"].includes(how);
    const page = document.scrollingElement ?? document.documentElement;
    let box = page;
    for (let el = from; el && el !== page && el !== document.body; el = parent(el)) {
      const [size, room, at] = across ? [el.scrollWidth, el.clientWidth, el.scrollLeft] : [el.scrollHeight, el.clientHeight, el.scrollTop];
      const overflow = getComputedStyle(el)[across ? "overflowX" : "overflowY"];
      if (["auto", "scroll"].includes(overflow) && (back ? at > 0 : at + room < size - 1)) { box = el; break; }
    }
    const by = how.startsWith("Arrow") ? 40 : ["Home", "End"].includes(how) ? box.scrollHeight : innerHeight;
    box.scrollBy({ [across ? "left" : "top"]: back ? -by : by, behavior: "instant" });
  }
  if (mode === "holds") return clean(this.isContentEditable ? this.innerText : this.value) === clean(arg);
  if (mode === "choose") {
    const index = Array.from(this.options).findIndex(option => option.label === arg.select.text && option.value === arg.select.value);
    if (index < 0) return "altered";
    if (this.selectedIndex === index && this.selectedOptions.length === 1) return "done";
    this.selectedIndex = index;
    this.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    this.dispatchEvent(new Event("change", { bubbles: true }));
    return this.selectedIndex === index ? "done" : "altered";
  }
  if (mode === "selectAll") {
    if (this.getRootNode().activeElement !== this) return false;
    if (this.isContentEditable) {
      const selection = getSelection();
      selection.selectAllChildren(this);
    } else {
      this.select();
    }
    return true;
  }
  if (mode === "look") {
    const outline = [], nodes = [];
    let size = 0, truncated = false;
    const secret = arg?.secret;
    function add(row, el) {
      const length = JSON.stringify(row).length + 24;
      if (size + length > 199_000) {
        truncated = true;
        return;
      }
      size += length;
      if (el) {
        row.index = nodes.length;
        nodes.push(el);
      }
      outline.push(row);
    }
    function walk(node) {
      if (truncated) return;
      if (node.nodeType === Node.TEXT_NODE) {
        const text = clean(node.nodeValue);
        if (text) add({ text: conceal(text, secret) });
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE || !visible(node) ||
          ["script", "style", "noscript", "template"].includes(tag(node)) ||
          node.id === "shaft-browser-signal") return;
      if (["iframe", "frame"].includes(tag(node))) {
        let host = "unknown";
        try { host = new URL(node.src, location.href).host || "unknown"; } catch {}
        add({ text: conceal(`[frame from ${host}: not reachable]`, secret) });
        return;
      }
      if (interactive(node)) {
        const row = { role: role(node) || "button", name: conceal(label(node), secret) };
        if (tag(node) === "select" && !sensitive(node)) {
          row.value = conceal(Array.from(node.selectedOptions, option => option.label).join(", "), secret);
        } else if (editable(node) || sensitive(node)) row.value = conceal(value(node), secret);
        if (toggle(node)) row.checked = checked(node);
        if (node.hasAttribute("aria-expanded")) row.expanded = attr(node, "aria-expanded") === "true";
        if (disabled(node)) row.disabled = true;
        add(row, node);
        if (tag(node) === "select" && !sensitive(node)) {
          for (const option of node.options) {
            if (truncated) break;
            add({ text: conceal(option.label, secret) });
          }
        }
        return;
      }
      const slotted = tag(node) === "slot" ? node.assignedNodes({ flatten: true }) : [];
      for (const child of slotted.length ? slotted : (node.shadowRoot ?? node).childNodes) walk(child);
    }
    if (document.body) walk(document.body);
    else if (document.documentElement) walk(document.documentElement);
    return { url: conceal(location.href, secret), title: conceal(document.title, secret), outline, nodes, truncated };
  }

  const { submitter: _, ...found } = gather(arg);
  return found;
}

export function cutFacts(facts) {
  return { ...facts, fields: facts.fields.slice(0, 40).map(field => {
    const { text, truncated } = truncate(field.value, 4000);
    return { ...field, value: text, cut: truncated };
  }) };
}

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { actRules, codeVersion, googleExport, guardRules, inAddress, isHTML, localPatterns, truncate, actionDigest, canonicalJSON, conceal, concealValue, cutFacts, digestInput, ownSubmitAllowed, passwordAllowed, scopeSecrets, sellsSomething, sensitiveField, submitRule } from "../core.mjs";

test("the manifest uses the contracted identity and permissions", async () => {
  const manifest = JSON.parse(await readFile(new URL("../manifest.json", import.meta.url), "utf8"));
  const digest = createHash("sha256").update(Buffer.from(manifest.key, "base64")).digest("hex");
  const id = digest.slice(0, 32).replace(/./g, digit => "abcdefghijklmnop"[parseInt(digit, 16)]);
  assert.equal(id, "jpofceidghbgfjeknkjklabphjpnlnhc");
  assert.equal(manifest.manifest_version, 3);
  assert.equal(codeVersion, manifest.version);
  assert.equal(manifest.incognito, "not_allowed");
  assert.deepEqual(manifest.permissions, ["tabs", "scripting", "nativeMessaging", "storage", "declarativeNetRequest", "debugger", "alarms"]);
  assert.deepEqual(manifest.optional_host_permissions, ["<all_urls>"]);
  assert.equal(manifest.externally_connectable, undefined);
  assert.equal(manifest.content_scripts, undefined);
});

test("a page that sells is told from one that does not", () => {
  for (const [address, text] of [["/a", "Total 1.299,00 €"], ["/a", "$ 12"], ["/a", "EUR 40"], ["/a", "da 30 euro"], ["/a", "Aggiungi al carrello"],
    ["/checkout/step2", ""], ["/booking", ""], ["/a", "Add to cart"]]) assert.equal(sellsSomething(address, text), true, address + text);
  for (const [address, text] of [["/news/12", "In 2026 the European team won 3 races"], ["/payload", "neuro 5"], ["/a", "5 europei"]]) {
    assert.equal(sellsSomething(address, text), false, address + text);
  }
});

test("Google export keeps account, format and the active sheet", () => {
  assert.deepEqual(googleExport("https://docs.google.com/document/u/2/d/doc-id/edit"), {
    kind: "gdoc", url: "https://docs.google.com/document/u/2/d/doc-id/export?format=md",
  });
  assert.deepEqual(googleExport("https://docs.google.com/spreadsheets/d/sheet/edit?gid=1#gid=52"), {
    kind: "gsheet", url: "https://docs.google.com/spreadsheets/d/sheet/export?format=csv&gid=52",
  });
  assert.deepEqual(googleExport("https://docs.google.com/spreadsheets/u/1/d/sheet/edit?gid=8"), {
    kind: "gsheet", url: "https://docs.google.com/spreadsheets/u/1/d/sheet/export?format=csv&gid=8",
  });
  assert.deepEqual(googleExport("https://docs.google.com/presentation/u/3/d/slides/edit?authuser=3"), {
    kind: "gslides", url: "https://docs.google.com/presentation/u/3/d/slides/export/txt?authuser=3",
  });
  assert.equal(googleExport("https://docs.google.com.evil.example/document/d/id/edit"), null);
  assert.equal(googleExport("https://docs.google.com/document/d/e/published/pub"), null);
});

test("truncation counts characters without splitting surrogate pairs", () => {
  assert.deepEqual(truncate("a😀b", 2), { text: "a😀", truncated: true });
  assert.deepEqual(truncate("😀", 1), { text: "😀", truncated: false });
  assert.deepEqual(truncate("a".repeat(400_001)), { text: "a".repeat(400_000), truncated: true });
  assert.deepEqual(truncate("x", 0), { text: "", truncated: true });
});

test("HTML content types and sign-in markup are detected in downloads", () => {
  assert.equal(isHTML("text/html; charset=UTF-8", "Access denied"), true);
  assert.equal(isHTML("application/xhtml+xml", ""), true);
  assert.equal(isHTML("text/plain", "\uFEFF \n<!-- login --><!DOCTYPE HTML><html>"), true);
  assert.equal(isHTML("", " \n<form action='/login'>"), true);
  assert.equal(isHTML("text/markdown", "# On HTML\n<html>"), false);
  assert.equal(isHTML("text/csv", "item,value\nlogin,true"), false);
});

test("the guard covers local, private and tailnet addresses and no public one", () => {
  const blocked = url => localPatterns.some(pattern => new RegExp(pattern, "i").test(url));
  for (const host of ["localhost", "LOCALHOST", "printer.local", "shaft.tail1234.ts.net", "a.home.arpa", "router.lan",
    "x.internal", "intranet", "a.corp.", "nas.home", "127.0.0.1", "10.1.2.3", "0.0.0.0", "192.168.1.1", "169.254.169.254",
    "172.16.0.1", "172.31.0.1", "100.64.0.1", "100.127.0.1", "[::1]", "[fd00::1]", "2130706433", "user:pw@127.0.0.1"]) {
    for (const tail of ["", "/", ":8000/a", "?q=1", "#a"]) assert.equal(blocked(`http://${host}${tail}`), true, host + tail);
  }
  for (const host of ["www.example.org", "example.com", "local.example.com", "home.example.com", "notlocalhost.com",
    "8.8.8.8", "172.32.0.1", "172.15.0.1", "100.63.0.1", "100.128.0.1", "192.169.1.1", "10.example.com"]) {
    for (const tail of ["", "/", "/localhost/", "/?u=http://127.0.0.1/"]) {
      assert.equal(blocked(`https://${host}${tail}`), false, host + tail);
    }
  }
});

test("one set of guard rules covers every tab", () => {
  const rules = guardRules([7, 1570090239]);
  assert.equal(rules.length, localPatterns.length);
  assert.equal(new Set(rules.map(rule => rule.id)).size, rules.length);
  for (const rule of rules) assert.deepEqual(rule.condition.tabIds, [7, 1570090239]);
  assert.deepEqual(guardRules([]), []);
});

test("sensitive fields are classified before returning values", () => {
  assert.equal(sensitiveField("password", "", "", ""), "password");
  assert.equal(sensitiveField("text", "one-time-code", "", ""), "code");
  assert.equal(sensitiveField("text", "", "creditCardNumber", ""), "card");
  assert.equal(sensitiveField("text", "cc-csc", "", ""), "card");
  assert.equal(sensitiveField("text", "email", "email", "Email"), "");
});

test("digest is canonical and includes all uncut fields and action arguments", async () => {
  const full = { fields: [{ label: "Message", value: "x".repeat(4001), cut: false }] };
  const args = { action: "type", ref: 1, text: "hello" };
  assert.equal(canonicalJSON({ b: 2, a: 1 }), '{"a":1,"b":2}');
  const digest = await actionDigest(full, args);
  assert.match(digest, /^[a-f0-9]{64}$/);
  assert.notEqual(digest, await actionDigest(full, { ...args, text: "bye" }));
  assert.notEqual(digest, await actionDigest(cutFacts(full), args));
  assert.equal(cutFacts(full).fields[0].value.length, 4000);
  assert.equal(cutFacts(full).fields[0].cut, true);
});

test("submit rules do not overlap the local guard", () => {
  const rule = submitRule(101, 2);
  assert.equal(rule.id, 101);
  assert.deepEqual(rule.condition.tabIds, [2]);
  assert.deepEqual(rule.condition.requestMethods, ["post", "put", "patch", "delete"]);
  assert.deepEqual(rule.condition.resourceTypes, ["main_frame", "sub_frame"]);
  assert.ok(guardRules([2]).every(rule => rule.id < 100));
});

test("guard and submit changes share a queue and preserve each other's rules", async () => {
  let rules = [];
  globalThis.chrome = { declarativeNetRequest: {
    getSessionRules: async () => structuredClone(rules),
    updateSessionRules: async ({ removeRuleIds, addRules }) => {
      rules = rules.filter(rule => !removeRuleIds.includes(rule.id)).concat(addRules);
    },
  } };
  try {
    const { changeGuard, changeSubmit, clearSubmitRules } = await import("../rules.mjs");
    await Promise.all([
      changeGuard(() => [10]),
      changeSubmit(10, true),
      changeGuard(tabs => [...tabs, 20]),
    ]);
    assert.deepEqual(rules.find(rule => rule.id === 101), submitRule(101, 10));
    assert.deepEqual(rules.filter(rule => rule.id < 100), guardRules([10, 20]));
    await clearSubmitRules();
    assert.deepEqual(rules, guardRules([10, 20]));
  } finally {
    delete globalThis.chrome;
  }
});

const secret = "pw-own-9F3a";
const passwordRow = { type: "password", sensitive: "password", value: secret, autocomplete: "current-password" };

test("own is true only when every sensitive field is that password", () => {
  assert.deepEqual(scopeSecrets([passwordRow], secret), { own: true, passwords: 1, new_password: false });
  assert.equal(scopeSecrets([passwordRow], "").own, false);
  assert.equal(scopeSecrets([passwordRow]).own, false);
  assert.equal(scopeSecrets([{ ...passwordRow, value: "" }], secret).own, false);
  assert.equal(scopeSecrets([{ ...passwordRow, value: "operator-typed-7Q" }], secret).own, false);
  const confirm = [passwordRow, { ...passwordRow, value: "", autocomplete: "new-password" }];
  assert.deepEqual(scopeSecrets(confirm, secret), { own: false, passwords: 2, new_password: true });
  assert.equal(scopeSecrets([passwordRow, { type: "text", sensitive: "code", value: "otp-code-xy", autocomplete: "one-time-code" }], secret).own, false);
  assert.equal(scopeSecrets([passwordRow, { type: "text", sensitive: "card", value: secret, autocomplete: "cc-number" }], secret).own, false);
  // A card or a code stays false even when someone labels it as a password field.
  assert.equal(scopeSecrets([{ type: "password", sensitive: "code", value: secret, autocomplete: "" }], secret).own, false);
  assert.equal(scopeSecrets([{ type: "password", sensitive: "card", value: secret, autocomplete: "" }], secret).own, false);
  assert.equal(scopeSecrets([], secret).own, false);
  assert.equal(scopeSecrets([{ type: "text", sensitive: "", value: "hello", autocomplete: "section-a new-password" }], secret).new_password, true);
  assert.equal(scopeSecrets([{ ...passwordRow, autocomplete: "new-password" }], secret).new_password, true);
});

test("a password action is only an editable https password field", () => {
  const ok = { tag: "input", type: "password", sensitive: "password", editable: true, disabled: false, url: "https://login.example/in" };
  assert.equal(passwordAllowed(ok), true);
  for (const facts of [
    { ...ok, url: "http://login.example/in" }, { ...ok, url: "http://localhost/in" }, { ...ok, url: "http://127.0.0.1/in" },
    { ...ok, disabled: true }, { ...ok, editable: false }, { ...ok, type: "text" }, { ...ok, sensitive: "card" },
    { ...ok, sensitive: "code" }, { ...ok, tag: "textarea" },
  ]) assert.equal(passwordAllowed(facts), false, facts.url + facts.type + facts.sensitive);
});

test("submitting a sensitive form stays refused without the account password", () => {
  const form = { own: true, sensitive: true, action: "https://login.example/session", passwords: 1, new_password: false };
  const facts = { url: "https://login.example/in", submits: true, form };
  const args = { action: "click", account: "mail", secret };
  assert.equal(ownSubmitAllowed(facts, args), true);
  assert.equal(ownSubmitAllowed(facts, { ...args, secret: "" }), false);
  assert.equal(ownSubmitAllowed(facts, { action: "click", secret }), false);
  assert.equal(ownSubmitAllowed({ ...facts, form: { ...form, own: false } }, args), false);
  assert.equal(ownSubmitAllowed({ ...facts, url: "http://login.example/in" }, args), false);
  assert.equal(ownSubmitAllowed({ ...facts, form: { ...form, action: "http://login.example/session" } }, args), false);
  assert.equal(ownSubmitAllowed({ ...facts, submits: false }, { ...args, action: "press", key: "Enter" }), true);
  assert.equal(ownSubmitAllowed({ ...facts, submits: false }, { ...args, action: "press", key: "Tab" }), false);
  assert.equal(ownSubmitAllowed({ ...facts, submits: false }, args), false);
});

test("the account secret never enters the digest and is replaced wherever text is returned", async () => {
  assert.equal(conceal(`Welcome ${secret}`, secret), "Welcome (hidden)");
  assert.equal(conceal(secret, secret), "(hidden)");
  assert.equal(conceal("untouched", secret), "untouched");
  assert.equal(conceal(secret, ""), secret);
  const facts = concealValue({
    title: `Welcome ${secret}`, label: secret,
    fields: [{ label: "Note", value: secret, cut: false }, { label: "Other", value: `x${secret}y`, cut: false }],
    form: { own: true, action: "https://login.example/session" },
  }, secret);
  assert.equal(JSON.stringify(facts).includes(secret), false);
  assert.equal(facts.fields[0].value, "(hidden)");
  assert.equal(facts.fields[1].value, "x(hidden)y");
  const kept = concealValue([["password", secret, true], ["note", `see ${secret}`]], secret);
  const input = digestInput(facts, { action: "password", ref: 3, secret, account: "mail", text: "visible" }, kept);
  assert.equal(JSON.stringify(input).includes(secret), false);
  assert.equal(input.action, "password");
  assert.equal(input.text, "visible");
  assert.equal(input.secret, undefined);
  const digest = await actionDigest(facts, { action: "password", ref: 3, secret, account: "mail" }, kept);
  assert.equal(digest, await actionDigest(facts, { action: "password", ref: 3 }, kept));
  // The copy that runs in the page has no module around it.
  const copied = eval(`(${concealValue.toString()})`);
  assert.equal(copied(secret, secret), "(hidden)");
  assert.equal(copied({ value: secret }, secret).value, "(hidden)");
  assert.equal(JSON.stringify(copied({ title: `a ${secret} b` }, secret)).includes(secret), false);
});

test("a filled password goes in no address and to one host, and filling it in sends nothing", () => {
  const rules = (...args) => actRules(7, "https://site.example/a", [7], ["never.example"], true, ...args);
  const blocks = list => list.map(rule => rule.condition);
  const words = inAddress("Ab1*!@|x+ é(");
  assert.ok(words.includes("Ab1*%21%40%7Cx%2B+%C3%A9%28"));
  assert.ok(words.includes("Ab1*!%40%7Cx%2B%20%C3%A9("));
  assert.ok(words.includes("Ab1%2A%21%40%7Cx%2B%20%C3%A9%28"));
  assert.ok(words.every(word => /^[\x21-\x7e]+$/.test(word) && !word.includes("|")));
  assert.deepEqual(inAddress(undefined), []);
  for (const destination of [undefined, "", "site.example"]) {
    const list = rules(destination, "pw-own-9F3a");
    assert.ok(list.every(rule => rule.id >= 200 && rule.id < 300));
    assert.equal(new Set(list.map(rule => rule.id)).size, list.length);
    assert.ok(blocks(list).some(c => c.tabIds?.[0] === 7 && c.requestDomains?.[0] === "never.example"));
    assert.ok(blocks(list).some(c => c.tabIds?.[0] === 7 && c.responseHeaders));
    assert.ok(blocks(list).some(c => c.tabIds?.[0] === 7 && c.urlFilter === "pw-own-9F3a" && c.isUrlFilterCaseSensitive === false && c.resourceTypes.includes("image")));
  }
  assert.ok(blocks(rules("")).some(c => c.tabIds?.[0] === 7 && c.requestMethods && c.resourceTypes.includes("xmlhttprequest")));
  assert.ok(!blocks(rules("site.example")).some(c => c.requestMethods && c.resourceTypes.includes("xmlhttprequest")));
});

test("filling in holds only the forms of the other open tabs", () => {
  const other = actRules(7, "https://site.example/a", [7, 8], ["never.example"], false, "", "pw-own-9F3a")
    .map(rule => rule.condition).filter(c => c.tabIds?.includes(8));
  assert.ok(other.some(c => c.requestMethods && !c.resourceTypes.includes("xmlhttprequest")));
  assert.ok(other.every(c => c.urlFilter || !c.resourceTypes.some(type => !["main_frame", "sub_frame"].includes(type))));
  assert.ok(!other.some(c => c.responseHeaders));
});

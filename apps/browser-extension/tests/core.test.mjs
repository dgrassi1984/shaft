import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { codeVersion, googleExport, guardRules, isHTML, localPatterns, truncate } from "../core.mjs";

test("the manifest uses the contracted identity and permissions", async () => {
  const manifest = JSON.parse(await readFile(new URL("../manifest.json", import.meta.url), "utf8"));
  const digest = createHash("sha256").update(Buffer.from(manifest.key, "base64")).digest("hex");
  const id = digest.slice(0, 32).replace(/./g, digit => "abcdefghijklmnop"[parseInt(digit, 16)]);
  assert.equal(id, "jpofceidghbgfjeknkjklabphjpnlnhc");
  assert.equal(manifest.manifest_version, 3);
  assert.equal(codeVersion, manifest.version);
  assert.equal(manifest.incognito, "not_allowed");
  assert.deepEqual(manifest.permissions, ["tabs", "scripting", "nativeMessaging", "storage", "declarativeNetRequest"]);
  assert.deepEqual(manifest.optional_host_permissions, ["<all_urls>"]);
  assert.equal(manifest.externally_connectable, undefined);
  assert.equal(manifest.content_scripts, undefined);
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

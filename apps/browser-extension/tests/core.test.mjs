import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { googleExport, isHTML, truncate } from "../core.mjs";

test("the manifest uses the contracted identity and permissions", async () => {
  const manifest = JSON.parse(await readFile(new URL("../manifest.json", import.meta.url), "utf8"));
  const digest = createHash("sha256").update(Buffer.from(manifest.key, "base64")).digest("hex");
  const id = digest.slice(0, 32).replace(/./g, digit => "abcdefghijklmnop"[parseInt(digit, 16)]);
  assert.equal(id, "jpofceidghbgfjeknkjklabphjpnlnhc");
  assert.equal(manifest.manifest_version, 3);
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

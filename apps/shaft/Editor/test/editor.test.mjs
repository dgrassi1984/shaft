// The editor's round-trip and bridge tests need the editor's own dependencies (Milkdown, jsdom): `npm ci` here.
// Without them the run says so as a skipped test, instead of failing on a missing module.
import { existsSync } from 'node:fs';
import { test } from 'node:test';

const deps = ['@milkdown/kit', 'jsdom'].map(name => new URL(`../node_modules/${name}/package.json`, import.meta.url));
const missing = deps.filter(url => !existsSync(url));
if (missing.length) {
  test('editor tests', { skip: 'run `npm ci` in apps/shaft/Editor first: its dependencies are not installed' }, () => {});
} else {
  await import('../cases/editor-cases.mjs');
}

import { build } from 'esbuild';
import { copyFile, mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const out = new URL('../../../supervisor/web_static/editor/', import.meta.url);
await mkdir(out, { recursive: true });
const { outputFiles } = await build({
  entryPoints: ['js', 'css'].map(ext => ({
    in: fileURLToPath(new URL(`./src/editor.${ext}`, import.meta.url)),
    out: 'doc-editor',
  })),
  outdir: fileURLToPath(out),
  bundle: true,
  minify: true,
  format: 'iife',
  globalName: 'ShaftDocEditor',
  write: false,
  define: { 'process.env.NODE_ENV': '"production"' },
});
for (const file of outputFiles) {
  // Keep the bundled ProseMirror diagnostic usable offline without its documentation URL.
  await writeFile(file.path, file.text.replace(' (see https://prosemirror.net/docs/guide/#generatable)', ''));
}
await copyFile(new URL('./src/editor.html', import.meta.url), new URL('editor.html', out));
await copyFile(new URL('./src/find.js', import.meta.url), new URL('doc-find.js', out));
await copyFile(new URL('./src/code-copy.js', import.meta.url), new URL('code-copy.js', out));

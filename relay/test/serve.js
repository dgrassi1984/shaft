// The production Worker on 127.0.0.1 with its storage in a given folder, for test/two_servers.py.
// node test/serve.js <port> <storage folder> <ADMIN_PUBLIC_KEY> <ID_SECRET>
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const [port, disk, ADMIN_PUBLIC_KEY, ID_SECRET] = process.argv.slice(2)
const root = fileURLToPath(new URL('../', import.meta.url))
const config = JSON.parse(await readFile(join(root, 'wrangler.jsonc'), 'utf8'))
const { Miniflare, convertV4MiniflareOptions } =
  createRequire(createRequire(import.meta.url).resolve('wrangler/package.json'))('miniflare')
const modules = await Promise.all(['worker.js', 'protocol.js', 'invite.js'].map(async name =>
  ({ type: 'ESModule', path: join(root, name), contents: await readFile(join(root, name), 'utf8') })))
const mf = new Miniflare({
  ...convertV4MiniflareOptions({
    modules, modulesRoot: root, host: '127.0.0.1', port: Number(port), compatibilityDate: config.compatibility_date,
    durableObjects: Object.fromEntries(config.durable_objects.bindings.map(b =>
      [b.name, { className: b.class_name, useSQLite: true }])),
    bindings: { ADMIN_PUBLIC_KEY, ID_SECRET },
  }),
  resourcePersistencePath: disk,
})
await mf.ready
console.log('ready')
process.on('SIGTERM', async () => { await mf.dispose(); process.exit(0) })

import assert from 'node:assert/strict'
import { createHash, createHmac, generateKeyPairSync, randomBytes, sign } from 'node:crypto'
import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { test } from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'

const root = fileURLToPath(new URL('../', import.meta.url))
const config = JSON.parse(await readFile(join(root, 'wrangler.jsonc'), 'utf8'))
const require = createRequire(import.meta.url)
const fromWrangler = createRequire(require.resolve('wrangler/package.json'))
const scratch = join(root, '.wrangler')
await mkdir(scratch, { recursive: true })
process.env.TMPDIR = scratch
const { Miniflare, convertV4MiniflareOptions } = fromWrangler('miniflare')

const ORIGIN = 'https://mailbox.example'
const NOW = 2_500_000_000_000
const DAY = 86_400_000
const ID_SECRET = randomBytes(32)
const sha = bytes => createHash('sha256').update(bytes).digest()
const random = size => randomBytes(size).toString('base64url')
const key = () => {
  const { publicKey, privateKey } = generateKeyPairSync('ed25519')
  return { public: publicKey.export({ format: 'der', type: 'spki' }).subarray(-32).toString('base64url'), privateKey }
}
const keys = { admin: key(), a: key(), b: key(), rival: key() }
const lp = data => {
  const length = Buffer.alloc(4)
  length.writeUInt32BE(Buffer.byteLength(data))
  return Buffer.concat([length, Buffer.from(data)])
}

async function fixture(t, { now = NOW, production = false } = {}) {
  const disk = await mkdtemp(join(scratch, 'mailbox-test-'))
  let mf
  const options = {
    modulesRoot: root,
    modules: await Promise.all([...(production ? [] : ['test/worker.js']), 'worker.js', 'protocol.js', 'invite.js']
      .map(async name => ({ type: 'ESModule', path: join(root, name), contents: await readFile(join(root, name), 'utf8') }))),
    compatibilityDate: config.compatibility_date,
    durableObjects: Object.fromEntries(config.durable_objects.bindings.map(binding => [
      binding.name, { className: binding.class_name, useSQLite: true },
    ])),
    bindings: {
      ADMIN_PUBLIC_KEY: keys.admin.public, ID_SECRET: ID_SECRET.toString('base64url'),
      ...(now === null ? {} : { TEST_NOW: now }),
    },
  }
  t.after(async () => {
    await mf?.dispose()
    await rm(disk, { recursive: true, force: true })
  })
  const restart = async () => {
    await mf?.dispose()
    mf = new Miniflare({ ...convertV4MiniflareOptions(options), resourcePersistencePath: disk })
    await mf.ready
  }
  await restart()

  function send(method, path, body, side, {
    at = now ?? Date.now(), signer = side, raw, target = path, headers = {},
  } = {}) {
    const payload = raw ?? (body === undefined ? undefined : JSON.stringify(body))
    if (side) {
      const time = String(Math.floor(at / 1000))
      const signed = Buffer.concat([
        Buffer.from('shaft-contacts/1 request'),
        ...[ORIGIN, method, target, time, sha(payload ?? '')].map(lp),
      ])
      headers = { ...headers, 'X-Shaft-Side': side, 'X-Shaft-Time': time,
        'X-Shaft-Sig': sign(null, signed, keys[signer].privateKey).toString('base64url') }
    }
    return mf.dispatchFetch(ORIGIN + path, { method, headers, body: payload })
  }

  async function check(status, promise, expected) {
    const response = await promise
    const body = await response.json()
    assert.equal(response.status, status, JSON.stringify(body))
    if (expected !== undefined) assert.deepEqual(body, expected)
    return body
  }

  function invitation(extra = {}) {
    const auth = random(32)
    return {
      data: { request_id: random(16), transport: keys.a.public,
        redeem_hash: sha(Buffer.from(auth, 'base64url')).toString('base64url'),
        expires: Math.floor((now ?? Date.now()) / 1000) + 3600, ...extra },
      redeem: { auth, transport: keys.b.public, hello: random(188) },
    }
  }

  async function create(invite = invitation()) {
    const { channel } = await check(201, send('POST', '/v1/channels', invite.data, 'admin'))
    return { ...invite, id: channel, path: '/v1/channels/' + channel }
  }

  async function activate(invite) {
    const { path, redeem } = invite ?? await create()
    await check(200, send('POST', path + '/redeem', redeem), { transport_a: keys.a.public })
    await check(200, send('PUT', path + '/hello', { hello: random(188) }, 'a'))
    await check(200, send('PUT', path + '/confirm', { confirm: random(64) }, 'a'))
    await check(200, send('PUT', path + '/confirm', { confirm: random(64) }, 'b'))
    return path
  }

  async function inspect(id, at) {
    const response = await send('GET', '/_test/channel?id=' + id + (at === undefined ? '' : '&at=' + at))
    assert.equal(response.status, 200)
    return response.json()
  }

  return { send, check, invitation, create, activate, restart, inspect,
    stream: (path, body) => mf.dispatchFetch(ORIGIN + path, { method: 'POST', body, duplex: 'half' }) }
}

const receipt = text => ({ text, sig: random(64) })

function envelope(seq, from = 'a', kib = 1) {
  return { v: 1, from, id: random(16), seq, sealed: random(kib * 1024 + 48), sig: random(64) }
}

test('creation, authentication, query signing, and rejection before storage', async t => {
  const f = await fixture(t)
  const invite = f.invitation()
  const { id, path } = await f.create(invite)
  const bytes = Buffer.from(id, 'base64url')
  assert.equal(bytes.length, 24)
  assert.deepEqual(bytes.subarray(16), createHmac('sha256', ID_SECRET).update(bytes.subarray(0, 16)).digest().subarray(0, 8))
  await f.check(201, f.send('POST', '/v1/channels', invite.data, 'admin'), { channel: id })
  await f.check(401, f.send('POST', '/v1/channels', invite.data, 'admin', {
    signer: 'rival', headers: { 'x-test-forbid-storage': '1' },
  }), { error: 'signature' })
  await f.check(401, f.send('POST', '/v1/channels', invite.data, 'a'), { error: 'side' })
  await f.check(401, f.send('GET', path, undefined, 'a', { signer: 'b' }), { error: 'signature' })
  await f.check(401, f.send('GET', path, undefined, 'b', { signer: 'a' }), { error: 'signature' })
  await f.check(401, f.send('GET', path, undefined, 'a', { at: NOW - 301_000 }),
    { error: 'clock', now: NOW / 1000 })
  await f.check(401, f.send('GET', path, undefined, 'a', { at: NOW + 301_000, signer: 'b' }),
    { error: 'signature' })
  await f.check(200, f.send('GET', path + '?x=%2f&y=2', undefined, 'a', { at: NOW + 300_000 }), {
    state: 'pending', transport_a: keys.a.public, transport_b: null,
    hello_a: null, hello_b: null, confirm_a: null, confirm_b: null,
    last_put: { a: 0, b: 0 }, last_ack: { a: 0, b: 0 }, receipt_a: null, receipt_b: null,
  })
  await f.check(401, f.send('GET', path + '?y=2&x=%2f', undefined, 'a', { target: path + '?x=%2f&y=2' }),
    { error: 'signature' })
  bytes[23] ^= 1
  const unknown = '/v1/channels/' + bytes.toString('base64url')
  await f.check(404, f.send('GET', unknown, undefined, 'a', { headers: { 'x-test-forbid-storage': '1' } }),
    { error: 'not_found' })
  await f.check(400, f.send('POST', '/v1/channels', f.invitation({ expires: NOW / 1000 + 86_401 }).data, 'admin'),
    { error: 'expires' })
})

test('one atomic redemption, immutable hellos and confirms, and a tombstone', async t => {
  const f = await fixture(t)
  const { path, redeem } = await f.create()
  const hello = { hello: random(188) }
  const confirm = { confirm: random(64) }
  await f.check(409, f.send('PUT', path + '/hello', hello, 'a'))
  for (let i = 0; i < 12; i++) {
    await f.check(401, f.send('POST', path + '/redeem', { ...redeem, auth: random(32) }), { error: 'auth' })
  }
  const candidates = [redeem, { ...redeem, transport: keys.rival.public }]
  const results = await Promise.all(candidates.map(body => f.send('POST', path + '/redeem', body)))
  assert.deepEqual(results.map(r => r.status).sort(), [200, 409])
  const winner = candidates[results.findIndex(r => r.status === 200)]
  await f.check(200, f.send('POST', path + '/redeem', winner), { transport_a: keys.a.public })
  await f.check(409, f.send('POST', path + '/redeem', { ...winner, hello: random(188) }))
  await f.check(409, f.send('POST', path + '/redeem', winner, undefined, { raw: JSON.stringify(winner) + ' ' }))
  await f.check(401, f.send('PUT', path + '/hello', hello, 'b'), { error: 'side' })
  await f.check(409, f.send('PUT', path + '/confirm', confirm, 'a'))
  await f.check(409, f.send('PUT', path + '/messages/1', envelope(1), 'a'))
  await f.check(200, f.send('PUT', path + '/hello', hello, 'a'))
  await f.check(200, f.send('PUT', path + '/hello', hello, 'a'))
  await f.check(409, f.send('PUT', path + '/hello', { hello: random(188) }, 'a'))
  await f.check(200, f.send('PUT', path + '/confirm', confirm, 'a'))
  await f.check(200, f.send('PUT', path + '/confirm', confirm, 'a'))
  await f.check(409, f.send('PUT', path + '/confirm', { confirm: random(64) }, 'a'))
  const signer = winner === redeem ? 'b' : 'rival'
  const confirmB = { confirm: random(64) }
  await f.check(200, f.send('PUT', path + '/confirm', confirmB, 'b', { signer }))
  await f.check(200, f.send('GET', path, undefined, 'b', { signer }), {
    state: 'active', transport_a: keys.a.public, transport_b: winner.transport,
    hello_a: hello.hello, hello_b: winner.hello, confirm_a: confirm.confirm, confirm_b: confirmB.confirm,
    last_put: { a: 0, b: 0 }, last_ack: { a: 0, b: 0 }, receipt_a: null, receipt_b: null,
  })
  await f.check(200, f.send('DELETE', path, undefined, 'b', { signer }))
  await f.check(410, f.send('DELETE', path, undefined, 'admin'), { error: 'gone' })
  await f.check(410, f.send('POST', path + '/redeem', winner))
  const declined = await f.create()
  await f.check(200, f.send('DELETE', declined.path, { reason: 'declined' }, 'a'))
  await f.check(410, f.send('GET', declined.path, undefined, 'a'), { error: 'declined' })
})

test('message direction, byte replays, pagination, ack replay, and counters', async t => {
  const f = await fixture(t)
  const path = await f.activate()
  const out = Array.from({ length: 21 }, (_, i) => envelope(i + 1))
  const back = envelope(1, 'b')
  await f.check(200, f.send('POST', path + '/ack', { seqs: [200], receipt: receipt('opaque') }, 'b'))
  for (const msg of out) await f.check(200, f.send('PUT', path + '/messages/' + msg.seq, msg, 'a'))
  await f.check(409, f.send('PUT', path + '/messages/2', envelope(2, 'b'), 'b'), { error: 'order' })
  await f.check(200, f.send('PUT', path + '/messages/1', back, 'b'))
  await f.check(200, f.send('POST', path + '/ack', { seqs: [200], receipt: receipt('opaque') }, 'b'))
  await f.check(200, f.send('PUT', path + '/messages/1', out[0], 'a'))
  await f.check(409, f.send('PUT', path + '/messages/1', out[0], 'a', { raw: JSON.stringify(out[0]) + ' ' }))
  const channel = await f.check(200, f.send('GET', path, undefined, 'a'))
  await f.check(200, f.send('GET', path + '/messages', undefined, 'a'), { messages: [JSON.stringify(back)], more: false, channel })
  await f.check(200, f.send('GET', path + '/messages', undefined, 'b'), { messages: out.slice(0, 20).map(msg => JSON.stringify(msg)), more: true, channel })
  const ack = { seqs: [1, 2, 19, 19, 1000], receipt: receipt('{"max":19,"missing":[]}') }
  const ackA = { seqs: [], receipt: receipt('receiver a') }
  await f.check(200, f.send('POST', path + '/ack', ackA, 'a'))
  await f.check(200, f.send('POST', path + '/ack', ack, 'b'))
  await f.check(200, f.send('POST', path + '/ack', ack, 'b'))
  await f.check(200, f.send('PUT', path + '/messages/1', out[0], 'a'), { gone: true })
  const status = await f.check(200, f.send('GET', path, undefined, 'a'))
  assert.deepEqual(status.last_put, { a: 21, b: 1 })
  assert.deepEqual(status.last_ack, { a: 0, b: 19 })
  assert.deepEqual(status.receipt_a, ackA.receipt)
  assert.deepEqual(status.receipt_b, ack.receipt)
})

test('strict JSON, base64url, field lengths, and the streamed body cap', async t => {
  const f = await fixture(t)
  const { data } = f.invitation()
  const create = (body, raw) => f.send('POST', '/v1/channels', body, 'admin', { raw })
  for (const invalid of [
    { ...data, unknown: true },
    { ...data, transport: random(31) },
    { ...data, redeem_hash: 'A'.repeat(42) + 'B' },
    { ...data, redeem_hash: data.redeem_hash + '=' },
    { ...data, expires: String(data.expires) },
    [],
  ]) await f.check(400, create(invalid), { error: 'body' })
  await f.check(400, create(data, JSON.stringify(data).replace('{', '{"\u0074ransport":"duplicate",')))
  await f.check(400, create(data, '\uFEFF' + JSON.stringify(data)))
  await f.check(413, create({ ...data, request_id: 'a'.repeat(49152) }))
  const large = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(30_000))
      controller.enqueue(new Uint8Array(30_000))
      controller.close()
    },
  })
  await f.check(413, f.stream('/v1/channels', large))
  const path = await f.activate()
  await f.check(400, f.send('PUT', path + '/messages/1', envelope(2), 'a'))
  await f.check(400, f.send('PUT', path + '/messages/1', envelope(1, 'b'), 'a'))
  await f.check(400, f.send('PUT', path + '/messages/1', { ...envelope(1), sealed: random(1071) }, 'a'))
  for (const invalid of [null, receipt('é'.repeat(1025)), { ...receipt('ok'), sig: random(63) }]) {
    await f.check(400, f.send('POST', path + '/ack', { seqs: [], receipt: invalid }, 'b'))
  }
  const ack = { seqs: [], receipt: receipt('é'.repeat(1024)) }
  await f.check(200, f.send('POST', path + '/ack', ack, 'b'))
  await f.check(400, f.send('POST', path + '/ack', ack, 'b', {
    raw: JSON.stringify(ack).replace('"text":', '"text":"","text":'),
  }))
  await f.check(200, f.send('PUT', path + '/messages/1', envelope(1, 'a', 24), 'a'))
})

test('the 400-message slot limit is atomic and independent of the other slot', async t => {
  const f = await fixture(t)
  const path = await f.activate()
  const put = n => f.send('PUT', path + '/messages/' + n, envelope(n), 'a')
  for (let n = 1; n < 400; n++) await f.check(200, put(n))
  const [first, second] = await Promise.all([put(400), put(401)])
  await f.check(200, first, {})
  if (second.status === 409) await f.check(409, second, { error: 'order' })   // 401 came first: refused, never `gone`
  else await f.check(429, second, { error: 'full' })
  await f.check(429, put(401), { error: 'full' })
  await f.check(200, f.send('PUT', path + '/messages/1', envelope(1, 'b'), 'b'))
  await f.check(200, f.send('POST', path + '/ack', { seqs: [1], receipt: receipt('received 1') }, 'b'))
  await f.check(409, put(402), { error: 'order' })
  await f.check(200, put(401))
})

test('the hourly request limit counts each admitted request, writes nothing for a poll, and expires', async t => {
  const f = await fixture(t)
  const { id, path } = await f.create(f.invitation({ expires: NOW / 1000 + 7200 }))
  const idle = await f.create()
  await f.activate(idle)
  for (const suffix of ['', '/messages']) {
    await f.check(200, f.send('GET', idle.path + suffix, undefined, 'a'))
    assert.equal((await f.inspect(idle.id)).written, 0)
  }
  const get = () => f.send('GET', path, undefined, 'a')
  for (let i = 0; i < 590; i += 10) await Promise.all(Array.from({ length: 10 }, () => f.check(200, get())))
  const responses = await Promise.all(Array.from({ length: 12 }, get))
  assert.equal(responses.filter(r => r.status === 200).length, 10)
  assert.equal(responses.filter(r => r.status === 429).length, 2)
  const hour = Math.ceil((NOW + 1) / 3_600_000) * 3_600_000
  assert.equal((await f.inspect(id)).written, 0)   // rows written by the last request: the free plan counts them
  await f.inspect(id, hour - 1)
  await f.check(429, f.send('GET', path, undefined, 'a', { at: hour - 1 }))
  await f.inspect(id, hour)
  await f.check(200, f.send('GET', path, undefined, 'a', { at: hour }))
})

test('the registry caps concurrent creation at 100 and frees a deleted slot', async t => {
  const f = await fixture(t)
  const invite = f.invitation()
  const post = input => f.send('POST', '/v1/channels', input.data, 'admin')
  const same = await Promise.all(Array.from({ length: 4 }, () => f.check(201, post(invite))))
  assert.equal(new Set(same.map(result => result.channel)).size, 1)
  for (let i = 0; i < 98; i += 7) await Promise.all(Array.from({ length: 7 }, () => f.check(201, post(f.invitation()))))
  const remaining = await Promise.all(Array.from({ length: 4 }, () => post(f.invitation())))
  assert.equal(remaining.filter(r => r.status === 201).length, 1)
  assert.equal(remaining.filter(r => r.status === 429).length, 3)
  await f.check(200, f.send('DELETE', '/v1/channels/' + same[0].channel, undefined, 'admin'))
  await f.check(201, post(invite), same[0])
  await f.check(201, post(f.invitation()))
  await f.check(429, post(f.invitation()))
})

test('invite, message, idle, and tombstone deadlines use the alarm cleanup', async t => {
  const f = await fixture(t)
  const expiring = await f.create(f.invitation({ expires: NOW / 1000 + 10 }))
  const active = await f.create()
  await f.activate(active)
  const msg = envelope(1)
  await f.check(200, f.send('PUT', active.path + '/messages/1', msg, 'a'))
  await f.check(200, f.send('POST', expiring.path + '/redeem', expiring.redeem))
  await f.check(200, f.send('PUT', expiring.path + '/hello', { hello: random(188) }, 'a'))
  await f.check(200, f.send('PUT', expiring.path + '/confirm', { confirm: random(64) }, 'a'))
  assert.equal((await f.inspect(expiring.id)).alarm, NOW + 10_000)
  const { state, alarm } = await f.inspect(expiring.id, NOW + 10_000)
  assert.deepEqual({ state, alarm }, { state: 'deleted', alarm: NOW + 10_000 + 30 * DAY })
  await f.check(410, f.send('POST', expiring.path + '/redeem', expiring.redeem), { error: 'expired' })
  assert.equal((await f.inspect(expiring.id, NOW + 10_000 + 30 * DAY)).state, null)
  await f.check(404, f.send('GET', expiring.path, undefined, 'a'))
  assert.equal((await f.inspect(active.id, NOW + 3_600_000)).alarm, NOW + 14 * DAY)
  assert.equal((await f.inspect(active.id, NOW + 14 * DAY)).alarm, NOW + 180 * DAY)
  await f.check(200, f.send('PUT', active.path + '/messages/1', msg, 'a', { at: NOW + 14 * DAY }), { gone: true })
  assert.equal((await f.inspect(active.id, NOW + 180 * DAY)).state, 'active')
  assert.equal((await f.inspect(active.id, NOW + 194 * DAY)).state, 'deleted')
})

test('the runtime delivers an invite expiry alarm without a mailbox request', async t => {
  const f = await fixture(t, { now: null })
  const expires = Math.floor(Date.now() / 1000) + 3
  const { id } = await f.create(f.invitation({ expires }))
  const { written: _, ...found } = await f.inspect(id)
  assert.deepEqual(found, { state: 'pending', alarm: expires * 1000 })
  const deadline = expires * 1000 + 5000
  while (Date.now() < deadline) {
    if ((await f.inspect(id)).state === 'deleted') return
    await delay(50)
  }
  assert.fail('invite expiry alarm did not leave a tombstone')
})

test('a runtime restart preserves registry, queued bytes, counters, receipts and tombstones', async t => {
  const f = await fixture(t)
  const invite = await f.create()
  const path = await f.activate(invite)
  await f.check(200, f.send('PUT', path + '/messages/1', envelope(1), 'a'))
  const ack = { seqs: [1], receipt: receipt('opaque') }
  await f.check(200, f.send('POST', path + '/ack', ack, 'b'))
  const msg = envelope(2)
  await f.check(200, f.send('PUT', path + '/messages/2', msg, 'a'))
  const deleted = await f.create()
  await f.check(200, f.send('DELETE', deleted.path, undefined, 'a'))
  await f.restart()
  await f.check(201, f.send('POST', '/v1/channels', invite.data, 'admin'), { channel: invite.id })
  const status = await f.check(200, f.send('GET', path, undefined, 'a'))
  await f.check(200, f.send('GET', path + '/messages', undefined, 'b'), { messages: [JSON.stringify(msg)], more: false, channel: status })
  assert.deepEqual(status.last_put, { a: 2, b: 0 })
  assert.deepEqual(status.receipt_b, ack.receipt)
  await f.check(410, f.send('GET', deleted.path, undefined, 'a'))
})

test('production /i uses an offline, click-only fragment handoff and ignores test clock bindings', async t => {
  const f = await fixture(t, { production: true })
  const clock = await f.check(401, f.send('POST', '/v1/channels', f.invitation().data, 'admin'))
  assert.equal(clock.error, 'clock')
  assert.ok(Math.abs(clock.now - Math.floor(Date.now() / 1000)) < 5)
  const r = await f.send('GET', '/i')
  assert.equal(r.status, 200)
  const html = await r.text()
  const script = /<script>([\s\S]+)<\/script>/.exec(html)[1]
  const style = /<style>([\s\S]+)<\/style>/.exec(html)[1]
  assert.equal(r.headers.get('content-security-policy'), "default-src 'none'; script-src 'sha256-" +
    sha(script).toString('base64') + "'; style-src 'sha256-" + sha(style).toString('base64') +
    "'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
  assert.doesNotMatch(html, /\b(?:src|href)="/)
  const location = { hash: '#abc_123' }
  let click
  const button = { disabled: true, addEventListener(event, callback) {
    assert.equal(event, 'click')
    click = callback
  } }
  runInNewContext(script, { location, document: { querySelector: () => button } })
  assert.equal(button.disabled, false)
  assert.equal(location.href, undefined)
  click()
  assert.equal(location.href, 'shaft://invite#abc_123')

  assert.match(html, /id="incomplete" hidden>This invitation link is incomplete\./)
  const elements = { button: { disabled: true }, '#incomplete': { hidden: true }, '#handoff': { hidden: false } }
  const missing = { hash: '' }
  runInNewContext(script, { location: missing, document: { querySelector: selector => elements[selector] } })
  assert.equal(elements.button.disabled, true)
  assert.equal(elements['#incomplete'].hidden, false)
  assert.equal(elements['#handoff'].hidden, true)
  assert.equal(missing.href, undefined)
})

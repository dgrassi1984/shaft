import { DurableObject } from 'cloudflare:workers'
import {
  authenticate, checkClock, DAY, equal, error, makeId, parse, reply, route, validId,
} from './protocol.js'
import { invitePage } from './invite.js'

const HOUR = DAY / 24
const RETRY = 30_000
const peer = side => side === 'a' ? 'b' : 'a'
const registry = env => env.REGISTRY.getByName('mailbox')
const channel = (env, id) => env.CHANNELS.getByName(id)

async function setAlarm(storage, at) {
  const current = await storage.getAlarm()
  if (at === current) return
  if (at === null) await storage.deleteAlarm()
  else await storage.setAlarm(at)
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url)
    if (request.method === 'GET' && url.pathname === '/i') return invitePage()
    const { op, id, seq } = route(request.method, url.pathname)
    let result
    try {
      if (!op || (id && !await validId(id, env.ID_SECRET))) {
        result = error(404, 'not_found')
      } else {
        const input = await parse(request, url, op, seq)
        // Checked here too, so a stranger's forged creation never wakes the Registry (its requests are counted).
        const refused = input.status ? input : op === 'create'
          ? await authenticate(input, env.ADMIN_PUBLIC_KEY, () => Date.now(), { clock: false }) : null
        result = refused ?? (op === 'create' ? await registry(env).create(input) : await channel(env, id).request(input))
      }
    } catch {
      result = error(500, 'internal')
    }
    return Response.json(result.body, { status: result.status, headers: { 'Cache-Control': 'no-store' } })
  },
}

export class Registry extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env)
    this.storage = ctx.storage
    this.sql = ctx.storage.sql
    this.sql.exec(`CREATE TABLE IF NOT EXISTS channels (
      request_id TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, live INTEGER NOT NULL, pending TEXT
    )`)
    this.sql.exec('CREATE INDEX IF NOT EXISTS channels_live ON channels(live) WHERE live = 1')
    this.sql.exec('CREATE INDEX IF NOT EXISTS channels_pending ON channels(id) WHERE pending IS NOT NULL')
  }

  now() {
    return Date.now()
  }

  async create(req) {
    const authError = await authenticate(req, this.env.ADMIN_PUBLIC_KEY, () => this.now())
    if (authError) return authError
    const id = await makeId(this.env.ID_SECRET)
    const { request_id, transport, redeem_hash, expires } = req.data
    const row = await this.storage.transaction(async () => {
      const now = this.now()
      const clockError = checkClock(req, now)
      if (clockError) return clockError
      const key = JSON.stringify(request_id)
      const previous = this.sql.exec('SELECT id, pending FROM channels WHERE request_id = ?', key).toArray()[0]
      if (previous) return previous
      const expiry = expires * 1000
      if (expiry <= now || expiry > now + DAY) return error(400, 'expires')
      const { count } = this.sql.exec('SELECT count(*) AS count FROM channels WHERE live = 1').one()
      if (count >= 100) return error(429, 'limit')
      const pending = JSON.stringify({ transport, redeem_hash, expiry })
      this.sql.exec('INSERT INTO channels VALUES (?, ?, 1, ?)', key, id, pending)
      if (await this.storage.getAlarm() === null) await this.storage.setAlarm(now + RETRY)
      return { id, pending }
    })
    if (row.status) return row
    if (row.pending) {
      // Persist the reservation and its recovery alarm before calling another object.
      await this.storage.sync()
      if (!await this.initialize(row)) return error(410, 'gone')
    }
    return reply(201, { channel: row.id })
  }

  async initialize({ id, pending }) {
    const live = await channel(this.env, id).initialize(id, JSON.parse(pending))
    if (live) this.sql.exec('UPDATE channels SET pending = NULL WHERE id = ?', id)
    else this.release(id)
    return live
  }

  release(id) {
    this.sql.exec('UPDATE channels SET live = 0, pending = NULL WHERE id = ?', id)
  }

  async alarm() {
    const pending = this.sql.exec('SELECT id, pending FROM channels WHERE pending IS NOT NULL LIMIT 20').toArray()
    if (!pending.length) return
    await this.storage.setAlarm(this.now() + RETRY)
    await Promise.all(pending.map(row => this.initialize(row)))
  }
}

export class Channel extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env)
    this.storage = ctx.storage
    this.sql = ctx.storage.sql
    this.sql.exec('CREATE TABLE IF NOT EXISTS channel (key INTEGER PRIMARY KEY CHECK(key = 1), value TEXT NOT NULL)')
    this.sql.exec(`CREATE TABLE IF NOT EXISTS messages (
      sender TEXT NOT NULL, seq INTEGER NOT NULL, raw TEXT NOT NULL, expires INTEGER NOT NULL,
      PRIMARY KEY(sender, seq)
    )`)
    this.sql.exec('CREATE INDEX IF NOT EXISTS messages_expiry ON messages(expires)')
    // In memory on purpose: a poll that finds nothing must write no row (the free plan counts rows written).
    this.window = { hour: 0, count: 0 }
  }

  now() {
    return Date.now()
  }

  load() {
    const row = this.sql.exec('SELECT value FROM channel WHERE key = 1').toArray()[0]
    return row && JSON.parse(row.value)
  }

  save(state) {
    this.sql.exec('INSERT OR REPLACE INTO channel VALUES (1, ?)', JSON.stringify(state))
  }

  async initialize(id, { transport, redeem_hash, expiry }) {
    return this.storage.transaction(async () => {
      if (this.load()) return true
      const now = this.now()
      if (expiry <= now) return false
      const state = {
        id, expiry, state: 'pending', redeem_hash, redemption: null,
        a: { transport, hello: null, confirm: null, put: 0, ack: 0 },
        b: { transport: null, hello: null, confirm: null, put: 0, ack: 0 },
      }
      this.save(state)
      await this.schedule(state, now)
      return true
    })
  }

  tombstone(state, now, reason) {
    const tomb = { id: state.id, state: 'deleted', expiry: now + 30 * DAY, release: true, reason }
    this.sql.exec('DELETE FROM messages')
    this.save(tomb)
    return tomb
  }

  maintain(now) {
    const state = this.load()
    if (!state) return null
    if (state.state === 'deleted') {
      if (state.expiry > now || state.release) return state
      this.sql.exec('DELETE FROM channel')
      return null
    }
    if (state.expiry <= now) return this.tombstone(state, now, state.state === 'active' ? 'lost' : 'expired')
    this.sql.exec('DELETE FROM messages WHERE expires <= ?', now)
    return state
  }

  async schedule(state, now) {
    let next = state?.expiry ?? null
    if (state?.state === 'deleted' && state.release) {
      next = now + RETRY
    } else if (state && state.state !== 'deleted') {
      const { expiry } = this.sql.exec('SELECT min(expires) AS expiry FROM messages').one()
      if (expiry !== null) next = Math.min(next, expiry)
    }
    await setAlarm(this.storage, next)
  }

  async release(state) {
    if (!state?.release) return
    // The alarm retries a release if either object resets between the two writes.
    await this.storage.sync()
    await registry(this.env).release(state.id)
    await this.storage.transaction(async () => {
      const current = this.load()
      if (!current?.release) return
      current.release = false
      this.save(current)
      const now = this.now()
      await this.schedule(this.maintain(now), now)
    })
  }

  async update(operation) {
    const { state, result } = await this.storage.transaction(async () => {
      const now = this.now()
      const current = this.maintain(now)
      const outcome = operation(current, now)
      await this.schedule(outcome.state, now)
      return outcome
    })
    await this.release(state)
    return result
  }

  async alarm() {
    await this.update(state => ({ state }))
  }

  async request(req) {
    const initial = this.load()
    if (!initial) return error(404, 'not_found')
    if (initial.state !== 'deleted' && initial.expiry > this.now() && req.op !== 'redeem') {
      const key = req.side === 'admin' ? this.env.ADMIN_PUBLIC_KEY : initial[req.side].transport
      const authError = await authenticate(req, key, () => this.now())
      if (authError) return authError
    } else if (req.op !== 'redeem') {
      return this.update(state => ({
        state, result: state ? error(410, state.reason ?? 'gone') : error(404, 'not_found'),
      }))
    }

    // WebCrypto yields. Read the current state again before mutating it.
    return this.update((state, now) => {
      if (!state) return { state, result: error(404, 'not_found') }
      if (state.state === 'deleted') return { state, result: error(410, state.reason ?? 'gone') }
      const clockError = req.op === 'redeem' ? null : checkClock(req, now)
      if (clockError) return { state, result: clockError }

      const hour = Math.floor(now / HOUR)
      if (this.window.hour !== hour) this.window = { hour, count: 0 }
      if (this.window.count >= 600) return { state, result: error(429, 'limit') }
      this.window.count += 1
      const before = JSON.stringify(state)

      if (req.op === 'delete') return { state: this.tombstone(state, now, req.data?.reason ?? 'gone'), result: reply(200) }
      // Moved at most once a day, for the same reason.
      if (state.state === 'active' && req.op !== 'redeem' && state.expiry < now + 179 * DAY) state.expiry = now + 180 * DAY
      const result = this.apply(state, req, now)
      if (JSON.stringify(state) !== before) this.save(state)
      return { state, result }
    })
  }

  status(state) {
    return {
      state: state.state, transport_a: state.a.transport, transport_b: state.b.transport,
      hello_a: state.a.hello, hello_b: state.b.hello, confirm_a: state.a.confirm, confirm_b: state.b.confirm,
      last_put: { a: state.a.put, b: state.b.put }, last_ack: { a: state.a.ack, b: state.b.ack },
      receipt_a: state.a.receipt ?? null, receipt_b: state.b.receipt ?? null,
    }
  }

  apply(state, { op, side, seq, raw, data, authHash, fingerprint }, now) {
    if (op === 'redeem') return this.redeem(state, data, authHash, fingerprint)
    const own = state[side]
    const other = state[peer(side)]
    switch (op) {
      case 'status':
        return reply(200, this.status(state))
      case 'hello':
      case 'confirm':
        if (!state.b.transport || (op === 'confirm' && !state.a.hello)) return error(409, 'state')
        if (own[op] !== null && own[op] !== data[op]) return error(409, 'conflict')
        own[op] = data[op]
        if (state.state !== 'active' && state.a.confirm && state.b.confirm) {
          state.state = 'active'
          state.expiry = now + 180 * DAY
        }
        return reply(200)
      case 'put':
        if (state.state !== 'active') return error(409, 'state')
        return this.put(own, side, seq, raw, now)
      case 'list': {
        const rows = this.sql.exec('SELECT raw FROM messages WHERE sender = ? ORDER BY seq LIMIT 21', peer(side)).toArray()
        return reply(200, { messages: rows.slice(0, 20).map(row => row.raw), more: rows.length > 20,
          channel: this.status(state) })
      }
      case 'ack':
        own.receipt = data.receipt
        if (other.put > 0) {
          const requested = new Set(data.seqs)
          for (const { seq } of this.sql.exec('SELECT seq FROM messages WHERE sender = ?', peer(side)).toArray()) {
            if (!requested.has(seq)) continue
            this.sql.exec('DELETE FROM messages WHERE sender = ? AND seq = ?', peer(side), seq)
            own.ack = Math.max(own.ack, seq)
          }
        }
        return reply(200)
    }
  }

  redeem(state, data, authHash, fingerprint) {
    // Both hashes are canonical encodings of fixed-size values.
    const bytes = value => new TextEncoder().encode(value)
    if (state.redeem_hash && !equal(bytes(authHash), bytes(state.redeem_hash))) return error(401, 'auth')
    if (state.redemption !== null) return state.redemption === fingerprint
      ? reply(200, { transport_a: state.a.transport }) : error(409, 'conflict')
    if (data.transport === state.a.transport) return error(409, 'conflict')
    state.state = 'redeemed'
    state.b.transport = data.transport
    state.b.hello = data.hello
    state.redemption = fingerprint
    return reply(200, { transport_a: state.a.transport })
  }

  put(own, side, seq, raw, now) {
    if (seq <= own.put) {
      const row = this.sql.exec('SELECT raw FROM messages WHERE sender = ? AND seq = ?', side, seq).toArray()[0]
      if (!row) return reply(200, { gone: true })
      return row.raw === raw ? reply(200) : error(409, 'conflict')
    }
    // A gap would let the skipped number answer `gone` later without ever having been stored.
    if (seq !== own.put + 1) return error(409, 'order')
    const { count } = this.sql.exec('SELECT count(*) AS count FROM messages WHERE sender = ?', side).one()
    if (count >= 400) return error(429, 'full')
    this.sql.exec('INSERT INTO messages VALUES (?, ?, ?, ?)', side, seq, raw, now + 14 * DAY)
    own.put = seq
    return reply(200)
  }
}

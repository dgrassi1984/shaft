export const SECOND = 1000
export const DAY = 86400 * SECOND
const MAX_BODY = 48 * 1024
const encoder = new TextEncoder()
const decoder = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true })
const jsonString = /"(?:[^"\\]|\\.)*"(\s*:)?/g

export function reply(status, body = {}) {
  return { status, body }
}

export function error(status, code) {
  return reply(status, { error: code })
}

export function b64(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes))).replaceAll('+', '-')
    .replaceAll('/', '_').replace(/=+$/, '')
}

function decode(value, size) {
  if (typeof value !== 'string' || (size !== undefined && value.length !== Math.ceil(size * 4 / 3)) ||
      !/^[A-Za-z0-9_-]+$/.test(value)) return null
  try {
    const bytes = Uint8Array.from(atob(value.replaceAll('-', '+').replaceAll('_', '/')), c => c.charCodeAt(0))
    return b64(bytes) === value ? bytes : null
  } catch {
    return null
  }
}

export function digest(bytes) {
  return crypto.subtle.digest('SHA-256', bytes)
}

function publicKey(value) {
  const bytes = decode(value, 32)
  if (!bytes) return null
  return crypto.subtle.importKey('raw', bytes, 'Ed25519', false, ['verify'])
}

async function idKey(secret) {
  const bytes = decode(secret, 32)
  if (!bytes) throw new Error('Invalid ID_SECRET')
  return crypto.subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
}

export async function makeId(secret) {
  const id = new Uint8Array(24)
  crypto.getRandomValues(id.subarray(0, 16))
  const mac = await crypto.subtle.sign('HMAC', await idKey(secret), id.subarray(0, 16))
  id.set(new Uint8Array(mac, 0, 8), 16)
  return b64(id)
}

export function equal(a, b) {
  return a.length === b.length && crypto.subtle.timingSafeEqual(a, b)
}

export async function validId(value, secret) {
  const id = decode(value, 24)
  if (!id) return false
  const mac = await crypto.subtle.sign('HMAC', await idKey(secret), id.subarray(0, 16))
  return equal(new Uint8Array(mac, 0, 8), id.subarray(16))
}

function signatureBytes(req) {
  const prefix = encoder.encode('shaft-contacts/1 request')
  const fields = [req.origin, req.method, req.target, req.time].map(s => encoder.encode(s))
  fields.push(new Uint8Array(req.hash))
  const bytes = new Uint8Array(prefix.length + fields.reduce((n, field) => n + 4 + field.length, 0))
  const view = new DataView(bytes.buffer)
  bytes.set(prefix)
  let offset = prefix.length
  for (const field of fields) {
    view.setUint32(offset, field.length)
    bytes.set(field, offset + 4)
    offset += 4 + field.length
  }
  return bytes
}

export async function authenticate(req, key, now, { clock = true } = {}) {
  const sig = decode(req.signature, 64)
  if (!sig || !/^(?:0|[1-9][0-9]{0,15})$/.test(req.time) ||
      !Number.isSafeInteger(Number(req.time))) return error(401, 'signature')
  let verified
  try {
    const imported = await publicKey(key)
    verified = imported && await crypto.subtle.verify('Ed25519', imported, sig, signatureBytes(req))
  } catch {
    return error(401, 'signature')
  }
  if (!verified) return error(401, 'signature')
  return clock ? checkClock(req, now()) : null
}

export function checkClock(req, now) {
  const seconds = Math.floor(now / SECOND)
  if (Math.abs(seconds - Number(req.time)) > 300) return reply(401, { error: 'clock', now: seconds })
  return null
}

async function readBytes(request) {
  const length = request.headers.get('Content-Length')
  if (length !== null && !/^\d+$/.test(length)) return error(400, 'body')
  if (Number(length) > MAX_BODY) return error(413, 'body')
  if (!request.body) return new Uint8Array(0)
  const reader = request.body.getReader()
  const bytes = new Uint8Array(MAX_BODY)
  let offset = 0
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      if (offset + value.length > MAX_BODY) {
        void reader.cancel().catch(() => {})
        return error(413, 'body')
      }
      bytes.set(value, offset)
      offset += value.length
    }
    return bytes.subarray(0, offset)
  } catch {
    return error(400, 'body')
  } finally {
    reader.releaseLock()
  }
}

const sequence = n => Number.isSafeInteger(n) && n > 0
const binary = size => value => Boolean(decode(value, size))
const hello = value => (decode(value)?.length ?? 0) > 28
const receipt = value => value && Object.keys(value).length === 2 &&
  typeof value.text === 'string' && encoder.encode(value.text).length <= 2048 && binary(64)(value.sig)
const inputs = {
  create: {
    request_id: value => typeof value === 'string' && value.length > 0,
    transport: binary(32),
    redeem_hash: binary(32),
    expires: sequence,
  },
  redeem: { auth: binary(32), transport: binary(32), hello },
  hello: { hello },
  confirm: { confirm: binary(64) },
  delete: { reason: value => value === 'declined' },
  put: {
    v: value => value === 1,
    from: value => value === 'a' || value === 'b',
    id: binary(16),
    seq: sequence,
    sealed: value => [1, 2, 4, 8, 16, 24].some(kib => binary(kib * 1024 + 48)(value)),
    sig: binary(64),
  },
  ack: { seqs: value => Array.isArray(value) && value.every(sequence), receipt },
}

export async function parse(request, url, op, seq) {
  const bytes = await readBytes(request)
  if (!(bytes instanceof Uint8Array)) return bytes
  let raw = ''
  let data
  const schema = op === 'delete' && !bytes.length ? undefined : inputs[op]
  if (schema) {
    try {
      raw = decoder.decode(bytes)
      data = JSON.parse(raw)
    } catch {
      return error(400, 'body')
    }
    // ACK adds exactly two keys in its nested receipt object.
    if (!data || Array.isArray(data) || typeof data !== 'object' ||
        Object.keys(data).length !== Object.keys(schema).length ||
        [...raw.matchAll(jsonString)].filter(match => match[1]).length !== Object.keys(schema).length + (op === 'ack' ? 2 : 0) ||
        !Object.entries(schema).every(([key, valid]) => Object.hasOwn(data, key) && valid(data[key]))) {
      return error(400, 'body')
    }
  } else if (bytes.length) {
    return error(400, 'body')
  }

  const side = request.headers.get('X-Shaft-Side')
  if (op !== 'redeem' && !(op === 'create' ? side === 'admin' :
      op === 'hello' ? side === 'a' : side === 'a' || side === 'b' || (op === 'delete' && side === 'admin'))) {
    return error(401, 'side')
  }
  if (op === 'put' && (data.seq !== seq || data.from !== side)) return error(400, 'body')
  const signature = request.headers.get('X-Shaft-Sig')
  const hash = await digest(bytes)
  let authHash
  if (op === 'redeem') {
    authHash = b64(await digest(decode(data.auth, 32)))
    delete data.auth
  }
  return {
    op, side, seq, raw: op === 'put' ? raw : undefined, data, hash, authHash, origin: url.origin,
    method: request.method, fingerprint: op === 'redeem' ? b64(hash) : undefined,
    // Preserve a trailing '?' as well as the query bytes and their order.
    target: request.url.slice(url.origin.length),
    time: request.headers.get('X-Shaft-Time') ?? '',
    signature,
  }
}

export function route(method, path) {
  if (path === '/v1/channels' && method === 'POST') return { op: 'create' }
  const match = /^\/v1\/channels\/([A-Za-z0-9_-]{32})(\/.*)?$/.exec(path)
  if (!match) return {}
  const [, id, tail = ''] = match
  const op = {
    'POST /redeem': 'redeem', 'GET ': 'status', 'DELETE ': 'delete',
    'PUT /hello': 'hello', 'PUT /confirm': 'confirm', 'GET /messages': 'list', 'POST /ack': 'ack',
  }[method + ' ' + tail]
  if (op) return { id, op }
  const seq = Number(/^\/messages\/([1-9][0-9]*)$/.exec(tail)?.[1])
  if (method === 'PUT' && sequence(seq)) return { id, op: 'put', seq }
  return {}
}

# Contacts protocol, version 1

Two SHAFT servers, each behind NAT, exchange short texts through a mailbox neither has to trust with content. This
file is the contract between the mailbox (`relay/`, a Cloudflare Worker) and the server (`supervisor/contacts_*.py`).

Notation: `b64` is unpadded base64url. `H` is SHA-256. `||` joins byte strings; every variable-length field inside a
hash or signature is preceded by its length as a 4-byte big-endian integer (`lp(x)`). JSON bodies are UTF-8.

## 1. What each party is trusted with

The mailbox sees IP addresses, times, padded sizes and which two slots form a channel. It can delay, drop or refuse
messages. It must not be able to read, alter, forge, reorder unnoticed, or replay them, nor to pair as either side.
Keys are made per channel: two contacts of one server share no public key.

## 2. Keys

| Key | Type | Holder |
|---|---|---|
| admin | Ed25519 | the mailbox owner's server; its public key is the Worker's `ADMIN_PUBLIC_KEY` |
| transport | Ed25519, per channel and side | signs mailbox requests only |
| signing | Ed25519, per channel and side | signs messages and confirmations |
| kem | X25519, per channel and side | opens messages sealed to this side |
| invite secret `T` | 32 random bytes | in the link's fragment; the mailbox never gets it |

From `T`: `auth = HKDF-SHA256(T, info="shaft-contacts/1 redeem", 32)` and
`pair = HKDF-SHA256(T, info="shaft-contacts/1 pair", 32)`, salt empty.

## 3. Pairing

Side `a` invites, side `b` accepts.

1. `a` makes its keys and a 32-byte nonce `Na`, and the commitment
   `C = H("shaft-contacts/1 commit" || lp(SIGNa) || lp(KEMa) || lp(Na))`.
   It creates a channel (admin-signed) with `TRANSPORTa`, `redeem_hash = H(auth)` and an expiry of at most 24 hours.
2. The link is `https://<relay>/i#<b64(json)>`, json = `{v:1, r:<relay origin>, c:<channel id>, t:b64(T), k:b64(C)}`.
3. `b` makes its keys and nonce `Nb`, and redeems with `auth`, `TRANSPORTb` and `hello_b`. The mailbox accepts one
   redemption, ever. `hello_b = seal_pair(json{sign, kem, nonce})`.
4. `a` fetches `hello_b`, fixes it (a second one is never read), and only then posts
   `hello_a = seal_pair(json{sign, kem, nonce})`. `b` checks it against `C`; a mismatch burns the channel.
5. Both compute the transcript
   `X = H("shaft-contacts/1 transcript" || lp(relay origin) || lp(channel id) || lp(C) || lp(SIGNa) || lp(KEMa) ||
   lp(TRANSPORTa) || lp(Na) || lp(SIGNb) || lp(KEMb) || lp(TRANSPORTb) || lp(Nb))`
   and show the code: the first 8 bytes of `H("shaft-contacts/1 code" || X)` as an integer modulo 1,000,000, six
   digits. The operators compare it by voice.
6. Each operator's yes sends `confirm = sign(SIGNself, "shaft-contacts/1 confirm" || side || X)`. A side is active
   once its operator said yes AND the peer's confirm verified. A no, or a wrong confirm, deletes the channel.

`seal_pair(p)` is ChaCha20-Poly1305 with key `pair`, a random 12-byte nonce put in front, and aad
`"shaft-contacts/1 hello" || side || lp(channel id)`. It keeps the mailbox from reading the keys; it authenticates nobody
(whoever has the link has `T`). The code does. `TRANSPORT*` values are told by the mailbox in clear and bound by `X`.

## 4. Messages

`epoch = X`. Header (canonical bytes): `"shaft-contacts/1 message" || side || lp(epoch) || id (16 random bytes) ||
seq (8-byte big-endian, from 1 to 2^53 - 1)`.

- Plaintext: JSON `{"t":"text","body":…,"at":<ISO 8601 UTC>}`, then padded: 4-byte length, the JSON, zeros up to the next
  of 1, 2, 4, 8, 16 or 24 KiB in total.
- `sealed = HPKE base mode (X25519, HKDF-SHA256, ChaCha20-Poly1305)` to the peer's `kem`, info = header, aad empty
  (the key schedule already binds the header).
- `sig = sign(SIGNself, header || lp(sealed))`.
- Envelope (the blob the mailbox stores): JSON `{v:1, from:side, id:b64, seq:int, sealed:b64, sig:b64}`.

The receiver checks version, side, epoch, signature, then opens, then stores the message and its `seq` in one database
transaction, then acknowledges. A `seq` or `id` already stored is acknowledged again and not delivered again. Same `seq`
with different bytes stops the channel ("pair again"). Missing numbers are shown as missing, never waited for.

## 5. Lost state

The mailbox reports, for each side, `last_put` (the highest `seq` that side has stored) and `last_ack` (the highest
`seq` that side has acknowledged). A server whose own counters are lower was restored from an older copy: it stops the
channel and asks to pair again. It never resumes numbering from the mailbox's value.

## 6. Mailbox API

All bodies JSON; errors `{"error": code}`. Every request except redeem and the invite page is signed with headers
`X-Shaft-Time` (unix seconds in decimal, within 300 of the mailbox's clock), `X-Shaft-Side` (`admin`, `a`, `b`) and `X-Shaft-Sig` =
b64 of the Ed25519 signature over `"shaft-contacts/1 request" || lp(origin) || lp(method) || lp(path with query) ||
lp(time) || lp(H(body))`. A 401 carries `{"error":"clock","now":…}` when only the time is wrong. Every operation is
idempotent, so a request replayed within the window changes nothing.

| Request | By | Does |
|---|---|---|
| `POST /v1/channels` `{request_id, transport, redeem_hash, expires}` | admin | 201 `{channel}`; the same `request_id` gives the same channel |
| `POST /v1/channels/<c>/redeem` `{auth, transport, hello}` | holder of the link | 200 `{transport_a}`; 409 once redeemed by another key (the same key and body gets 200 again); 410 expired; 10 wrong `auth` burn the channel |
| `GET /v1/channels/<c>` | a, b | `{state, transport_a, transport_b, hello_a, hello_b, confirm_a, confirm_b, last_put:{a,b}, last_ack:{a,b}}` |
| `PUT /v1/channels/<c>/hello` `{hello}` | a | once, after redemption; other bytes later: 409 |
| `PUT /v1/channels/<c>/confirm` `{confirm}` | a, b | once each |
| `PUT /v1/channels/<c>/messages/<seq>` (envelope) | a, b | into the other side's slot; needs both confirms; same bytes again: 200; other bytes: 409; `seq` at or under `last_put` and already gone: 200 `{gone:true}` |
| `GET /v1/channels/<c>/messages` | a, b | `{messages:[…], more}`: the oldest 20 waiting for the caller, each the exact envelope text it was put with |
| `POST /v1/channels/<c>/ack` `{seqs:[…]}` | a, b | deletes them; unknown ones are ignored. A side acknowledges only what it has stored |
| `DELETE /v1/channels/<c>` | admin, a, b | deletes everything and leaves a tombstone: 410 from then on |
| `GET /i` | anyone | a static page that opens `shaft://invite#…` from its own fragment; the fragment is never sent |

A channel id is `b64(r || HMAC-SHA256(ID_SECRET, r)[:8])` with 16 random bytes `r`: the Worker refuses an id it did not make with
404 before touching storage.

Limits: 48 KiB per body (413); 400 waiting messages per slot (429 `full`); 600 requests per channel per hour and 100 live
channels (429). Expiry: an unpaired channel at its own expiry, a message after 14 days, tombstones after 30 days. An
active channel with no signed request for 180 days is deleted. Logs never contain a body, an `auth` or a signature.

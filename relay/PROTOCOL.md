# Contacts protocol, version 1

Two SHAFT servers, each behind NAT, exchange short texts through a mailbox neither has to trust with content. This
file is the contract between the mailbox (`relay/`, a Cloudflare Worker) and the server (`supervisor/contacts_*.py`).

Notation: `b64` is unpadded base64url. `H` is SHA-256. `||` joins byte strings. `lp(x)` is `x` preceded by its length as a
4-byte big-endian integer, and stands exactly where the formulas below write it. Quoted literals are raw ASCII. `side` is
the single byte `a` or `b`. Keys, nonces, hashes and `X` are raw bytes (32 each) inside formulas and b64 inside JSON. A
channel id enters formulas as its b64 text, the relay origin as the link's `r` (scheme and host, a port only when not the
default, no trailing slash). JSON is UTF-8; KiB is 1024 bytes.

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
   `C = H("shaft-contacts/1 commit" || lp(SIGNa) || lp(KEMa) || lp(TRANSPORTa) || lp(Na))`.
   It creates a channel (admin-signed) with `TRANSPORTa`, `redeem_hash = H(auth)` and an expiry of at most 24 hours.
2. The link is `https://<relay>/i#<b64(json)>`, json = `{v:1, r:<relay origin>, c:<channel id>, t:b64(T), k:b64(C)}`, and
   optionally `n`, the inviter's name for itself (at most 60 characters): shown as unverified, in no formula.
3. `b` makes its keys and nonce `Nb`, and redeems with `auth`, `TRANSPORTb` and `hello_b`. The mailbox accepts one
   redemption, ever. `hello_b = seal_pair(json{sign, kem, transport, nonce})`.
4. `a` fetches `hello_b`, fixes it (a second one is never read), and only then posts
   `hello_a = seal_pair(json{sign, kem, transport, nonce})`. `b` checks it against `C`; a mismatch burns the channel.
   Each side also checks that the transport key the mailbox names for the peer is the one in the peer's hello.
5. Both compute the transcript
   `X = H("shaft-contacts/1 transcript" || lp(relay origin) || lp(channel id) || lp(C) || lp(SIGNa) || lp(KEMa) ||
   lp(TRANSPORTa) || lp(Na) || lp(SIGNb) || lp(KEMb) || lp(TRANSPORTb) || lp(Nb))`
   and show the code: the first 8 bytes of `H("shaft-contacts/1 code" || X)` as an integer (big-endian) modulo 1,000,000,
   zero-padded to six digits. The operators compare it by voice.
6. Each operator's yes sends `confirm = sign(SIGNself, "shaft-contacts/1 confirm" || side || X)`. A side is active
   once its operator said yes AND the peer's confirm verified. A no, or a wrong confirm, deletes the channel.

`seal_pair(p)` is ChaCha20-Poly1305 with key `pair`, a random 12-byte nonce put in front, and aad
`"shaft-contacts/1 hello" || side || lp(channel id)`. It keeps the mailbox from reading the keys; it authenticates nobody
(whoever has the link has `T`). The code does.

Every input of `X` must be fixed before the other side's nonce is known, or six digits can be searched for: `a`'s by `C`
in the link, `b`'s by step 4. This includes the transport keys. An earlier draft took `TRANSPORTa` from the mailbox after
`hello_b` and an attacker holding the link could match both codes with about a million hashes. Never add a field to `X`
that is not in `C` or `hello_b`, or known from the link.

A channel without both confirmations is deleted at the invite's expiry, also when already redeemed.

## 4. Messages

`epoch = X`. Header (canonical bytes): `"shaft-contacts/1 message" || side || lp(epoch) || id (16 random bytes) ||
seq (8-byte big-endian, from 1 to 2^53 - 1)`.

- Plaintext: JSON `{"t":"text","body":…,"at":<ISO 8601 UTC>}`, then padded: 4-byte big-endian
  length of the JSON, the JSON, zeros up to the smallest of 1, 2, 4, 8, 16 or 24 KiB that holds all of it.
- `sealed = HPKE base mode (X25519, HKDF-SHA256, ChaCha20-Poly1305)` to the peer's `kem`, info = header, aad empty
  (the key schedule already binds the header).
- `sig = sign(SIGNself, header || lp(sealed))`.
- Envelope (the blob the mailbox stores): JSON `{v:1, from:side, id:b64, seq:int, sealed:b64, sig:b64}`.

The receiver requires `v` 1, `from` equal to the peer's side, and `sig` valid under the peer's signing key over the header it
rebuilds with this channel's `X`. An envelope that fails this is ignored: not stored, not acknowledged, not a conflict.
One that passes but does not open, or opens to something else than section 4 allows, is stored as unreadable, so it is
acknowledged and cannot hold up the queue. The message and its `seq` go into one database transaction, then the
acknowledgement is sent. A `seq` or `id` already stored is acknowledged again and not delivered again. Same `seq` with
different bytes and a valid signature stops the channel ("pair again"). Missing numbers are shown as missing, never
waited for.

**Receipts.** With each acknowledgement the receiver sends a receipt: the text of JSON `{"max":n,"missing":[[from,to],…]}`
(`n` the highest `seq` it has stored, at most 50 ranges, the oldest kept) and
`sign(SIGNself, "shaft-contacts/1 receipt" || side || lp(X) || lp(text))`, `side` being the receiver's. The sender calls a
message received only when a receipt with a valid signature covers it. The mailbox taking a message proves only that the
mailbox took it; a message it dropped stays "not confirmed" at the sender, also when it was the last one.

## 5. Lost state

The mailbox reports, for each side, `last_put` (the highest `seq` that side has stored) and `last_ack` (the highest
`seq` that side has acknowledged). A server whose own counters are lower was restored from an older copy: it stops the
channel and asks to pair again. It never resumes numbering from the mailbox's value. The same holds for a
valid receipt whose `max` is above the server's own last `seq`. The mailbox's counters are its word only: they can stop a
channel, never mark a message as received. A mailbox that lies low can hide a restore until a receipt or a conflict
shows it.

## 6. Mailbox API

All bodies JSON; errors `{"error": code}`. Every request except redeem and the invite page is signed with headers
`X-Shaft-Time` (unix seconds in decimal, within 300 of the mailbox's clock), `X-Shaft-Side` (`admin`, `a`, `b`) and `X-Shaft-Sig` =
b64 of the Ed25519 signature over `"shaft-contacts/1 request" || lp(origin) || lp(method) || lp(path with query) ||
lp(time) || lp(H(body))`. A 401 carries `{"error":"clock","now":…}` when only the time is wrong. The path is
signed as sent, query included, never normalised. Every operation is idempotent: a request replayed within the window (a
time is valid for up to 600 seconds) changes nothing, except that an older receipt may replace a newer one, which the
sender ignores because `max` only grows.

| Request | By | Does |
|---|---|---|
| `POST /v1/channels` `{request_id, transport, redeem_hash, expires}` | admin | 201 `{channel}`; the same `request_id` gives the same channel |
| `POST /v1/channels/<c>/redeem` `{auth, transport, hello}` | holder of the link | 200 `{transport_a}`; 409 once redeemed by another key (the same body gets 200 again, any other is refused and the first kept); 410 if tombstoned (see DELETE); 401 wrong `auth`, which changes nothing |
| `GET /v1/channels/<c>` | a, b | `{state, transport_a, transport_b, hello_a, hello_b, confirm_a, confirm_b, last_put:{a,b}, last_ack:{a,b}, receipt_a, receipt_b}` (a receipt is `{text, sig}` or null) |
| `PUT /v1/channels/<c>/hello` `{hello}` | a | once, after redemption; same bytes again: 200; other bytes: 409 |
| `PUT /v1/channels/<c>/confirm` `{confirm}` | a, b | once each; same bytes again: 200; other bytes: 409 |
| `PUT /v1/channels/<c>/messages/<seq>` (envelope) | a, b | into the other side's slot; needs both confirms; a new `seq` must be `last_put` + 1 (409 `order`); same bytes again: 200; other bytes: 409; `seq` at or under `last_put` and already gone: 200 `{gone:true}` |
| `GET /v1/channels/<c>/messages` | a, b | `{messages:[…], more}`: the oldest 20 waiting for the caller, each the exact envelope text it was put with, and `channel`, the same object `GET /v1/channels/<c>` gives: an idle poll is one request |
| `POST /v1/channels/<c>/ack` `{seqs:[…], receipt:{text, sig}}` | a, b | keeps the receipt as the caller's latest (text at most 2 KiB, not interpreted) and deletes those messages; unknown ones are ignored. A side acknowledges only what it has stored |
| `DELETE /v1/channels/<c>` (empty or `{reason:"declined"}`) | admin, a, b | deletes the channel data and leaves a tombstone. Later requests get 410 `declined` for a no, `gone` for an ordinary deletion, `expired` for an invitation deadline, or `lost` for an idle active channel |
| `GET /i` | anyone | a static page that opens `shaft://invite#…` from its own fragment; the fragment is never sent |

A channel id is `b64(r || HMAC-SHA256(ID_SECRET, r)[:8])` with 16 random bytes `r`: the Worker refuses an id it did not make with
404 before touching storage.

Limits: 48 KiB per body (413); 400 waiting messages per slot (429 `full`); 600 requests per channel per hour and 100 live
channels (429). Expiry: an unpaired channel at its own expiry, a message after 14 days, tombstones after 30 days. An
active channel with no signed request for 180 days is deleted. Logs never contain a body, an `auth` or a signature.

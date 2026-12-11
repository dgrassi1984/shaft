# Contacts mailbox

This Worker holds encrypted pairing data and messages for the SHAFT
[contacts protocol](PROTOCOL.md). It can see network metadata, channel IDs,
transport public keys, the derived redemption proof, receipt ranges, counters, and ciphertext
sizes. The invite secret stays in the URL fragment. SHAFT peers hold the
keys that open messages.

After a sync, the sender's Contacts status reports inclusive sequence ranges
under `sent.confirmed`, `sent.missing`, and `sent.unconfirmed`. A peer's
signed receipt establishes which sequences it stored or reported missing. A
sent sequence with no receipt coverage stays unconfirmed.

## Test locally

From the repository root, install the pinned development dependency and run
the tests.

```sh
cd relay
npm install
npm test
```

The tests use Wrangler's bundled Miniflare and local SQLite storage.
They need no Cloudflare account or internet access after installation.

## Deploy

Use a Cloudflare Workers Free account. In `wrangler.jsonc`, set
`ADMIN_PUBLIC_KEY` to the operator's raw 32-byte Ed25519 public key in
unpadded base64url. Set `ID_SECRET` to 32 random bytes in the same encoding.
Keep it stable across redeployments because it authenticates existing
channel IDs.

From `relay/`, put `ID_SECRET` in an ignored Wrangler secrets file
named `.dev.vars`, then deploy with the local Wrangler.

```sh
npx wrangler deploy --secrets-file .dev.vars
```

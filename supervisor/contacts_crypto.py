"""Single-request crypto worker. Run with the isolated Contacts interpreter."""
import hashlib
from pathlib import Path
import secrets
import sys

# Isolated mode drops the script directory; import only our adjacent wire module.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from contacts_wire import BODY_LIMIT, PREFIX, b64, dump, load, lp, seq_bytes, sequence, side_bytes, unb64
else:
    from .contacts_wire import BODY_LIMIT, PREFIX, b64, dump, load, lp, seq_bytes, sequence, side_bytes, unb64


def _serve():
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives import hashes, hpke
    from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    def sign(key, data):
        return b64(ed25519.Ed25519PrivateKey.from_private_bytes(unb64(key, 32)).sign(data))

    def verify(key, signature, data):
        ed25519.Ed25519PublicKey.from_public_bytes(unb64(key, 32)).verify(unb64(signature, 64), data)

    def keys(kind):
        classes = {"ed25519": ed25519.Ed25519PrivateKey, "x25519": x25519.X25519PrivateKey}
        key = classes[kind].generate()
        return {"private": b64(key.private_bytes_raw()), "public": b64(key.public_key().public_bytes_raw())}

    def invite(secret):
        def derive(label):
            return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"", info=PREFIX + label).derive(secret)

        auth = derive(b"redeem")
        return {"auth": b64(auth), "redeem_hash": b64(hashlib.sha256(auth).digest()), "pair": b64(derive(b"pair"))}

    def hello_fields(hello):
        if not isinstance(hello, dict) or set(hello) != {"sign", "kem", "transport", "nonce"}:
            raise ValueError("invalid hello")
        return [unb64(hello[field], 32) for field in ("sign", "kem", "transport", "nonce")]

    def hello(q):
        aad = PREFIX + b"hello" + side_bytes(q["side"]) + lp(q["channel"].encode("ascii"))
        cipher = ChaCha20Poly1305(unb64(q["pair"], 32))
        if q["op"] == "seal_hello":
            value = q["hello"]
            hello_fields(value)
            nonce = secrets.token_bytes(12)
            return b64(nonce + cipher.encrypt(nonce, dump(value), aad))
        blob = unb64(q["sealed"])
        value = load(cipher.decrypt(blob[:12], blob[12:], aad))
        hello_fields(value)
        return value

    def transcript(q):
        fields = [q["origin"].encode("ascii"), q["channel"].encode("ascii"), unb64(q["commitment"], 32)]
        for side in ("a", "b"):
            fields.extend(hello_fields(q[side]))
        return b64(hashlib.sha256(PREFIX + b"transcript" + b"".join(map(lp, fields))).digest())

    def confirm(q):
        data = PREFIX + b"confirm" + side_bytes(q["side"]) + unb64(q["epoch"], 32)
        if q["op"] == "sign_confirm":
            return sign(q["key"], data)
        verify(q["key"], q["signature"], data)
        return True

    def request(q):
        fields = [q[field].encode("ascii") for field in ("origin", "method", "path", "time")]
        fields.append(hashlib.sha256(unb64(q["body"])).digest())
        data = PREFIX + b"request" + b"".join(map(lp, fields))
        if q["op"] == "sign_request":
            return sign(q["key"], data)
        verify(q["key"], q["signature"], data)
        return True

    def receipt(q):
        data = PREFIX + b"receipt" + side_bytes(q["side"]) + lp(unb64(q["epoch"], 32)) + lp(q["text"].encode("utf-8"))
        if q["op"] == "sign_receipt":
            return sign(q["key"], data)
        verify(q["key"], q["signature"], data)
        return True

    def header(side, epoch, ident, seq):
        return PREFIX + b"message" + side_bytes(side) + lp(unb64(epoch, 32)) + unb64(ident, 16) + seq_bytes(sequence(seq))

    buckets = (1024, 2048, 4096, 8192, 16384, 24576)

    def seal_message(q):
        raw = dump(q["plaintext"])
        size = next((bucket for bucket in buckets if len(raw) + 4 <= bucket), None)
        if size is None:
            raise ValueError("oversized plaintext")
        padded = (len(raw).to_bytes(4, "big") + raw).ljust(size, b"\0")
        ident = b64(secrets.token_bytes(16))
        info = header(q["side"], q["epoch"], ident, q["seq"])
        public = x25519.X25519PublicKey.from_public_bytes(unb64(q["kem"], 32))
        suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.CHACHA20_POLY1305)
        sealed = suite.encrypt(padded, public, info=info)
        return {"v": 1, "from": q["side"], "id": ident, "seq": q["seq"], "sealed": b64(sealed),
                "sig": sign(q["sign"], info + lp(sealed))}

    def open_message(q):
        envelope = q["envelope"]
        if (set(envelope) != {"v", "from", "id", "seq", "sealed", "sig"} or type(envelope["v"]) is not int
                or envelope["v"] != 1 or envelope["from"] != q["side"]):
            raise ValueError("invalid envelope")
        info = header(q["side"], q["epoch"], envelope["id"], envelope["seq"])
        sealed = unb64(envelope["sealed"])
        # The epoch is implicit in the authenticated header.
        verify(q["sign"], envelope["sig"], info + lp(sealed))
        private = x25519.X25519PrivateKey.from_private_bytes(unb64(q["kem"], 32))
        suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.CHACHA20_POLY1305)
        try:
            padded = suite.decrypt(sealed, private, info=info)
            length = int.from_bytes(padded[:4], "big")
            size = next((bucket for bucket in buckets if length + 4 <= bucket), None)
            if len(padded) != size or any(padded[length + 4:]):
                return None
            value = load(padded[4:length + 4])
            dump(value)  # Reject values that cannot be returned as UTF-8 JSON.
            return value
        except (InvalidTag, ValueError, RecursionError):
            return None

    try:
        q = load(sys.stdin.buffer.read(4 * BODY_LIMIT + 1))
        handlers = {
            "keys": lambda: keys(q["kind"]),
            "invite": lambda: invite(unb64(q["secret"], 32)),
            "seal_hello": lambda: hello(q),
            "open_hello": lambda: hello(q),
            "commitment": lambda: b64(hashlib.sha256(PREFIX + b"commit" + b"".join(map(lp, hello_fields(q["hello"])))).digest()),
            "transcript": lambda: transcript(q),
            "code": lambda: f'{int.from_bytes(hashlib.sha256(PREFIX + b"code" + unb64(q["epoch"], 32)).digest()[:8], "big") % 1000000:06}',
            "sign_confirm": lambda: confirm(q),
            "verify_confirm": lambda: confirm(q),
            "sign_request": lambda: request(q),
            "verify_request": lambda: request(q),
            "sign_receipt": lambda: receipt(q),
            "verify_receipt": lambda: receipt(q),
            "seal_message": lambda: seal_message(q),
            "open_message": lambda: open_message(q),
        }
        return {"ok": handlers[q["op"]]()}
    except (InvalidSignature, InvalidTag, KeyError, ValueError, TypeError, RecursionError):
        return {"error": "invalid"}


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(dump(_serve()) + b"\n")
    except ImportError:
        sys.stdout.buffer.write(b'{"error":"missing_dependency"}\n')
    except Exception:
        sys.stdout.buffer.write(b'{"error":"worker_failed"}\n')

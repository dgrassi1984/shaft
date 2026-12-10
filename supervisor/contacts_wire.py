"""Shared Contacts wire encodings. This module uses only the standard library."""
import base64
import binascii
import hashlib
import json

PREFIX = b"shaft-contacts/1 "
BODY_LIMIT = 48 * 1024
RECEIPT_LIMIT = 2 * 1024
RECEIPT_RANGES = 50
MAX_SEQ = 2**53 - 1   # the mailbox counts in JavaScript numbers


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def unb64(value, size=None):
    if not isinstance(value, str):
        raise ValueError("invalid base64url")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("invalid base64url") from None
    if b64(raw) != value or (size is not None and len(raw) != size):
        raise ValueError("invalid base64url")
    return raw


def dump(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def comparison_code(epoch):
    digest = hashlib.sha256(PREFIX + b"code" + unb64(epoch, 32)).digest()
    return f"{int.from_bytes(digest[:8], 'big') % 1000000:06}"


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _constant(_value):
    raise ValueError("invalid JSON constant")


def load(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)


def lp(value):
    return len(value).to_bytes(4, "big") + value


def side_bytes(side):
    if side not in ("a", "b"):
        raise ValueError("invalid side")
    return side.encode("ascii")


def sequence(value, minimum=1):
    if type(value) is not int or not minimum <= value <= MAX_SEQ:
        raise ValueError("invalid sequence")
    return value


def seq_bytes(value):
    return sequence(value, minimum=0).to_bytes(8, "big")

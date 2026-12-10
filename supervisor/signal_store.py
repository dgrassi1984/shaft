"""Signal Desktop's encrypted database, opened read-only as an in-memory SQLite copy. Stdlib only (macOS).

Signal keeps its messages in an SQLCipher 4 database whose key is itself encrypted in config.json, under a secret in
the login Keychain (Electron's safeStorage; read through the SHAFT app, messages_reader.py). Nothing decrypted touches
the disk: the pages are decrypted in memory, the write-ahead log's committed pages laid over them, and the result given
to SQLite as a deserialized database. Signal's own files are only read.

  database_key(config, secret)      the database's raw key from config.json and the Keychain secret.
  plain(db, wal, key)               the decrypted database image of the two files' bytes.
  attachment(data, local_key, size) the plain bytes of one attachment file.

SQLCipher 4: pages of 4096 bytes, each ending in an 80-byte reserve (16 of IV, 64 of HMAC-SHA512 over the page and its
number); AES-256-CBC; the first page's first 16 bytes are the salt. Signal passes a raw key, so only the HMAC key is
derived (PBKDF2-SHA512, 2 rounds, the salt XOR 0x3a).
"""
from __future__ import annotations

import ctypes
import functools
import hashlib
import hmac
import json
import struct

PAGE, RESERVE = 4096, 80
_HEADER = b"SQLite format 3\0"
_WAL_MAGIC = (0x377F0682, 0x377F0683)


class StoreError(RuntimeError):
    """Signal's files are not what this module reads (a changed format, another key, a torn copy)."""


@functools.cache
def _lib():
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    lib.CCCrypt.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t,
                            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                            ctypes.POINTER(ctypes.c_size_t)]
    lib.CCCrypt.restype = ctypes.c_int32
    return lib


def aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes, *, padding: bool) -> bytes:
    if len(iv) != 16 or len(key) not in (16, 32) or len(data) % 16:
        raise StoreError("malformed encrypted data")
    out, moved = ctypes.create_string_buffer(len(data) + 16), ctypes.c_size_t()
    if _lib().CCCrypt(1, 0, 1 if padding else 0, key, len(key), iv, data, len(data), out, len(out), ctypes.byref(moved)):
        raise StoreError("encrypted data could not be decrypted")
    return out.raw[:moved.value]


def database_key(config: bytes, secret: str) -> bytes:
    try:
        wrapped = bytes.fromhex(json.loads(config)["encryptedKey"])
    except (ValueError, KeyError, TypeError):
        raise StoreError("Signal's config.json has no encrypted database key") from None
    if not wrapped.startswith(b"v10"):
        raise StoreError("Signal's database key is wrapped in a way this SHAFT does not know")
    unwrap = hashlib.pbkdf2_hmac("sha1", secret.encode(), b"saltysalt", 1003, 16)
    try:
        key = bytes.fromhex(aes_cbc_decrypt(unwrap, b" " * 16, wrapped[3:], padding=True).decode("ascii"))
    except (ValueError, UnicodeDecodeError):
        key = b""
    if len(key) != 32:
        raise StoreError("the Keychain secret does not open Signal's database key")
    return key


def _page(raw: bytes, number: int, key: bytes, mac_key: bytes) -> bytes:
    """One decrypted page, its HMAC checked first. The reserve is kept (zeroed): SQLite skips it."""
    start = 16 if number == 1 else 0
    body, iv, mac = raw[start:PAGE - RESERVE], raw[PAGE - RESERVE:PAGE - 64], raw[PAGE - 64:]
    want = hmac.digest(mac_key, body + iv + struct.pack("<I", number), "sha512")
    if not hmac.compare_digest(want, mac):
        raise StoreError("a page of Signal's database does not check out")
    return (_HEADER if number == 1 else b"") + aes_cbc_decrypt(key, iv, body, padding=False) + bytes(RESERVE)


def _checksum(order: str, data: bytes, sums: tuple[int, int]) -> tuple[int, int]:
    """SQLite's running checksum of a write-ahead log, over `data` in the byte order the log's header names."""
    a, b = sums
    words = struct.unpack(f"{order}{len(data) // 4}I", data)
    for x, y in zip(words[::2], words[1::2]):
        a = (a + x + b) & 0xFFFFFFFF
        b = (b + y + a) & 0xFFFFFFFF
    return a, b


def _committed(wal: bytes) -> tuple[dict[int, bytes], int]:
    """(the newest committed encrypted copy of each page in the log, the database's size in pages after the last
    commit). Frames of an earlier log carry other salts; a transaction without its commit frame is not there yet."""
    if len(wal) < 32:
        return {}, 0
    magic, _, size, _ = struct.unpack(">4I", wal[:16])
    if magic not in _WAL_MAGIC or size != PAGE:
        raise StoreError("Signal's write-ahead log has an unknown format")
    order = ">" if magic & 1 else "<"
    sums = _checksum(order, wal[:24], (0, 0))
    if struct.pack(">2I", *sums) != wal[24:32]:
        raise StoreError("Signal's write-ahead log does not check out")
    salts, pages, open_, total = wal[16:24], {}, {}, 0
    for at in range(32, len(wal) - 24 - PAGE + 1, 24 + PAGE):
        number, after = struct.unpack(">2I", wal[at:at + 8])
        if wal[at + 8:at + 16] != salts or number == 0:
            break
        sums = _checksum(order, wal[at:at + 8] + wal[at + 24:at + 24 + PAGE], sums)
        if struct.pack(">2I", *sums) != wal[at + 16:at + 24]:     # SQLite ends the log here too
            break
        open_[number] = wal[at + 24:at + 24 + PAGE]
        if after:
            pages.update(open_)
            open_, total = {}, after
    return pages, total


def plain(db: bytes, wal: bytes, key: bytes) -> bytes:
    if len(db) < PAGE or len(db) % PAGE:
        raise StoreError("Signal's database has an unexpected size")
    salt = db[:16]
    mac_key = hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3A for b in salt), 2, 32)
    newer, total = _committed(wal)
    out = bytearray()
    for number in range(1, (total or len(db) // PAGE) + 1):
        raw = newer.get(number) or db[(number - 1) * PAGE:number * PAGE]
        if len(raw) != PAGE:
            raise StoreError("a page of Signal's database is missing")
        # A page never written (allocated and free) is all zeros, in the plain database too.
        out += _page(raw, number, key, mac_key) if any(raw) else raw
    if out[16:18] != struct.pack(">H", PAGE) or out[20] != RESERVE:
        raise StoreError("Signal's database did not decrypt")
    out[18:20] = b"\x01\x01"   # its log is laid in already: opened as a plain database, not as one with a log
    return bytes(out)


def attachment(data: bytes, local_key: bytes, size: int) -> bytes:
    """An attachment file (version 2): IV, AES-256-CBC, then HMAC-SHA256 over both. Padded past its size."""
    if len(local_key) != 64 or len(data) < 64:
        raise StoreError("malformed attachment")
    body, mac = data[:-32], data[-32:]
    if not hmac.compare_digest(hmac.digest(local_key[32:], body, "sha256"), mac):
        raise StoreError("the attachment does not check out")
    found = aes_cbc_decrypt(local_key[:32], body[:16], body[16:], padding=True)
    if size < 0 or size > len(found):
        raise StoreError("the attachment is shorter than its message says")
    return found[:size]

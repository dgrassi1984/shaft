"""Change where documents and folders sit in the reMarkable cloud, and what they are called: one commit per change.

The cloud keeps an account as a tree of content-addressed blobs. The root index lists every document and folder with
the hash of its own index; that one lists its files, among them `<id>.metadata` (JSON: `visibleName`, `parent`, …).
`parent` is a folder's id, "" for the home or "trash". So a move, a rename and a delete are all the same thing: new
metadata, a new index for that item, a new root index, and the root pointer set to it. Deleting is moving to the trash,
where the operator can restore a document with everything written on it; nothing here removes an item for good.

The root pointer carries a generation: the cloud refuses a write made on an older one (the tablet synced meanwhile),
and change() starts again from the new tree, so a change made on the tablet is never overwritten. Every index read is
checked against its hash, and a new root must list exactly the items the old one did.

It knows nothing of tokens or HTTP: `request(method, path, headers, body) -> (status, bytes)` is remarkable.py's."""
from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

TRASH = "trash"
TRIES = 5                       # roots read again after another device's change or while a new item is not listed yet
Request = Callable[[str, str, dict, bytes | None], tuple[int, bytes]]


class SyncError(RuntimeError):
    """The cloud's tree is not what this module understands, or it refused a change: nothing was changed."""


class NotThere(SyncError):
    """An item to change is not in the account."""


@dataclass(frozen=True)
class Entry:
    hash: str
    type: str
    id: str
    subfiles: int
    size: int

    def line(self) -> str:
        return f"{self.hash}:{self.type}:{self.id}:{self.subfiles}:{self.size}\n"


def _crc_table() -> list[int]:
    table = []
    for n in range(256):
        for _ in range(8):
            n = (n >> 1) ^ 0x82F63B78 if n & 1 else n >> 1
        table.append(n)
    return table


_CRC = _crc_table()


def crc32c(data: bytes) -> str:
    """The base64 CRC-32C the cloud's storage checks an upload with (x-goog-hash)."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc = _CRC[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return base64.b64encode((crc ^ 0xFFFFFFFF).to_bytes(4, "big")).decode("ascii")


def parse_index(raw: bytes) -> tuple[int, list[Entry]]:
    """(schema version, entries) of a root or item index."""
    try:
        version, *lines = raw.decode("utf-8").removesuffix("\n").split("\n")
        count = None
        if version == "4":
            zero, _, count, _ = lines.pop(0).split(":")
            if zero != "0":
                raise ValueError("schema 4 header")
        elif version != "3":
            raise ValueError(f"schema version {version[:20]!r}")
        entries = []
        for line in lines:
            digest, kind, item, subfiles, size = line.split(":")
            entries.append(Entry(digest, kind, item, int(subfiles), int(size)))
        if count is not None and int(count) != len(entries):
            raise ValueError(f"{count} entries announced, {len(entries)} listed")
    except (ValueError, IndexError) as e:
        raise SyncError(f"the reMarkable cloud's index is not one SHAFT understands ({e}): nothing was changed") from None
    return int(version), entries


def index(version: int, name: str, entries: list[Entry]) -> tuple[str, bytes]:
    """(hash, bytes) of an index. Schema 3 hashes the entries' hashes, schema 4 the file itself."""
    head = f"4\n0:{name}:{len(entries)}:{sum(e.size for e in entries)}\n" if version == 4 else "3\n"
    raw = (head + "".join(e.line() for e in entries)).encode("utf-8")
    return _index_hash(version, entries, raw), raw


def _index_hash(version: int, entries: list[Entry], raw: bytes) -> str:
    return hashlib.sha256(b"".join(bytes.fromhex(e.hash) for e in entries) if version == 3 else raw).hexdigest()


def _get(request: Request, digest: str, name: str) -> bytes:
    status, raw = request("GET", f"/sync/v3/files/{digest}", {"rm-filename": name}, None)
    if status != 200:
        raise SyncError(f"the reMarkable cloud did not give {name} (HTTP {status}): nothing was changed")
    return raw


def _get_index(request: Request, digest: str, name: str) -> tuple[int, list[Entry]]:
    raw = _get(request, digest, f"{name}.docSchema")
    version, entries = parse_index(raw)
    if _index_hash(version, entries, raw) != digest:   # cut short or of another shape: never written back
        raise SyncError(f"the reMarkable cloud's index of {name} does not match its hash: nothing was changed")
    return version, entries


def _put(request: Request, digest: str, name: str, raw: bytes) -> None:
    status, _ = request("PUT", f"/sync/v3/files/{digest}",
                        {"rm-filename": name, "x-goog-hash": f"crc32c={crc32c(raw)}",
                         "Content-Type": "application/octet-stream"}, raw)
    if status not in (200, 201, 202, 204):
        raise SyncError(f"the reMarkable cloud refused {name} (HTTP {status}): nothing was changed")


def _changed(request: Request, entry: Entry, fields: dict) -> Entry:
    """The item's root entry with `fields` set in its metadata (the blobs uploaded), or the same entry when they
    already are. Every other field and file of the item stays as it was."""
    version, files = _get_index(request, entry.hash, entry.id)
    name = f"{entry.id}.metadata"
    at = next((i for i, f in enumerate(files) if f.id == name), None)
    if at is None:
        raise SyncError(f"document {entry.id} has no metadata in the reMarkable cloud: nothing was changed")
    try:
        meta = json.loads(_get(request, files[at].hash, name))
    except ValueError:
        meta = None
    if not isinstance(meta, dict):
        raise SyncError(f"the metadata of {entry.id} is not readable: nothing was changed")
    if all(meta.get(k) == v for k, v in fields.items()):
        return entry
    count = meta.get("version")
    meta |= {**fields, "version": (count if isinstance(count, int) else 0) + 1, "metadatamodified": True}
    raw = json.dumps(meta, ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    _put(request, digest, name, raw)
    files[at] = replace(files[at], hash=digest, size=len(raw))
    digest, raw = index(version, entry.id, files)
    _put(request, digest, f"{entry.id}.docSchema", raw)
    return replace(entry, hash=digest, subfiles=len(files), size=sum(f.size for f in files))


def change(request: Request, changes: dict[str, dict]) -> None:
    """Set metadata fields ({item id: {"parent": …, "visibleName": …}}) in one commit: all of them or none."""
    for attempt in range(TRIES):
        if attempt:
            time.sleep(attempt)
        status, raw = request("GET", "/sync/v4/root", {}, None)
        try:
            root = json.loads(raw) if status == 200 else {}
            digest, generation = root["hash"], root["generation"]
        except (ValueError, KeyError, TypeError):
            raise SyncError(f"the reMarkable cloud did not say where its documents are (HTTP {status}): nothing was "
                            "changed") from None
        _, entries = _get_index(request, digest, "root")
        missing = changes.keys() - {e.id for e in entries}
        if missing:   # a document uploaded a moment ago can still be on its way into the root
            if attempt < TRIES - 1:
                continue
            raise NotThere(f"not on the reMarkable: {', '.join(sorted(missing))}; nothing was changed")
        new = [_changed(request, e, changes[e.id]) if e.id in changes else e for e in entries]
        if new == entries:
            return
        # the cloud takes new roots only as schema 4, sorted by id, whatever the old one was
        new = sorted((replace(e, type="0") for e in new), key=lambda e: e.id)
        if [e.id for e in new] != sorted(e.id for e in entries):
            raise SyncError("the new index would not list the same documents: nothing was changed")
        digest, raw = index(4, ".", new)
        _put(request, digest, "root.docSchema", raw)
        body = json.dumps({"hash": digest, "generation": generation, "broadcast": True}).encode("ascii")
        status, raw = request("PUT", "/sync/v3/root", {"Content-Type": "application/json"}, body)
        if status == 200:
            return
        if status not in (409, 412) and b"precondition failed" not in raw:
            raise SyncError(f"the reMarkable cloud refused the change (HTTP {status}): nothing was changed")
    raise SyncError("the tablet kept syncing meanwhile: nothing was changed, try again")

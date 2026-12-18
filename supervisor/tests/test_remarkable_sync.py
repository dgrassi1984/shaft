"""One-commit changes to the reMarkable cloud's tree (supervisor/remarkable_sync.py), against a cloud held in memory
that checks what the real one does: hashes, CRCs, the root's generation, its schema and its order."""
from __future__ import annotations

import hashlib
import json
import unittest
from unittest import mock

from supervisor import remarkable_sync as sync


class Cloud:
    """`items`: {id: metadata}."""

    def __init__(self, version: int = 4, items: dict[str, dict] | None = None):
        self.blobs: dict[str, bytes] = {}
        self.generation, self.writes, self.before_root, self.answer = 7, 0, [], None
        items = items if items is not None else {
            f"doc-{n}": {"visibleName": f"Doc {n} è", "parent": "", "type": "DocumentType", "unknown": [n]}
            for n in range(3)}
        self.set_root([self.item(i, meta, version) for i, meta in items.items()], version)

    def set_root(self, entries: list[sync.Entry], version: int = 4) -> None:
        self.root, raw = sync.index(version, ".", entries)
        self.blobs[self.root] = raw
        self.generation += 1

    def entries(self) -> list[sync.Entry]:
        return sync.parse_index(self.blobs[self.root])[1]

    def edit(self, name: str, **fields) -> None:
        """Another device's change: an item added, or its metadata set."""
        meta = self.tree().get(name, {"visibleName": name, "parent": "", "type": "DocumentType"}) | fields
        self.set_root([e for e in self.entries() if e.id != name] + [self.item(name, meta)])

    def put(self, raw: bytes) -> str:
        digest = hashlib.sha256(raw).hexdigest()
        self.blobs[digest] = raw
        return digest

    def item(self, name: str, meta: dict, version: int = 4) -> sync.Entry:
        files = [sync.Entry(self.put(raw), "0", f"{name}.{kind}", 0, len(raw)) for kind, raw in (
            ("content", b"{}"), ("metadata", json.dumps(meta).encode()), ("pdf", b"%PDF " + name.encode()))]
        digest, raw = sync.index(version, name, files)
        self.blobs[digest] = raw
        return sync.Entry(digest, "0" if version == 4 else "80000000", name, len(files), sum(f.size for f in files))

    def __call__(self, method, path, headers, body):
        if (method, path) == ("GET", "/sync/v4/root"):
            return 200, json.dumps({"hash": self.root, "generation": self.generation, "schemaVersion": 4}).encode()
        if (method, path) == ("PUT", "/sync/v3/root"):
            if self.before_root:
                self.before_root.pop(0)()
            asked = json.loads(body)
            if asked["generation"] != self.generation:
                return 412, b'{"message":"precondition failed"}\n'
            version, entries = sync.parse_index(self.blobs[asked["hash"]])
            if version != 4 or [e.id for e in entries] != sorted(e.id for e in entries):
                return 400, b'{"message":"invalid root schema"}'
            self.root, self.generation, self.writes = asked["hash"], self.generation + 1, self.writes + 1
            if self.answer:
                raise self.answer
            return 200, body
        digest = path.removeprefix("/sync/v3/files/")
        if method == "GET":
            return (200, self.blobs[digest]) if digest in self.blobs else (404, b"")
        assert headers["rm-filename"].endswith((".metadata", ".docSchema")), headers
        assert body[:2] == b"3\n" or hashlib.sha256(body).hexdigest() == digest
        assert headers["x-goog-hash"] == f"crc32c={sync.crc32c(body)}"
        self.blobs[digest] = body
        return 200, b""

    def tree(self) -> dict[str, dict]:
        out = {}
        for e in sync.parse_index(self.blobs[self.root])[1]:
            files = sync.parse_index(self.blobs[e.hash])[1]
            assert e.size == sum(f.size for f in files)
            out[e.id] = json.loads(next(self.blobs[f.hash] for f in files if f.id.endswith(".metadata")))
        return out


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(sync.time, "sleep"))

    def test_crc32c_is_the_castagnoli_one(self):
        self.assertEqual(sync.crc32c(b"123456789"), "4waSgw==")   # 0xE3069283, the published check value

    def change(self, cloud, changes, own=frozenset(), base=None):
        sync.change(cloud, changes, sync.snapshot(cloud) if base is None else base, set(own))

    def test_one_commit_changes_only_what_was_asked(self):
        for version in (3, 4):
            with self.subTest(version=version):
                cloud = Cloud(version)
                before = cloud.tree()
                self.change(cloud, {"doc-0": {"parent": "folder"}, "doc-2": {"parent": sync.TRASH, "visibleName": "Più"}})
                after = cloud.tree()
                self.assertEqual(after["doc-1"], before["doc-1"])
                self.assertEqual(after["doc-0"], before["doc-0"] | {"parent": "folder", "version": 1, "metadatamodified": True})
                self.assertEqual((after["doc-2"]["parent"], after["doc-2"]["visibleName"]), ("trash", "Più"))
                self.assertEqual(cloud.writes, 1)
                self.change(cloud, {"doc-0": {"parent": "folder"}})   # already so: nothing is written
                self.assertEqual(cloud.writes, 1)

    def test_a_change_made_meanwhile_on_the_tablet_is_never_written_over(self):
        for when in ("before the root is read", "before it is written"):
            with self.subTest(when=when):
                cloud = Cloud()
                base = sync.snapshot(cloud)
                race = lambda: cloud.edit("doc-1", visibleName="Renamed on the tablet")
                if when == "before it is written":
                    cloud.before_root.append(race)
                else:
                    race()
                with self.assertRaises(sync.Stale):
                    self.change(cloud, {"doc-0": {"parent": "folder"}}, base=base)
                self.assertEqual((cloud.writes, cloud.tree()["doc-0"]["parent"]), (0, ""))

    def test_an_upload_must_be_in_the_tree_before_anything_else_changes(self):
        cloud = Cloud()
        base = sync.snapshot(cloud)
        with self.assertRaises(sync.SyncError):
            self.change(cloud, {"doc-0": {"parent": "trash"}}, own={"new"}, base=base)
        self.assertEqual(cloud.writes, 0)
        cloud.edit("new")
        self.change(cloud, {"doc-0": {"parent": "trash"}}, own={"new"}, base=base)
        self.assertEqual(cloud.writes, 1)

    def test_an_unanswered_write_is_looked_up(self):
        cloud = Cloud()
        cloud.answer = sync.Unreached("timeout")
        self.change(cloud, {"doc-0": {"parent": "x"}})          # it was made: no error

        def lost(method, path, headers, body):
            if (method, path) == ("PUT", "/sync/v3/root"):
                raise sync.Unreached("timeout")
            return cloud(method, path, headers, body)
        with self.assertRaises(sync.SyncError) as e:
            self.change(lost, {"doc-1": {"parent": "x"}})
        self.assertIn("nothing was changed", str(e.exception))

    def test_nothing_is_written_when_the_tree_is_not_understood(self):
        """A root index cut short and written back would drop every document it no longer lists."""
        cloud = Cloud()
        whole, root = cloud.blobs[cloud.root], cloud.root
        _, entries = sync.parse_index(whole)
        base = sync.snapshot(cloud)
        twice = sync.index(4, ".", [*entries, entries[0]])[1]
        short = sync.index(4, ".", entries[:1])[1]
        for raw in (short, twice, whole[:-30], b"5\n", b"", b"<html>busy</html>", whole.replace(b"4\n", b"4\n9:", 1)):
            cloud.blobs[root] = raw
            with self.subTest(raw=raw[:20]), self.assertRaises(sync.SyncError):
                self.change(cloud, {"doc-0": {"parent": "x"}}, base=base)
        self.assertEqual((cloud.root, cloud.writes), (root, 0))
        cloud.blobs[root] = whole
        meta = next(f for f in sync.parse_index(cloud.blobs[entries[0].hash])[1] if f.id.endswith(".metadata"))
        cloud.blobs[meta.hash] = b'{"parent": ""}'
        with self.assertRaises(sync.SyncError):     # metadata of other content than its hash
            self.change(cloud, {"doc-0": {"parent": "x"}}, base=base)

    def test_a_missing_item_refuses_the_whole_change(self):
        cloud = Cloud()
        with self.assertRaises(sync.SyncError):
            self.change(cloud, {"doc-0": {"parent": "x"}, "nope": {"parent": "x"}})
        self.assertEqual(cloud.writes, 0)


if __name__ == "__main__":
    unittest.main()

"""One-commit changes to the reMarkable cloud's tree (supervisor/remarkable_sync.py), against a cloud held in memory
that checks what the real one does: hashes, CRCs, the root's generation, its schema and its order."""
from __future__ import annotations

import hashlib
import json
import unittest
from unittest import mock

from supervisor import remarkable_sync as sync


class Cloud:
    def __init__(self, version: int = 4, count: int = 3):
        self.blobs: dict[str, bytes] = {}
        self.generation, self.writes, self.before_root = 7, 0, None
        entries = [self.item(f"doc-{n}", {"visibleName": f"Doc {n} è", "parent": "", "type": "DocumentType",
                                          "lastOpened": "1", "unknown": [n]}, version) for n in range(count)]
        self.root, raw = sync.index(version, ".", entries)
        self.blobs[self.root] = raw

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
                race, self.before_root = self.before_root, None
                race()
            asked = json.loads(body)
            if asked["generation"] != self.generation:
                return 412, b'{"message":"precondition failed"}\n'
            version, entries = sync.parse_index(self.blobs[asked["hash"]])
            if version != 4 or [e.id for e in entries] != sorted(e.id for e in entries):
                return 400, b'{"message":"invalid root schema"}'
            self.root, self.generation, self.writes = asked["hash"], self.generation + 1, self.writes + 1
            return 200, body
        digest = path.removeprefix("/sync/v3/files/")
        if method == "GET":
            return (200, self.blobs[digest]) if digest in self.blobs else (404, b"")
        assert headers["rm-filename"].endswith((".metadata", ".docSchema")), headers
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

    def test_one_commit_changes_only_what_was_asked(self):
        for version in (3, 4):
            with self.subTest(version=version):
                cloud = Cloud(version)
                before = cloud.tree()
                sync.change(cloud, {"doc-0": {"parent": "folder"}, "doc-2": {"parent": sync.TRASH, "visibleName": "Più"}})
                after = cloud.tree()
                self.assertEqual(after["doc-1"], before["doc-1"])
                self.assertEqual(after["doc-0"], before["doc-0"] | {"parent": "folder", "version": 1, "metadatamodified": True})
                self.assertEqual((after["doc-2"]["parent"], after["doc-2"]["visibleName"]), ("trash", "Più"))
                self.assertEqual(cloud.writes, 1)
                sync.change(cloud, {"doc-0": {"parent": "folder"}})   # already so: nothing is written
                self.assertEqual(cloud.writes, 1)

    def test_a_change_made_meanwhile_on_the_tablet_survives(self):
        cloud = Cloud()

        def tablet():
            _, entries = sync.parse_index(cloud.blobs[cloud.root])
            entries.append(cloud.item("doc-9", {"visibleName": "Written meanwhile", "parent": ""}))
            cloud.root, raw = sync.index(4, ".", entries)
            cloud.blobs[cloud.root] = raw
            cloud.generation += 1
        cloud.before_root = tablet
        sync.change(cloud, {"doc-0": {"parent": "folder"}})
        self.assertEqual(sorted(cloud.tree()), ["doc-0", "doc-1", "doc-2", "doc-9"])
        self.assertEqual(cloud.tree()["doc-0"]["parent"], "folder")

    def test_nothing_is_written_when_the_tree_is_not_understood(self):
        """A root index cut short and written back would drop every document it no longer lists."""
        cloud = Cloud()
        whole, root = cloud.blobs[cloud.root], cloud.root
        _, entries = sync.parse_index(whole)
        short = sync.index(4, ".", entries[:1])[1]
        for raw in (short, whole[:-30], b"5\n", b"", b"<html>busy</html>", whole.replace(b"4\n", b"4\n9:", 1)):
            cloud.blobs[root] = raw
            with self.subTest(raw=raw[:20]), self.assertRaises(sync.SyncError):
                sync.change(cloud, {"doc-0": {"parent": "x"}})
        self.assertEqual((cloud.root, cloud.writes), (root, 0))

    def test_a_missing_item_refuses_the_whole_change(self):
        cloud = Cloud()
        with self.assertRaises(sync.NotThere):
            sync.change(cloud, {"doc-0": {"parent": "x"}, "nope": {"parent": "x"}})
        self.assertEqual(cloud.writes, 0)


if __name__ == "__main__":
    unittest.main()

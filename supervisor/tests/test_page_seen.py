"""One operator's page marks across the app API and the browser."""
import json
from unittest import mock

from supervisor import artifacts, delete, docs, order, page_seen
from supervisor.tests import test_app_api


class PageSeenTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        for cache in (artifacts._cache, page_seen._baseline_retry):
            cache.clear()
            self.addCleanup(cache.clear)
        self.root = self.inst / "wisp" / "notes"
        self.path = self.root / "docs" / "plan.md"
        self.board = self.root / "artifacts" / "board" / "index.html"
        self.doc_url = "/app/v1/docs/wisp"
        self.art_url = "/app/v1/artifacts/wisp"
        self.marks = self.sup / "web" / "page-seen" / "wisp.json"

    def put_board(self, content):
        self.board.parent.mkdir(parents=True, exist_ok=True)
        self.board.write_text(content)

    def doc_row(self, **kw):
        return self.get(self.doc_url, **kw)["docs"][0]

    def art_row(self, **kw):
        return self.get(self.art_url, **kw)["artifacts"][0]

    def test_baseline_empty_and_two_devices_with_stale_marks(self):
        self.get("/app/v1/instances")
        self.assertEqual(json.loads(self.marks.read_text()), {"artifacts": {}, "docs": {}})
        self.put_board("<title>Board</title>")
        self.path.write_text("first")
        doc, art = self.doc_row(), self.art_row()
        self.assertTrue(doc["changed"])
        self.assertTrue(art["changed"])
        device, secret = self.pair_app("other")
        other = {"bearer": f"Bearer {device}.{secret}"}
        self.assertTrue(self.doc_row(**other)["changed"])
        self.path.write_text("second version")
        self.put_board("<title>Board updated</title>")
        for url, identifier, version, old, current, row in (
            (self.doc_url, "path", "sha", doc, self.doc_row(), self.doc_row),
            (self.art_url, "slug", "version", art, self.art_row(), self.art_row),
        ):
            before = self.marks.read_bytes()
            data = {identifier: old[identifier], version: old[version]}
            self.assertEqual(self.get(url + "/seen", method="POST", data=data, **other), {"seen": False})
            self.assertEqual(self.marks.read_bytes(), before)
            data[version] = current[version]
            self.assertEqual(self.get(url + "/seen", method="POST", data=data), {"seen": True})
            self.assertFalse(row(**other)["changed"])
            stamp = self.marks.stat().st_mtime_ns
            self.assertEqual(self.get(url + "/seen", method="POST", data=data, **other), {"seen": True})
            self.assertEqual(self.marks.stat().st_mtime_ns, stamp)
            data[version] = old[version]
            self.assertEqual(self.get(url + "/seen", method="POST", data=data, **other), {"seen": False})
            self.assertFalse(row()["changed"])
            self.assertEqual(self.marks.stat().st_mtime_ns, stamp)

    def test_existing_pages_and_failed_or_corrupt_baseline(self):
        self.path.write_text("first")
        self.put_board("<title>Board</title>")
        with mock.patch.object(page_seen, "time") as clock:
            clock.monotonic.return_value = 100
            with mock.patch.object(artifacts, "snapshot", side_effect=OSError("unreadable")) as snapshot:
                self.assertFalse(self.doc_row()["changed"])
                self.assertFalse(self.marks.exists())
                self.assertFalse(self.doc_row()["changed"])
                snapshot.assert_called_once_with("wisp")
                self.assertIsNone(page_seen.baseline("other"))
                self.assertEqual(snapshot.call_count, 2)
            clock.monotonic.return_value = 159
            self.assertFalse(self.doc_row()["changed"])
            self.assertFalse(self.marks.exists())
            clock.monotonic.return_value = 160
            self.assertFalse(self.doc_row()["changed"])
            self.assertFalse(self.art_row()["changed"])
            self.marks.write_text("corrupt")
            self.assertFalse(self.art_row()["changed"])
            self.assertEqual(json.loads(self.marks.read_text())["docs"]["plan.md"], docs.sha(b"first"))

    def test_valid_baseline_is_read_during_backoff(self):
        with mock.patch.object(artifacts, "snapshot", side_effect=OSError("unreadable")) as snapshot:
            self.assertIsNone(page_seen.baseline("wisp"))
            self.marks.parent.mkdir(parents=True, exist_ok=True)
            marks = {"artifacts": {}, "docs": {"plan.md": "sha"}}
            self.marks.write_text(json.dumps(marks))
            self.assertEqual(page_seen.baseline("wisp"), marks)
            snapshot.assert_called_once_with("wisp")

    def test_a_failed_baseline_in_another_store_holds_nothing_back_here(self):
        """Gate 2026-12-18: the wait was kept by instance name, so another test's failed baseline of wisp hid this one."""
        with mock.patch.object(page_seen.core, "SUP_DIR", self.sup / "other"), \
                mock.patch.object(artifacts, "snapshot", side_effect=OSError("unreadable")):
            self.assertIsNone(page_seen.baseline("wisp"))
        self.assertIsNotNone(page_seen.baseline("wisp"))
        self.assertTrue(self.marks.exists())

    def test_operator_write_and_delete_forget_but_instance_write_lights(self):
        self.get("/app/v1/instances")
        data = {"path": "plan.md", "text": "operator", "sha": "none"}
        self.get(self.doc_url + "/save", method="POST", data=data)
        self.assertFalse(self.doc_row()["changed"])
        self.get(self.doc_url + "/rename", method="POST", data={"path": "plan.md", "title": "Plan"})
        self.assertFalse(self.doc_row()["changed"])
        self.path.write_text("instance update")
        current = self.doc_row()
        self.assertTrue(current["changed"])
        self.get(self.doc_url + "/seen", method="POST", data={"path": "plan.md", "sha": current["sha"]})
        self.get(self.doc_url + "/delete", method="POST", data={"path": "plan.md", "sha": current["sha"]})
        self.path.write_text("instance update")
        self.assertTrue(self.doc_row()["changed"])
        self.put_board("<title>Board</title>")
        art = self.art_row()
        self.get(self.art_url + "/seen", method="POST", data={"slug": "board", "version": art["version"]})
        self.get(self.art_url + "/rename", method="POST", data={"slug": "board", "title": "Renamed"})
        self.assertFalse(self.art_row()["changed"])
        self.get(self.art_url + "/delete", method="POST", data={"slug": "board"})
        self.put_board("<title>Board</title>")
        self.assertTrue(self.art_row()["changed"])

    def test_pinned_document_uses_cached_digest_and_instance_delete_selects_marks(self):
        self.path.write_text("first")
        self.get("/app/v1/instances")
        self.get(self.doc_url + "/pin", method="POST", data={"path": "plan.md"})
        with mock.patch.object(docs, "listing", side_effect=AssertionError("walked docs")), \
                mock.patch.object(docs, "read_beneath", side_effect=AssertionError("hashed again")):
            pin = order.sidebar(["wisp"])[0]
        self.assertEqual(pin["version"], docs.sha(b"first"))
        self.assertFalse(pin["changed"])
        with mock.patch.object(delete, "SUP_DIR", self.sup):
            self.assertIn(self.marks, delete.own_files("wisp"))
            self.assertNotIn(self.marks, delete.own_files("other"))

    def test_validation_and_web_seen_needs_csrf(self):
        self.get("/app/v1/instances")
        self.path.write_text("new")
        sha = self.doc_row()["sha"]
        for url, body, status in (
            (self.doc_url, {}, 400),
            (self.doc_url, {"path": "../bad.md", "sha": sha}, 409),
            (self.doc_url, {"path": "missing.md", "sha": sha}, 404),
            (self.art_url, {"slug": "../bad", "version": "v"}, 400),
            (self.art_url, {"slug": "missing", "version": "v"}, 404),
        ):
            self.assertEqual(self.api(url + "/seen", "POST", body).status, status)
        self.get(self.doc_url + "/pin", method="POST", data={"path": "plan.md"})
        cookie = self.paired()
        rail = self.req("/fragment/rail", cookie=cookie).body
        self.assertIn(b'data-new-id="plan.md"', rail)
        view = self.req("/fragment/docs/wisp?doc=plan.md", cookie=cookie).body
        self.assertIn(b'data-page-id="plan.md"', view)
        self.assertTrue(self.doc_row()["changed"])
        body = json.dumps({"path": "plan.md", "sha": sha}).encode()
        headers = {"content-type": "application/json", "sec-fetch-site": "same-origin"}
        url = "/docs/wisp/seen"
        self.assertEqual(self.req(url, "POST", cookie=cookie, body=body, headers=headers).status, 403)
        headers["x-csrf-token"] = self.csrf(cookie)
        r = self.req(url, "POST", cookie=cookie, body=body, headers=headers)
        self.assertEqual((r.status, json.loads(r.body)), (200, {"seen": True}))
        self.assertNotIn(b'data-new-id="plan.md"', self.req("/fragment/rail", cookie=cookie).body)
        self.assertFalse(self.doc_row()["changed"])

"""Original photos attach to a specific operator send and expire independently of its light copy."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from datetime import datetime
from email.message import Message
from pathlib import Path
from unittest import mock

from supervisor import core, messages, photo_originals, trial, web, web_chat
from supervisor.tests import test_app_api, test_web

JPEG = b"\xff\xd8\xff"
LIGHT = JPEG + b"light"
FULL = JPEG + b"full"
ROUTE = "/app/v1/chat/wisp/photo-original"


class UploadTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp"
        self.location = self.enterContext(mock.patch.object(core, "location_enabled", return_value=True))

    def put(self, query="mid=m-1&j=0", data=FULL, route=ROUTE, **kw):
        return self.api(f"{route}?{query}", "PUT", body=data, headers={"content-type": "image/jpeg"}, **kw)

    def send_photo(self, **kw):
        r = self.send(files=[("photo.jpg", LIGHT)], **kw)
        self.assertEqual(r.status, 200, r.body)
        return json.loads(r.body)

    def stored(self, response):
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), {"stored": True})

    def test_send_then_store_and_repeat_without_a_second_attachment(self):
        cid = self.send_photo(voice="1")["chat"]
        before = web_chat.feed("wisp", cid)["items"]
        light, = self.root.glob("attachments/from-operator/*/photo.jpg")
        original = light.parent / "original" / light.name
        self.assertIsNone(photo_originals.original_of(self.root, str(light.relative_to(self.root))))
        self.error(self.put(bearer=False), 401, "unpaired")
        self.stored(self.put())
        self.stored(self.put(data=JPEG + b"a different original"))
        self.assertEqual(original.read_bytes(), FULL)
        self.assertEqual(light.read_bytes(), LIGHT)
        self.assertEqual(photo_originals.original_of(self.root, str(light.relative_to(self.root))), original)
        self.assertEqual(web_chat.feed("wisp", cid)["items"], before)
        light.unlink()
        self.error(self.put(), 404, "not_found")

    def test_unknown_and_other_instances_mid(self):
        self.send_photo()
        self.error(self.put("mid=missing&j=0"), 404, "not_found")
        (self.inst / "other" / "shaft").mkdir(parents=True)
        with mock.patch.object(web, "_names", return_value=["wisp", "other"]):
            self.error(self.put(route="/app/v1/chat/other/photo-original"), 404, "not_found")
        self.assertFalse(list(self.inst.rglob("original")))

    def test_bad_mid_and_index(self):
        self.send_photo()
        for query in ("j=0", "mid=bad%2Fmid&j=0", "mid=m-1", "mid=m-1&j=-1", "mid=m-1&j=1.5"):
            with self.subTest(query=query):
                self.error(self.put(query), 400, "bad_request")
        self.error(self.put("mid=m-1&j=1"), 404, "not_found")

    def test_queued_then_combined_then_archived_with_per_message_indexes(self):
        cid = self.get("/app/v1/chat/wisp/new", method="POST", data={})["chat"]["id"]
        self.chat([], state="replying", cid=cid, reply={"started": web_chat._now()})
        self.send_photo(mode="queue", mid="first", cid=cid)
        r = self.send(mode="queue", mid="second", cid=cid, files=[("second.jpg", LIGHT), ("third.jpg", LIGHT)])
        self.assertEqual(r.status, 200, r.body)
        self.stored(self.put("mid=first&j=0"))
        chat = web_chat.load(cid)
        self.assertTrue(web_chat._flush_queue(chat))
        combined = chat["turns"][-1]
        self.assertEqual(combined["mids"], ["first", "second"])
        chat.update(state="ended", reply=None)
        web_chat.save(chat)
        self.stored(self.put("mid=second&j=1"))
        self.error(self.put("mid=first&j=1"), 404, "not_found")
        self.assertEqual({p.name for p in self.root.glob("attachments/from-operator/*/original/*")},
                         {"photo.jpg", "third.jpg"})
        del combined["attachment_ranges"]  # An older combined turn has only the flattened files.
        web_chat.save(chat)
        self.error(self.put("mid=second&j=0"), 404, "not_found")

    def test_next_cycle_message(self):
        self.send_photo(mode="background")
        self.stored(self.put())
        original, = self.root.glob("attachments/from-operator/*/original/photo.jpg")
        self.assertEqual(original.read_bytes(), FULL)

    def test_invalid_images_and_oversize(self):
        self.send_photo()
        self.error(self.put(data=b"text"), 400, "bad_request")
        with mock.patch.object(messages, "ATTACH_MAX_BYTES", len(FULL) - 1):
            self.error(self.put(), 413, "too_large")
        r = self.send(mode="background", mid="text", files=[("text.jpg", b"text")])
        self.assertEqual(r.status, 200, r.body)
        self.error(self.put("mid=text&j=0"), 400, "bad_request")

    def test_symlinked_original_folder_is_refused(self):
        self.send_photo()
        light, = self.root.glob("attachments/from-operator/*/photo.jpg")
        outside = self.inst / "outside"
        outside.mkdir()
        (light.parent / "original").symlink_to(outside, target_is_directory=True)
        self.error(self.put(), 404, "not_found")
        self.assertIsNone(photo_originals.original_of(self.root, str(light.relative_to(self.root))))
        self.assertEqual(list(outside.iterdir()), [])

    def test_location_off_stores_the_scrubbed_bytes(self):
        self.send_photo()
        self.location.return_value = False
        scrubber = mock.Mock(without_location=mock.Mock(return_value=JPEG + b"scrubbed"))
        with mock.patch.object(photo_originals, "photo_location", scrubber):
            self.stored(self.put())
        self.assertEqual(scrubber.without_location.call_args.args[0], FULL)
        original, = self.root.glob("attachments/from-operator/*/original/photo.jpg")
        self.assertEqual(original.read_bytes(), JPEG + b"scrubbed")

    def http_put(self, path, length, stream):
        handler = object.__new__(web.Handler)
        handler.headers = Message()
        for key, value in {
            "Host": test_web.HOST, "Tailscale-User-Login": test_web.ME,
            "Authorization": f"Bearer {self.device}.{self.secret}",
            "Content-Length": str(length), "Content-Type": "image/jpeg",
        }.items():
            handler.headers[key] = value
        handler.path, handler.rfile, handler.wfile = path, stream, io.BytesIO()
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        handler.do_PUT()
        return handler.send_response.call_args.args[0], json.loads(handler.wfile.getvalue())

    def test_a_cut_upload_is_refused_and_the_whole_photo_stored_when_sent_again(self):
        self.send_photo()
        for data, expected in ((FULL[:-2], 408), (FULL, 200)):
            status, _ = self.http_put(ROUTE + "?mid=m-1&j=0", len(FULL), io.BytesIO(data))
            self.assertEqual(status, expected)
            originals = [p.read_bytes() for p in core.INSTANCES.rglob("original/*")]
            self.assertEqual(originals, [FULL] if expected == 200 else [])

    def test_unreadable_metadata_is_logged(self):
        self.send_photo()
        with mock.patch.object(core, "location_enabled", return_value=False), mock.patch.object(core, "log") as log:
            self.assertEqual(self.put().status, 200)
        self.assertRegex(log.call_args.args[0], r"^Could not read all photo metadata: attachments/.*/original/")

    def test_body_limit_is_raised_only_for_photo_original(self):
        self.send_photo()
        data = FULL.ljust(web.DEFAULT_BODY_LIMIT + 1, b"x")
        status, body = self.http_put(ROUTE + "?mid=m-1&j=0", len(data), io.BytesIO(data))
        self.assertEqual((status, body), (200, {"stored": True}))
        for path, length in ((ROUTE, messages.ATTACH_MAX_BYTES + 1), ("/app/v1/chat/wisp/seen", len(data))):
            with self.subTest(path=path):
                stream = mock.Mock()
                status, body = self.http_put(path, length, stream)
                self.assertEqual((status, body["error"]["code"]), (413, "too_large"))
                stream.read.assert_not_called()


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.batches = self.root / "attachments" / "from-operator"

    def batch(self, stamp):
        folder = self.batches / stamp
        (folder / "original").mkdir(parents=True)
        (folder / "photo.jpg").write_bytes(LIGHT)
        (folder / "original" / "photo.jpg").write_bytes(FULL)
        return folder

    def test_prune_uses_the_batch_timestamp_and_only_touches_originals(self):
        old = self.batch("20261130-120000")
        young = self.batch("20261216-120000")
        invalid = self.batch("20261199-120000")
        unrelated = self.batches / "original"
        unrelated.write_bytes(b"keep")
        named_original = old / "other" / "original"
        named_original.parent.mkdir()
        named_original.write_bytes(b"keep")
        symlink = self.batches / "20261129-100000"
        symlink.mkdir()
        (symlink / "original").symlink_to(young / "original", target_is_directory=True)
        os.utime(young / "original" / "photo.jpg", (0, 0))

        photo_originals.prune(self.root, datetime(2026, 12, 31, 12))
        self.assertFalse((old / "original").exists())
        self.assertEqual((old / "photo.jpg").read_bytes(), LIGHT)
        self.assertEqual((young / "original" / "photo.jpg").read_bytes(), FULL)
        self.assertEqual((invalid / "original" / "photo.jpg").read_bytes(), FULL)
        self.assertTrue((symlink / "original").is_symlink())
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertEqual(named_original.read_bytes(), b"keep")

    def test_daily_pass_includes_paused_instances_and_records_the_day(self):
        now = datetime(2026, 12, 31)
        sup = self.root / "supervisor"
        sup.mkdir()
        (sup / "paused").touch()
        names = self.root / "agents"
        for name in ("example", "other"):
            (names / name / "shaft").mkdir(parents=True)
        with mock.patch.object(core, "SUP_DIR", sup), mock.patch.object(core, "INSTANCES", names), \
                mock.patch.object(photo_originals, "prune") as prune:
            photo_originals.prune_daily(now)
            photo_originals.prune_daily(now.replace(hour=21))
            photo_originals.prune_daily(datetime(2027, 1, 1))
        self.assertEqual(prune.call_args_list, [
            mock.call(names / name, day) for day in (now, datetime(2027, 1, 1)) for name in ("example", "other")
        ])

    def test_trial_copies_the_original_inside_its_batch(self):
        batch = self.batch("20261216-120000")
        came = datetime(2026, 12, 16, 12, 1).timestamp()
        os.utime(batch / "original" / "photo.jpg", (came, came))
        dest = self.root / "replay"
        copied = trial.copy_attachments(self.root, dest, datetime(2026, 12, 17))
        self.assertEqual(copied, 2)
        self.assertEqual((dest / batch.relative_to(self.root) / "original" / "photo.jpg").read_bytes(), FULL)

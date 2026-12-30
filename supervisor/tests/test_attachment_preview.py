from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import random
import struct
import subprocess
import threading
import unittest
from unittest import mock
import zlib

from supervisor import vision, web
from supervisor.tests import test_app_api


def png(width=640, height=320, *, alpha=False, noise=True):
    channels = 4 if alpha else 3
    random_bytes = random.Random(7).randbytes
    rows = b"".join(b"\0" + (random_bytes(width * channels) if noise else bytes(width * channels))
                    for _ in range(height))

    def chunk(kind, raw):
        return struct.pack(">I", len(raw)) + kind + raw + struct.pack(">I", zlib.crc32(kind + raw))

    header = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class AttachmentPreviewTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(vision._preview_cache.clear)
        name = "20261103-140230-1-from-wisp.md"
        self.path = self.inst / "wisp" / "photo.png"
        attachment = {"name": self.path.name, "path": "instances/wisp/photo.png"}
        self.chat([test_app_api.turn("user", "2026-11-03T13:58:40", attachments=[attachment])])
        self.message("2026-11-03T14:02:30", name, "photo", attachments=[attachment])
        self.urls = (f"/app/v1/file/chat/{test_app_api.CID}/0/0", f"/app/v1/file/message/{name}/0")

    def test_both_routes_preview_png_with_alpha_and_share_the_cache(self):
        data = png(alpha=True)
        self.path.write_bytes(data)
        with mock.patch.object(web, "_read_attachment", wraps=web._read_attachment) as read, \
                mock.patch.object(vision, "_sips", wraps=vision._sips) as sips:
            for url in self.urls:
                original = self.api(url)
                self.assertEqual((original.status, original.body), (200, data))
            self.assertEqual(sips.call_count, 0)
            for url in self.urls:
                preview = self.api(url + "?preview=120")
                self.assertEqual((preview.status, preview.headers["Content-Type"]), (200, "image/png"))
                self.assertEqual(struct.unpack_from(">II", preview.body, 16), (120, 60))
                self.assertLess(len(preview.body), len(data))
            self.assertEqual(read.call_count, 4)
            self.assertEqual(sips.call_count, 2)  # one probe and one resize
        out = self.sup / "preview.png"
        out.write_bytes(preview.body)
        self.assertIn("hasAlpha: yes", vision._sips("-g", "hasAlpha", str(out)).stdout)
        self.assertEqual(self.api(self.urls[0]).body, data)

    def test_jpeg_preview_retains_exif_orientation(self):
        source, jpeg = self.sup / "source.png", self.sup / "source.jpg"
        source.write_bytes(png())
        r = vision._sips("-s", "format", "jpeg", "-s", "formatOptions", "best", str(source), "--out", str(jpeg))
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = jpeg.read_bytes()
        i = raw.index(b"\xff\xe1")
        tail = i + 2 + int.from_bytes(raw[i + 2:i + 4], "big")
        exif = b"Exif\0\0" + struct.pack(">2sHIHHHIII", b"MM", 42, 8, 1, 274, 3, 1, 6 << 16, 0)
        self.path.write_bytes(raw[:i] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[tail:])
        preview = self.api(self.urls[0] + "?preview=120")
        self.assertEqual((preview.status, preview.headers["Content-Type"]), (200, "image/jpeg"))
        self.assertLess(len(preview.body), self.path.stat().st_size)
        self.assertIn(struct.pack(">HHII", 274, 3, 1, 6 << 16), preview.body)
        jpeg.write_bytes(preview.body)
        dimensions = vision._sips("-g", "pixelWidth", "-g", "pixelHeight", str(jpeg)).stdout
        self.assertIn("pixelWidth: 120", dimensions)
        self.assertIn("pixelHeight: 60", dimensions)

    def test_original_fallbacks(self):
        # A two-frame GIF with a large comment so it passes the byte cutoff.
        gif_header = bytes.fromhex("47494638396101000100800000000000ffffff")
        frame = bytes.fromhex("2c0000000001000100000202440100")
        gif = gif_header + b"\x21\xfe" + (b"\xff" + bytes(255)) * 600 + b"\0" + frame * 2 + b"\x3b"
        for data in (png(noise=False), png(240, 240), gif, b"document\n" * 20_000):
            with self.subTest(data=data[:8], size=len(data)):
                self.path.write_bytes(data)
                original = self.api(self.urls[1])
                self.assertEqual(original.status, 200)
                self.assertEqual(self.api(self.urls[1] + "?preview=300"), original)

    def test_bad_values_clamping_and_access_checks(self):
        self.path.write_bytes(png())
        for url in self.urls:
            for query in ("preview", "preview=", "preview=0", "preview=-1", "preview=2.5", "preview=abc",
                          "preview=80&preview=160"):
                with self.subTest(url=url, query=query):
                    self.error(self.api(f"{url}?{query}"), 400, "bad_request")
            self.error(self.api(url + "?preview=64", bearer=False), 401, "unpaired")
            self.error(self.api(url[:-1] + "9?preview=64"), 404, "not_found")
        with mock.patch.object(vision, "attachment_preview", return_value=None) as preview:
            self.api(self.urls[0] + "?preview=1")
            self.assertEqual(preview.call_args.args[1], 64)
            self.api(self.urls[1] + "?preview=" + "9" * 5000)
            self.assertEqual(preview.call_args.args[1], 1600)
            target = self.sup / "target.png"
            self.path.rename(target)
            for url in self.urls:
                self.error(self.api(url + "?preview=120"), 404, "not_found")
            self.path.symlink_to(target)
            for url in self.urls:
                self.error(self.api(url + "?preview=120"), 404, "not_found")
            self.assertEqual(preview.call_count, 2)

    def test_sips_failure_and_timeout_serve_the_original(self):
        self.path.write_bytes(png())
        url = self.urls[0]
        original = self.api(url)
        failure = subprocess.CompletedProcess(["sips"], 1, "", "cannot read")
        with mock.patch.object(vision, "_sips", return_value=failure) as sips:
            self.assertEqual(self.api(url + "?preview=120"), original)
            sips.assert_called()
        # The same picture and size again: a failure is not kept, and nobody is left waiting for it.
        with mock.patch.object(vision, "_sips", side_effect=subprocess.TimeoutExpired("sips", 5)) as sips:
            self.assertEqual(self.api(url + "?preview=120"), original)
            sips.assert_called()
        self.assertEqual(vision._preview_running, {})

    def test_preview_that_is_not_smaller_serves_the_original(self):
        data = png()
        self.path.write_bytes(data)
        url = self.urls[0]
        original = self.api(url)

        def resize(*args, timeout):
            Path(args[-1]).write_bytes(data)
            return subprocess.CompletedProcess(args, 0)

        with mock.patch.object(vision, "_edge", return_value=640), \
                mock.patch.object(vision, "_sips", side_effect=resize):
            self.assertEqual(self.api(url + "?preview=120"), original)


class PreviewCacheTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(vision._preview_cache.clear)

    def test_concurrent_requests_share_one_conversion(self):
        data = png()
        expected = ("image/png", b"preview")
        converting, waiting = threading.Event(), threading.Event()

        class WatchedFuture(Future):
            def result(self):
                waiting.set()
                return super().result(timeout=3)

        def resize(*args):
            converting.set()
            self.assertTrue(waiting.wait(3))
            return expected

        with mock.patch.object(vision, "Future", WatchedFuture), \
                mock.patch.object(vision, "_make_attachment_preview", side_effect=resize) as convert, \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(vision.attachment_preview, data, 120)
            self.assertTrue(converting.wait(3))
            second = pool.submit(vision.attachment_preview, data, 120)
            self.assertEqual(first.result(timeout=3), expected)
            self.assertEqual(second.result(timeout=3), expected)
            convert.assert_called_once_with(data, ".png", 120)

    def test_cache_uses_content_and_size_and_evicts_the_least_recent(self):
        data = png()
        with mock.patch.object(vision, "_PREVIEW_CACHE_ENTRIES", 2), \
                mock.patch.object(vision, "_make_attachment_preview", return_value=("image/png", b"small")) as convert:
            for raw, pixels in ((data, 120), (data, 200), (data, 120), (data + b"x", 120), (data, 120), (data, 200)):
                vision.attachment_preview(raw, pixels)
            self.assertEqual(convert.call_args_list, [
                mock.call(data, ".png", 120), mock.call(data, ".png", 200),
                mock.call(data + b"x", ".png", 120), mock.call(data, ".png", 200),
            ])

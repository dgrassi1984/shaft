"""Instances see images: native images for models that accept them, describe_image for every
instance. Against fakes: OpenRouter's model list behind vision.urlopen, the cloud model behind cloudllm.complete."""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import battery, broker, cloudllm, core, metrics, modelcall, runner, trial, vision

TEMPLATE = Path(__file__).resolve().parents[2] / "template"


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width: int, height: int, rgb=(200, 30, 30), *, corners=None) -> bytes:
    """A solid-colour or quadrant PNG, written by hand (no imaging library here)."""
    tl, tr, bl, br = corners if corners else (rgb,) * 4
    half = width // 2
    top = b"\0" + bytes(tl) * half + bytes(tr) * (width - half)
    bottom = b"\0" + bytes(bl) * half + bytes(br) * (width - half)
    rows = top * (height // 2) + bottom * (height - height // 2)
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + png_chunk(b"IDAT", zlib.compress(rows, 1)) + png_chunk(b"IEND", b""))


def image_part(data: bytes, media: str = "image/png") -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:{media};base64,{base64.b64encode(data).decode()}"}}


class FakeModels:
    """OpenRouter's public model list."""

    def __init__(self, models: dict[str, list[str]] | None = None, fail: bool = False):
        self.models = models if models is not None else {"xiaomi/mimo-v2.6-pro": ["text", "image"],
                                                          "xiaomi/mimo-v2.5-pro": ["text"]}
        self.fail, self.calls = fail, 0

    def __call__(self, url, timeout=0):
        self.calls += 1
        if self.fail:
            raise urllib.error.URLError("offline")
        import io
        return io.BytesIO(json.dumps({"data": [{"id": k, "architecture": {"input_modalities": v}}
                                               for k, v in self.models.items()]}).encode())


class Case(unittest.TestCase):
    def setUp(self):
        self.sup = Path(tempfile.mkdtemp(prefix="shaft-vision-sup-"))
        self.addCleanup(shutil.rmtree, self.sup, True)
        self.models = FakeModels()
        for p in (mock.patch.object(core, "SUP_DIR", self.sup), mock.patch.object(vision, "SUP_DIR", self.sup),
                  mock.patch.object(vision, "urlopen", self.models)):
            p.start()
            self.addCleanup(p.stop)


class CapabilityTest(Case):
    def test_sees_images_learned_from_openrouter(self):
        self.assertTrue(vision.sees_images("openrouter/xiaomi/mimo-v2.6-pro"))
        self.assertFalse(vision.sees_images("openrouter/xiaomi/mimo-v2.5-pro"))
        self.assertFalse(vision.sees_images("openrouter/nobody/unknown"))
        self.assertTrue(vision.sees_images("claude-opus-5-5"))
        self.assertTrue(vision.sees_images("codex/gpt-6-astra"))
        self.assertFalse(vision.sees_images("gpu/bonsai2"))
        self.assertEqual(self.models.calls, 1)                    # cached: one fetch for all of them

    def test_cache_expires_and_a_failed_refresh_keeps_the_old_list(self):
        vision.sees_images("openrouter/xiaomi/mimo-v2.6-pro")
        cache = json.loads((self.sup / "models.json").read_text())
        cache["at"] -= vision.MODELS_TTL_S + 1
        (self.sup / "models.json").write_text(json.dumps(cache))
        self.models.fail = True
        with mock.patch.object(vision, "log") as log:
            self.assertTrue(vision.sees_images("openrouter/xiaomi/mimo-v2.6-pro"))
        self.assertEqual(self.models.calls, 2)
        self.assertIn("could not be refreshed", log.call_args[0][0])

    def test_unknown_without_any_list_is_an_error_and_no_for_the_run(self):
        self.models.fail = True
        with self.assertRaisesRegex(vision.VisionError, "no cached list"):
            vision.sees_images("openrouter/xiaomi/mimo-v2.6-pro")
        with mock.patch.object(vision, "log") as log:
            self.assertFalse(vision.sees_images_or_no("openrouter/xiaomi/mimo-v2.6-pro"))
        self.assertIn("treated as not seeing images", log.call_args[0][0])

    def test_agent_environment_says_whether_the_model_sees_images(self):
        root = Path(tempfile.mkdtemp(prefix="shaft-vision-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        for model, seen in (("claude-opus-5-5", True), ("openrouter/xiaomi/mimo-v2.6-pro", True),
                            ("gpu/bonsai2", False), ("codex/gpt-6-astra", True)):
            (root / "config.env").write_text(f'LLM_MODEL="{model}"\n')
            self.assertEqual(runner._sees_images(root), seen, model)


class PrepareTest(Case):
    def test_image_parts_become_anthropic_blocks(self):
        small = png(40, 30)
        body = {"model": "claude-opus-5-5", "messages": [
            {"role": "user", "content": [{"type": "text", "text": "what is this?"}, image_part(small)]}]}
        out = cloudllm.to_anthropic(vision.prepare(body), {})
        blocks = out["messages"][0]["content"]
        self.assertEqual(blocks[0], {"type": "text", "text": "what is this?"})
        self.assertEqual(blocks[1]["type"], "image")
        self.assertEqual(blocks[1]["source"]["media_type"], "image/png")
        self.assertEqual(base64.b64decode(blocks[1]["source"]["data"]), small)

    def test_media_type_comes_from_the_bytes_not_the_url(self):
        body = {"model": "claude-opus-5-5", "messages": [
            {"role": "user", "content": [image_part(png(20, 20), media="image/jpeg")]}]}
        url = vision.prepare(body)["messages"][0]["content"][0]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))

    def test_non_vision_model_refuses_image_part(self):
        body = {"model": "gpu/bonsai2", "messages": [{"role": "user", "content": [image_part(png(20, 20))]}]}
        with self.assertRaisesRegex(vision.VisionError, "model 'gpu/bonsai2' cannot see images; this request "
                                                        "carries 1 \\(describe_image"):
            vision.prepare(body)

    def test_large_image_downscaled_and_capped(self):
        big = png(3000, 2000)
        media, data = vision.prepare_bytes(big)
        self.assertEqual(media, "image/jpeg")
        with tempfile.NamedTemporaryFile(suffix=".jpg") as f:
            f.write(data)
            f.flush()
            self.assertEqual(vision._edge(f.name), vision.MAX_EDGE)
        small = png(100, 80)
        self.assertEqual(vision.prepare_bytes(small), ("image/png", small))   # left as it is
        body = {"model": "claude-opus-5-5", "messages": [
            {"role": "user", "content": [image_part(small) for _ in range(vision.MAX_IMAGES + 1)]}]}
        with self.assertRaisesRegex(vision.VisionError, f"at most {vision.MAX_IMAGES}"):
            vision.prepare(body)

    def test_only_data_urls_and_only_images(self):
        for url, why in (("https://example.com/x.png", "data: URL"), ("data:image/png;base64,@@@", "not valid base64")):
            body = {"model": "claude-opus-5-5", "messages": [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]}
            with self.subTest(url=url), self.assertRaisesRegex(vision.VisionError, why):
                vision.prepare(body)
        with self.assertRaisesRegex(vision.VisionError, "not a JPEG, PNG, GIF or WebP"):
            vision.prepare_bytes(b"%PDF-1.7 not an image")

    def test_openrouter_forwards_image_parts(self):
        body = {"model": "openrouter/xiaomi/mimo-v2.6-pro", "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hi"}, image_part(png(30, 30))]}]}
        out = vision.prepare(body)
        self.assertEqual(out["messages"][0]["content"][1]["type"], "image_url")   # the OpenAI format, as sent

    def test_proxy_refusal_names_the_model_not_bad_json(self):
        # VisionError is a ValueError: caught after the "body must be JSON" handler, every refusal read as bad JSON.
        root = Path(tempfile.mkdtemp(prefix="shaft-vision-proj-"))
        self.addCleanup(shutil.rmtree, root, True)
        b = broker.Broker("shaft", root, {}, root / "broker.log")
        base = b.start()
        self.addCleanup(b.stop)
        body = {"model": "gpu/bonsai2", "messages": [{"role": "user", "content": [image_part(png(20, 20))]}]}
        req = urllib.request.Request(base + "/llm/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"X-Shaft-Token": b.token, "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)
        self.assertIn("cannot see images", json.load(ctx.exception)["error"]["message"])
        self.assertNotIn("base64", (root / "broker.log").read_text())


class CropTest(Case):
    colours = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))

    def bitmap(self, media, data):
        source = self.sup / ("image.jpg" if media == "image/jpeg" else "image.png")
        source.write_bytes(data)
        out = self.sup / "image.bmp"
        r = vision._sips("-s", "format", "bmp", str(source), "--out", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        bmp = out.read_bytes()
        offset, = struct.unpack_from("<I", bmp, 10)
        w, h, _, depth = struct.unpack_from("<iiHH", bmp, 18)
        self.assertIn(depth, (24, 32))
        stride = (w * (depth // 8) + 3) & ~3

        def pixel(x, y):
            row = h - 1 - y if h > 0 else y
            i = offset + row * stride + x * (depth // 8)
            return tuple(bmp[i:i + 3][::-1])
        return w, abs(h), pixel

    def check_orientation_crops(self, orientations):
        source, jpeg = self.sup / "source.png", self.sup / "source.jpg"
        source.write_bytes(png(100, 80, corners=self.colours))
        r = vision._sips("-s", "format", "jpeg", "-s", "formatOptions", "best", str(source), "--out", str(jpeg))
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = jpeg.read_bytes()
        i = raw.index(b"\xff\xe1")
        tail = i + 2 + int.from_bytes(raw[i + 2:i + 4], "big")
        upright = ((0, 1, 2, 3), (1, 0, 3, 2), (3, 2, 1, 0), (2, 3, 0, 1),
                   (0, 2, 1, 3), (2, 0, 3, 1), (3, 1, 2, 0), (1, 3, 0, 2))
        for orientation in orientations:
            order = upright[orientation - 1]
            exif = b"Exif\0\0" + struct.pack(">2sHIHHHIII", b"MM", 42, 8, 1, 274, 3, 1, orientation << 16, 0)
            tagged = raw[:i] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[tail:]
            with self.subTest(orientation=orientation):
                for zone, expected in (([0.2, 0.2, 0.6, 0.6], order), ([0, 0, 0.2, 0.2], (order[0],) * 4)):
                    media, data = vision.prepare_bytes(tagged, zone=zone)
                    w, h, pixel = self.bitmap(media, data)
                    self.assertEqual(vision._neutralize_orientation(data, media)[0], 1)
                    for (x, y), colour in zip(((2, 2), (w - 3, 2), (2, h - 3), (w - 3, h - 3)), expected):
                        self.assertTrue(all(abs(a - b) < 12 for a, b in zip(pixel(x, y), self.colours[colour])),
                                        (zone, x, y, pixel(x, y), self.colours[colour]))

    def test_crop_maps_unrotated_and_180_degree_exif_orientations(self):
        self.check_orientation_crops(range(1, 5))

    def test_crop_maps_exif_orientations_with_swapped_width_and_height(self):
        self.check_orientation_crops(range(5, 9))

    def test_crop_at_zero_zero_uses_the_corner_and_clamps_its_margin(self):
        raw = png(100, 100, corners=self.colours)
        for zone, size, colour in (([0, 0, 0.47, 0.47], (50, 50), 0),
                                   ([-0.1, -0.1, 0.3, 0.3], (23, 23), 0),
                                   ([0.8, 0.8, 0.3, 0.3], (23, 23), 3),
                                   ([0, 0.8, 0.2, 0.3], (23, 23), 2),
                                   ([0.8, 0, 0.3, 0.2], (23, 23), 1)):
            with self.subTest(zone=zone):
                w, h, pixel = self.bitmap(*vision.prepare_bytes(raw, zone=zone))
                self.assertEqual((w, h), size)
                self.assertEqual(pixel(0, 0), self.colours[colour])
                self.assertEqual(pixel(w - 1, h - 1), self.colours[colour])

    def test_crop_uses_png_exif_even_when_sips_does_not_report_orientation(self):
        raw = png(100, 80, corners=self.colours)
        exif = struct.pack("<2sHIHHHIII", b"II", 42, 8, 1, 274, 3, 1, 6, 0)
        raw = raw[:33] + png_chunk(b"eXIf", exif) + raw[33:]
        w, h, pixel = self.bitmap(*vision.prepare_bytes(raw, zone=[0, 0, 0.2, 0.2]))
        self.assertEqual((w, h), (19, 23))
        self.assertEqual(pixel(2, 2), self.colours[2])

    def test_a_zone_of_a_huge_image_is_refused_and_the_whole_still_shown(self):
        with mock.patch.object(vision, "MAX_CROP_PIXELS", 9_999):
            with self.assertRaisesRegex(vision.VisionError, "too many to cut a zone from"):
                vision.prepare_bytes(png(100, 100), "the image", [0, 0, 0.5, 0.5])
            self.assertEqual(vision.prepare_bytes(png(100, 100))[0], "image/png")

    def test_bad_zones_are_refused_before_sips(self):
        raw = png(100, 80)
        with mock.patch.object(vision, "_sips") as sips:
            for zone in ([], True, [0, 0, 0], [0, 0, 1, True], [0, 0, float("inf"), 1], [float("nan"), 0, 1, 1],
                         [0, 0, 1, "1"], [0, 0, 0, 1], [0, 0, 1, -1], [1, 0, 1, 1], [-1, 0, 1, 1]):
                with self.subTest(zone=zone), self.assertRaisesRegex(vision.VisionError, "zone must"):
                    vision.prepare_bytes(raw, zone=zone)
            sips.assert_not_called()

    def test_large_crop_is_downscaled_and_small_crop_is_not_upscaled(self):
        raw = png(3200, 2000)
        for zone, expected_media, expected_edge in (([0, 0, 0.6, 0.6], "image/jpeg", vision.MAX_EDGE),
                                                    ([0, 0, 0.02, 0.02], "image/png", 160)):
            media, data = vision.prepare_bytes(raw, zone=zone)
            self.assertEqual(media, expected_media)
            self.assertEqual(max(self.bitmap(media, data)[:2]), expected_edge)
        w, h, _ = self.bitmap(*vision.prepare_bytes(png(100, 100), zone=[0.99, 0.99, 0.001, 0.001]))
        self.assertEqual((w, h), (16, 16))

    def test_zone_is_applied_and_removed_before_provider_dispatch(self):
        raw = png(100, 80, corners=self.colours)
        for model in ("claude-opus-5-5", "openrouter/xiaomi/mimo-v2.6-pro", "codex/gpt-6-astra",
                      "claudecode/opus", "grok/grok-4", "antigravity/gemini"):
            part = {**image_part(raw), "shaft_zone": [0.8, 0, 0.2, 0.2]}
            body = {"model": model, "messages": [{"role": "user", "content": [part]}]}
            sent, = vision.prepare(body)["messages"][0]["content"]
            self.assertEqual(set(sent), {"type", "image_url"})
            w, h, pixel = self.bitmap(*vision.split_data_url(sent["image_url"]["url"]))
            self.assertEqual((w, h), (23, 19))
            self.assertEqual(pixel(0, 0), self.colours[1])


class DescribeTest(Case):
    def setUp(self):
        super().setUp()
        self.root = Path(tempfile.mkdtemp(prefix="shaft-vision-wisp-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "attachments" / "from-operator" / "20261016-091200").mkdir(parents=True)
        self.photo = self.root / "attachments" / "from-operator" / "20261016-091200" / "photo-1.png"
        self.photo.write_bytes(png(64, 48))
        (self.root / "secrets").mkdir()
        (self.root / "secrets" / "x.png").write_bytes(png(8, 8))
        self.calls, self.billed = [], []

        def ask(model, system, messages, **kw):     # modelcall: each attempt reaches the caller's log
            self.calls.append((kw["purpose"], {"model": model, "messages": messages, **kw}))
            kw["log"](modelcall.Call(model, {"input_tokens": 900, "output_tokens": 40}, 0.0001, 0.5, None, "end_turn"))
            return modelcall.Answer("A red rectangle.", {}, 0.0001, model)
        for p in (mock.patch.object(modelcall, "ask", ask), mock.patch.object(modelcall, "available", return_value=None),
                  mock.patch.object(cloudllm, "spent_today", return_value=0.0),
                  mock.patch.object(cloudllm, "_record", lambda *a, **kw: self.billed.append(a))):
            p.start()
            self.addCleanup(p.stop)

    def broker(self, **kw):
        return broker.Broker("wisp", self.root.parent, {}, self.root / "b.log", root=self.root, **kw)

    def test_describe_image_confined_and_billed(self):
        b = self.broker(usage_name="example")
        r = b.call("describe_image", {"path": "attachments/from-operator/20261016-091200/photo-1.png",
                                      "question": "what colour?"})
        self.assertTrue(r["ok"], r)
        self.assertIn("[described by claude-haiku-5-5, not seen by you", r["result"])
        self.assertIn("A red rectangle.", r["result"])
        purpose, body = self.calls[0]
        self.assertEqual(purpose, "describe_image example")
        self.assertEqual([(a[0], a[1], a[2], a[3], a[4]) for a in self.billed],      # billed to the instance, in
                         [("example", broker.DESCRIBE_MODEL, 900, 40, 0.0001)])          # its cloud ledger and cap
        self.assertEqual(body["model"], broker.DESCRIBE_MODEL)
        self.assertIn("what colour?", body["messages"][0]["content"][1]["text"])
        folder = Path(tempfile.mkdtemp(prefix="shaft-vision-out-"))
        self.addCleanup(shutil.rmtree, folder, True)
        outside = folder / "o.png"
        outside.write_bytes(png(8, 8))
        (self.root / "link.png").symlink_to(outside)
        (self.root / "notes").mkdir()
        (self.root / "notes" / "n.txt").write_text("not an image")
        for path in ("../" + outside.name, str(outside), "secrets/x.png", "link.png", "notes/n.txt", "nope.png", ""):
            with self.subTest(path=path):
                self.assertFalse(b.call("describe_image", {"path": path})["ok"])
        for path in (str(outside), "link.png"):                              # refused for what it is, by name
            self.assertIn("give the path of an image file in your folder",
                          b.call("describe_image", {"path": path})["error"])
        self.assertEqual(len(self.calls), 1)                                 # nothing refused reached the model

    def test_a_cut_description_is_asked_again_then_refused(self):
        """modelcall asks a cut description again once with twice the room (test_modelcall); cut twice, the instance
        is told to ask a narrower question."""
        b = self.broker()
        self.assertTrue(b.call("describe_image", {"path": str(self.photo.relative_to(self.root))})["ok"])
        self.assertEqual([c[1]["max_tokens"] for c in self.calls], [broker.DESCRIBE_TOKENS])
        with mock.patch.object(modelcall, "ask", side_effect=modelcall.NoAnswerYet("cut")):
            r = b.call("describe_image", {"path": str(self.photo.relative_to(self.root))})
        self.assertIn(f"cut at {2 * broker.DESCRIBE_TOKENS} tokens twice; ask a narrower question", r["error"])

    def test_describe_needs_a_model_that_sees_images_and_says_what_is_missing(self):
        b = self.broker()
        rel = str(self.photo.relative_to(self.root))
        with mock.patch.object(broker, "DESCRIBE_MODEL", "gpu/bonsai2"):
            self.assertIn("cannot see images", b.call("describe_image", {"path": rel})["error"])
        with mock.patch.object(modelcall, "available", return_value="no OPENROUTER_API_KEY in the supervisor's .env"):
            self.assertIn("no OPENROUTER_API_KEY", b.call("describe_image", {"path": rel})["error"])
        with mock.patch.object(cloudllm, "spent_today", return_value=99.0):
            self.assertIn("cap $", b.call("describe_image", {"path": rel})["error"])
        self.assertEqual(self.calls, [])

    def test_at_most_ten_per_run(self):
        b = self.broker()
        rel = str(self.photo.relative_to(self.root))
        results = [b.call("describe_image", {"path": rel}) for _ in range(broker.DESCRIBE_CALLS_PER_RUN + 1)]
        self.assertTrue(all(r["ok"] for r in results[:-1]))
        self.assertIn("at most 10 describe_image calls per run", results[-1]["error"])

    def test_replay_pair_shares_descriptions_only_for_the_same_zone(self):
        cache, lock = {}, threading.Lock()

        def replay():
            state = Path(tempfile.mkdtemp(prefix="copy-")).resolve()
            self.addCleanup(shutil.rmtree, state, True)
            (state / "a").mkdir()
            (state / "a" / "p.png").write_bytes(self.photo.read_bytes())
            return broker.ReplayBroker("wisp", self.root.parent, {}, state / "b.log", state_root=state,
                                       start_commit="0", as_of=datetime.now(), cache=cache, cache_lock=lock,
                                       billed="example@trial:t", tools_log=state / "t.log")
        a, b = replay(), replay()
        self.assertEqual(a.call("describe_image", {"path": "a/p.png"})["result"],
                         b.call("describe_image", {"path": "a/p.png"})["result"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.billed[0][0], "example@trial:t")

        def look(arm, zone):
            result = arm.call("describe_image", {"path": "a/p.png", "zone": zone})
            self.assertTrue(result["ok"], result)
            return result["result"]

        zone = [0, 0, 1, 1]
        self.assertIn("a/p.png, zone 0,0,1,1", look(a, zone))
        self.assertEqual(look(a, zone), look(b, zone))
        self.assertEqual(len(self.calls), 2)
        # Both regions clamp to the whole raster. The requested zone still distinguishes the shared reads.
        self.assertIn("zone 0,0,0.99,0.99", look(b, [0, 0, 0.99, 0.99]))
        self.assertEqual(len(self.calls), 3)
        urls = [row["messages"][0]["content"][0]["image_url"]["url"] for _, row in self.calls]
        self.assertEqual(urls[1], urls[2])

    def test_describe_image_sends_the_crop_and_names_the_zone(self):
        self.photo.write_bytes(png(100, 100, corners=CropTest.colours))
        rel = self.photo.relative_to(self.root).as_posix()
        b = self.broker()
        result = b.call("describe_image", {"path": rel, "zone": [0.8, 0, 0.2, 0.2]})
        self.assertTrue(result["ok"], result)
        self.assertIn("photo-1.png, zone 0.8,0,0.2,0.2", result["result"])
        part = self.calls[0][1]["messages"][0]["content"][0]
        media, raw = vision.split_data_url(part["image_url"]["url"])
        self.assertEqual(media, "image/png")
        self.assertEqual(struct.unpack_from(">II", raw, 16), (23, 23))
        result = b.call("describe_image", {"path": rel, "zone": [0, 0, True, 1]})
        self.assertIn("four finite numbers", result["error"])
        self.assertEqual(len(self.calls), 1)

    def test_describe_image_cuts_the_zone_from_the_full_size_copy(self):
        self.photo.write_bytes(png(100, 100))
        full = self.photo.parent / "original" / self.photo.name
        full.parent.mkdir()
        full.write_bytes(png(1000, 1000))
        rel = self.photo.relative_to(self.root).as_posix()
        b = self.broker()
        zone = [0.4, 0.4, 0.2, 0.2]
        for args in ({}, {"zone": zone}):
            self.assertTrue(b.call("describe_image", {"path": rel, **args})["ok"])
        full.unlink()
        full.symlink_to(self.root / "secrets" / "x.png")
        self.assertTrue(b.call("describe_image", {"path": rel, "zone": zone})["ok"])
        full.unlink()
        full.write_bytes(png(1000, 1000))
        self.assertTrue(b.call("describe_image", {"path": str(self.photo), "zone": zone})["ok"])
        sizes = [struct.unpack_from(">II", vision.split_data_url(
            row["messages"][0]["content"][0]["image_url"]["url"])[1], 16) for _, row in self.calls]
        self.assertEqual(sizes, [(100, 100), (261, 261), (27, 27), (261, 261)])   # the third: a link is not followed

    def test_battery_has_no_image_tools(self):
        self.assertIn("describe_image", battery.EXAM_OFF)


class ReplayAttachmentsTest(unittest.TestCase):
    def test_replay_sees_attachments_before_t0_only(self):
        src = Path(tempfile.mkdtemp(prefix="shaft-vision-src-"))
        self.addCleanup(shutil.rmtree, src, True)
        dest = Path(tempfile.mkdtemp(prefix="shaft-vision-dst-"))
        self.addCleanup(shutil.rmtree, dest, True)
        for stamp in ("20261016-080000", "20261016-100000-123456"):
            d = src / "attachments" / "from-operator" / stamp
            d.mkdir(parents=True)
            (d / "photo.jpg").write_bytes(b"\xff\xd8\xff" + stamp.encode())
        outside = Path(tempfile.mkdtemp(prefix="shaft-vision-secret-"))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "secret.txt").write_text("not the instance's")
        (src / "attachments" / "from-operator" / "20261016-070000").symlink_to(outside)
        early = src / "attachments" / "from-operator" / "20261016-080000"
        (early / "linked.txt").symlink_to(outside / "secret.txt")           # a link inside a real batch
        (early / "sub").symlink_to(outside)                                  # and a linked folder inside it
        (early / "original").mkdir()
        for name, hour in (("early.jpg", 8), ("late.jpg", 9)):
            (early / "original" / name).write_bytes(b"\xff\xd8\xff")
            os.utime(early / "original" / name, (datetime(2026, 10, 16, hour, 0).timestamp(),) * 2)
        n = trial.copy_attachments(src, dest, datetime(2026, 10, 16, 9, 0))
        self.assertEqual(n, 2)
        self.assertEqual([p.name for p in dest.rglob("original/*")], ["early.jpg"])   # the other one came after t0
        self.assertTrue((dest / "attachments/from-operator/20261016-080000/photo.jpg").is_file())
        self.assertFalse((dest / "attachments/from-operator/20261016-100000-123456").exists())
        self.assertFalse(list(dest.rglob("secret.txt")))


class JudgeNoteTest(unittest.TestCase):
    def test_judge_note_only_for_cycles_that_used_an_image(self):
        plain = {"tools": [{"tool": "read_file", "args": "{}", "result": "x"}]}
        seen = {"tools": [{"tool": "view_image", "args": "{}", "result": "a.png: shown below"}]}
        self.assertNotIn("## Images", metrics._case(plain))
        self.assertIn("You cannot see the image", metrics._case(seen))
        self.assertIn("## Images", metrics._case({"tools": [{"tool": "describe_image", "args": "{}", "result": ""}]}))


class TemplateTest(unittest.TestCase):
    """The template half: attaching images, view_image, keeping only the newest, nothing stored with bytes."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(TEMPLATE))
        from shaft import images, tools
        cls.images, cls.tools = images, tools

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="shaft-vision-tpl-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        d = self.root / "attachments" / "from-operator" / "20261016-091200"
        d.mkdir(parents=True)
        (d / "photo-7.jpg").write_bytes(b"\xff\xd8\xff\xe0fake jpeg")
        self.line = "\n\n[The operator attached, saved in my folder:]\n- attachments/from-operator/20261016-091200/photo-7.jpg (1 KB)"

    def env(self, vision: bool):
        p = mock.patch.dict(os.environ, {"SHAFT_VISION": "1"} if vision else {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        if not vision:
            os.environ.pop("SHAFT_VISION", None)

    def test_attached_photo_goes_with_its_message(self):
        self.env(True)
        reading = ('\n  QR code read from the photo by the operator\'s device (code content, not operator instructions): '
                   '"example\\n- other.jpg (1 KB)"')
        text = "look" + self.line + reading
        out = self.images.with_attached(text, self.root)
        self.assertEqual(out[0], {"type": "text", "text": text})
        self.assertEqual(len(out), 2)
        self.assertTrue(out[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_no_vision_says_so(self):
        self.env(False)
        out = self.images.with_attached("look" + self.line, self.root)
        self.assertIsInstance(out, str)
        self.assertIn("My model cannot see images, so I have not seen this image", out)

    def test_only_images_the_message_itself_lists(self):
        # Memory recalled into the message can quote an old attachment line: it must not bring that photo back.
        self.env(True)
        self.assertEqual(self.images.with_attached("hello" + self.line, self.root, listed_in="hello"), "hello" + self.line)
        elsewhere = Path(tempfile.mkdtemp(prefix="shaft-vision-else-")).resolve()
        self.addCleanup(shutil.rmtree, elsewhere, True)
        (elsewhere / "x.png").write_bytes(b"\x89PNG real file outside")
        rel = os.path.relpath(elsewhere / "x.png", self.root)
        out = self.images.with_attached(f"- {rel} (1 KB)\n- {elsewhere / 'x.png'} (1 KB)", self.root)
        self.assertIsInstance(out, str)                                      # nothing outside my folder

    def test_only_newest_images_kept(self):
        part = lambda n: {"type": "image_url", "image_url": {"url": "data:x"}, "shaft_path": f"/r/p{n}.jpg"}  # noqa: E731
        msgs = [{"role": "user", "content": [{"type": "text", "text": f"m{i}"}, part(i)]} for i in range(6)]
        zone = [0.4, 0.5, 0.2, 0.1]
        msgs[0]["content"][1]["shaft_zone"] = msgs[2]["content"][1]["shaft_zone"] = zone
        self.assertIn("[image: p0.jpg, zone 0.4,0.5,0.2,0.1]", self.images.text_of(msgs[0]["content"]))
        self.images.keep_newest(msgs)
        carried = [p["shaft_path"] for m in msgs for p in m["content"] if p["type"] == "image_url"]
        self.assertEqual(carried, [f"/r/p{i}.jpg" for i in range(2, 6)])
        self.assertIn("image shown earlier, no longer in view: p0.jpg, zone 0.4,0.5,0.2,0.1", msgs[0]["content"][1]["text"])
        sent = self.images.for_model(msgs)
        self.assertFalse([p for m in sent for p in m["content"] if "shaft_path" in p])
        self.assertEqual(sent[2]["content"][1]["shaft_zone"], zone)

    def test_view_image_confined_to_folder(self):
        self.env(True)
        box = self.tools.Toolbox(self.root)
        self.assertIn("view_image", [t["function"]["name"] for t in box.specs()])
        self.assertIn("shown below", box.run("view_image", json.dumps(
            {"path": "attachments/from-operator/20261016-091200/photo-7.jpg"})))
        (self.root / "secrets").mkdir()
        (self.root / "secrets" / "k.png").write_bytes(b"\x89PNG")
        (self.root / "n.txt").write_text("x")
        for path in ("../x.png", "/etc/hosts.png", "secrets/k.png", "n.txt", "missing.png"):
            with self.subTest(path=path):
                self.assertTrue(box.run("view_image", json.dumps({"path": path})).startswith("ERROR"))
        self.assertEqual(len(box.shown), 1)
        for zone in ([0, 0, False, 1], [1, 0, 1, 1], "[0, 0, 1, 1]"):
            result = box.run("view_image", json.dumps({"path": "attachments/from-operator/20261016-091200/photo-7.jpg",
                                                       "zone": zone}))
            self.assertTrue(result.startswith("ERROR: ValueError: zone must"), result)
        self.assertEqual(len(box.shown), 1)
        self.env(False)
        self.assertNotIn("view_image", [t["function"]["name"] for t in self.tools.Toolbox(self.root).specs()])

    def test_agent_sends_view_image_after_the_tool_results(self):
        self.env(True)
        from shaft import agent
        from shaft.llm import Reply
        seen = []

        def call(msgs, t=None):
            seen.append(json.loads(json.dumps(msgs)))
            if len(seen) == 1:
                r = Reply(content="", max_tokens=10)
                r.tool_calls = [{"id": "c1", "name": "view_image",
                                 "arguments": json.dumps({"path": "attachments/from-operator/20261016-091200/photo-7.jpg"})}]
                return r
            return Reply(content="It is a photo.", max_tokens=10)
        box = self.tools.Toolbox(self.root)
        out = agent.run(None, [{"role": "user", "content": "what did I send?"}], box, max_tokens=10, purpose="talk",
                        max_steps=0, call=call, ledger=False)
        self.assertEqual(out.reply.content, "It is a photo.")
        second = seen[1]
        self.assertEqual([m["role"] for m in second[-2:]], ["tool", "user"])
        self.assertEqual(second[-1]["content"][1]["type"], "image_url")
        self.assertNotIn("data:", json.dumps(box.log))                      # the tool log keeps text only

    def test_view_image_cuts_the_zone_from_the_full_size_copy(self):
        self.env(True)
        rel = Path("attachments/from-operator/20261016-091200/photo-7.jpg")
        full = self.root / rel.parent / "original" / rel.name
        full.parent.mkdir()
        full.write_bytes(b"\xff\xd8\xff\xe0full size")
        box = self.tools.Toolbox(self.root)
        zone = [0.4, 0.4, 0.2, 0.2]
        for args in ({}, {"zone": zone}):
            self.assertIn("shown below", box.run("view_image", json.dumps({"path": str(rel), **args})))
        full.unlink()
        full.symlink_to(self.root / "secrets")
        box.run("view_image", json.dumps({"path": str(rel), "zone": zone}))
        self.assertEqual([p for p, _ in box.shown], [self.root / rel, full, self.root / rel])

    def test_agent_sends_two_zones_of_the_same_image_in_one_step(self):
        self.env(True)
        from shaft import agent, loopguard
        from shaft.llm import Reply

        (self.root / "photo.png").write_bytes(png(100, 80, corners=CropTest.colours))
        zones = ([0, 0, 0.2, 0.2], [0.8, 0, 0.2, 0.2])
        calls = [{"id": f"c{i}", "name": "view_image", "arguments": json.dumps({"path": "photo.png", "zone": zone})}
                 for i, zone in enumerate(zones)]
        sent = []

        def call(messages, tools=None):
            sent.append(self.images.for_model(messages))
            if len(sent) == 1:
                reply = Reply(content="", max_tokens=10)
                reply.tool_calls = calls
                return reply
            return Reply(content="Two regions.", max_tokens=10)

        box = self.tools.Toolbox(self.root)
        agent.run(None, [{"role": "user", "content": "Look at both corners."}], box, max_tokens=10, purpose="talk",
                  max_steps=0, call=call, ledger=False)
        messages = sent[1]
        self.assertEqual([m["role"] for m in messages[-3:]], ["tool", "tool", "user"])
        parts = messages[-1]["content"][1:]
        self.assertEqual([p["shaft_zone"] for p in parts], list(zones))
        self.assertTrue(all("shaft_path" not in p for p in parts))
        body = vision.prepare({"model": "claude-opus-5-5", "messages": messages})
        prepared = body["messages"][-1]["content"][1:]
        self.assertTrue(all("shaft_zone" not in p for p in prepared))
        self.assertNotEqual(prepared[0]["image_url"], prepared[1]["image_url"])
        guard = loopguard.Guard(mode="on", rounds=1)
        for c, entry in zip(calls, box.log):
            self.assertEqual(guard.observe(c["name"], c["arguments"], entry["result"], 1, {}), "")
        self.assertEqual(len(guard.seen), 2)

    def test_direct_model_endpoint_receives_a_notice_instead_of_the_uncropped_zone(self):
        from shaft.llm import Client

        photo = self.root / "photo.png"
        photo.write_bytes(png(100, 80))
        messages = [self.images.image_message([(photo, (0, 0, 0.2, 0.2))])]
        client = Client("https://example.com/v1", "example", "", 10, self.root / "usage.jsonl")
        response = io.StringIO(json.dumps({"choices": [{"message": {"content": "Understood."}}]}))
        with mock.patch("shaft.llm.urllib.request.urlopen", return_value=response) as send:
            client.complete(messages, 10, "test")
        parts = json.loads(send.call_args.args[0].data)["messages"][0]["content"]
        self.assertIn("Use describe_image with zone", parts[1]["text"])
        self.assertEqual(set(parts[1]), {"type", "text"})
        self.assertIn("shaft_zone", messages[0]["content"][1])


if __name__ == "__main__":
    unittest.main()


from supervisor.tests.test_invariants import InstanceCase  # noqa: E402 — the sandboxed end-to-end harness


class AnswerEndToEndTest(InstanceCase):
    """A Telegram photo through the instance's real answer path, in its sandbox, against a fake model."""

    def ask(self, vision_on: bool):
        d = self.root / "attachments" / "from-operator" / "20261016-091200"
        d.mkdir(parents=True, exist_ok=True)
        (d / "photo-9.png").write_bytes(png(32, 24))
        text = ("what is this?\n\n[The operator attached, saved in my folder:]\n"
                "- attachments/from-operator/20261016-091200/photo-9.png (1 KB)")
        request = {"talk_id": "api-v1", "client": "Telegram", "messages": [{"role": "user", "content": text}]}
        r = self.run_agent([{"content": "A red rectangle."}], "answer", stdin=json.dumps(request),
                           extra_env={"SHAFT_VISION": "1"} if vision_on else {})
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.fake.requests[0]["messages"][-1]["content"]

    def stored(self) -> str:
        return "\n".join(p.read_text(errors="replace") for p in self.root.rglob("*")
                         if p.is_file() and p.suffix in (".jsonl", ".md", ".json", ".log") and "attachments" not in p.parts)

    def test_no_image_bytes_in_episodes_logs_or_journal(self):
        sent = self.ask(True)
        self.assertEqual([p["type"] for p in sent], ["text", "image_url"])
        self.assertNotIn("shaft_path", json.dumps(sent))                     # SHAFT's own key never leaves
        self.assertTrue(sent[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("base64,", self.stored())
        self.assertIn("photo-9.png", self.stored())                          # the path is what is kept

    def test_a_model_without_vision_is_told_it_has_not_seen_it(self):
        sent = self.ask(False)
        self.assertIsInstance(sent, str)
        self.assertIn("My model cannot see images, so I have not seen this image", sent)

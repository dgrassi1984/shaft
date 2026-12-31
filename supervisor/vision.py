"""Images for instances: which models see them, and every image prepared in one place.

An image travels in the OpenAI chat format, as a user message part {"type": "image_url", "image_url": {"url":
"data:<type>;base64,<data>"}}. The broker's /llm proxy runs `prepare` on every request before any provider sees it:
  - a model that cannot see images gets a refusal naming the model, never an image silently dropped;
  - only data: URLs (an instance never makes a provider fetch a URL for it, and a replay stays offline);
  - JPEG, PNG, GIF or WebP, recognised from the bytes themselves, not from what the URL claims;
  - anything with a long edge over MAX_EDGE px or over MAX_BYTES is downscaled with macOS `sips`, here in the
    supervisor (outside the sandbox);
  - at most MAX_IMAGES per call.
`cloudllm.to_anthropic` turns the parts into Claude image blocks; OpenRouter takes them as they are.

Claude and Codex models see images; an OpenRouter model does if OpenRouter's model
list says "image" among its input modalities (cached for a day in .supervisor/models.json); a self-hosted model
(gpu/bonsai2) does not.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
import zlib
from collections import OrderedDict
from concurrent.futures import Future
from pathlib import Path

from .core import NETWORK_ERRORS, SUP_DIR, knob, positive_int, log

MAX_EDGE = 1568                 # Claude's advice: larger images are scaled down anyway, at the same token cost
MAX_CROP_PIXELS = 100_000_000   # a crop may write the whole photo uncompressed (300 MB here) beside it first
MAX_BYTES = 3_750_000           # under Claude's 5 MB per image once base64-encoded
MAX_IMAGES, _ = knob(
    "SHAFT_MAX_IMAGES", "4", positive_int, "images one model call may carry", group="Runs and conversations",
    services=("runs", "api"))
MODELS_URL = "https://openrouter.ai/api/v1/models"
MODELS_TTL_S = 86400
TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
SUFFIXES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
            ".webp": "image/webp"}
urlopen = urllib.request.urlopen     # the tests put a fake OpenRouter behind it


class VisionError(ValueError):
    """An image the call cannot carry; the message says which and why."""


# -- which models see images ---------------------------------------------------------------------------------------
def _cache() -> Path:
    return SUP_DIR / "models.json"   # read at call time: tests move SUP_DIR


def _openrouter_modalities() -> dict[str, list[str]]:
    """{model id: input modalities}, from OpenRouter's public model list, cached for a day. A failed refresh keeps
    the cache it has (logged); with no cache at all it raises."""
    path = _cache()
    try:
        cached = json.loads(path.read_text())
    except (OSError, ValueError):
        cached = None
    if cached and time.time() - cached.get("at", 0) < MODELS_TTL_S:
        return cached["models"]
    try:
        with urlopen(MODELS_URL, timeout=30) as resp:
            data = json.load(resp)["data"]
        models = {m["id"]: list((m.get("architecture") or {}).get("input_modalities") or []) for m in data}
    except (*NETWORK_ERRORS, ValueError, KeyError, TypeError) as e:
        if cached:
            log(f"vision: OpenRouter's model list could not be refreshed ({type(e).__name__}: {e}); "
                f"using the one from {time.strftime('%Y-%m-%d %H:%M', time.localtime(cached.get('at', 0)))}")
            return cached["models"]
        raise VisionError(f"cannot tell which OpenRouter models see images: {MODELS_URL} failed "
                          f"({type(e).__name__}: {e}) and there is no cached list") from None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": time.time(), "models": models}))
    return models


def sees_images(model: str | None) -> bool:
    """Whether `model`, as an instance's config.env names it, accepts images. Raises VisionError when it cannot be
    known (OpenRouter's list unreachable and never cached)."""
    from . import planchannel, selfhosted
    model = str(model or "")
    if planchannel.serves(model):
        return planchannel.sees_images(model)
    if selfhosted.serves(model):
        return False
    if model.startswith("openrouter/"):
        return "image" in _openrouter_modalities().get(model.removeprefix("openrouter/"), [])
    return model.startswith("claude-")


def sees_images_or_no(model: str | None) -> bool:
    """For the run's environment (SHAFT_VISION): unknown counts as no, and is logged — the instance is then told it
    cannot see images, and the proxy refuses any image it sends anyway."""
    try:
        return sees_images(model)
    except VisionError as e:
        log(f"vision: {model}: {e}; treated as not seeing images for this run")
        return False


# -- preparing one image ---------------------------------------------------------------------------------------------
def sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _sips(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/sips", *args], capture_output=True, text=True, timeout=timeout)


def _dimensions(path: str, *, timeout: int = 60) -> tuple[int, int]:
    r = _sips("-g", "pixelWidth", "-g", "pixelHeight", path, timeout=timeout)
    sizes = {}
    for line in r.stdout.splitlines():
        key, _, value = line.strip().partition(":")
        if key in ("pixelWidth", "pixelHeight") and value.strip().isdigit():
            sizes[key] = int(value)
    if r.returncode or not all(sizes.get(key) for key in ("pixelWidth", "pixelHeight")):
        raise VisionError(f"the image could not be read (sips: {(r.stderr or r.stdout).strip()[:200]})")
    return sizes["pixelWidth"], sizes["pixelHeight"]


def _edge(path: str, *, timeout: int = 60) -> int:
    return max(_dimensions(path, timeout=timeout))


ZONE_SCHEMA = {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
               "description": "[x, y, width, height] as fractions of the upright image, from the top left. "
                              "Cut from the original to read small text. Leave a little room around the target."}


def validate_zone(zone):
    """Validate a rectangle in upright image coordinates, before adding any margin."""
    error = "zone must be [x, y, width, height] with four finite numbers"
    try:
        if not isinstance(zone, (list, tuple)) or len(zone) != 4 or not all(
                type(v) in (int, float) and math.isfinite(v) for v in zone):
            raise VisionError(error)
    except OverflowError:
        raise VisionError(error) from None
    x, y, w, h = zone
    if w <= 0 or h <= 0 or x >= 1 or y >= 1 or x + w <= 0 or y + h <= 0:
        raise VisionError("zone must have positive width and height and overlap the image")
    return x, y, w, h


def _chunks(data: bytes, start: int, *, png: bool):
    """Yield each PNG or WebP chunk's type and payload span."""
    while start + 8 <= len(data):
        size = int.from_bytes(data[start:start + 4] if png else data[start + 4:start + 8],
                              "big" if png else "little")
        payload_end = start + 8 + size
        end = payload_end + (4 if png else size % 2)
        if end > len(data):
            break
        yield data[start + 4:start + 8] if png else data[start:start + 4], start + 8, payload_end
        start = end


def _exif_span(data: bytes, media: str) -> tuple[int, int]:
    if media == "image/jpeg":
        i = 2
        while i + 4 <= len(data) and data[i] == 0xff:
            marker = data[i + 1]
            i += 2
            if marker == 0xff:  # marker fill bytes
                i -= 1
                continue
            if marker in (0xda, 0xd9):  # image scan or end
                break
            if marker == 1 or 0xd0 <= marker <= 0xd7:
                continue
            size = int.from_bytes(data[i:i + 2], "big")
            if size < 2 or i + size > len(data):
                break
            if marker == 0xe1 and size >= 8 and data[i + 2:i + 8] == b"Exif\0\0":
                return i + 8, i + size
            i += size
    elif media in ("image/png", "image/webp"):
        png = media == "image/png"
        for kind, a, b in _chunks(data, 8 if png else 12, png=png):
            if kind == (b"eXIf" if png else b"EXIF"):
                return a, b
    return 0, 0


def _neutralize_orientation(data: bytes, media: str) -> tuple[int, bytes]:
    """Return the orientation and the same stored raster with an upright EXIF tag."""
    a, b = _exif_span(data, media)
    start_of_tiff = a + 6 if data.startswith(b"Exif\0\0", a, b) else a
    tiff = memoryview(data)[start_of_tiff:b]
    order = {b"II*\0": "little", b"MM\0*": "big"}.get(bytes(tiff[:4]))
    if order is not None and len(tiff) >= 8:
        start = int.from_bytes(tiff[4:8], order)
        count = int.from_bytes(tiff[start:start + 2], order)
        for i in range(start + 2, min(start + 2 + 12 * count, len(tiff) - 11), 12):
            if (int.from_bytes(tiff[i:i + 2], order) == 274
                    and int.from_bytes(tiff[i + 2:i + 4], order) == 3
                    and int.from_bytes(tiff[i + 4:i + 8], order) == 1):
                value = int.from_bytes(tiff[i + 8:i + 10], order)
                if 2 <= value <= 8:
                    pos = start_of_tiff + i + 8
                    neutral = data[:pos] + (1).to_bytes(2, order) + data[pos + 2:]
                    if media == "image/png":
                        crc = zlib.crc32(neutral[a - 4:b]).to_bytes(4, "big")
                        neutral = neutral[:b] + crc + neutral[b + 4:]
                    return value, neutral
                break
    return 1, data


def _crop_axis(start, end, size: int) -> tuple[int, int]:
    lo = math.floor(max(0, start - 0.03) * size)
    hi = math.ceil(min(1, end + 0.03) * size)
    length = max(hi - lo, min(16, size))
    return min(max(0, lo - (length - (hi - lo)) // 2), size - length), length


def _crop(src: str, data: bytes, media: str, zone, name: str) -> tuple[str, bytes, int]:
    """Crop in stored pixel coordinates, then turn the resulting raster upright."""
    x, y, w, h = zone
    width, height = _dimensions(src)
    if width * height > MAX_CROP_PIXELS:
        raise VisionError(f"{name} has {width * height // 1_000_000} million pixels, too many to cut a zone from "
                          f"(at most {MAX_CROP_PIXELS // 1_000_000} million): look at it whole, or cut it to a file first")
    orientation, neutral = _neutralize_orientation(data, media)
    if orientation != 1:
        # sips preserves EXIF in conversions. Set it to upright before moving the stored pixels ourselves.
        Path(src).write_bytes(neutral)
    swapped = orientation >= 5
    upright_width, upright_height = (height, width) if swapped else (width, height)
    left, cw = _crop_axis(x, x + w, upright_width)
    top, ch = _crop_axis(y, y + h, upright_height)
    right, bottom = left + cw, top + ch
    # Inverse EXIF transform, from upright pixel bounds to the stored crop origin.
    px, py = (
        (left, top), (width - right, top), (width - right, height - bottom), (left, height - bottom),
        (top, left), (top, height - right), (width - bottom, height - right), (width - bottom, left),
    )[orientation - 1]
    upright_size = cw, ch
    if swapped:
        cw, ch = ch, cw

    def step(source: str, stem: str, *args: str, kind: str = "png") -> str:
        out = str(Path(src).with_name(f"{stem}.{kind}"))
        r = _sips(*args, "-s", "format", kind, source, "--out", out)
        if r.returncode or not Path(out).is_file():
            raise VisionError(f"{name} could not be cropped (sips: {(r.stderr or r.stdout).strip()[:200]})")
        return out

    source = src
    if (cw, ch) == (width, height):
        # Also converts the first frame of an animated GIF to a still.
        cropped = step(source, "crop")
    else:
        if px == 0 or py == 0:
            # sips can center or skip a crop with a zero offset. A border makes both offsets explicit.
            # It holds the whole photo, so it is left uncompressed: as a PNG it took seconds on a 48 MP photo.
            source = step(source, "padded", "-p", str(height + 2), str(width + 2), kind="tiff")
            px += 1
            py += 1
        cropped = step(source, "crop", "-c", str(ch), str(cw), "--cropOffset", str(py), str(px))

    if orientation != 1:
        rotation = {3: "180", 5: "90", 6: "90", 7: "90", 8: "270"}.get(orientation)
        flip = {2: "horizontal", 4: "vertical", 5: "horizontal", 7: "vertical"}.get(orientation)
        if rotation:
            cropped = step(cropped, "rotated", "-r", rotation)
        if flip:
            cropped = step(cropped, "flipped", "-f", flip)
    result = Path(cropped).read_bytes()
    actual = int.from_bytes(result[16:20], "big"), int.from_bytes(result[20:24], "big")
    if sniff(result) != "image/png" or actual != upright_size:
        raise VisionError(f"{name} could not be cropped: sips did not return the expected image size")
    return cropped, result, max(upright_size)


def prepare_bytes(data: bytes, name: str = "the image", zone=None) -> tuple[str, bytes]:
    """Return media type and bytes, cropping the original if asked and then applying the size limits."""
    media = sniff(data)
    if media is None:
        raise VisionError(f"{name} is not a JPEG, PNG, GIF or WebP image")
    with tempfile.TemporaryDirectory(prefix="shaft-vision-") as tmp:
        src = os.path.join(tmp, "in" + {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                                        "image/webp": ".webp"}[media])
        Path(src).write_bytes(data)
        if zone is None:
            edge = _edge(src)
        else:
            src, data, edge = _crop(src, data, media, validate_zone(zone), name)
            media = "image/png"
        if edge <= MAX_EDGE and len(data) <= MAX_BYTES:
            return media, data
        out = os.path.join(tmp, "out.jpg")
        limit = MAX_EDGE if zone is None else min(edge, MAX_EDGE)
        r = _sips("-Z", str(limit), "-s", "format", "jpeg", "-s", "formatOptions", "85", src, "--out", out)
        if r.returncode or not Path(out).is_file():
            raise VisionError(f"{name} could not be downscaled (sips: {(r.stderr or r.stdout).strip()[:200]})")
        small = Path(out).read_bytes()
    if len(small) > MAX_BYTES:
        raise VisionError(f"{name} is still {len(small)} bytes after downscaling to {MAX_EDGE} px")
    return "image/jpeg", small


# -- chat attachment previews ---------------------------------------------------------------------------------------
_PREVIEW_TIMEOUT = 5
_PREVIEW_CACHE_BYTES = 16 * 1024 * 1024
_PREVIEW_CACHE_ENTRIES = 64
_preview_cache: OrderedDict[tuple[bytes, int], tuple[str, bytes] | None] = OrderedDict()
_preview_running: dict[tuple[bytes, int], Future[tuple[str, bytes] | None]] = {}
_preview_lock = threading.Lock()
_preview_slots = threading.BoundedSemaphore(2)


def _still_gif(data: bytes) -> bool:
    """Count image blocks without mistaking bytes inside an extension or frame for another frame."""
    i = 13
    if data[10] & 0x80:
        i += 3 << ((data[10] & 7) + 1)
    frames = 0
    while i < len(data):
        block = data[i]
        if block == 0x3b:
            return frames == 1
        if block == 0x2c and i + 10 < len(data):
            frames += 1
            if frames > 1:
                return False
            flags = data[i + 9]
            i += 11  # descriptor and LZW code size
            if flags & 0x80:
                i += 3 << ((flags & 7) + 1)
        elif block == 0x21:
            i += 2  # extension and label
        else:
            return False
        while i < len(data) and data[i]:
            i += data[i] + 1
        i += 1  # sub-block terminator
    return False


def _preview_suffix(data: bytes) -> str | None:
    media = sniff(data)
    if media is not None:
        return {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}[media]
    if data[4:8] == b"ftyp":
        end = min(int.from_bytes(data[:4], "big"), len(data), 64)
        brands = [data[8:12], *(data[i:i+4] for i in range(16, end - 3, 4))]
        if any(brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs")
               for brand in brands):
            return ".heic"
    return None


def _make_attachment_preview(data: bytes, suffix: str, pixels: int) -> tuple[str, bytes] | None:
    if suffix == ".gif" and not _still_gif(data):
        return None
    with _preview_slots, tempfile.TemporaryDirectory(prefix="shaft-preview-") as tmp:
        src = Path(tmp, "in" + suffix)
        src.write_bytes(data)
        if _edge(str(src), timeout=_PREVIEW_TIMEOUT) <= pixels:
            return None
        # sips carries EXIF orientation through the resize. PNG keeps alpha in non-JPEG sources.
        jpeg = suffix == ".jpg"
        out = Path(tmp, "out.jpg" if jpeg else "out.png")
        fmt = ("jpeg", "-s", "formatOptions", "85") if jpeg else ("png",)
        r = _sips("-Z", str(pixels), "-s", "format", *fmt, str(src), "--out", str(out), timeout=_PREVIEW_TIMEOUT)
        if r.returncode:
            raise VisionError("sips could not resize the attachment")
        if out.stat().st_size >= len(data):
            return None
        small = out.read_bytes()
        media = "image/jpeg" if jpeg else "image/png"
        if sniff(small) != media:
            raise VisionError("sips did not return the requested image format")
        return media, small


def attachment_preview(data: bytes, pixels: int) -> tuple[str, bytes] | None:
    """A smaller preview of bytes the attachment reader already cleared, or None to serve those bytes."""
    if len(data) <= 150_000 or (suffix := _preview_suffix(data)) is None:
        return None
    key = hashlib.sha256(data).digest(), pixels
    with _preview_lock:
        if key in _preview_cache:
            _preview_cache.move_to_end(key)
            return _preview_cache[key]
        pending = _preview_running.get(key)
        if pending is None:
            _preview_running[key] = future = Future()
    if pending is not None:
        return pending.result()
    preview = None
    try:
        preview = _make_attachment_preview(data, suffix, pixels)
        with _preview_lock:
            _preview_cache[key] = preview
            size = sum(len(item[1]) for item in _preview_cache.values() if item is not None)
            while len(_preview_cache) > _PREVIEW_CACHE_ENTRIES or size > _PREVIEW_CACHE_BYTES:
                _, oldest = _preview_cache.popitem(last=False)
                if oldest is not None:
                    size -= len(oldest[1])
        return preview
    except (OSError, subprocess.SubprocessError, VisionError):
        return None
    finally:
        # Wake callers sharing this conversion even if sips fails.
        with _preview_lock:
            future.set_result(preview)
            del _preview_running[key]


def data_url(media: str, data: bytes) -> str:
    return f"data:{media};base64,{base64.b64encode(data).decode()}"


def split_data_url(url: str) -> tuple[str, bytes]:
    """(claimed media type, bytes) of a data: URL; anything else is refused."""
    head, comma, payload = str(url or "").partition(",")
    if not (url.startswith("data:") and comma and head.endswith(";base64")):
        raise VisionError("an image must be sent as a base64 data: URL (no links to fetch)")
    try:
        return head[5:-7], base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise VisionError("an image's data: URL is not valid base64") from None


def _parts(body: dict):
    for m in body.get("messages") or []:
        if isinstance(m.get("content"), list):
            for part in m["content"]:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    yield m, part


def count(body: dict) -> int:
    return sum(1 for _ in _parts(body))


def prepare(body: dict, model: str | None = None) -> dict:
    """The request with every image checked and prepared, or VisionError. A request without images is returned as
    it is (and costs nothing here)."""
    images = list(_parts(body))
    if not images:
        return body
    model = model or body.get("model")
    if images and not sees_images(model):
        raise VisionError(f"model {model!r} cannot see images; this request carries {len(images)} "
                          "(describe_image can tell you what is in one)")
    if len(images) > MAX_IMAGES:
        raise VisionError(f"{len(images)} images in one call; at most {MAX_IMAGES} (SHAFT_MAX_IMAGES)")
    for n, (_, part) in enumerate(images, 1):
        url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else None
        _, raw = split_data_url(url or "")
        media, data = prepare_bytes(raw, f"image {n}", part.pop("shaft_zone", None))
        part["image_url"] = {**part["image_url"], "url": data_url(media, data)}
    return body


def without_images(content):
    """`content` with each image part replaced by a short text, for anything that is stored or logged."""
    if not isinstance(content, list):
        return content
    return "".join(p.get("text", "") if p.get("type") == "text" else "[image]" for p in content
                   if isinstance(p, dict))

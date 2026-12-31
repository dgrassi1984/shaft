"""Remove GPS metadata in place within a copy of a photo's bytes."""
from __future__ import annotations

import re
import struct
import zlib
from xml.parsers import expat

from . import vision

_EXIF = b"Exif\0\0"
_XMP = b"http://ns.adobe.com/xap/1.0/\0"
_XMP_MORE = b"http://ns.adobe.com/xmp/extension/\0"
_HEIF_BRANDS = {b"avif", b"avis", b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_TIFF_TYPES = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8, 4)


def _require(condition):
    if not condition:
        raise ValueError("invalid photo metadata")


def _tiff(data, out, start, end):
    if data.startswith(_EXIF, start, end):
        start += len(_EXIF)
    order = {b"II": "<", b"MM": ">"}.get(data[start:start + 2])
    _require(order is not None and start + 8 <= end)

    def number(code, at):
        return struct.unpack_from(order + code, data, at)[0]

    def directory(offset):
        at = start + offset
        _require(offset >= 8 and at + 2 <= end)
        count = number("H", at)
        entries_end = at + 2 + 12 * count
        _require(entries_end + 4 <= end)
        return at, entries_end

    head, tail = directory(number("I", start + 4))
    write = head + 2
    seen = set()
    bad = False
    for at in range(write, tail, 12):
        if number("H", at) != 0x8825:
            out[write:write + 12] = data[at:at + 12]
            write += 12
            continue
        try:
            _require(number("H", at + 2) in (4, 13) and number("I", at + 4) == 1)
            offset = number("I", at + 8)
            if offset in seen:
                continue
            seen.add(offset)
            gps, gps_tail = directory(offset)
            _require(gps_tail + 4 <= head or tail + 4 <= gps)
            for entry in range(gps + 2, gps_tail, 12):
                kind = number("H", entry + 2)
                if not 0 < kind < len(_TIFF_TYPES):
                    bad = True
                    continue
                size = _TIFF_TYPES[kind] * number("I", entry + 4)
                if size > 4:
                    value = start + number("I", entry + 8)
                    value_end = value + size
                    if (start + 8 <= value and value_end <= end
                            and (value_end <= head or tail + 4 <= value)
                            and (value_end <= gps or gps_tail + 4 <= value)):
                        out[value:value_end] = b"\0" * size
                    else:
                        bad = True
            bad |= number("I", gps_tail) != 0
            out[gps:gps_tail + 4] = b"\0" * (gps_tail + 4 - gps)
        except ValueError:
            bad = True
    if write != tail:
        # Keep the other tags ordered and move IFD0's next-IFD link with them.
        struct.pack_into(order + "H", out, head, (write - head - 2) // 12)
        out[write:write + 4] = data[tail:tail + 4]
        out[write + 4:tail + 4] = b"\0" * (tail - write)
    _require(not bad)


_XML_TAG = re.compile(rb"""(?:[^<>'"]|"[^"]*"|'[^']*')*>""")
_XML_ATTR = re.compile(rb"""([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def _is_gps(name):
    """A drone writes drone-dji:GpsLatitude, and a file may give the Exif namespace any prefix."""
    return name.rpartition(":")[2].lower().startswith("gps")


def _xml(data, out, start, end):
    packet = data[start:end]
    encoding = "utf-8"
    syntax = packet
    space = b" "
    if packet.startswith((b"\xff\xfe", b"<\0", b"\xfe\xff", b"\0<")):
        little = packet.startswith((b"\xff\xfe", b"<\0"))
        encoding = "UTF-16LE" if little else "UTF-16BE"
        low = 0 if little else 1
        # Index the XML punctuation by code unit, even if a value contains non-ASCII text.
        syntax = bytes(lo if not hi else 128 for lo, hi in zip(packet[low::2], packet[1 - low::2]))
        space = " ".encode(encoding)
    unit = len(space)
    parser = expat.ParserCreate(encoding)
    elements = []
    gps_start = None

    def blank(first, last):
        out[start + first * unit:start + last * unit] = space * (last - first)

    def opening(name, _attrs):
        nonlocal gps_start
        index = parser.CurrentByteIndex // unit
        tag = _XML_TAG.match(syntax, index + 1)
        _require(tag is not None)
        attrs = index + 1 + len(name.encode(encoding)) // unit
        for attr in _XML_ATTR.finditer(syntax, attrs, tag.end()):
            if _is_gps(attr[1].decode("latin-1")):
                value = 2 if attr[2] is not None else 3
                blank(*attr.span(value))
        is_gps = gps_start is None and _is_gps(name) and syntax[tag.end() - 2] != ord("/")
        elements.append(is_gps)
        if is_gps:
            gps_start = tag.end()

    def closing(_name):
        nonlocal gps_start
        if elements.pop():
            blank(gps_start, parser.CurrentByteIndex // unit)
            gps_start = None

    def doctype(*_):
        raise ValueError("unexpected XMP doctype")

    # Refuse DTDs before entity expansion.
    parser.StartElementHandler = opening
    parser.EndElementHandler = closing
    parser.StartDoctypeDeclHandler = doctype
    parser.Parse(packet, True)


# Within a scan, FF00 is a stuffed FF and restart markers have no payload.
_SCAN_MARKER = re.compile(rb"\xff[^\xff\x00\x01\xd0-\xd7]")


def _jpeg(photo):
    data = photo.data
    image = 0
    while image >= 0:
        at = image + 2
        scan = False
        header = True
        while at < len(data):
            if scan:
                marker = _SCAN_MARKER.search(data, at)
                _require(marker is not None)
                at = marker.end() - 2
                scan = False
            _require(data[at] == 0xff)
            while at < len(data) and data[at] == 0xff:
                at += 1
            _require(at < len(data))
            kind = data[at]
            at += 1
            if kind == 0xd9:
                break
            if kind == 0x01:
                continue
            _require(0xc0 <= kind <= 0xfe and kind != 0xd8 and at + 2 <= len(data))
            size = int.from_bytes(data[at:at + 2], "big")
            end = at + size
            _require(size >= 2 and end <= len(data))
            if header and kind == 0xe1:
                if data.startswith(_EXIF, at + 2, end):
                    photo.packet(_tiff, at + 2, end)
                elif data.startswith(_XMP, at + 2, end):
                    photo.packet(_xml, at + 2 + len(_XMP), end)
                elif data.startswith(_XMP_MORE, at + 2, end):
                    # One slice of a longer packet, so it cannot be parsed alone: a slice that names GPS goes whole.
                    start = at + 2 + len(_XMP_MORE)
                    if b"gps" in data[start:end].lower():
                        photo.out[start:end] = b" " * (end - start)
            scan = kind == 0xda
            if scan:
                header = False
            at = end
        else:
            raise ValueError("JPEG has no EOI")
        image = data.find(b"\xff\xd8\xff", at)


def _png(photo):
    data = photo.data
    at = 8
    while at + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        start = at + 8
        end = start + size
        _require(end + 4 <= len(data))
        if kind == b"eXIf":
            photo.packet(_tiff, start, end)
        elif kind == b"iTXt" and data.startswith(b"XML:com.adobe.xmp\0", start, end):
            flag = start + len(b"XML:com.adobe.xmp\0")
            if flag + 2 > end or data[flag:flag + 2] not in (b"\0\0", b"\1\0"):
                photo.bad = True
            elif data[flag]:
                photo.bad = True   # compressed: not read
            else:
                language = data.find(b"\0", flag + 2, end)
                translated = data.find(b"\0", language + 1, end) if language >= 0 else -1
                if translated == -1:
                    photo.bad = True
                else:
                    photo.packet(_xml, translated + 1, end)
        if kind in (b"eXIf", b"iTXt") and photo.out[start:end] != data[start:end]:
            struct.pack_into(">I", photo.out, end, zlib.crc32(memoryview(photo.out)[at + 4:end]))
        if kind == b"IEND":
            return
        at = end + 4
    raise ValueError("PNG has no IEND")


def _webp(photo):
    data = photo.data
    end = int.from_bytes(data[4:8], "little") + 8
    photo.bad = end > len(data)
    end = min(end, len(data))
    at = 12
    while at + 8 <= end:
        kind, size = struct.unpack_from("<4sI", data, at)
        start = at + 8
        stop = start + size
        _require(stop <= end)
        if kind == b"EXIF":
            photo.packet(_tiff, start, stop)
        elif kind == b"XMP ":
            photo.packet(_xml, start, stop)
        at = stop + (size & 1)
    _require(at == end)


def _boxes(data, at, end):
    while at < end:
        _require(at + 8 <= end)
        size, kind = struct.unpack_from(">I4s", data, at)
        head = at + 8
        if size == 1:
            _require(head + 8 <= end)
            size = int.from_bytes(data[head:head + 8], "big")
            head += 8
        elif size == 0:
            size = end - at
        stop = at + size
        _require(head <= stop <= end)
        yield kind, head, stop
        at = stop


def _heif_brand(data):
    if data[4:8] != b"ftyp":
        return False
    # ftyp's major brand and compatible brands, with a minor version between them.
    size = int.from_bytes(data[:4], "big")
    head = 16 if size == 1 else 8
    if size == 1:
        size = int.from_bytes(data[8:16], "big")
    end = min(size or len(data), len(data))
    return (data[head:head + 4] in _HEIF_BRANDS
            or any(data[at:at + 4] in _HEIF_BRANDS for at in range(head + 8, end - 3, 4)))


def _heif_types(data, start, end):
    _require(start + 4 <= end and data[start] in (0, 1))
    start += 6 if data[start] == 0 else 8  # FullBox header and item count
    _require(start <= end)
    for kind, at, stop in _boxes(data, start, end):
        _require(kind == b"infe" and at + 4 <= stop)
        version = data[at]
        if version in (2, 3):
            width = 2 if version == 2 else 4
            entry = at + 4 + width + 2
            _require(entry + 4 <= stop)
            item = int.from_bytes(data[at + 4:at + 4 + width], "big")
            kind = data[entry:entry + 4]
            if kind == b"Exif":
                yield item, _tiff
            elif kind == b"mime":
                fields = data[entry + 4:stop].split(b"\0", 3)
                _require(len(fields) >= 3)
                if fields[1] in (b"application/rdf+xml", b"application/xml", b"text/xml"):
                    _require(not fields[2])
                    yield item, _xml


def _heif_items(data, start, end, wanted, mdat, idat):
    at = start

    def read(width):
        nonlocal at
        _require(at + width <= end)
        value = int.from_bytes(data[at:at + width], "big")
        at += width
        return value

    version = read(1)
    _require(version in (0, 1, 2))
    read(3)
    widths = read(2)
    offset_width, length_width, base_width, index_width = ((widths >> bit) & 15 for bit in (12, 8, 4, 0))
    _require(max(offset_width, length_width, base_width, index_width) <= 8)
    for _ in range(read(4 if version == 2 else 2)):
        item = read(4 if version == 2 else 2)
        method = read(2) & 15 if version else 0
        reference = read(2)
        base = read(base_width)
        count = read(2)
        extent_width = (index_width if version else 0) + offset_width + length_width
        _require(at + count * extent_width <= end)
        if item not in wanted:
            at += count * extent_width
            continue
        extents = []
        total = 0
        for extent in range(count):
            if version:
                read(index_width)
            offset, length = base + read(offset_width), read(length_width)
            ranges = mdat if method == 0 else idat
            if method == 1 and idat:
                offset += idat[0][0]
            stop = offset + length
            if not length:
                stop = next((hi for lo, hi in ranges if lo <= offset < hi), offset)
            total += stop - offset
            if (reference or method not in (0, 1) or total > len(data)
                    or not any(lo <= offset < stop <= hi for lo, hi in ranges)):
                extents = []
                at += (count - extent - 1) * extent_width
                break
            extents.append((offset, stop))
        yield item, extents


def _heif(photo):
    data = photo.data
    boxes = []
    try:
        boxes.extend(_boxes(data, 0, len(data)))
    except ValueError:
        photo.bad = True
    mdat = [(lo, hi) for kind, lo, hi in boxes if kind == b"mdat"]
    for kind, start, end in boxes:
        if kind != b"meta":
            continue
        children = {kind: (lo, hi) for kind, lo, hi in _boxes(data, start + 4, end)}
        if b"iinf" not in children:
            continue
        wanted = {}
        try:
            wanted.update(_heif_types(data, *children[b"iinf"]))
        except ValueError:
            photo.bad = True
        if not wanted:
            continue
        _require(b"iloc" in children)
        idat = [children[b"idat"]] if b"idat" in children else []
        for item, extents in _heif_items(data, *children[b"iloc"], wanted, mdat, idat):
            parser = wanted.pop(item)
            if not extents:
                photo.bad = True
                continue
            payload = b"".join(data[lo:hi] for lo, hi in extents)
            result = bytearray(payload)
            try:
                offset = 0
                if parser is _tiff:
                    _require(len(payload) >= 4)
                    offset = 4 + int.from_bytes(payload[:4], "big")
                parser(payload, result, offset, len(payload))
            except (ValueError, expat.ExpatError):
                photo.bad = True
            at = 0
            for lo, hi in extents:
                photo.out[lo:hi] = result[at:at + hi - lo]
                at += hi - lo
        photo.bad |= bool(wanted)

    # Recover an Exif block in an unboxed tail of a damaged file.
    if photo.bad and boxes and not any(kind == b"meta" for kind, _, _ in boxes):
        at = data.find(_EXIF, boxes[-1][2])
        if at >= 0:
            photo.packet(_tiff, at, len(data))


class _Photo:
    def __init__(self, data):
        self.data = data
        self.out = bytearray(data)
        self.bad = False

    def packet(self, parser, start, end):
        try:
            parser(self.data, self.out, start, end)
        except (ValueError, expat.ExpatError):
            self.bad = True


def _scrub(data: bytes) -> tuple[bytes, bool]:
    """Return the scrubbed bytes and whether any recognized metadata was unreadable."""
    parser = {"image/jpeg": _jpeg, "image/png": _png, "image/webp": _webp}.get(vision.sniff(data))
    if parser is None:
        if not _heif_brand(data):
            return data, False
        parser = _heif
    photo = _Photo(data)
    try:
        parser(photo)
    except (ValueError, expat.ExpatError):
        photo.bad = True
    return bytes(photo.out), photo.bad


def without_location(data: bytes) -> bytes:
    """Blank GPS metadata where readable, preserving the original file length."""
    return _scrub(data)[0]

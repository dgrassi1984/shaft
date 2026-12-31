"""Remove location metadata in place within a copy of a photo's bytes."""
from __future__ import annotations

import re
import struct
import zlib
from bisect import bisect_right
from xml.parsers import expat

from . import core, vision

_EXIF = b"Exif\0\0"
_XMP = b"http://ns.adobe.com/xap/1.0/\0"
_XMP_MORE = b"http://ns.adobe.com/xmp/extension/\0"
_HEIF_BRANDS = {b"avif", b"avis", b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_TIFF_TYPES = (0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8, 4)
_TIFF = (b"II*\0", b"MM\0*")
_BIG_TIFF = (b"II+\0", b"MM\0+")
_PACKET_ERRORS = (ValueError, expat.ExpatError, zlib.error)


def _merged(ranges):
    merged = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def _require(condition):
    if not condition:
        raise ValueError("invalid photo metadata")


class _Budget:
    def __init__(self):
        # Bound Python-level parsing as well as native decompression and byte processing.
        self.steps = 128 * 1024
        self.metadata = 16 * 1024 * 1024
        self.inflate = 16 * 1024 * 1024
        self.deflate_search = 64 * 1024

    def step(self, count=1):
        self.steps -= count
        _require(self.steps >= 0)

    def packet(self, size):
        self.metadata -= size
        _require(self.metadata >= 0)


_TIFF_METADATA = {700, 33723, 34377}
_TIFF_STORAGE = {273, 279, 324, 325, 330, 513, 514, 519, 520, 521}


def _overlaps(ranges, lo, hi):
    index = bisect_right(ranges, (lo, hi)) - 1
    return ((index >= 0 and lo < ranges[index][1])
            or (index + 1 < len(ranges) and ranges[index + 1][0] < hi))


def _tiff(data, out, start, end, budget, depth=0):
    _require(depth <= 8)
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
        budget.step(count + 1)
        return at, entries_end

    def field(at):
        kind = number("H", at + 2)
        _require(0 < kind < len(_TIFF_TYPES))
        size = _TIFF_TYPES[kind] * number("I", at + 4)
        value = at + 8 if size <= 4 else start + number("I", at + 8)
        _require(start + 8 <= value and value + size <= end)
        return value, value + size

    def values(at):
        lo, hi = field(at)
        code = {3: "H", 4: "I", 13: "I"}.get(number("H", at + 2))
        _require(code is not None)
        budget.step(number("I", at + 4))
        return (value for (value,) in struct.iter_unpack(order + code, memoryview(data)[lo:hi]))

    _require(number("H", start + 2) == 42)
    pending = [number("I", start + 4)]
    embedded = start > 0 or end < len(data)   # in a photo of another format, not a TIFF file with its own pixels
    directories = {}
    protected = []
    targets = []
    bad = False

    def discover(offset):
        head, tail = directory(offset)
        directories[offset] = (head, tail + 4)
        pending.append(number("I", tail))
        storage = {}
        has_location = False
        for entry in range(head + 2, tail, 12):
            tag = number("H", entry)
            if tag == 0x8825 or tag in _TIFF_METADATA:
                has_location = True
                continue
            if tag in _TIFF_STORAGE:
                _require(tag not in storage)
                storage[tag] = entry
            try:
                lo, hi = field(entry)
            except ValueError:
                _require(tag not in _TIFF_STORAGE)
                continue   # an unreadable tag of another kind must not keep the location in
            if hi - lo > 4:
                protected.append((lo, hi))
        if has_location:
            targets.append((head, tail))
        if 330 in storage:
            pending.extend(values(storage[330]))
        for offsets, sizes in ((273, 279), (324, 325), (513, 514)):
            if offsets in storage or sizes in storage:
                _require(offsets in storage and sizes in storage)
                for value, size in zip(values(storage[offsets]), values(storage[sizes]), strict=True):
                    _require(value + size <= end - start)
                    if size:
                        protected.append((start + value, start + value + size))
        # Old-style JPEG tables contain data referenced by offset.
        for tag, size in ((519, 64), (520, 272), (521, 272)):
            if tag in storage:
                for value in values(storage[tag]):
                    _require(start + value < end)
                    protected.append((start + value, min(start + value + size, end)))

    # Discover every image directory and protected range before following any GPS pointers.
    while pending:
        offset = pending.pop()
        if offset == 0 or offset in directories:
            continue
        try:
            discover(offset)
        except ValueError:
            # In a TIFF file the pixels sit beside the metadata, so every range must be known before anything is erased.
            # In a photo's Exif only the small preview does: clean what can be read.
            _require(embedded)
            bad = True

    image_ranges = sorted(directories.values())
    protected = _merged(protected)
    seen = set()
    erase = []
    metadata = []
    protected_data = _merged(protected + image_ranges)
    if embedded:
        # A broken preview link can claim the location's own bytes, so only the main directory is kept from the erasing,
        # and a directory that runs into it is left alone.
        main = next(iter(directories.values()), (0, 0))
        protected = []
        protected_data = [main]
        bad |= any(lo < main[1] and main[0] < hi for lo, hi in directories.values() if (lo, hi) != main)
        targets = [(head, tail) for head, tail in targets
                   if (head, tail + 4) == main or tail + 4 <= main[0] or main[1] <= head]
    else:
        _require(all(left[1] <= right[0] for left, right in zip(image_ranges, image_ranges[1:])))
    for head, tail in targets:
        if _overlaps(protected, head, tail + 4):
            bad = True
            continue
        write = head + 2
        for at in range(write, tail, 12):
            tag = number("H", at)
            if tag != 0x8825:
                if tag in _TIFF_METADATA:
                    metadata.append((tag, at, write))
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
                _require(not _overlaps(protected_data, gps, gps_tail + 4))
                for entry in range(gps + 2, gps_tail, 12):
                    try:
                        lo, hi = field(entry)
                        if hi - lo > 4:
                            _require(not _overlaps(protected_data, lo, hi)
                                     and (hi <= gps or gps_tail + 4 <= lo))
                            erase.append((lo, hi))
                    except ValueError:
                        bad = True
                bad |= number("I", gps_tail) != 0
                erase.append((gps, gps_tail + 4))
            except ValueError:
                bad = True
        if write != tail:
            # Keep the other tags ordered and move the next-IFD link with them.
            struct.pack_into(order + "H", out, head, (write - head - 2) // 12)
            out[write:write + 4] = data[tail:tail + 4]
            out[write + 4:tail + 4] = b"\0" * (tail - write)
    for lo, hi in _merged(erase):
        if hi - lo > budget.metadata:
            bad = True
            break
        budget.packet(hi - lo)
        out[lo:hi] = b"\0" * (hi - lo)

    for tag, at, target in metadata:
        try:
            lo, hi = field(at)
            if hi - lo <= 4:
                payload = data[lo:hi]
                result = bytearray(payload)
                scrub = {700: _xml, 33723: _iptc, 34377: _photoshop}[tag]
                scrub(payload, result, 0, len(payload), budget)
                out[target + 8:target + 8 + len(result)] = result
            else:
                _require(not _overlaps(protected_data, lo, hi))
                if tag == 700:
                    _xml(data, out, lo, hi, budget)
                elif tag == 33723:
                    _tiff_iptc(data, out, lo, hi, order, number("H", at + 2), budget)
                else:
                    _photoshop(data, out, lo, hi, budget, depth)
        except _PACKET_ERRORS:
            bad = True
    _require(not bad)


_IPTC_LOCATION = {26, 27, 90, 92, 95, 100, 101}


def _iptc(data, out, start, end, budget, padded=False):
    budget.packet(end - start)
    at = start
    while at < end:
        budget.step()
        if padded and end - at <= 3 and not any(data[at:end]):
            return
        _require(at + 5 <= end and data[at] == 0x1c)
        record, dataset, size = struct.unpack_from(">BBH", data, at + 1)
        at += 5
        if size & 0x8000:
            width = size & 0x7fff
            _require(1 <= width <= 4 and at + width <= end)
            size = int.from_bytes(data[at:at + width], "big")
            at += width
        stop = at + size
        _require(stop <= end)
        if record == 2 and dataset in _IPTC_LOCATION:
            out[at:stop] = b" " * size
        at = stop


def _tiff_iptc(data, out, lo, hi, order, kind, budget):
    if kind != 4:
        _iptc(data, out, lo, hi, budget)
        return
    budget.packet(hi - lo)
    # TIFF LONG can store the IIM stream in word order with up to three pad bytes.
    swapped = order == "<" and data[lo] != 0x1c
    payload = data[lo:hi]
    if swapped:
        payload = bytearray(payload)
        payload[0::4], payload[1::4], payload[2::4], payload[3::4] = (
            payload[3::4], payload[2::4], payload[1::4], payload[0::4])
    result = bytearray(payload)
    try:
        # A dataset may itself end in NUL, so recognize padding only at a dataset boundary.
        _iptc(payload, result, 0, len(payload), budget, padded=True)
    finally:
        if swapped:
            result[0::4], result[1::4], result[2::4], result[3::4] = (
                result[3::4], result[2::4], result[1::4], result[0::4])
        out[lo:hi] = result


_XML_TAG = re.compile(rb"""(?:[^<>'"]++|"[^"]*"|'[^']*')*>""")
_XML_ATTR = re.compile(rb"""([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_PLACES = {
    "city", "state", "country", "location", "countrycode", "locationshown",
    "locationcreated", "sublocation", "provincestate", "countryname",
    "worldregion", "locationname", "locationid",
}


def _is_location(name):
    name = name.lower()
    if name == "xmlns" or name.startswith("xmlns:"):
        return False
    local = name.rpartition(":")[2]
    return (local.startswith("gps") or local.endswith(("latitude", "longitude", "longtitude"))
            or local in _PLACES)


def _xml(data, out, start, end, budget):
    budget.packet(end - start)
    packet = data[start:end]
    encoding = "utf-8"
    syntax = packet
    space = b" "
    if packet.startswith((b"\xff\xfe", b"<\0", b"\xfe\xff", b"\0<")):
        little = packet.startswith((b"\xff\xfe", b"<\0"))
        encoding = "UTF-16LE" if little else "UTF-16BE"
        low = 0 if little else 1
        budget.packet(end - start)
        # Index the XML punctuation by code unit, even if a value contains non-ASCII text.
        syntax = bytes(lo if not hi else 128 for lo, hi in zip(packet[low::2], packet[1 - low::2]))
        space = " ".encode(encoding)
    unit = len(space)
    if unit == 1 or len(packet) % 2 == 0 or packet.endswith(b"\0"):
        packet = packet[:len(syntax.rstrip(b"\0 \t\r\n")) * unit]
    parser = expat.ParserCreate(encoding)
    depth = 0
    location = None

    def blank(first, last):
        out[start + first * unit:start + last * unit] = space * (last - first)

    def opening(name, attrs):
        nonlocal depth, location
        budget.step(1 + len(attrs))
        depth += 1
        if location is not None:
            return
        names_location = _is_location(name)
        if not names_location and not any(map(_is_location, attrs)):
            return
        index = parser.CurrentByteIndex // unit
        tag = _XML_TAG.match(syntax, index + 1)
        _require(tag is not None)
        first_attr = index + 1 + len(name.encode(encoding)) // unit
        for attr in _XML_ATTR.finditer(syntax, first_attr, tag.end()):
            if _is_location(attr[1].decode("latin-1")):
                value = 2 if attr[2] is not None else 3
                blank(*attr.span(value))
        if names_location and syntax[tag.end() - 2] != ord("/"):
            location = (depth, tag.end())

    def closing(_name):
        nonlocal depth, location
        if location is not None and location[0] == depth:
            blank(location[1], parser.CurrentByteIndex // unit)
            location = None
        depth -= 1

    def doctype(*_):
        raise ValueError("unexpected XMP doctype")

    # Refuse DTDs before entity expansion.
    parser.StartElementHandler = opening
    parser.EndElementHandler = closing
    parser.StartDoctypeDeclHandler = doctype
    parser.Parse(packet, True)


def _photoshop(data, out, at, end, budget, depth=0):
    bad = False
    while at < end:
        budget.step()
        _require(at + 7 <= end and data.startswith(b"8BIM", at))
        resource = struct.unpack_from(">H", data, at + 4)[0]
        name_size = data[at + 6] + 1
        at += 6 + name_size + (name_size & 1)
        _require(at + 4 <= end)
        size = struct.unpack_from(">I", data, at)[0]
        start, stop = at + 4, at + 4 + size
        at = stop + (size & 1)
        _require(at <= end)
        parser = {0x0404: _iptc, 0x0422: _tiff, 0x0424: _xml}.get(resource)
        if parser is not None:
            try:
                if parser is _tiff:
                    parser(data, out, start, stop, budget, depth + 1)
                else:
                    parser(data, out, start, stop, budget)
            except _PACKET_ERRORS:
                bad = True
    _require(not bad)


_XMP_TOKEN = re.compile(rb"""<!--|<!\[CDATA\[|<\?|</?|[=>/"']|[^\s<>=/"']+""")
_XMP_END = {b"<!--": b"-->", b"<![CDATA[": b"]]>", b"<?": b"?>", b'"': b'"', b"'": b"'"}


def _names_location(packet, budget):
    # Extended XMP slices may form an XML fragment. Read names without searching values.
    budget.packet(len(packet))
    at = 0
    in_tag = False
    previous = b""
    while token := _XMP_TOKEN.search(packet, at):
        budget.step()
        word = token[0]
        at = token.end()
        if word in _XMP_END and (in_tag or word.startswith(b"<")):
            marker = _XMP_END[word]
            stop = packet.find(marker, at)
            if stop < 0:
                return False
            at = stop + len(marker)
            word = b""
        elif ((previous in (b"<", b"</") and _is_location(word.decode("latin-1")))
              or (in_tag and word == b"=" and _is_location(previous.decode("latin-1")))):
            return True
        if word in (b"<", b"</", b">"):
            in_tag = word != b">"
        previous = word
    return False


def _extended_xmp(photo, groups):
    for slices in groups.values():
        slices.sort()
        expected = 0
        total = slices[0][3]
        parts = []
        for offset, lo, hi, size in slices:
            if offset != expected or size != total:
                photo.bad = True
                parts.append(b">")
            parts.append(memoryview(photo.data)[lo:hi])
            expected = offset + hi - lo
        photo.bad |= expected != total
        if _names_location(b"".join(parts), photo.budget):
            for _, lo, hi, _ in slices:
                photo.out[lo:hi] = b" " * (hi - lo)


# Within a scan, FF00 is a stuffed FF and restart markers have no payload.
_JPEG_FILL = re.compile(rb"\xff++")
_SCAN_MARKER = re.compile(rb"\xff[^\xff\x00\x01\xd0-\xd7]")


def _jpeg(photo):
    data = photo.data
    video = data.find(b"ftyp")
    image = 0
    while image >= 0:
        at = image + 2
        scan = False
        header = True
        extended = {}
        while at < len(data):
            photo.budget.step()
            if scan:
                marker = _SCAN_MARKER.search(data, at)
                _require(marker is not None)
                at = marker.end() - 2
                scan = False
            _require(data[at] == 0xff)
            if data[at:at + 2] == b"\xff\xff":
                at = _JPEG_FILL.match(data, at).end() - 1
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
                    start = at + 2 + len(_XMP_MORE)
                    if start + 40 <= end:
                        guid, total, offset = struct.unpack_from(">32sII", data, start)
                        if offset <= total and end - start - 40 <= total - offset:
                            extended.setdefault(guid, []).append((offset, start + 40, end, total))
                        else:
                            photo.bad = True
                            if _names_location(data[start + 40:end], photo.budget):
                                photo.out[start:end] = b" " * (end - start)
                    else:
                        photo.bad = True
            elif header and kind == 0xed and data.startswith(b"Photoshop 3.0\0", at + 2, end):
                try:
                    _photoshop(data, photo.out, at + 2 + len(b"Photoshop 3.0\0"), end, photo.budget)
                except ValueError:
                    photo.bad = True
            scan = kind == 0xda
            if scan:
                header = False
            at = end
        else:
            raise ValueError("JPEG has no EOI")
        _extended_xmp(photo, extended)
        image = data.find(b"\xff\xd8\xff", at)
        # An Android motion photo ends with an MP4, on some phones after a marker of the maker's own.
        if 0 <= video < at + 4:
            video = data.find(b"ftyp", at + 4)
        if video >= 0 and (image < 0 or video < image):
            _motion(photo, video - 4)
            return


_PNG_XMP = b"XML:com.adobe.xmp"
_RAW_PROFILE = b"Raw profile type "
_HEX = re.compile(rb"[0-9a-fA-F]+")
_MAX_INFLATED = 4 * 1024 * 1024


def _raw_profile(data, out, start, end, profile, budget, keep_orientation=False):
    budget.packet(end - start)
    _require(data.startswith(b"\n", start, end))
    name_end = data.find(b"\n", start + 1, end)
    size_end = data.find(b"\n", name_end + 1, end) if name_end >= 0 else -1
    _require(size_end >= 0)
    size = data[name_end + 1:size_end].strip()
    _require(0 < len(size) <= 10 and size.isdigit())
    hex_start = size_end + 1
    original = data[hex_start:end].translate(None, b" \t\n\r\v\f")
    payload = bytes.fromhex(original.decode("ascii"))
    _require(len(original) == 2 * len(payload) and len(payload) == int(size))
    result = bytearray(payload)
    exif = False
    try:
        if profile == b"iptc":
            _iptc(payload, result, 0, len(payload), budget)
        elif profile == b"xmp" or (profile == b"app1" and payload.startswith(
                (b"<", b"\0<", b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"))):
            _xml(payload, result, 0, len(payload), budget)
        elif payload.startswith(_XMP):
            _xml(payload, result, len(_XMP), len(payload), budget)
        elif profile == b"exif" or payload.startswith((_EXIF,) + _TIFF + _BIG_TIFF):
            exif = True
            _tiff(payload, result, 0, len(payload), budget)
    finally:
        if result != payload:
            before, after = original.lower(), result.hex().encode()
            at = 0
            for match in _HEX.finditer(data, hex_start, end):
                budget.step()
                stop = at + match.end() - match.start()
                previous, clean = before[at:stop], after[at:stop]
                if previous != clean:
                    old = match[0]
                    if old != previous:
                        clean = bytes(value if lower == new else new
                                      for value, lower, new in zip(old, previous, clean))
                    out[match.start():match.end()] = clean
                at = stop
    if exif and keep_orientation and result != payload:
        return _orientation_tiff(payload)


def _orientation_tiff(payload):
    start = len(_EXIF) if payload.startswith(_EXIF) else 0
    order = "<" if payload[start:start + 2] == b"II" else ">"
    head = start + struct.unpack_from(order + "I", payload, start + 4)[0]
    count = struct.unpack_from(order + "H", payload, head)[0]
    for at in range(head + 2, head + 2 + 12 * count, 12):
        if struct.unpack_from(order + "HHI", payload, at) == (0x112, 3, 1):
            value = struct.unpack_from(order + "H", payload, at + 8)[0]
            if 1 <= value <= 8:
                return payload[start:start + 4] + struct.pack(order + "IHHHIHHI", 8, 1, 0x112, 3, 1, value, 0, 0)


_EMPTY_STORED = b"\x00\x00\x00\xff\xff"


def _fixed_empty(count):
    # A non-final fixed block with only its end-of-block symbol is ten bits.
    return sum(2 << (10 * i) for i in range(count))


def _pad_deflate(stream, size, budget, payload):
    gap = size - len(stream)
    if gap <= 0:
        return stream if gap == 0 else None
    # End the prefix at a byte boundary before the original DEFLATE blocks.
    # An empty stored block aligns the preceding empty fixed blocks.
    fixed = {0: 0, 1: 1, 2: 2, 4: 3}.get(gap % 5)
    if fixed is not None:
        head = (10 * fixed + 10) // 8
        used = head + 4
        if gap >= used:
            prefix = _fixed_empty(fixed).to_bytes(head, "little") + _EMPTY_STORED[1:]
            return stream[:2] + prefix + _EMPTY_STORED * ((gap - used) // 5) + stream[2:]
    if gap >= 13 and gap % 5 == 3:
        # Six and seven bytes of padding cover this last residue.
        prefix = (_fixed_empty(1).to_bytes(2, "little") + _EMPTY_STORED[1:]
                  + _fixed_empty(2).to_bytes(3, "little") + _EMPTY_STORED[1:])
        return stream[:2] + prefix + _EMPTY_STORED * ((gap - 13) // 5) + stream[2:]

    stored, remainder = divmod(gap, 5)
    payload_size = len(payload)
    for count in range(1, 4):
        shift = count * 10
        if not shift // 8 <= remainder <= (shift + 7) // 8:
            continue
        if budget.inflate < payload_size:
            return None
        raw = stream[2:-4]
        bits = (int.from_bytes(raw, "little") << shift) | _fixed_empty(count)
        width = len(raw) + remainder
        if bits.bit_length() > width * 8:
            continue
        candidate = stream[:2] + _EMPTY_STORED * stored + bits.to_bytes(width, "little") + stream[-4:]
        # Shifting may expose or consume the original final block's alignment bits.
        # Check that the existing Adler-32 immediately follows the padded stream.
        decoder = zlib.decompressobj()
        budget.inflate -= payload_size
        try:
            restored = decoder.decompress(candidate, payload_size + 1)
        except zlib.error:
            continue
        if decoder.eof and not decoder.unused_data and restored == payload:
            return candidate


def _png_deflate(payload, size, budget):
    if len(payload) <= budget.deflate_search:
        budget.deflate_search -= len(payload)
        stream = _pad_deflate(zlib.compress(payload, 9), size, budget, payload)
        if stream is not None:
            return stream
    # These level-9 strategies avoid the expensive match search on large inputs.
    for strategy in (zlib.Z_RLE, zlib.Z_HUFFMAN_ONLY):
        if len(payload) > budget.metadata:
            return None
        budget.packet(len(payload))
        encoder = zlib.compressobj(9, strategy=strategy)
        stream = _pad_deflate(encoder.compress(payload) + encoder.flush(), size, budget, payload)
        if stream is not None:
            return stream


def _png_inflate(data, start, end, budget):
    _require(budget.inflate > 0)
    limit = min(budget.inflate, _MAX_INFLATED)
    inflater = zlib.decompressobj()
    parts = []
    tail = b""
    at = start
    while True:
        if not tail:
            stop = min(at + 64 * 1024, end)
            tail = memoryview(data)[at:stop]
            at = stop
        allowance = min(limit + 1, 64 * 1024)
        try:
            part = inflater.decompress(tail, allowance)
        except zlib.error:
            # A decoder error can discard output from this call.
            budget.inflate -= allowance
            raise
        parts.append(part)
        limit -= len(part)
        budget.inflate -= len(part)
        _require(limit >= 0)
        if inflater.eof:
            _require(at == end and not inflater.unused_data)
            return b"".join(parts)
        tail = inflater.unconsumed_tail
        _require(tail or at < end or len(part) == allowance)


def _png_text(photo, kind, start, end, fallbacks):
    data = photo.data
    nul = data.find(b"\0", start, min(start + 80, end))
    if nul < 0:
        _require(not (data.startswith(_PNG_XMP, start, end) or data.startswith(_RAW_PROFILE, start, end)))
        return False
    keyword = data[start:nul]
    profile = keyword[len(_RAW_PROFILE):].lower() if keyword.startswith(_RAW_PROFILE) else b""
    if keyword != _PNG_XMP and profile not in (b"exif", b"app1", b"xmp", b"iptc"):
        return False
    at = nul + 1
    compressed = kind == b"zTXt"
    if kind == b"iTXt":
        _require(at + 2 <= end and data[at:at + 2] in (b"\0\0", b"\1\0"))
        compressed = bool(data[at])
        at = data.find(b"\0", at + 2, end)
        _require(at >= 0)
        at = data.find(b"\0", at + 1, end)
        _require(at >= 0)
        at += 1
    elif compressed:
        _require(at < end and data[at] == 0)
        at += 1

    budget = photo.budget

    def scrub(source, result, lo, hi):
        if profile:
            return _raw_profile(source, result, lo, hi, profile, budget, compressed)
        _xml(source, result, lo, hi, budget)

    if compressed:
        payload = _png_inflate(data, at, end, budget)
        result = bytearray(payload)
        orientation = None
        kept = False
        try:
            orientation = scrub(payload, result, 0, len(payload))
            if result != payload:
                encoded = _png_deflate(result, end - at, budget)
                if encoded is not None:
                    photo.out[at:end] = encoded
                    kept = True
        finally:
            if result != payload and not kept:
                photo.out[start - 4:end] = b"prVt" + b"\0" * (end - start)
                if orientation is not None and end - start >= len(orientation) + 12:
                    fallbacks.append((start - 8, end + 4, orientation))
                else:
                    photo.bad = True
    else:
        scrub(data, photo.out, at, end)
    return True


def _png_chunk(kind, payload):
    body = kind + payload
    return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body))


def _png(photo):
    data = photo.data
    at = 8
    has_exif = False
    fallbacks = []
    while at + 12 <= len(data):
        photo.budget.step()
        size, kind = struct.unpack_from(">I4s", data, at)
        start = at + 8
        end = start + size
        _require(end + 4 <= len(data))
        if kind == b"eXIf":
            has_exif = True
            photo.packet(_tiff, start, end)
        elif kind in (b"tEXt", b"zTXt", b"iTXt"):
            try:
                if not _png_text(photo, kind, start, end, fallbacks):
                    at = end + 4
                    continue
            except _PACKET_ERRORS:
                photo.bad = True
        if kind in (b"eXIf", b"tEXt", b"zTXt", b"iTXt"):
            payload = memoryview(photo.out)[at + 4:end]
            if payload != memoryview(data)[at + 4:end]:
                struct.pack_into(">I", photo.out, end, zlib.crc32(payload))
        if kind == b"IEND":
            if fallbacks and not has_exif:
                lo, hi, orientation = fallbacks.pop(0)
                exif = _png_chunk(b"eXIf", orientation)
                filler = _png_chunk(b"prVt", b"\0" * (hi - lo - len(exif) - 12))
                photo.out[lo:hi] = exif + filler
            photo.bad |= bool(fallbacks)
            return
        at = end + 4
    raise ValueError("PNG has no IEND")


_GIF_XMP_TRAILER = b"\x01" + bytes(range(255, -1, -1)) + b"\0"


def _gif_split_xmp(photo, at):
    data = photo.data
    spans = []
    while data[at]:
        # The outer scan has already checked and charged the sub-blocks.
        spans.append((at + 1, at + 1 + data[at]))
        at += 1 + data[at]
    payload = b"".join(data[lo:hi] for lo, hi in spans)
    result = bytearray(payload)
    try:
        _xml(payload, result, 0, len(payload), photo.budget)
    except _PACKET_ERRORS:
        photo.bad = True
    at = 0
    for lo, hi in spans:
        photo.out[lo:hi] = result[at:at + hi - lo]
        at += hi - lo


def _gif(photo):
    data = photo.data
    end = len(data)
    _require(end >= 13)
    at = 13

    def table(flags):
        return 3 * (2 << (flags & 7)) if flags & 0x80 else 0

    def subblocks(at):
        while at < end:
            photo.budget.step()
            size = data[at]
            at += 1
            if size == 0:
                return at
            at += size
        raise ValueError("truncated GIF sub-blocks")

    at += table(data[10])
    while at < end:
        photo.budget.step()
        kind = data[at]
        at += 1
        if kind == 0x3b:
            return
        if kind == 0x2c:
            _require(at + 9 < end)
            at += 10 + table(data[at + 8])  # Image descriptor, local table and LZW code size.
        elif kind == 0x21:
            _require(at < end)
            if data.startswith(b"\xff\x0bXMP DataXMP", at):
                start = at + 13
                if data[start + 1:start + 2] in (b"<", b"\xef"):
                    # macOS splits the packet into ordinary sub-blocks, each after its length byte.
                    at = subblocks(start)
                    _gif_split_xmp(photo, start)
                    continue
                stop = data.find(_GIF_XMP_TRAILER, start)
                _require(stop >= 0)
                photo.packet(_xml, start, stop)
                at = stop + len(_GIF_XMP_TRAILER)
                continue
            at += 1  # Extension label.
        else:
            raise ValueError("invalid GIF block")
        at = subblocks(at)
    raise ValueError("GIF has no trailer")


def _webp(photo):
    data = photo.data
    end = int.from_bytes(data[4:8], "little") + 8
    photo.bad = end > len(data)
    end = min(end, len(data))
    at = 12
    while at + 8 <= end:
        photo.budget.step()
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


def _boxes(data, at, end, budget):
    while at < end:
        budget.step()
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


def _motion_meta(photo, start, end):
    data = photo.data
    _require(start + 4 <= end)
    keys = items = None
    for kind, lo, hi in _boxes(data, start + 4, end, photo.budget):
        if kind == b"keys":
            keys = lo, hi
        elif kind == b"ilst":
            items = lo, hi
    if keys is None or items is None:
        return
    lo, hi = keys
    _require(lo + 8 <= hi)
    count = struct.unpack_from(">I", data, lo + 4)[0]
    indexes = set()
    at = lo + 8
    photo.budget.step(count)
    for index in range(1, count + 1):
        _require(at + 8 <= hi)
        size, namespace = struct.unpack_from(">I4s", data, at)
        _require(8 <= size <= hi - at)
        if (namespace == b"mdta" and size == 8 + len(b"com.apple.quicktime.location.ISO6709")
                and data.startswith(b"com.apple.quicktime.location.ISO6709", at + 8)):
            indexes.add(index)
        at += size
    _require(at == hi)
    if indexes:
        for index, lo, hi in _boxes(data, *items, photo.budget):
            if int.from_bytes(index, "big") in indexes:
                for kind, value, stop in _boxes(data, lo, hi, photo.budget):
                    if kind == b"data":
                        _require(value + 8 <= stop)
                        photo.out[value + 8:stop] = b" " * (stop - value - 8)


def _motion_udta(photo, start, end):
    for kind, lo, hi in _boxes(photo.data, start, end, photo.budget):
        if kind in (b"\xa9xyz", b"loci"):
            photo.out[lo:hi] = b"\0" * (hi - lo)
        elif kind == b"meta":
            _motion_meta(photo, lo, hi)


def _motion(photo, start):
    data = photo.data
    for kind, lo, hi in _boxes(data, start, len(data), photo.budget):
        if kind != b"moov":
            continue
        for kind, child, stop in _boxes(data, lo, hi, photo.budget):
            if kind == b"meta":
                _motion_meta(photo, child, stop)
            elif kind == b"udta":
                _motion_udta(photo, child, stop)
            elif kind == b"trak":
                for kind, value, end in _boxes(data, child, stop, photo.budget):
                    if kind == b"udta":
                        _motion_udta(photo, value, end)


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


def _heif_types(data, start, end, budget):
    _require(start + 4 <= end and data[start] in (0, 1))
    start += 6 if data[start] == 0 else 8  # FullBox header and item count
    _require(start <= end)
    for kind, at, stop in _boxes(data, start, end, budget):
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


def _heif_items(data, start, end, wanted, mdat, idat, budget):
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
    item_count = read(4 if version == 2 else 2)
    budget.step(item_count)
    for _ in range(item_count):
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
        _require(extent_width or count <= 1)
        budget.step(count)
        extents = []
        total = 0
        for extent in range(count):
            if version:
                read(index_width)
            offset, length = base + read(offset_width), read(length_width)
            ranges = mdat if method == 0 else idat
            if method == 1 and idat:
                offset += idat[0][0]
            index = bisect_right(ranges, (offset, len(data))) - 1
            lo, hi = ranges[index] if index >= 0 else (0, 0)
            stop = offset + length if length else hi
            total += stop - offset
            if (reference or method not in (0, 1) or total > len(data)
                    or not lo <= offset < stop <= hi):
                extents = []
                at += (count - extent - 1) * extent_width
                break
            extents.append((offset, stop))
        yield item, extents


def _heif(photo):
    data = photo.data
    boxes = []
    try:
        boxes.extend(_boxes(data, 0, len(data), photo.budget))
    except ValueError:
        photo.bad = True
    mdat = [(lo, hi) for kind, lo, hi in boxes if kind == b"mdat"]
    budget = len(data)
    for kind, start, end in boxes:
        if kind != b"meta":
            continue
        _require(start + 4 <= end)
        children = {kind: (lo, hi) for kind, lo, hi in _boxes(data, start + 4, end, photo.budget)}
        if b"iinf" not in children:
            continue
        wanted = {}
        try:
            wanted.update(_heif_types(data, *children[b"iinf"], photo.budget))
        except ValueError:
            photo.bad = True
        if not wanted:
            continue
        _require(b"iloc" in children)
        idat = [children[b"idat"]] if b"idat" in children else []
        for item, extents in _heif_items(data, *children[b"iloc"], wanted, mdat, idat, photo.budget):
            parser = wanted.pop(item)
            if not extents:
                photo.bad = True
                continue
            budget -= sum(hi - lo for lo, hi in extents)
            _require(budget >= 0)
            payload = b"".join(data[lo:hi] for lo, hi in extents)
            result = bytearray(payload)
            try:
                offset = 0
                if parser is _tiff:
                    _require(len(payload) >= 4)
                    offset = 4 + int.from_bytes(payload[:4], "big")
                parser(payload, result, offset, len(payload), photo.budget)
            except _PACKET_ERRORS:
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
        self.budget = _Budget()

    def packet(self, parser, start, end):
        try:
            parser(self.data, self.out, start, end, self.budget)
        except _PACKET_ERRORS:
            self.bad = True


def _scrub(data: bytes) -> tuple[bytes, bool]:
    """Return the scrubbed bytes and whether any recognized metadata was unreadable."""
    if data.startswith(_BIG_TIFF):
        return data, True
    if data.startswith(_TIFF):
        photo = _Photo(data)
        photo.packet(_tiff, 0, len(data))
        return bytes(photo.out), photo.bad
    parser = {"image/jpeg": _jpeg, "image/png": _png, "image/webp": _webp, "image/gif": _gif}.get(
        vision.sniff(data))
    if parser is None:
        if not _heif_brand(data):
            return data, False
        parser = _heif
    photo = _Photo(data)
    try:
        parser(photo)
    except _PACKET_ERRORS:
        photo.bad = True
    return bytes(photo.out), photo.bad


def without_location(data: bytes, name: str = "") -> bytes:
    """Blank location metadata where readable, preserving the original file length. The log names a photo (`name`) that
    could not be read in full."""
    data, unreadable = _scrub(data)
    if unreadable and name:
        core.log(f"Could not read all photo metadata: {name}")
    return data

"""Location metadata in operator attachments, built with fictional coordinates."""
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from supervisor import core, messages, photo_location

PNG = b"\x89PNG\r\n\x1a\n"
EXIF = b"Exif\0\0"
XMP = b"http://ns.adobe.com/xap/1.0/\0"
XML = (b'<rdf xmlns:exif="http://ns.adobe.com/exif/1.0/" xmlns:photoshop="urn:example" '
       b'exif:GPSLatitude="12,34.56N" exif:GPSAltitude=\'123\' photoshop:City="Example">'
       b'<exif:GPSLongitude>0,0.12E</exif:GPSLongitude><exif:GPSMapDatum/>'
       b'<exif:DateTimeOriginal>2000-01-01</exif:DateTimeOriginal></rdf>')
CLEAN_XML = XML.replace(b"12,34.56N", b" " * 9).replace(b"'123'", b"'   '").replace(b"0,0.12E", b" " * 7)


def tiff(order="<"):
    def pack(fmt, *values):
        return struct.pack(order + fmt, *values)

    # IFD0 has orientation and a GPS pointer. GPS stores a reference inline and latitude out of line.
    return ((b"II" if order == "<" else b"MM") + pack("HI", 42, 8)
            + pack("H", 2) + pack("HHI", 0x112, 3, 1) + pack("HH", 6, 0)
            + pack("HHII", 0x8825, 4, 1, 38) + pack("I", 0)
            + pack("H", 2) + pack("HHI", 1, 2, 2) + b"N\0\0\0"
            + pack("HHII", 2, 5, 3, 68) + pack("I", 0)
            + pack("6I", 12, 1, 34, 1, 56, 1))


def clean_tiff(order="<"):
    original = tiff(order)
    return original[:8] + struct.pack(order + "H", 1) + original[10:22] + b"\0" * (len(original) - 22)


def app1(payload):
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def jpeg(*packets):
    return b"\xff\xd8" + b"".join(app1(packet) for packet in packets) + b"\xff\xd9"


def png_chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def webp_chunk(kind, payload):
    return kind + struct.pack("<I", len(payload)) + payload + b"\0" * (len(payload) % 2)


def webp(*chunks):
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def box(kind, payload):
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def heif(exif, xml):
    ftyp = box(b"ftyp", b"heic\0\0\0\0mif1")
    exif = struct.pack(">I", len(EXIF)) + EXIF + exif
    media = box(b"mdat", exif + xml)
    infos = box(b"infe", b"\2\0\0\0" + struct.pack(">HH", 1, 0) + b"Exif\0")
    infos += box(b"infe", b"\2\0\0\0" + struct.pack(">HH", 2, 0) + b"mime\0application/rdf+xml\0\0")
    locations = b"\0\0\0\0\x44\0" + struct.pack(">H", 2)
    offset = len(ftyp) + 8
    for item, payload in enumerate((exif, xml), 1):
        locations += struct.pack(">HHHII", item, 0, 1, offset, len(payload))
        offset += len(payload)
    return ftyp + media + box(b"meta", b"\0" * 4 + box(b"iinf", b"\0" * 4 + b"\0\2" + infos)
                              + box(b"iloc", locations))


class PhotoLocationTest(unittest.TestCase):
    def assert_scrubbed(self, original, expected):
        clean = photo_location.without_location(original)
        self.assertEqual(len(clean), len(original))
        self.assertEqual(clean, expected)

    def test_jpeg_in_both_byte_orders_preserves_orientation(self):
        for order in ("<", ">"):
            with self.subTest(order=order):
                self.assert_scrubbed(jpeg(EXIF + tiff(order)), jpeg(EXIF + clean_tiff(order)))

    def test_xmp_attributes_and_elements_in_jpeg(self):
        self.assert_scrubbed(jpeg(XMP + XML), jpeg(XMP + CLEAN_XML))

    def test_xmp_gps_under_any_prefix(self):
        for name in (b"drone-dji:GpsLatitude", b"gps:GPSLatitude"):
            with self.subTest(name=name):
                packet = XMP + b'<rdf ' + name + b'="+12.34" a:Model="gps"><' + name + b'>+12.34</' + name + b'></rdf>'
                self.assert_scrubbed(jpeg(packet), jpeg(packet.replace(b"+12.34", b" " * 6)))

    def test_extended_xmp_slice_that_names_gps_is_blanked(self):
        more = b"http://ns.adobe.com/xmp/extension/\0"
        plain, gps = b"0" * 40 + b"depth map", b"0" * 40 + b"<exif:GPSLatitude>12,34.56N"
        self.assert_scrubbed(jpeg(more + plain, more + gps), jpeg(more + plain, more + b" " * len(gps)))

    def test_avif_is_read_like_heif(self):
        def avif(data):
            return data.replace(b"heic", b"avif", 1).replace(b"mif1", b"avif", 1)
        self.assert_scrubbed(avif(heif(tiff(), XML)), avif(heif(clean_tiff(), CLEAN_XML)))

    def test_utf16_xmp_preserves_byte_order_and_length(self):
        for encoding, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
            with self.subTest(encoding=encoding):
                packet = XMP + bom + XML.decode().encode(encoding)
                expected = XMP + bom + CLEAN_XML.decode().encode(encoding)
                self.assert_scrubbed(jpeg(packet), jpeg(expected))

    def test_png_updates_both_metadata_crcs(self):
        header = b"XML:com.adobe.xmp\0\0\0\0\0"
        self.assert_scrubbed(PNG + png_chunk(b"eXIf", tiff()) + png_chunk(b"iTXt", header + XML)
                             + png_chunk(b"IEND", b""),
                             PNG + png_chunk(b"eXIf", clean_tiff()) + png_chunk(b"iTXt", header + CLEAN_XML)
                             + png_chunk(b"IEND", b""))

    def test_webp_keeps_chunk_padding(self):
        self.assert_scrubbed(webp(webp_chunk(b"EXIF", tiff()), webp_chunk(b"XMP ", XML)),
                             webp(webp_chunk(b"EXIF", clean_tiff()), webp_chunk(b"XMP ", CLEAN_XML)))

    def test_heif_exif_and_xmp_items(self):
        self.assert_scrubbed(heif(tiff(), XML), heif(clean_tiff(), CLEAN_XML))

    def test_heif_recovers_an_unboxed_exif_block(self):
        prefix = box(b"ftyp", b"mif1\0\0\0\0heix") + b"\0\0\0\6Exif\0\0"
        self.assert_scrubbed(prefix + tiff(), prefix + clean_tiff())

    def test_jpeg_after_eoi_and_stuffed_markers_in_scan(self):
        scan = b"\xff\xda\0\x02\xff\0\xe1Exif\0\0\xff\xd0\xff\0\xd9\xff\xd9"
        first = jpeg(EXIF + tiff())[:-2] + scan
        clean_first = jpeg(EXIF + clean_tiff())[:-2] + scan
        self.assert_scrubbed(first + b"padding" + jpeg(EXIF + tiff(">"), XMP + XML),
                             clean_first + b"padding" + jpeg(EXIF + clean_tiff(">"), XMP + CLEAN_XML))

    def test_truncated_and_looping_ifds_leave_readable_xmp_scrubbed(self):
        loop = tiff()[:30] + struct.pack("<I", 8) + tiff()[34:]  # GPS pointer loops back to IFD0.
        for broken in (tiff()[:45], loop):
            with self.subTest(broken=broken):
                original = jpeg(EXIF + broken, XMP + XML)
                clean = photo_location.without_location(original)
                self.assertEqual(len(clean), len(original))
                self.assertTrue(clean.endswith(app1(XMP + CLEAN_XML) + b"\xff\xd9"))

    def test_non_photo_is_unchanged(self):
        data = b"Notes about a photo\n" + EXIF + tiff() + XML
        self.assertEqual(photo_location.without_location(data), data)

    def test_from_operator_checks_the_switch_once_per_message_and_logs_unreadable_metadata(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "example").mkdir()
        self.enterContext(mock.patch.object(messages, "INSTANCES", folder))
        self.enterContext(mock.patch.object(messages, "log"))
        log = self.enterContext(mock.patch.object(core, "log"))
        enabled = self.enterContext(mock.patch.object(core, "location_enabled", side_effect=[False, True]))
        original = jpeg(EXIF + tiff(), XMP + XML)
        broken = jpeg(EXIF + tiff()[:7])
        files = [("photo.jpg", original), ("../damaged.jpg", broken)]
        for expected in (jpeg(EXIF + clean_tiff(), XMP + CLEAN_XML), original):
            attachments, _ = messages.from_operator("example", files, "test")
            self.assertEqual([(folder / "example" / item["rel"]).read_bytes() for item in attachments],
                             [expected, broken])
        self.assertEqual(enabled.call_args_list, [mock.call("example"), mock.call("example")])
        log.assert_called_once_with("Could not read all photo metadata: damaged.jpg")

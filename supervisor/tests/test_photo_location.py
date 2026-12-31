"""Location metadata in operator attachments, built with fictional coordinates."""
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock
from xml.parsers import expat

from supervisor import core, messages, photo_location

PNG = b"\x89PNG\r\n\x1a\n"
EXIF = b"Exif\0\0"
XMP = b"http://ns.adobe.com/xap/1.0/\0"
XML = (b'<rdf xmlns:exif="http://ns.adobe.com/exif/1.0/" xmlns:photoshop="urn:example" '
       b'exif:GPSLatitude="12,34.56N" exif:GPSAltitude=\'123\' photoshop:City="Example">'
       b'<exif:GPSLongitude>0,0.12E</exif:GPSLongitude><exif:GPSMapDatum/>'
       b'<exif:DateTimeOriginal>2000-01-01</exif:DateTimeOriginal></rdf>')
CLEAN_XML = (XML.replace(b"12,34.56N", b" " * 9).replace(b"'123'", b"'   '")
             .replace(b"0,0.12E", b" " * 7).replace(b'"Example"', b'"       "'))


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


def tiff_with_strip(offset, size):
    original = tiff()
    return (original[:8] + struct.pack("<H", 4)
            + struct.pack("<HHII", 273, 4, 1, offset) + struct.pack("<HHII", 279, 4, 1, size)
            + original[10:30] + struct.pack("<I", 62) + original[34:60]
            + struct.pack("<I", 92) + original[64:])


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

    def test_a_broken_preview_directory_or_tag_does_not_keep_the_location_in(self):
        # IFD0's next link points at a preview directory with an offset and no size.
        preview = struct.pack("<HHHIII", 1, 513, 4, 1, 8, 0)
        original = tiff()[:34] + struct.pack("<I", len(tiff())) + tiff()[38:] + preview
        clean, bad = photo_location._scrub(jpeg(EXIF + original))
        self.assertTrue(bad)
        self.assertNotIn(struct.pack("<6I", 12, 1, 34, 1, 56, 1), clean)
        self.assertIn(preview, clean)
        # The next link can point anywhere in the block, also at the location's own numbers or into IFD0.
        for link in range(8, len(tiff()) - 2):
            with self.subTest(link=link):
                original = tiff()[:34] + struct.pack("<I", link) + tiff()[38:]
                clean, _ = photo_location._scrub(jpeg(EXIF + original))
                self.assertNotIn(struct.pack("<6I", 12, 1, 34, 1, 56, 1), clean)
                self.assertEqual(clean[12:12 + 22][10:], clean_tiff()[10:22])   # the orientation stays
        # A maker's tag whose value lies outside the block, in the place of the orientation.
        original = tiff()[:10] + struct.pack("<HHII", 0x112, 7, 9999, 9999) + tiff()[22:]
        clean, bad = photo_location._scrub(jpeg(EXIF + original))
        self.assertFalse(bad)
        self.assertNotIn(struct.pack("<6I", 12, 1, 34, 1, 56, 1), clean)

    def test_non_photo_is_unchanged(self):
        data = b"Notes about a photo\n" + EXIF + tiff() + XML
        self.assertEqual(photo_location.without_location(data), data)

    def test_gif_xmp_split_into_sub_blocks_as_macos_writes_it(self):
        def gif(packet):
            blocks = b"".join(bytes([len(packet[i:i + 255])]) + packet[i:i + 255] for i in range(0, len(packet), 255))
            return b"GIF89a\1\0\1\0\0\0\0!\xff\x0bXMP DataXMP" + blocks + b"\0;"
        self.assertGreater(len(XML), 255)   # the value must be able to cross a block
        self.assertEqual(photo_location._scrub(gif(XML)), (gif(CLEAN_XML), False))

    def test_standalone_tiff_bigtiff_and_gif_xmp(self):
        for order in ("<", ">"):
            self.assertEqual(photo_location._scrub(tiff(order)), (clean_tiff(order), False))
        bigtiff = b"II+\0\x08\0\0\0" + b"\0" * 8
        self.assertEqual(photo_location._scrub(bigtiff), (bigtiff, True))

        # A strip can overlap the GPS directory itself or its out-of-line latitude.
        pixels = b"fictional pixels"
        original = tiff_with_strip(116, len(pixels)) + pixels
        expected = original[:8] + struct.pack("<H", 3) + original[10:46] + b"\0" * 70 + pixels
        self.assertEqual(photo_location._scrub(original), (expected, False))
        for strip in (62, 92):
            original = tiff_with_strip(strip, 24)
            clean, bad = photo_location._scrub(original)
            self.assertEqual(len(clean), len(original))
            self.assertTrue(bad)
            self.assertEqual(clean[strip:strip + 24], original[strip:strip + 24])
            self.assertEqual(clean[8:10], b"\x03\0")

        gif = b"GIF89a\x01\0\x01\0\x80\0\0" + b"\0" * 6
        blocks = b"\x21\xfe\x03gif\0\x2c" + b"\0" * 8 + b"\x80" + b"\0" * 6 + b"\x02\x02xy\0"
        gif += blocks + b"\x21\xff\x0bXMP DataXMP"
        trailer = b"\x01" + bytes(range(255, -1, -1)) + b"\0\x3b"
        self.assertEqual(photo_location._scrub(gif + XML + trailer), (gif + CLEAN_XML + trailer, False))

    def test_png_text_profiles_and_bounded_compressed_packets(self):
        def raw(name, payload):
            hexed = payload.hex().encode()
            return b"\n" + name + b"\n%8d\n" % len(payload) + hexed[:10] + b"\n" + hexed[10:] + b"\n"

        def iim(value):
            return b"\x1c\x02Z\0" + bytes([len(value)]) + value

        keyword = b"XML:com.adobe.xmp\0"
        original = [png_chunk(b"tEXt", keyword + XML)]
        expected = [png_chunk(b"tEXt", keyword + CLEAN_XML)]
        for name, payload, clean in ((b"exif", EXIF + tiff(), EXIF + clean_tiff()),
                                     (b"APP1", XMP + XML, XMP + CLEAN_XML),
                                     (b"xmp", XML, CLEAN_XML),
                                     (b"iptc", iim(b"Example"), iim(b" " * 7))):
            header = b"Raw profile type " + name + b"\0"
            original.append(png_chunk(b"tEXt", header + raw(name, payload)))
            expected.append(png_chunk(b"tEXt", header + raw(name, clean)))
            compressed_header = header + b"\0"
            compressed = zlib.compress(raw(name, payload), 0)
            original_chunk = PNG + png_chunk(b"zTXt", compressed_header + compressed) + png_chunk(b"IEND", b"")
            scrubbed, bad = photo_location._scrub(original_chunk)
            self.assertFalse(bad)
            self.assertEqual(len(scrubbed), len(original_chunk))
            start = 16 + len(compressed_header)
            self.assertEqual(zlib.decompress(scrubbed[start:start + len(compressed)]), raw(name, clean))

        clean = png_chunk(b"zTXt", keyword + b"\0" + zlib.compress(b'<rdf Model="GPSLatitude"/>'))
        end = png_chunk(b"IEND", b"")
        self.assertEqual(photo_location._scrub(PNG + b"".join(original) + clean + end),
                         (PNG + b"".join(expected) + clean + end, False))
        for damaged in (b"truncated", zlib.compress(b" " * (4 * 1024 * 1024 + 1))):
            broken = PNG + png_chunk(b"zTXt", keyword + b"\0" + damaged) + end
            self.assertEqual(photo_location._scrub(broken), (broken, True))

    def test_png_compressed_orientation_and_exif_fallback(self):
        def raw(payload):
            return b"\nexif\n%8d\n" % len(payload) + payload.hex().encode() + b"\n"

        keyword = b"Raw profile type exif\0"
        end = png_chunk(b"IEND", b"")
        for kind, header, payload, expected in (
                (b"zTXt", keyword + b"\0", raw(tiff()), raw(clean_tiff())),
                (b"iTXt", keyword + b"\1\0en\0Exif\0", raw(tiff(">")), raw(clean_tiff(">"))),
                (b"iTXt", b"XML:com.adobe.xmp\0\1\0en\0XMP\0",
                 b'<rdf Orientation="8" GPSLatitude="+12.34"/>',
                 b'<rdf Orientation="8" GPSLatitude="      "/>')):
            with self.subTest(kind=kind, header=header):
                # A stored stream gives the level-9 result room for DEFLATE padding.
                compressed = zlib.compress(payload, 0)
                original = PNG + png_chunk(kind, header + compressed) + end
                clean, bad = photo_location._scrub(original)
                self.assertFalse(bad)
                self.assertEqual(len(clean), len(original))
                self.assertEqual(clean[8:16 + len(header)], original[8:16 + len(header)])
                encoded = clean[16 + len(header):16 + len(header) + len(compressed)]
                self.assertNotEqual(encoded, compressed)
                decoder = zlib.decompressobj()
                self.assertEqual(decoder.decompress(encoded), expected)
                self.assertTrue(decoder.eof)
                self.assertEqual(decoder.unused_data, b"")
                self.assertEqual(clean, PNG + png_chunk(kind, header + encoded) + end)

        # The repeated bytes compress well before scrubbing and leave too little room after it.
        compressed = keyword + b"\0" + zlib.compress(raw(tiff() + tiff()[8:] * 3), 9)
        chunk = png_chunk(b"zTXt", compressed)
        orientation = clean_tiff()[:26]
        exif = png_chunk(b"eXIf", orientation)
        filler = png_chunk(b"prVt", b"\0" * (len(chunk) - len(exif) - 12))
        self.assertEqual(photo_location._scrub(PNG + chunk + end), (PNG + exif + filler + end, False))
        self.assertEqual(photo_location._scrub(PNG + chunk + exif + end),
                         (PNG + png_chunk(b"prVt", b"\0" * len(compressed)) + exif + end, True))

    def test_png_compressed_text_shares_one_inflate_budget(self):
        header = b"XML:com.adobe.xmp\0\0"
        limit = 4 * 1024 * 1024
        packet = b"<rdf/>"
        chunk = png_chunk(b"zTXt", header + zlib.compress(packet.ljust(limit - 128)))
        skipped = png_chunk(b"zTXt", header + zlib.compress(XML.ljust(1024)))
        text = b"XML:com.adobe.xmp\0"
        end = png_chunk(b"IEND", b"")
        prefix = PNG + chunk * 4 + skipped * 2
        with mock.patch.object(zlib, "decompressobj", wraps=zlib.decompressobj) as inflaters:
            result = photo_location._scrub(prefix + png_chunk(b"tEXt", text + XML) + end)
        self.assertEqual(inflaters.call_count, 5)
        self.assertEqual(result, (prefix + png_chunk(b"tEXt", text + CLEAN_XML) + end, True))

    def test_tiff_scrubs_later_pages_and_subifds_with_pixel_protection(self):
        def ifd(entries, link=0):
            return struct.pack("<H", len(entries)) + b"".join(
                struct.pack("<HHII", *entry) for entry in entries) + struct.pack("<I", link)

        # Page zero has no GPS of its own. Its strip can overlap the SubIFD GPS payload.
        for strip in (158, 134):
            storage = [(273, 4, 1, strip), (279, 4, 1, 24), (330, 13, 1, 68)]
            first = b"II*\0" + struct.pack("<I", 8) + ifd(storage, 50)
            page = ifd([(0x8825, 4, 1, 86)])
            subifd = ifd([(0x8825, 4, 1, 116)])
            gps = ifd([(2, 5, 3, 134)])
            coords = struct.pack("<6I", 12, 1, 34, 1, 56, 1)
            original = first + page + subifd + gps + b"\0" * 12 + gps + coords + b"p" * 24
            self.assertEqual(original[134:158], coords)
            expected = (first + b"\0" * 84 + (coords if strip == 134 else b"\0" * 24) + b"p" * 24)
            self.assertEqual(photo_location._scrub(original), (expected, strip == 134))

    def test_motion_movie_scrubs_loci_and_track_udta(self):
        where = b"+12.34-056.78/"
        loci = b"\0" * 6 + b"Example\0" + where
        xyz = struct.pack(">HH", len(where), 0) + where

        def movie(location, track_xyz):
            return (box(b"ftyp", b"isom\0\0\0\0")
                    + box(b"moov", box(b"udta", box(b"loci", location))
                          + box(b"trak", box(b"udta", box(b"loci", location)
                                             + box(b"\xa9xyz", track_xyz) + box(b"name", b"Example")))))

        self.assertEqual(photo_location._scrub(jpeg() + movie(loci, xyz)),
                         (jpeg() + movie(b"\0" * len(loci), b"\0" * len(xyz)), False))

    def test_tiff_photoshop_tag_uses_resource_walker(self):
        def resource(tag, payload):
            return b"8BIM" + struct.pack(">HHI", tag, 0, len(payload)) + payload + b"\0" * (len(payload) % 2)

        def tagged(iim, exif, xml):
            resources = (resource(0x0404, iim) + resource(0x0422, EXIF + exif)
                         + resource(0x0424, xml) + resource(0x0405, b"keep"))
            return (b"II*\0\x08\0\0\0" + struct.pack("<HHHII", 1, 34377, 1, len(resources), 26)
                    + b"\0" * 4 + resources)

        iim = b"\x1c\x02Z\0\x03"
        self.assertEqual(photo_location._scrub(tagged(iim + b"ABC", tiff(), XML)),
                         (tagged(iim + b"   ", clean_tiff(), CLEAN_XML), False))

    def test_xmp_location_names_leave_namespaces_and_well_formed_xml(self):
        declared = b'<rdf xmlns:gps="urn:gps" xmlns:rdf="urn:rdf" xmlns:iptc="urn:iptc"'
        keep = b' Model="GpsVersionless" Orientation="6">'
        attrs = b' a:City="A" b:CountryCode="AA" skydio:Latitude="B" dji:Longtitude="C"'
        attrs_clean = b' a:City=" " b:CountryCode="  " skydio:Latitude=" " dji:Longtitude=" "'
        declared += b' xmlns:a="urn:a" xmlns:b="urn:b" xmlns:skydio="urn:s" xmlns:dji="urn:d"'
        bag = b"<rdf:Bag><rdf:li><iptc:City>Example</iptc:City></rdf:li></rdf:Bag>"
        first = b"<iptc:LocationShown>"
        end = b"</iptc:LocationShown><a:Model>GpsVersionless</a:Model></rdf>"
        packet = declared + attrs + keep + first + bag + end
        expected = declared + attrs_clean + keep + first + b" " * len(bag) + end
        original = jpeg(XMP + packet)
        cleaned, bad = photo_location._scrub(original)
        self.assertEqual((cleaned, bad), (jpeg(XMP + expected), False))
        expat.ParserCreate(namespace_separator="|").Parse(cleaned[6 + len(XMP):-2], True)

    def test_photoshop_resources_and_tiff_xmp_and_iptc_tags(self):
        def resource(tag, payload, name=b""):
            return (b"8BIM" + struct.pack(">H", tag) + bytes([len(name)]) + name
                    + b"\0" * ((len(name) + 1) % 2) + struct.pack(">I", len(payload))
                    + payload + b"\0" * (len(payload) % 2))

        def app13(payload):
            body = b"Photoshop 3.0\0" + payload
            return b"\xff\xd8\xff\xed" + struct.pack(">H", len(body) + 2) + body + b"\xff\xd9"

        headers = [bytes([28, 2, tag, 0, 3]) for tag in (26, 27, 90, 92, 95, 100, 101)]
        headers.append(b"\x1c\x02Z\x80\x01\x03")  # Extended length.
        keep = b"\x1c\x02x\0\x03GPS"
        iptc = b"".join(header + b"ABC" for header in headers) + keep
        clean = b"".join(header + b"   " for header in headers) + keep

        def photoshop(iim, exif, xml):
            return app13(resource(0x0404, iim, b"IPTC") + resource(0x0422, EXIF + exif)
                         + resource(0x0424, xml) + resource(0x0405, b"other"))

        self.assertEqual(photo_location._scrub(photoshop(iptc, tiff(), XML)),
                         (photoshop(clean, clean_tiff(), CLEAN_XML), False))
        damaged = photoshop(b"\x1c\x02Z\0\x08ABC", tiff(), XML)
        self.assertEqual(photo_location._scrub(damaged),
                         (photoshop(b"\x1c\x02Z\0\x08ABC", clean_tiff(), CLEAN_XML), True))

        def tiff_with_tags(xml, iim):
            return (b"II*\0\x08\0\0\0" + struct.pack("<H", 2)
                    + struct.pack("<HHII", 700, 1, len(xml), 38)
                    + struct.pack("<HHII", 33723, 7, len(iim), 38 + len(xml)) + b"\0" * 4 + xml + iim)

        self.assertEqual(photo_location._scrub(tiff_with_tags(XML, iptc)),
                         (tiff_with_tags(CLEAN_XML, clean), False))

    def test_xmp_jpeg_padding_is_preserved_and_readable(self):
        for encoding, bom in (("utf-8", b""), ("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
            with self.subTest(encoding=encoding):
                padding = " \0\t".encode(encoding) + b"\0"
                packet = bom + XML.decode().encode(encoding) + padding
                clean = bom + CLEAN_XML.decode().encode(encoding) + padding
                self.assertEqual(photo_location._scrub(jpeg(XMP + packet)), (jpeg(XMP + clean), False))

    def test_extended_xmp_joins_slices_by_guid_and_offset(self):
        more = b"http://ns.adobe.com/xmp/extension/\0"
        first, second = b'<rdf drone-skydio:Lati', b'tude="12.34"/>'
        guid = b"1" * 32
        total = len(first) + len(second)
        a = more + struct.pack(">32sII", guid, total, 0)
        b = more + struct.pack(">32sII", guid, total, len(first))
        other = b'<rdf Model="GpsVersionless"/>'
        other = more + struct.pack(">32sII", b"2" * 32, len(other), 0) + other
        self.assertEqual(photo_location._scrub(jpeg(b + second, other, a + first)),
                         (jpeg(b + b" " * len(second), other, a + b" " * len(first)), False))

    def test_jpeg_motion_movie_blanks_both_location_atom_styles(self):
        def movie(xyz, value):
            location_key = box(b"mdta", b"com.apple.quicktime.location.ISO6709")
            other_key = box(b"mdta", b"com.apple.quicktime.model")
            keys = box(b"keys", b"\0" * 4 + struct.pack(">I", 2) + other_key + location_key)
            model = box(b"\0\0\0\1", box(b"data", b"\0" * 8 + b"Example"))
            location = box(b"\0\0\0\2", box(b"data", b"\0" * 8 + value))
            metadata = box(b"meta", b"\0" * 4 + keys + box(b"ilst", model + location))
            return (box(b"ftyp", b"isom\0\0\0\0") + box(b"mdat", b"\xff\xd8\xff")
                    + box(b"moov", box(b"udta", box(b"\xa9xyz", xyz)) + metadata))

        where = b"+12.34-056.78/"
        xyz = struct.pack(">HH", len(where), 0) + where
        for between in (b"\0" * 5, b"MotionPhoto_Data"):
            with self.subTest(between=between):
                self.assertEqual(
                    photo_location._scrub(jpeg(XMP + XML) + between + movie(xyz, where)),
                    (jpeg(XMP + CLEAN_XML) + between + movie(b"\0" * len(xyz), b" " * len(where)), False))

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

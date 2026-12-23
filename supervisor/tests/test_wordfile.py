"""Word artifact rendering and comment export, using small OOXML packages."""
import io
import re
import unittest
import zipfile
from unittest.mock import patch
from xml.etree import ElementTree as ET

from supervisor import docexport, wordfile

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"w": W}


def package(body, extras=None, rels="", namespace=W, path="word/document.xml"):
    parts = {
        "_rels/.rels": f'<Relationships xmlns="{P}"><Relationship Id="r1" Type="{R}/officeDocument" Target="{path}"/></Relationships>',
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        path: f'<w:document xmlns:w="{namespace}" xmlns:r="{R}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:x="urn:extra" mc:Ignorable="x"><w:body>{body}</w:body></w:document>',
        path.rsplit("/", 1)[0] + "/_rels/" + path.rsplit("/", 1)[1] + ".rels":
            f'<Relationships xmlns="{P}">{rels}</Relationships>',
    }
    parts.update(extras or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in parts.items():
            z.writestr(name, value)
    return out.getvalue()


def para(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def thread(exact=None, prefix="", suffix="", posts=None):
    return {"anchor": None if exact is None else dict(exact=exact, prefix=prefix, suffix=suffix, start=0),
            "posts": posts or [dict(by="Ada", text="Check & confirm", ts="2026-01-01T12:00:00Z")]}


def commented_text(root):
    """Collect actual document text covered by each comment range."""
    active, covered = set(), {}
    for node in root.iter():
        ident = node.get(f"{{{W}}}id")
        if node.tag == f"{{{W}}}commentRangeStart":
            active.add(ident)
            covered[ident] = ""
        elif node.tag == f"{{{W}}}commentRangeEnd":
            active.discard(ident)
        elif node.tag in (f"{{{W}}}t", f"{{{W}}}delText"):
            for ident in active:
                covered[ident] += node.text or ""
    return covered


class WordFileTests(unittest.TestCase):
    def test_export_fixture(self):
        html = wordfile.render(docexport.docx("# Heading\n\n**bold** and *italic*\n\n1. one\n2. two", "Title"))
        for part in ("<h1", "Heading", "<strong>bold", "<em>italic", "1.", "2.", "user-select:none"):
            self.assertIn(part, html)

    def test_rich_content(self):
        body = """<w:p><w:pPr><w:pStyle w:val="Custom"/><w:jc w:val="center"/><w:ind w:left="720"/></w:pPr>
        <w:r><w:rPr><w:b/><w:i/><w:u w:val="single"/><w:strike/><w:vertAlign w:val="superscript"/>
        <w:color w:val="FF0000"/><w:highlight w:val="yellow"/><w:sz w:val="40"/></w:rPr><w:t>&lt;script&gt;</w:t>
        <w:tab/><w:br/><w:br w:type="page"/></w:r></w:p>
        <w:p><w:sdt><w:sdtContent><w:smartTag><w:r><w:t>content</w:t><w:instrText>SECRET</w:instrText></w:r></w:smartTag></w:sdtContent></w:sdt>
        <w:ins w:author="A &amp; B"><w:r><w:t>new</w:t></w:r></w:ins><w:del><w:r><w:delText>old</w:delText></w:r></w:del>
        <mc:AlternateContent><mc:Choice><w:r><w:t>choice</w:t></w:r></mc:Choice><mc:Fallback><w:r><w:t>fallback</w:t></w:r></mc:Fallback></mc:AlternateContent>
        <w:hyperlink r:id="good"><w:r><w:t>link</w:t></w:r></w:hyperlink><w:hyperlink r:id="bad"><w:r><w:t>unsafe</w:t></w:r></w:hyperlink></w:p>"""
        styles = f'<w:styles xmlns:w="{W}"><w:style w:styleId="Custom"><w:basedOn w:val="Heading2"/></w:style></w:styles>'
        rels = f'<Relationship Id="s" Type="{R}/styles" Target="styles.xml"/><Relationship Id="good" Type="{R}/hyperlink" Target="https://example.com/?a=1&amp;b=2" TargetMode="External"/><Relationship Id="bad" Type="{R}/hyperlink" Target="javascript:alert(1)" TargetMode="External"/>'
        html = wordfile.render(package(body, {"word/styles.xml": styles}, rels))
        for part in ("<h2", "text-align:center", "&lt;script&gt;", "<strong>", "<em>", "<u>", "<s>", "<sup>", "FF0000", "FFFF00", "font-size:20pt", "\t", "word-page-break", "<br", "choice", "content", "<ins", "<del", "https://example.com/?a=1&amp;b=2", "unsafe"):
            self.assertIn(part, html)
        for part in ("SECRET", "fallback", "javascript:", "<script>"):
            self.assertNotIn(part, html)

    def test_tables(self):
        body = '<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:vMerge w:val="restart"/><w:shd w:fill="ABCDEF"/></w:tcPr>' + para("head") + '</w:tc></w:tr><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:vMerge/></w:tcPr>' + para("") + '</w:tc></w:tr></w:tbl>'
        html = wordfile.render(package(body))
        for part in ("<table", "<th", 'colspan="2"', 'rowspan="2"', "ABCDEF", "head"):
            self.assertIn(part, html)

    def test_comments_round_trip(self):
        body = '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>before 😀 tar</w:t></w:r><w:r><w:t>get after</w:t></w:r></w:p>' + para("target")
        original = package(body, {"word/media/arbitrary.bin": b"unchanged"})
        result, unplaced = wordfile.annotate(original, [thread("😀 target", "before "), thread("missing"), thread()])
        self.assertEqual(unplaced, 1)
        with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(result)) as b:
            self.assertEqual(b.namelist()[:len(a.namelist())], a.namelist())
            self.assertEqual(a.read("word/media/arbitrary.bin"), b.read("word/media/arbitrary.bin"))
            raw = b.read("word/document.xml")
            self.assertIn(b'mc:Ignorable="x"', raw)
            self.assertIn(b'xmlns:x="urn:extra"', raw)
            doc = ET.fromstring(raw)
            self.assertEqual("".join(t.text or "" for t in doc.findall(".//w:t", NS)), "before 😀 target aftertarget")
            self.assertEqual(len(doc.findall(".//w:commentRangeStart", NS)), 3)
            self.assertEqual(commented_text(doc)["0"], "😀 target")
        html = wordfile.render(result)
        self.assertIn("<aside", html)
        self.assertIn("Check &amp; confirm", html)
        self.assertIn("missing", html)
        twice, count = wordfile.annotate(result, [thread("target", suffix=" after")])
        self.assertEqual(count, 0)
        with zipfile.ZipFile(io.BytesIO(twice)) as z:
            comments = ET.fromstring(z.read("word/comments.xml"))
            self.assertEqual(len(list(comments)), 4)
            self.assertEqual(len({c.get(f"{{{W}}}id") for c in comments}), 4)

    def test_cross_paragraph_cell_and_repeats(self):
        doc = package(para("same first") + para("same second") + '<w:tbl><w:tr><w:tc>' + para("one") + '</w:tc><w:tc>' + para("two") + '</w:tc></w:tr></w:tbl>')
        result, count = wordfile.annotate(doc, [thread("same", suffix=" second"), thread("second\none\u00a0two")])
        self.assertEqual(count, 0)
        with zipfile.ZipFile(io.BytesIO(result)) as z:
            root = ET.fromstring(z.read("word/document.xml"))
            ps = root.findall(".//w:p", NS)
            self.assertIsNone(ps[0].find("w:commentRangeStart", NS))
            self.assertIsNotNone(ps[1].find("w:commentRangeStart", NS))
            self.assertIsNotNone(ps[-1].find("w:commentRangeEnd", NS))
            self.assertEqual(commented_text(root), {"0": "same", "1": "secondonetwo"})

    def test_numbering_styles_and_restarts(self):
        styles = f'<w:styles xmlns:w="{W}"><w:style w:styleId="Listed"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style></w:styles>'
        numbering = f"""<w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="0">
        <w:lvl w:ilvl="0"><w:start w:val="2"/><w:numFmt w:val="upperRoman"/><w:lvlText w:val="%1."/></w:lvl>
        <w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%1.%2)"/></w:lvl>
        <w:lvl w:ilvl="2"><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/></w:lvl>
        </w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
        <w:num w:numId="2"><w:abstractNumId w:val="0"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="5"/></w:lvlOverride></w:num></w:numbering>"""
        def item(value, level=0, num=1, style=False):
            props = '<w:pStyle w:val="Listed"/>' if style else f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{num}"/></w:numPr>'
            return f'<w:p><w:pPr>{props}</w:pPr><w:r><w:t>{value}</w:t></w:r></w:p>'
        body = item("a", style=True) + item("b", 1) + item("c", 1) + item("d", style=True) + item("e", 1) + item("f", 2) + item("g", num=2)
        rels = f'<Relationship Id="s" Type="{R}/styles" Target="styles.xml"/><Relationship Id="n" Type="{R}/numbering" Target="numbering.xml"/>'
        html = wordfile.render(package(body, {"word/styles.xml": styles, "word/numbering.xml": numbering}, rels))
        for label in ("II.", "II.a)", "II.b)", "III.", "III.a)", "•", "V."):
            self.assertIn(f">{label}</span>", html)

    def test_notes_images_furniture_math(self):
        rels = "".join(f'<Relationship Id="{ident}" Type="{R}/{kind}" Target="{path}"/>'
                       for ident, kind, path in (("h", "header", "header1.xml"), ("f", "footer", "footer1.xml"),
                                                  ("fn", "footnotes", "footnotes.xml"), ("en", "endnotes", "endnotes.xml"),
                                                  ("im", "image", "media/image.png"), ("emf", "image", "media/image.emf")))
        body = ("""<w:p xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
        xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">
        <w:r><w:drawing><wp:extent cx="95250" cy="190500"/><a:blip r:embed="im"/></w:drawing>
        <w:drawing><a:blip r:embed="emf"/></w:drawing><w:footnoteReference w:id="1"/><w:endnoteReference w:id="2"/></w:r>
        <m:oMath><m:r><m:t>x+y</m:t></m:r></m:oMath></w:p>
        <w:sectPr><w:headerReference w:type="default" r:id="h"/><w:footerReference w:type="default" r:id="f"/></w:sectPr>""")
        extras = {"word/header1.xml": f'<w:hdr xmlns:w="{W}">{para("Header")}</w:hdr>',
                  "word/footer1.xml": f'<w:ftr xmlns:w="{W}">{para("Footer")}</w:ftr>',
                  "word/footnotes.xml": f'<w:footnotes xmlns:w="{W}"><w:footnote w:id="1">{para("Foot body")}</w:footnote></w:footnotes>',
                  "word/endnotes.xml": f'<w:endnotes xmlns:w="{W}"><w:endnote w:id="2">{para("End body")}</w:endnote></w:endnotes>',
                  "word/media/image.png": b"\x89PNG\r\n\x1a\n", "word/media/image.emf": b"emf"}
        html = wordfile.render(package(body, extras, rels))
        for value in ('data:image/png;base64,', 'width="10" height="20"', 'EMF image', 'x+y',
                      'Foot body', 'End body', 'Header', 'Footer'):
            self.assertIn(value, html)
        self.assertEqual(html.count("Header"), 1)
        self.assertEqual(html.count("Footer"), 1)

    def test_strict_utf16_and_nonstandard_main_part(self):
        strict = "http://purl.oclc.org/ooxml/wordprocessingml/main"
        document = f'<?xml version="1.0" encoding="UTF-16"?><q:document xmlns:q="{strict}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:z="urn:z" mc:Ignorable="z"><q:body><q:p><q:r><q:t>é 😀 target</q:t></q:r></q:p></q:body></q:document>'
        data = package("", {"custom/main.xml": document.encode("utf-16")}, path="custom/main.xml")
        self.assertIn("é 😀 target", wordfile.render(data))
        edited, unplaced = wordfile.annotate(data, [thread("😀")])
        self.assertEqual(unplaced, 0)
        with zipfile.ZipFile(io.BytesIO(edited)) as z:
            xml = z.read("custom/main.xml")
            self.assertIn(b'mc:Ignorable="z"', xml)
            self.assertIn(b'<q:document', xml)
            self.assertIn(b'xmlns:z="urn:z"', xml)
            self.assertEqual("".join(n.text or "" for n in ET.fromstring(xml).iter(f"{{{strict}}}t")), "é 😀 target")
            self.assertIn("custom/comments.xml", z.namelist())
        self.assertIn("<mark>😀</mark>", wordfile.render(edited))

    def test_unchanged_document_bytes_for_whole_run_and_reply(self):
        body = '<w:p><w:r><w:t>target</w:t></w:r></w:p>'
        original = package(body, {"word/other.bin": b"other"})
        posts = [dict(by="Ada", text="one", ts="2026-01-01T00:00:00Z"),
                 dict(by="Bob", text="two", ts="2026-01-02T00:00:00Z")]
        marked, count = wordfile.annotate(original, [thread("target", posts=posts)])
        self.assertEqual(count, 0)
        with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(marked)) as b:
            xml = b.read("word/document.xml")
            self.assertEqual(commented_text(ET.fromstring(xml)), {"0": "target", "1": "target"})
            xml = re.sub(rb'<w:commentRange(?:Start|End) [^>]*/>', b'', xml)
            xml = re.sub(rb'<w:r xmlns:w="[^"]+"><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:commentReference [^>]*/></w:r>', b'', xml)
            self.assertEqual(xml, a.read("word/document.xml"))
            self.assertEqual([(i.filename, i.compress_type) for i in a.infolist()],
                             [(i.filename, i.compress_type) for i in b.infolist()[:len(a.infolist())]])
            self.assertEqual(a.read("word/other.bin"), b.read("word/other.bin"))
            comments = ET.fromstring(b.read("word/comments.xml"))
            self.assertEqual([n.get(f"{{{W}}}author") for n in comments], ["Ada", "Bob"])

    def test_deleted_text_and_existing_comment(self):
        body = '<w:p><w:del w:author="Revision"><w:r><w:delText>same</w:delText></w:r></w:del><w:r><w:t> kept </w:t></w:r><w:commentRangeStart w:id="7"/><w:r><w:t>same</w:t></w:r><w:commentRangeEnd w:id="7"/><w:r><w:commentReference w:id="7"/></w:r></w:p>'
        comments = f'<w:comments xmlns:w="{W}"><w:comment w:id="7" w:author="Original" w:date="2025-01-01">{para("Existing comment")}</w:comment></w:comments>'
        rels = f'<Relationship Id="c" Type="{R}/comments" Target="comments.xml"/>'
        data = package(body, {"word/comments.xml": comments}, rels)
        html = wordfile.render(data)
        self.assertIn('<mark>same</mark>', html)
        self.assertIn('Existing comment', html)
        self.assertIn('Original', html)
        result, count = wordfile.annotate(data, [thread("same", "kept")])
        self.assertEqual(count, 0)
        with zipfile.ZipFile(io.BytesIO(result)) as z:
            doc = ET.fromstring(z.read("word/document.xml"))
            self.assertIsNone(doc.find(".//w:del/w:commentRangeStart", NS))
            ids = [n.get(f"{{{W}}}id") for n in ET.fromstring(z.read("word/comments.xml"))]
            self.assertEqual(ids, ["7", "8"])

    def test_empty_first_paragraph_and_split(self):
        result, count = wordfile.annotate(package('<w:p/>' + para("a target b")), [thread(), thread("target")])
        self.assertEqual(count, 0)
        self.assertIn("<mark>target</mark>", wordfile.render(result))

    def test_textbox_localized_style_unknown_and_subscript(self):
        body = """<w:p><w:pPr><w:pStyle w:val="Titel"/></w:pPr><w:r><w:t>Title</w:t></w:r></w:p>
        <w:p><w:pPr><w:pStyle w:val="Titre3"/></w:pPr><w:r><w:t>Heading</w:t></w:r></w:p>
        <w:p><w:r><w:pict><mc:AlternateContent><mc:Choice><x:shape><w:txbxContent><w:p><w:r><w:t>Box</w:t></w:r></w:p></w:txbxContent></x:shape></mc:Choice>
        <mc:Fallback><w:txbxContent><w:p><w:r><w:t>Duplicate</w:t></w:r></w:p></w:txbxContent></mc:Fallback></mc:AlternateContent></w:pict></w:r>
        <x:tblPr>before<x:unknown><w:r><w:rPr><w:vertAlign w:val="subscript"/></w:rPr><w:t>sub</w:t></w:r></x:unknown>after</x:tblPr></w:p>"""
        html = wordfile.render(package(body))
        for value in ("<h1", "Title", "<h3", "Heading", "Box", "before<sub>sub</sub>after"):
            self.assertIn(value, html)
        self.assertNotIn("Duplicate", html)

    def test_fallback_empty_body_and_unplaced_replies(self):
        posts = [dict(by="A", text="one", ts=""), dict(by="B", text="two", ts="")]
        data, count = wordfile.annotate(package(""), [thread("quote", posts=posts)])
        self.assertEqual(count, 2)
        html = wordfile.render(data)
        self.assertEqual(html.count("Quoted passage:"), 2)
        self.assertIn("one", html)
        self.assertIn("two", html)

    def test_existing_comment_extended(self):
        w14 = "http://schemas.microsoft.com/office/word/2010/wordml"
        w15 = "http://schemas.microsoft.com/office/word/2012/wordml"
        body = '<w:p><w:commentRangeStart w:id="1"/><w:r><w:t>text</w:t></w:r><w:commentRangeEnd w:id="1"/></w:p>'
        comments = f"""<w:comments xmlns:w="{W}" xmlns:w14="{w14}"><w:comment w:id="1" w:author="Parent"><w:p w14:paraId="AAAA"><w:r><w:t>first</w:t></w:r></w:p></w:comment>
        <w:comment w:id="2" w:author="Reply"><w:p w14:paraId="BBBB"><w:r><w:t>second</w:t></w:r></w:p></w:comment></w:comments>"""
        extended = f'<w15:commentsEx xmlns:w15="{w15}"><w15:commentEx w15:paraId="AAAA" w15:done="1"/><w15:commentEx w15:paraId="BBBB" w15:paraIdParent="AAAA"/></w15:commentsEx>'
        rels = f'<Relationship Id="c" Type="{R}/comments" Target="comments.xml"/><Relationship Id="e" Type="http://schemas.microsoft.com/office/2011/relationships/commentsExtended" Target="commentsExtended.xml"/>'
        html = wordfile.render(package(body, {"word/comments.xml": comments, "word/commentsExtended.xml": extended}, rels))
        self.assertIn("Resolved", html)
        self.assertIn("Reply", html)
        self.assertEqual(html.count("second"), 1)

    def test_entities_and_multiple_cuts_in_one_run(self):
        body = '<w:p><w:r><w:rPr><w:i/></w:rPr><w:t xml:space="preserve">x &amp; 😀 &#13; alpha beta</w:t></w:r></w:p>'
        result, unplaced = wordfile.annotate(package(body), [thread("& 😀"), thread("alpha"), thread("beta")])
        self.assertEqual(unplaced, 0)
        with zipfile.ZipFile(io.BytesIO(result)) as z:
            xml = ET.fromstring(z.read("word/document.xml"))
            self.assertEqual("".join(n.text or "" for n in xml.iter(f"{{{W}}}t")), "x & 😀 \r alpha beta")
            for run in xml.findall(".//w:r", NS):
                if run.find("w:t", NS) is not None:
                    self.assertIsNotNone(run.find("w:rPr/w:i", NS))

    def test_conventional_comments_preserved_without_relationship(self):
        comments = f'<w:comments xmlns:w="{W}"><w:comment w:id="4" w:author="Old">{para("original")}</w:comment></w:comments>'
        data = package(para("text"), {"word/comments.xml": comments})
        self.assertIn("original", wordfile.render(data))
        edited, count = wordfile.annotate(data, [thread("text")])
        self.assertEqual(count, 0)
        with zipfile.ZipFile(io.BytesIO(edited)) as z:
            self.assertIn(b'Target="comments.xml"', z.read("word/_rels/document.xml.rels"))
            self.assertEqual(len(ET.fromstring(z.read("word/comments.xml"))), 2)

    def test_hostile(self):
        for data in (b"not a zip", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", package("", {"_rels/.rels": "<x/>"}),
                     package("", {"word/document.xml": '<!DOCTYPE x [<!ENTITY x "x">]><x/>'}),
                     package("<x>" * 300 + "</x>" * 300),
                     package(para("ok"), {"word/unused.xml": '<!DOCTYPE x><x/>'}),
                     package(para("ok"), {"word/unused.xml": '<!DOCTYPE x><x/>'.encode("utf-16")})):
            with self.subTest(data=data[:8]), self.assertRaises(wordfile.Refused):
                wordfile.render(data)
        with patch.object(wordfile, "MAX_FILE", 1), self.assertRaises(wordfile.Refused):
            wordfile.render(package(para("ok")))
        with patch.object(wordfile, "_MAX_UNPACKED", 100), self.assertRaises(wordfile.Refused):
            wordfile.render(package(para("ok")))
        with patch.object(wordfile, "_MAX_ENTRIES", 1), self.assertRaises(wordfile.Refused):
            wordfile.render(package(para("ok")))


if __name__ == "__main__":
    unittest.main()

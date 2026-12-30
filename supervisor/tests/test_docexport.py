"""Word and Google Docs exports through the paired app and web routes."""
from __future__ import annotations

import io
import json
import re
import unittest
import urllib.parse
import zipfile
from unittest import mock
from xml.etree import ElementTree as ET

from supervisor import core, docexport, docs, gdocs, google, wordfile
from supervisor.tests import test_app_api

MARKDOWN = """# Export heading

## Details

**Bold text**, *italic*, ~~strike~~, `inline code`, [link](https://example.test/?a=1&b=2),
[local](relative.md), [email](mailto:hello@example.test), città 🙌.\x20\x20
Next line.

- List item
  - Nested

    3. Nested number
6. First number
7. Second number

- [ ] To do
- [x] Done

> Quoted text

| Column | Amount | Rating |
| ------ | -----: | :----: |
| Table cell | 42 | Great |

---

```python
    print("code")
    return
```

![Remote *alt*](https://example.test/image.png) and ![Local **alt**](image.png).

##### Fifth level
###### Sixth level
"""
DOCX_BYTES = b"PK\x03\x04test"
GOOGLE_URL = "https://docs.google.com/document/d/test-file/edit"
NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "dc": "http://purl.org/dc/elements/1.1/",
      "xml": "http://www.w3.org/XML/1998/namespace"}
W = "{" + NS["w"] + "}"


class DocxTest(unittest.TestCase):
    def test_word_footnotes_have_their_own_links_and_share_numbering(self):
        source = (
            "# Heading[^a]\n\n- List[^b]\n\n> Quote[^c]\n\n"
            "| Column | Table[^d] |\n| --- | --- |\n| Cell[^a] | 42 |\n\n"
            "[^a]: Note with [only in note](https://example.test/note) and nested[^e].\n\n"
            "    - A note list item\n\n"
            "[^b]: List note.\n[^c]: Quote note.\n[^d]: Table note.\n[^e]: Nested note."
        )
        data = docexport.docx(source, "Footnotes")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            parts = {name: ET.fromstring(archive.read(name)) for name in archive.namelist()}
        document = parts["word/document.xml"]
        self.assertEqual([node.get(W + "id") for node in document.findall(".//w:footnoteReference", NS)],
                         ["1", "2", "3", "4"])
        repeats = [run.findtext("w:t", namespaces=NS) for run in document.findall(".//w:tc/w:p/w:r", NS)
                   if run.find("w:rPr/w:rStyle[@w:val='FootnoteReference']", NS) is not None
                   and run.find("w:t", NS) is not None]
        self.assertEqual(repeats, ["1"])
        self.assertNotIn("Note with", "".join(document.itertext()))
        notes = parts["word/footnotes.xml"]
        self.assertEqual([(node.get(W + "id"), node.get(W + "type")) for node in notes],
                         [("-1", "separator"), ("0", "continuationSeparator"), ("1", None),
                          ("2", None), ("3", None), ("4", None)])
        self.assertEqual(len(notes.findall(".//w:footnoteRef", NS)), 4)
        self.assertIsNone(notes.find(".//w:footnoteReference", NS))
        first = notes.find("w:footnote[@w:id='1']", NS)
        paragraphs = ["".join(node.itertext()) for node in first.findall("w:p", NS)]
        self.assertTrue(any("Nested note." in para for para in paragraphs[1:]))
        self.assertNotIn("↩", "".join(notes.itertext()))
        note_num = first.find(".//w:numId", NS).get(W + "val")
        numbering = parts["word/numbering.xml"]
        self.assertIsNotNone(numbering.find(f"w:num[@w:numId='{note_num}']", NS))
        href = first.find(".//w:hyperlink", NS).get("{" + NS["r"] + "}id")
        part_links = parts["word/_rels/footnotes.xml.rels"]
        self.assertEqual([(rel.get("Id"), rel.get("Target")) for rel in part_links],
                         [(href, "https://example.test/note")])
        self.assertIn("footnotes.xml", [rel.get("Target") for rel in parts["word/_rels/document.xml.rels"]])
        self.assertIn("/word/footnotes.xml", [entry.get("PartName") for entry in parts["[Content_Types].xml"]])
        for style in ("FootnoteText", "FootnoteReference"):
            self.assertIsNotNone(parts["word/styles.xml"].find(f"w:style[@w:styleId='{style}']", NS))
        rendered = wordfile.render(data)
        for shown in ("Footnotes", "Nested note.", "A note list item", 'href="https://example.test/note"'):
            self.assertIn(shown, rendered)

    def test_markdown_to_word(self):
        title = 'Città & "idee" 🙌'
        with zipfile.ZipFile(io.BytesIO(docexport.docx(MARKDOWN, title))) as archive:
            parts = {name: ET.fromstring(archive.read(name)) for name in archive.namelist()}
        self.assertEqual(set(parts), {
            "[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/numbering.xml",
            "word/_rels/document.xml.rels", "docProps/core.xml", "docProps/app.xml",
        })
        self.assertEqual(parts["docProps/core.xml"].findtext("dc:title", namespaces=NS), title)
        self.assertEqual(parts["docProps/app.xml"].tag,
                         "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}Properties")
        document = parts["word/document.xml"]
        styles = parts["word/styles.xml"]
        for level in range(1, 7):
            style = styles.find(f"w:style[@w:styleId='Heading{level}']", NS)
            self.assertEqual(style.find("w:pPr/w:outlineLvl", NS).get(W + "val"), str(level - 1))

        def shown(node):
            return "".join(node.itertext())

        paragraphs = {shown(p): p for p in document.findall("w:body/w:p", NS)}
        for label, style in (("Export heading", "Heading1"), ("Details", "Heading2"), ("Fifth level", "Heading5"),
                             ("Sixth level", "Heading6"), ("Quoted text", "Quote"),
                             ('    print("code")    return', "CodeBlock")):
            self.assertEqual(paragraphs[label].find("w:pPr/w:pStyle", NS).get(W + "val"), style)
        self.assertIn("☐ To do", paragraphs)
        self.assertIn("☑ Done", paragraphs)
        self.assertIn("[Remote alt] and [Local alt].", paragraphs)

        numbering = parts["word/numbering.xml"]
        lists = {}
        for label, level, abstract in (("List item", 0, "0"), ("Nested", 1, "0"), ("Nested number", 2, "1"),
                                       ("First number", 0, "1"), ("Second number", 0, "1")):
            num = paragraphs[label].find("w:pPr/w:numPr", NS)
            self.assertEqual(num.find("w:ilvl", NS).get(W + "val"), str(level))
            num_id = num.find("w:numId", NS).get(W + "val")
            lists[label] = numbering.find(f"w:num[@w:numId='{num_id}']", NS)
            self.assertEqual(lists[label].find("w:abstractNumId", NS).get(W + "val"), abstract)
        self.assertIs(lists["First number"], lists["Second number"])
        self.assertEqual(lists["First number"].find("w:lvlOverride/w:startOverride", NS).get(W + "val"), "6")
        self.assertEqual(lists["Nested number"].find("w:lvlOverride/w:startOverride", NS).get(W + "val"), "3")
        self.assertEqual({fmt.get(W + "val") for fmt in numbering.findall(".//w:numFmt", NS)}, {"bullet", "decimal"})

        rels = {rel.get("Id"): rel for rel in parts["word/_rels/document.xml.rels"] if rel.get("TargetMode") == "External"}
        hyperlinks = document.findall(".//w:hyperlink", NS)
        self.assertEqual({shown(link): rels[link.get("{" + NS["r"] + "}id")].get("Target") for link in hyperlinks},
                         {"link": "https://example.test/?a=1&b=2", "email": "mailto:hello@example.test"})
        self.assertEqual(len(rels), 2)
        for label, property_name in (("Bold text", "b"), ("italic", "i"), ("strike", "strike"), ("inline code", "rStyle")):
            run = next(run for run in document.findall(".//w:r", NS) if shown(run) == label)
            prop = run.find(f"w:rPr/w:{property_name}", NS)
            self.assertIsNotNone(prop)
            if property_name == "rStyle":
                self.assertEqual(prop.get(W + "val"), "Code")
        self.assertIn("città 🙌", shown(document))
        code = paragraphs['    print("code")    return']
        self.assertEqual(code.find("w:r/w:t", NS).get("{" + NS["xml"] + "}space"), "preserve")
        self.assertIsNotNone(code.find(".//w:br", NS))
        for path in (".//w:br", ".//w:pPr/w:pBdr/w:bottom"):
            self.assertIsNotNone(document.find(path, NS))
        header, row = document.findall(".//w:tbl/w:tr", NS)
        self.assertIsNotNone(header.find("w:trPr/w:tblHeader", NS))
        self.assertEqual([shown(cell) for cell in row.findall("w:tc", NS)], ["Table cell", "42", "Great"])
        self.assertEqual(len(header.findall(".//w:rPr/w:b", NS)), 3)
        self.assertEqual([jc.get(W + "val") for jc in row.findall(".//w:jc", NS)], ["right", "center"])
        self.assertIsNotNone(document.find(".//w:tblPr/w:tblBorders", NS))

    def _document(self, text):
        with zipfile.ZipFile(io.BytesIO(docexport.docx(text, "t"))) as archive:
            return ET.fromstring(archive.read("word/document.xml")), ET.fromstring(archive.read("word/styles.xml"))

    def test_reference_links_export_as_clickable_word_links(self):
        source = "Read [the **reference**][r].\n\n[r]: https://example.org/?a=1&b=2 'Title'"
        with zipfile.ZipFile(io.BytesIO(docexport.docx(source, "t"))) as archive:
            document = ET.fromstring(archive.read("word/document.xml"))
            rels = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
        link = document.find(".//w:hyperlink", NS)
        self.assertIsNotNone(link)
        self.assertEqual("".join(document.itertext()), "Read the reference.")
        rel = next(rel for rel in rels if rel.get("Id") == link.get("{" + NS["r"] + "}id"))
        self.assertEqual((rel.get("Target"), rel.get("TargetMode")), ("https://example.org/?a=1&b=2", "External"))

    def test_yaml_front_matter_does_not_export_as_text_or_rules(self):
        document, _ = self._document("---\ntitle: X\n---\n\n# Body")
        self.assertEqual("".join(document.itertext()), "Body")
        self.assertIsNone(document.find(".//w:pBdr", NS))
        document, _ = self._document("---\n\nBody\n---")
        self.assertEqual(len(document.findall(".//w:pBdr", NS)), 2)

    def _tables(self, text):
        document, _ = self._document(text)
        return [([int(col.get(W + "w")) for col in table.findall("w:tblGrid/w:gridCol", NS)], table)
                for table in document.findall(".//w:tbl", NS)]

    def test_body_text_is_arial_11_with_paragraph_spacing(self):
        # Regression: with no document defaults Google Docs showed every export in 10 pt Times New Roman, single
        # spaced, with no space between paragraphs.
        _, styles = self._document("One.\n\nTwo.")
        defaults = styles.find("w:docDefaults", NS)
        self.assertEqual(defaults.find("w:rPrDefault/w:rPr/w:rFonts", NS).get(W + "ascii"), "Arial")
        self.assertEqual(defaults.find("w:rPrDefault/w:rPr/w:sz", NS).get(W + "val"), "22")
        spacing = defaults.find("w:pPrDefault/w:pPr/w:spacing", NS)
        self.assertEqual((spacing.get(W + "after"), spacing.get(W + "line"), spacing.get(W + "lineRule")),
                         ("160", "276", "auto"))

    def test_table_columns_follow_their_content_and_fill_the_page(self):
        # Regression: every column had the same width, so a short label column took as much room as a long one.
        widths, table = self._tables(
            "| Tema | Prima: assetto attuale | Dopo |\n|---|---|---|\n"
            "| CdA | Da 6 a 9 membri, nominati con voto di lista e maggioranza qualificata dei soci | 5 membri |\n")[0]
        self.assertEqual(sum(widths), docexport._TEXT_WIDTH)
        self.assertGreater(widths[1], 2 * widths[0])
        self.assertGreater(widths[1], 2 * widths[2])
        self.assertEqual(table.find("w:tblPr/w:tblW", NS).get(W + "type"), "pct")
        self.assertEqual(table.find("w:tblPr/w:tblLayout", NS).get(W + "type"), "fixed")
        cells = table.findall("w:tr/w:tc", NS)
        self.assertEqual([int(c.find("w:tcPr/w:tcW", NS).get(W + "w")) for c in cells[:3]], widths)

    def test_table_width_comment_sets_word_grid_and_preferred_width(self):
        for shares, expected, percent in (("33.34% 50% 16.66%", [3121, 4680, 1559], "5000"),
                                          ("10.39% 20.39% 29.39%", [973, 1909, 2750], "3008")):
            with self.subTest(shares=shares):
                source = f"<!-- columns: {shares} -->\n\n| a | b | c |\n|---|---|---|"
                widths, table = self._tables(source)[0]
                self.assertEqual(widths, expected)
                preferred = table.find("w:tblPr/w:tblW", NS)
                self.assertEqual((preferred.get(W + "w"), preferred.get(W + "type")), (percent, "pct"))
                document, _ = self._document(source)
                self.assertEqual("".join(document.itertext()), "abc")

    def test_header_row_is_shaded_bold_and_repeated(self):
        _, table = self._tables("| A | B |\n|---|---|\n| x | y |\n")[0]
        header, row = table.findall("w:tr", NS)
        self.assertIsNotNone(header.find("w:trPr/w:tblHeader", NS))
        self.assertIsNone(row.find("w:trPr/w:tblHeader", NS))
        self.assertEqual({c.find("w:tcPr/w:shd", NS).get(W + "fill") for c in header.findall("w:tc", NS)},
                         {docexport._HEADER_FILL})
        self.assertEqual([c.find("w:tcPr/w:shd", NS) for c in row.findall("w:tc", NS)], [None, None])

    def test_number_columns_align_right_unless_the_markdown_says_otherwise(self):
        _, table = self._tables("| Nome | Importo | Quota | Nota |\n|---|---|:-:|---|\n"
                                "| Rossi | 1.000.000,00 | 36,5% | 12 soci |\n| Bianchi | (2.500) | 5% | — |\n| Verdi | — | 1% | x |\n")[0]
        for row in table.findall("w:tr", NS):
            aligns = [(c.find(".//w:jc", NS).get(W + "val") if c.find(".//w:jc", NS) is not None else "")
                      for c in row.findall("w:tc", NS)]
            self.assertEqual(aligns, ["", "right", "center", ""])

    def test_wide_number_table_steps_its_font_down_to_fit(self):
        # Regression: the 8-column money table of a real export wrapped every amount across two lines.
        def table(amounts):
            header = "| Investitore | " + " | ".join(f"Colonna {n}" for n in range(amounts)) + " |\n|"
            rows = "".join(f"| Investitore numero {n} con nome lungo | " + " | ".join(["3.750.000,00"] * amounts)
                           + " |\n" for n in range(3))
            return self._tables(header + "---|" * (amounts + 1) + "\n" + rows)[0]

        # Each table takes the largest size at which every amount stays on one line.
        for amounts, size in ((5, None), (6, 20), (7, 16)):
            widths, element = table(amounts)
            self.assertEqual(sum(widths), docexport._TEXT_WIDTH)
            sizes = {int(sz.get(W + "val")) for sz in element.findall(".//w:r/w:rPr/w:sz", NS)}
            self.assertEqual(sizes, {size} if size else set(), amounts)
            amount = docexport._text_width("3.750.000,00", size or docexport._BODY_SIZE, False)
            self.assertTrue(all(width > amount for width in widths[1:]), amounts)

    def test_long_link_does_not_squeeze_the_other_columns(self):
        # Review finding: one unbreakable 300-character link left the ID column narrower than its own padding.
        for length in (300, 40000):
            widths, _ = self._tables(f"| ID | Link |\n|---|---|\n| 7 | https://example.test/{'a' * length} |\n")[0]
            self.assertEqual(sum(widths), docexport._TEXT_WIDTH)
            self.assertGreater(widths[0], 2 * 100 + docexport._text_width("ID", docexport._BODY_SIZE, True))

    def test_no_break_spaces_inside_amounts_count_as_one_word(self):
        # Review finding: amounts grouped with U+00A0 were measured as separate words, so the table kept 11 pt.
        amount = "3\u00a0750\u00a0000,00"
        text = "| Key | " + " | ".join(["X"] * 7) + " |\n|" + "---|" * 8 + "\n| A | " + " | ".join([amount] * 7) + " |\n"
        widths, table = self._tables(text)[0]
        size = int(table.find(".//w:r/w:rPr/w:sz", NS).get(W + "val"))
        self.assertLess(size, docexport._BODY_SIZE)
        self.assertTrue(all(w > docexport._text_width(amount, size, False) for w in widths[1:]))

    def test_number_detection(self):
        for text in ("2027", "€2,5 mln", "1.000.000,00", "2,5 M€", "EUR 2,5 mln", "1\u202f000\u202f000,00 €",
                     "(2.500)", "36,5%", "-12", "3x"):
            self.assertTrue(docexport._NUMBER.fullmatch(text) and not docexport._DATE.fullmatch(text), text)
        for text in ("07.12.2026", "07/12/2026", "Q1 2026", "12 soci", "v2"):
            self.assertFalse(docexport._NUMBER.fullmatch(text) and not docexport._DATE.fullmatch(text), text)

    def test_narrow_table_keeps_body_size(self):
        _, table = self._tables("| A | B |\n|---|---|\n| 1 | 2 |\n")[0]
        self.assertIsNone(table.find(".//w:r/w:rPr/w:sz", NS))

    def test_adjacent_tables_stay_apart(self):
        document, _ = self._document("| A |\n|---|\n| 1 |\n\n| B |\n|---|\n| 2 |\n")
        body = list(document.find("w:body", NS))
        first = next(i for i, el in enumerate(body) if el.tag == W + "tbl")
        self.assertEqual(body[first + 1].find("w:pPr/w:pStyle", NS).get(W + "val"), "TableGap")
        self.assertEqual(body[first + 2].tag, W + "tbl")

    def test_list_items_sit_closer_than_paragraphs(self):
        document, _ = self._document("- one\n- two\n\nAfter.")
        styles = [p.find("w:pPr/w:pStyle", NS).get(W + "val") for p in document.findall("w:body/w:p", NS)]
        self.assertEqual(styles, ["ListParagraph", "ListParagraph", "Normal"])

    def test_other_html_keeps_its_text(self):
        rendered = '<p><unknown><u>underlined</u></unknown> <img alt="picture &amp; text"> <a href="file:///foo">file</a></p>'
        with mock.patch.object(docexport, "markdown", return_value=rendered):
            data = docexport.docx("", "")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            document = ET.fromstring(archive.read("word/document.xml"))
        self.assertEqual("".join(document.itertext()), "underlined [picture & text] file")
        self.assertIsNotNone(document.find(".//w:rPr/w:u", NS))
        self.assertIsNone(document.find(".//w:hyperlink", NS))


class DocExportRouteTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.path = "reports/Export sample.md"
        target = self.inst / "wisp" / "notes" / "docs" / self.path
        target.parent.mkdir()
        target.write_text(MARKDOWN, encoding="utf-8")
        conversion = mock.patch.object(docexport, "docx", return_value=DOCX_BYTES)
        self.convert = conversion.start()
        self.addCleanup(conversion.stop)

    def test_word_download_and_document_errors(self):
        url = "/app/v1/docs/wisp/word"
        r = self.api(url + "?path=reports/Export%20sample.md")
        self.assertEqual((r.status, r.body), (200, DOCX_BYTES))
        self.assertEqual(r.headers["Content-Type"],
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertEqual(r.headers["Content-Disposition"],
                         'attachment; filename="Export sample.docx"; filename*=UTF-8\'\'Export%20sample.docx')
        self.error(self.api(url + "?path=gone.md"), 404, "not_found")
        self.error(self.api(url), 400, "bad_request")
        self.error(self.api(url + "?path=../outside.md"), 409, "refused")
        with mock.patch.object(docs, "MAX_BYTES", 1):
            self.error(self.api(url + "?path=reports/Export%20sample.md"), 409, "too_big")
        self.convert.assert_called_once_with(MARKDOWN, "Export sample")

    def test_word_filename_escaping(self):
        cookie = self.paired()
        # Exercise the header with names outside the current document-name allowlist.
        for title, fallback, encoded in (('A "quote" \\ slash', "A _quote_ _ slash", "A%20%22quote%22%20%5C%20slash"),
                                         ("Città 🙌", "Citt_ _", "Citt%C3%A0%20%F0%9F%99%8C")):
            with self.subTest(title=title), mock.patch.object(docs, "NAME", re.compile(r".+")):
                filename = title + ".md"
                (self.inst / "wisp" / "notes" / "docs" / filename).write_text(MARKDOWN, encoding="utf-8")
                path = "/docs/wisp/word?path=" + urllib.parse.quote(filename, safe="")
                expected = f'attachment; filename="{fallback}.docx"; ' + "filename*=UTF-8''" + encoded + ".docx"
                for response in (self.api("/app/v1" + path), self.req(path, cookie=cookie)):
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers["Content-Disposition"], expected)

    def test_google_accounts_and_export(self):
        url = "/app/v1/docs/wisp/google"
        account = {"scope": google.DRIVE_FILE, "address": "test@example.test"}
        with mock.patch.object(google, "accounts", return_value={"work": account}), \
                mock.patch.object(gdocs, "export", return_value={"id": "test-file", "url": GOOGLE_URL}) as export:
            self.assertEqual(self.get(url), {"accounts": [
                {"alias": "work", "email": "test@example.test", "ready": True, "why": ""}]})
            self.assertEqual(self.get(url, method="POST", data={"path": self.path, "account": "work"}),
                             {"url": GOOGLE_URL})
        self.convert.assert_called_once_with(MARKDOWN, "Export sample")
        export.assert_called_once_with("work", "Export sample", DOCX_BYTES)

    def test_google_export_errors(self):
        url = "/app/v1/docs/wisp/google"
        self.error(self.api(url, "POST", {"path": self.path, "account": []}), 400, "bad_request")
        self.error(self.api(url, "POST", {"path": "gone.md", "account": "work"}), 404, "not_found")
        for failure, status, code in ((google.AccountError("missing grant"), 409, "refused"),
                                      (google.ApiError(503, "failed"), 502, "google"),
                                      (ValueError("Invalid Google account alias."), 400, "bad_request")):
            with self.subTest(code=code), mock.patch.object(gdocs, "export", side_effect=failure):
                self.error(self.api(url, "POST", {"path": self.path, "account": "work"}), status, code)

    def test_missing_drive_file_answers_with_its_fix_steps(self):
        """The reported refusal ("Google account 'axyon' lacks drive.file …") came as text only; the account list and
        the refused export now carry the steps as data (fix) the apps and web UI turn into buttons."""
        url = "/app/v1/docs/wisp/google"
        account = {"scope": google.GMAIL, "address": "op@example.test", "client": "work"}
        env = {"GMAIL_WORK_CLIENT_ID": "123456789012-abc.apps.googleusercontent.com", "GMAIL_WORK_CLIENT_SECRET": "SECRETVALUE"}
        want = {"kind": "google_scope", "alias": "work", "address": "op@example.test", "client": "work",
                "command": "shaft google login work op@example.test", "web": False, "scope": "drive.file",
                "console": "https://console.cloud.google.com/auth/scopes?project=123456789012"}
        with mock.patch.object(google, "accounts", return_value={"work": account}), \
                mock.patch.object(google, "account", return_value=account), \
                mock.patch.object(core, "secrets_env", return_value=env):
            row, = self.get(url)["accounts"]
            self.assertFalse(row["ready"])
            self.assertIn("lacks drive.file", row["why"])
            self.assertEqual(row["fix"], want)
            r = self.api(url, "POST", {"path": self.path, "account": "work"})
            self.error(r, 409, "refused")
            self.assertEqual(json.loads(r.body)["error"]["fix"], want)
            self.assertNotIn("SECRETVALUE", r.body.decode())     # a project number at most, never a credential

    def test_web_exports_use_pairing_and_google_post_checks_csrf(self):
        cookie = self.paired()
        word = self.req("/docs/wisp/word?path=reports/Export%20sample.md", cookie=cookie)
        self.assertEqual((word.status, word.body), (200, DOCX_BYTES))
        url = "/docs/wisp/google"
        body = json.dumps({"path": self.path, "account": "work"}).encode()
        headers = {"sec-fetch-site": "same-origin", "content-type": "application/json"}
        with mock.patch.object(google, "accounts", return_value={}), \
                mock.patch.object(gdocs, "export", return_value={"url": GOOGLE_URL}) as export:
            self.assertEqual(json.loads(self.req(url, cookie=cookie).body), {"accounts": []})
            self.assertEqual(self.req(url, "POST", cookie=cookie, body=body, headers=headers).status, 403)
            headers["x-csrf-token"] = self.csrf(cookie)
            self.assertEqual(self.req(url, "POST", cookie=cookie, body=body,
                                      headers={**headers, "sec-fetch-site": "cross-site"}).status, 403)
            export.assert_not_called()
            response = self.req(url, "POST", cookie=cookie, body=body, headers=headers)
            self.assertEqual((response.status, json.loads(response.body)), (200, {"url": GOOGLE_URL}))
            export.assert_called_once_with("work", "Export sample", DOCX_BYTES)


class GoogleDocsUploadTest(unittest.TestCase):
    def test_upload_imports_docx_as_a_google_document(self):
        with mock.patch.object(google, "account", return_value={"scope": google.DRIVE_FILE}), \
                mock.patch.object(core, "secrets_env", return_value={}), \
                mock.patch.object(google.Account, "upload", return_value={"id": "test-file"}) as upload:
            result = gdocs.export("work", "Export sample", DOCX_BYTES)
        self.assertEqual(result, {"id": "test-file", "url": GOOGLE_URL})
        upload.assert_called_once()
        method, url, body, content_type = upload.call_args.args
        self.assertEqual((method, url), ("POST", google.DRIVE_CREATE))
        self.assertEqual(upload.call_args.kwargs, {"uploadType": "multipart", "fields": "id"})
        self.assertTrue(content_type.startswith("multipart/related; boundary="))
        self.assertIn(b'{"name": "Export sample", "mimeType": "application/vnd.google-apps.document"}', body)
        self.assertIn(f"Content-Type: {docexport.DOCX}\r\n\r\n".encode() + DOCX_BYTES, body)

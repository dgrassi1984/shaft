"""Marked PDF sends through the paired API, and synthetic PDFs through the isolated worker."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from supervisor import pdfmarks, pyenv, web_chat
from supervisor.tests import test_app_api

PDF = b"%PDF-1.7 synthetic source"
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
PNG = PNG_HEADER + struct.pack(">II", 20, 30) + b"\0" * 9
DIGEST = hashlib.sha256(PDF).hexdigest()


class MarkedSendTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.source = self.inst / "wisp" / "notes" / "Example & notes.pdf"
        self.source.write_bytes(PDF)
        self.url = "/app/v1/file/instance/wisp?path=" + urllib.parse.quote("notes/" + self.source.name)
        self.saved = self.inst / "wisp" / "attachments" / "from-operator"

    def marked(self, files=(("page-2.png", PNG),), bearer=True, **fields):
        form = {"mid": "marked-1", "source": self.url, "sha256": DIGEST, "page_count": "2", **fields}
        body = b"".join(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                        for k, v in form.items())
        for name, data in files:
            body += (f'--B\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                     'Content-Type: image/png\r\n\r\n').encode() + data + b"\r\n"
        return self.api("/app/v1/chat/wisp/marked", "POST", bearer=bearer, body=body + b"--B--\r\n",
                        headers={"content-type": "multipart/form-data; boundary=B"})

    @contextmanager
    def composed(self, original, count, marks):
        self.assertEqual((original, count, marks), (PDF, 2, {2: PNG}))
        picture = self.sup / "page-002.png"
        picture.write_bytes(b"synthetic picture")
        yield PDF + b" appended", [(2, picture)], "incremental"

    def test_changed_source_returns_conflict_without_composing_or_storing(self):
        self.source.write_bytes(PDF + b" changed")
        with mock.patch.object(pdfmarks, "compose") as compose:
            self.error(self.marked(), 409, "changed")
            compose.assert_not_called()
        self.assertFalse(self.saved.exists())
        self.assertIsNone(web_chat.from_chat("wisp"))

    def test_unpaired_wrong_instance_and_urls_outside_the_file_routes(self):
        chat = self.chat([])
        web_chat.save({**chat, "instance": "other"})
        self.message("2026-12-01T12:00:00", "example.md", "Example", frm="other")
        self.error(self.marked(bearer=False), 401, "unpaired")
        for source in ("/app/v1/file/instance/other?path=notes%2Fexample.pdf",
                       f"/app/v1/file/chat/{chat['id']}/0/0", "/app/v1/file/message/example.md/0"):
            with self.subTest(source=source):
                self.error(self.marked(source=source), 404, "not_found")
        for source in ("https://example.com" + self.url, "//example.com" + self.url,
                       "/app/v1/file/instance/wisp?path=notes%2F%2e%2e%2Fx.pdf",
                       "/app/v1/file/message/%2e%2e%2Fexample.md/0", self.url + "&path=other.pdf"):
            with self.subTest(source=source):
                self.error(self.marked(source=source), 400, "bad_request")
        self.assertFalse(self.saved.exists())

    def test_bad_mark_uploads_are_rejected_before_composing(self):
        for files in ([], [("page-2.png", b"no")], [("page-2.png", b"")], [("page-3.png", PNG)],
                      [("page-2.png", PNG)] * 2, [("page-2.png", PNG), ("page-2.png", b"")],
                      [("page-2.png", PNG_HEADER + struct.pack(">II", 4097, 1) + b"\0" * 9)],
                      [(f"page-{n}.png", PNG) for n in range(1, 202)]):
            with self.subTest(files=len(files)), mock.patch.object(pdfmarks, "compose") as compose:
                self.error(self.marked(files=files, page_count="200" if len(files) > 200 else "2"), 400, "bad_marks")
                compose.assert_not_called()

    def test_repeat_stores_one_message_and_one_set_of_files_and_feed_shows_only_pdf(self):
        with mock.patch.object(pdfmarks, "compose", side_effect=self.composed) as compose:
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: self.marked(text="Please check.", surface='{"on":"ipad"}'), range(2)))
            self.assertEqual([r.status for r in results], [200, 200], [r.body for r in results])
            self.assertCountEqual([json.loads(r.body)["said"] for r in results],
                                  ["already sent to wisp", "sent to wisp"])
            self.source.unlink()
            self.assertEqual(self.marked().status, 200)
            self.assertIn(compose.call_count, (1, 2))
        chat = web_chat.from_chat("wisp")
        turn, = chat["turns"]
        pdf, = turn["attachments"]
        picture = Path(pdf["path"]).with_name("Example & notes (marked)-page-002.png")
        self.assertCountEqual([p.name for p in self.saved.glob("*/*")], [pdf["name"], picture.name])
        self.assertEqual(picture.read_bytes(), b"synthetic picture")
        self.assertEqual(Path(pdf["path"]).read_bytes(), PDF + b" appended")
        self.assertIn("notes/Example & notes.pdf", turn["content"])
        self.assertIn("page 2 of 2", turn["content"])
        self.assertIn(picture.name, turn["content"])
        self.assertEqual(turn["surface"]["on"], "ipad")
        feed = self.get("/app/v1/chat/wisp")
        item, = [item for item in feed["items"] if item.get("mid") == "marked-1"]
        self.assertEqual(item["text"], "Please check.")
        self.assertEqual([a["name"] for a in item["attachments"]], ["Example & notes (marked).pdf"])

        chat.update(state="ended", reply=None, mids=[])
        web_chat.save(chat)
        with mock.patch.object(pdfmarks, "compose") as compose:
            response = self.marked()
            self.assertEqual(json.loads(response.body)["said"], "already sent to wisp")
            compose.assert_not_called()

    def test_chat_and_message_urls_use_the_downloads_and_keep_an_existing_marked_suffix(self):
        self.source.rename(self.source.with_name("Example(marked).pdf"))
        path = self.source.with_name("Example(marked).pdf")
        attachment = {"name": path.name, "path": str(path), "bytes": len(PDF)}
        chat = self.chat([test_app_api.turn("assistant", "2026-12-01T12:00:00", attachments=[attachment])])
        file = "example #1.md"
        self.message("2026-12-01T12:00:00", file, "Example", attachments=[attachment])
        urls = (f"/app/v1/file/chat/{chat['id']}/0/0", f"/app/v1/file/message/{urllib.parse.quote(file)}/0")
        for number, source in enumerate(urls):
            with self.subTest(source=source), mock.patch.object(pdfmarks, "compose", side_effect=self.composed):
                cid = self.chat([], cid=f"web-{number:016x}")["id"]
                response = self.marked(source=source, cid=cid, mid=f"file-{number}")
                self.assertEqual(response.status, 200, response.body)
                self.assertEqual(web_chat.load(cid)["turns"][0]["attachments"][0]["name"], path.name)

    def test_marked_interjection_contains_picture_paths(self):
        first = self.send(text="Start", mid="first")
        self.assertEqual(first.status, 200, first.body)
        with (mock.patch.object(pdfmarks, "compose", side_effect=self.composed),
              mock.patch.object(web_chat, "_post", return_value=(202, {})) as post):
            response = self.marked()
        self.assertEqual(response.status, 200, response.body)
        self.assertIn("Example & notes (marked)-page-002.png", post.call_args.args[2]["messages"][-1]["content"])

    def test_editing_a_marked_message_queued_while_stopping_keeps_picture_paths(self):
        first = self.send(text="Start", mid="first")
        self.assertEqual(first.status, 200, first.body)
        cid = web_chat.from_chat("wisp")["id"]
        relay = web_chat.Relay(cid)
        relay.stopped = True
        with (mock.patch.dict(web_chat._relays, {cid: relay}),
              mock.patch.object(pdfmarks, "compose", side_effect=self.composed)):
            response = self.marked()
            self.assertEqual(response.status, 200, response.body)
            queued, = web_chat.load(cid)["queued"]
            self.assertEqual(queued["shown"], "")
            web_chat.requeue("wisp", "marked-1", "Corrected words")
            web_chat._finish(relay, "Stopped", [], None, 0)
        edited = web_chat.load(cid)["turns"][-1]
        self.assertEqual(edited["shown"], "Corrected words")
        self.assertEqual(edited["content"], "Corrected words\n\n" + queued["content"])
        self.assertEqual(edited["attachments"], queued["attachments"])

    def pictures(self):
        return sorted(p.name for p in self.saved.glob("*/*.png"))

    def test_pictures_go_after_an_answer_and_not_after_a_stopped_or_failed_one(self):
        with mock.patch.object(pdfmarks, "compose", side_effect=self.composed):
            self.assertEqual(self.marked().status, 200)
        cid = web_chat.from_chat("wisp")["id"]
        name = "Example & notes (marked)-page-002.png"
        relay = web_chat.Relay(cid)
        relay.stopped = True
        web_chat._finish(relay, "Half an ans", [], None, 0)
        self.assertEqual(self.pictures(), [name])
        for n, (answer, error, left) in enumerate((("", "test failure", [name]), ("", None, [name]), ("I read it.", None, []))):
            with self.subTest(answer=answer, error=error):
                self.assertEqual(self.send(text="Go on", mid=f"go-{n}").status, 200)
                web_chat._finish(web_chat.Relay(cid), answer, [], error, 0)
                self.assertEqual(web_chat.load(cid)["state"], "idle")
                self.assertEqual(self.pictures(), left)
        self.assertEqual([p.name for p in self.saved.glob("*/*")], ["Example & notes (marked).pdf"])

    def test_retry_sends_the_marked_pdf_and_its_pictures_again(self):
        """Retry sent the words alone: the reply never saw the PDF, answered, and the pictures were deleted unread."""
        with mock.patch.object(pdfmarks, "compose", side_effect=self.composed):
            self.assertEqual(self.marked(text="Signed, send it").status, 200)
        cid = web_chat.from_chat("wisp")["id"]
        first = web_chat.load(cid)["turns"][0]
        name = "Example & notes (marked)-page-002.png"
        for n in range(2):                              # a retry that fails is retried too
            web_chat._finish(web_chat.Relay(cid), "", [], "test failure", 0, tools=False, error_kind="interrupted")
            failed = len(web_chat.load(cid)["turns"]) - 1
            self.assertEqual(self.send(text="Signed, send it", mid=f"again-{n}", retry_of=str(failed)).status, 200)
            chat = web_chat.load(cid)
            self.assertTrue(chat["turns"][failed]["retried"])
            again = chat["turns"][-1]
            self.assertEqual((again["attachments"], again["pictures"]), (first["attachments"], first["pictures"]))
            read = web_chat._api_messages(chat)
            self.assertEqual(len(read), 1)
            self.assertIn(name, read[0]["content"])
            self.assertIn("Example & notes (marked).pdf", read[0]["content"])
            self.assertEqual(self.pictures(), [name])
        web_chat._finish(web_chat.Relay(cid), "I read it.", [], None, 0)
        self.assertEqual(self.pictures(), [])

    def test_a_folded_message_without_its_file_list_is_not_folded(self):
        with mock.patch.object(pdfmarks, "compose", side_effect=self.composed):
            self.assertEqual(self.marked(text="Signed").status, 200)
        cid = web_chat.from_chat("wisp")["id"]
        web_chat._finish(web_chat.Relay(cid), "", [], "test failure", 0, tools=False, error_kind="interrupted")
        chat = web_chat.load(cid)
        del chat["turns"][0]["file_lines"]              # sent before the server kept it
        web_chat.save(chat)
        self.assertEqual(self.send(text="Signed", mid="again", retry_of="1").status, 200)
        self.assertIn("(marked).pdf", web_chat._api_messages(web_chat.load(cid))[0]["content"])

    def test_pictures_stay_when_the_reply_ran_out_of_steps(self):
        from supervisor import api
        for ended in ("steps", "repeating"):
            with self.subTest(ended=ended):
                with mock.patch.object(pdfmarks, "compose", side_effect=self.composed):
                    self.assertEqual(self.marked(mid=f"marked-{ended}").status, 200)
                cid = web_chat.from_chat("wisp")["id"]
                web_chat._finish(web_chat.Relay(cid), api.no_answer({"ended_by": ended}), [], None, 0)
                self.assertEqual(len(self.pictures()), 1)
                self.assertEqual(self.send(text="Go on", mid=f"on-{ended}").status, 200)
                web_chat._finish(web_chat.Relay(cid), "I read it.", [], None, 0)
                self.assertEqual(self.pictures(), [])

    def test_a_stop_before_a_cancelled_messages_files_go_does_not_keep_them(self):
        self.assertEqual(self.send(text="Start", mid="first").status, 200)
        cid = web_chat.from_chat("wisp")["id"]
        relay = web_chat.Relay(cid)
        relay.stopped = True
        with (mock.patch.dict(web_chat._relays, {cid: relay}),
              mock.patch.object(pdfmarks, "compose", side_effect=self.composed)):
            self.assertEqual(self.marked().status, 200)
            with mock.patch.object(web_chat, "_remove_files", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                web_chat.unqueue("wisp", "marked-1", cid=cid)
            self.assertEqual(len(list(self.saved.glob("*/*"))), 2)
            web_chat._finish(relay, "Stopped", [], None, 0)
        self.assertEqual(list(self.saved.glob("*/*")), [])
        self.assertNotIn("cancelled_files", web_chat.load(cid))

    def test_pictures_of_a_message_the_answer_did_not_read_stay(self):
        for heard, left in ((0, 1), (None, 1), (1, 0)):
            with self.subTest(heard=heard):
                cid = self.chat([], cid=f"web-{(heard or 0) + (heard is None) * 7:016x}")["id"]
                self.assertEqual(self.send(text="Start", mid=f"first-{heard}", cid=cid).status, 200)
                with (mock.patch.object(pdfmarks, "compose", side_effect=self.composed),
                      mock.patch.object(web_chat, "_post", return_value=(202, {}))):
                    self.assertEqual(self.marked(mid=f"marked-{heard}", cid=cid).status, 200)
                before = len(self.pictures())
                web_chat._finish(web_chat.Relay(cid), "Done", [], None, heard)
                self.assertEqual(len(self.pictures()), before - 1 + left)

    def test_cancelling_a_queued_marked_message_deletes_its_files_only(self):
        self.assertEqual(self.send(text="Start", mid="first").status, 200)
        cid = web_chat.from_chat("wisp")["id"]
        relay = web_chat.Relay(cid)
        relay.stopped = True
        with (mock.patch.dict(web_chat._relays, {cid: relay}),
              mock.patch.object(pdfmarks, "compose", side_effect=self.composed)):
            self.assertEqual(self.marked().status, 200)
            self.assertEqual(len(list(self.saved.glob("*/*"))), 2)
            web_chat.unqueue("wisp", "marked-1", cid=cid)
        self.assertEqual(list(self.saved.glob("*/*")), [])
        self.assertEqual(self.source.read_bytes(), PDF)

    def test_queued_pictures_go_with_the_answer_to_the_queue(self):
        self.assertEqual(self.send(text="Start", mid="first").status, 200)
        cid = web_chat.from_chat("wisp")["id"]
        relay = web_chat.Relay(cid)
        relay.stopped = True
        with (mock.patch.dict(web_chat._relays, {cid: relay}),
              mock.patch.object(pdfmarks, "compose", side_effect=self.composed)):
            self.assertEqual(self.marked().status, 200)
            web_chat._finish(relay, "Stopped", [], None, 0)
        self.assertEqual(len(self.pictures()), 1)
        self.assertEqual(web_chat.load(cid)["state"], "replying")
        web_chat._finish(web_chat.Relay(cid), "I read it.", [], None, 0)
        self.assertEqual(self.pictures(), [])

    def test_missing_uv_is_retryable(self):
        with mock.patch.object(pyenv, "uv_binary", side_effect=RuntimeError("uv is not installed")):
            err = self.error(self.marked(), 503, "unavailable")
        self.assertIn("uv is not installed", err["message"])
        self.assertFalse(self.saved.exists())


# These scripts use the worker interpreter. The unittest runner stays stdlib-only.
BUILD_PDF = """
import pymupdf as p
with p.open() as doc:
    for rotation in (0, 90, 180, 270, 90, 0):
        page = doc.new_page(width=400, height=320)
        page.set_cropbox(p.Rect(48, 36, 348, 236))
        page.draw_rect(page.rect, color=None, fill=(0, 1, 0))
        page.insert_text((100, 100), "Synthetic original")
        if page.number == 4:
            widget = p.Widget()
            widget.field_name = "example"
            widget.field_type = p.PDF_WIDGET_TYPE_TEXT
            widget.rect = p.Rect(2, 2, 298, 198)
            widget.fill_color = (0, 0, 1)
            page.add_widget(widget)
        page.set_rotation(rotation)
        if page.number == 5:
            continue
        w, h = int(page.rect.width), int(page.rect.height)
        ink = p.Pixmap(p.csRGB, p.IRect(0, 0, w, h), True)
        ink.clear_with()
        ink.set_rect(p.IRect(8, 8, 48, 48), (255, 0, 0, 255))
        ink.save(f"mark-{page.number + 1}.png")
    doc.save("original.pdf")
    doc.save("locked.pdf", encryption=p.PDF_ENCRYPT_AES_256, user_pw="example", owner_pw="example-owner")
"""

CHECK_PDF = """
from pathlib import Path
import pymupdf as p

original = Path("original.pdf").read_bytes()
result = Path("marked.pdf").read_bytes()
assert result.startswith(original) and len(result) > len(original)
with p.open("original.pdf") as before, p.open("marked.pdf") as after:
    assert before.page_count == after.page_count == 6
    assert before[5].read_contents() == after[5].read_contents()
    assert before[5].rect == after[5].rect
    for index in range(5):
        page = after[index]
        assert page.cropbox == before[index].cropbox
        assert page.rotation == before[index].rotation
        pic = p.Pixmap(f"page-{index + 1:03d}.png")
        assert max(pic.width, pic.height) <= 1568
        red = (255, 0, 0)
        assert pic.pixel(40, 40) == red, (index, pic.pixel(40, 40))
        assert pic.pixel(pic.width - 40, 40) != red
        assert pic.pixel(40, pic.height - 40) != red
        if index < 4:
            assert pic.pixel(130, 130) == (0, 255, 0)
            assert page.get_pixmap().pixel(20, 20) == red
            assert not page.annot_xrefs()
        else:
            assert page.first_widget.field_name == "example"
            assert page.first_annot.type[0] == p.PDF_ANNOT_STAMP
            assert page.first_annot.flags & p.PDF_ANNOT_IS_PRINT
            assert pic.pixel(130, 130) == (0, 0, 255)
"""


# One page per rotation and kind of page: a highlight, a filled field over the whole page. The field's is last once.
BUILD_STAMPED = """
import pymupdf as p
with p.open() as doc:
    for kind in ("highlight", "field"):
        for rotation in (0, 90, 180, 270):
            page = doc.new_page(width=300, height=200)
            page.insert_text((50, 100), "Synthetic original")
            if kind == "highlight":
                page.add_highlight_annot(p.Rect(50, 90, 120, 105))
            else:
                widget = p.Widget()
                widget.field_name = f"example{rotation}"
                widget.field_type = p.PDF_WIDGET_TYPE_TEXT
                widget.rect = p.Rect(2, 2, 298, 198)
                widget.fill_color = (1, 1, .8)
                page.add_widget(widget)
            page.set_rotation(rotation)
            w, h = int(page.rect.width), int(page.rect.height)
            ink = p.Pixmap(p.csRGB, p.IRect(0, 0, w, h), True)
            ink.clear_with()
            ink.set_rect(p.IRect(w // 10, h // 20, w * 3 // 10, h // 8), (255, 0, 0, 255))
            ink.save(f"mark-{page.number + 1}.png")
    doc.save("original.pdf")
"""

# PDFKit, the engine of Preview, iPhone and iPad, without a window.
DRAW_WITH_PDFKIT = """
ObjC.import("PDFKit"); ObjC.import("AppKit");
function run(args) {
    const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(args[0]));
    for (let i = 0; i < doc.pageCount; i++) {
        const page = doc.pageAtIndex(i), box = page.boundsForBox($.kPDFDisplayBoxCropBox).size;
        const size = page.rotation % 180 ? $.NSMakeSize(box.height, box.width) : $.NSMakeSize(box.width, box.height);
        const rep = $.NSBitmapImageRep.imageRepWithData(page.thumbnailOfSizeForBox(size, $.kPDFDisplayBoxCropBox).TIFFRepresentation);
        rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({})).writeToFileAtomically(`${args[1]}/kit-${i + 1}.png`, true);
    }
}
"""

FIND_INK = """
import sys, pymupdf as p
for name in sys.argv[1:]:
    pic = p.Pixmap(name)
    red = [(x, y) for y in range(pic.height) for x in range(pic.width)
           if pic.pixel(x, y)[0] > 200 and max(pic.pixel(x, y)[1:3]) < 90]
    assert red, f"{name}: the ink is missing"
    xs, ys = zip(*red)
    found = min(xs) / pic.width, min(ys) / pic.height, (max(xs) + 1) / pic.width, (max(ys) + 1) / pic.height
    assert max(abs(a - b) for a, b in zip(found, (.1, .05, .3, .125))) < .02, f"{name}: the ink is at {found}"
"""


class PdfWorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.python = os.environ.get("SHAFT_TEST_PDF_PYTHON", sys.executable)
        probe = subprocess.run([cls.python, "-I", "-c", "import pymupdf"], capture_output=True)
        if probe.returncode:
            raise unittest.SkipTest("PyMuPDF is missing. Set SHAFT_TEST_PDF_PYTHON to the PDF worker venv's Python.")

    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="shaft-pdf-test-")))
        self.run_worker("-c", BUILD_PDF)

    def run_worker(self, *args):
        return subprocess.run([self.python, "-I", *args], cwd=self.scratch, check=True, capture_output=True,
                              text=True, timeout=9)

    def compose(self, pages=6, limit=20 * 1024 * 1024):
        self.run_worker(str(pdfmarks.WORKER), str(pages), str(limit))
        return json.loads((self.scratch / "result.json").read_text())

    def test_rotated_offset_crops_widget_transparency_and_incremental_prefix(self):
        self.assertEqual(self.compose(), {"status": "incremental"})
        try:
            self.run_worker("-c", CHECK_PDF)
        except subprocess.CalledProcessError as e:
            self.fail(e.stderr)

    def test_the_ink_is_where_it_was_drawn_for_the_instance_and_in_preview(self):
        """The stamp's 1 by 1 box: PDFKit squeezed the signature into a square in the middle of the page. And a field
        on the last page hid the signature in the picture the instance reads."""
        self.run_worker("-c", BUILD_STAMPED)
        for mark in self.scratch.glob("mark-*.png"):
            if int(mark.stem[5:]) > 8:
                mark.unlink()
        self.assertEqual(self.compose(8), {"status": "incremental"})
        pictures = [f"page-{n:03d}.png" for n in range(1, 9)]
        if sys.platform == "darwin":
            drawn = subprocess.run(["osascript", "-l", "JavaScript", "-e", DRAW_WITH_PDFKIT,
                                    str(self.scratch / "marked.pdf"), str(self.scratch)],
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(drawn.returncode, 0, drawn.stderr)
            pictures += [f"kit-{n}.png" for n in range(1, 9)]
        try:
            self.run_worker("-c", FIND_INK, *pictures)
        except subprocess.CalledProcessError as e:
            self.fail(e.stderr)

    def test_repaired_pdf_reports_full_save_and_enforces_maximum_size(self):
        self.assertEqual(self.compose(limit=128)["status"], "too_large")
        original = self.scratch / "original.pdf"
        data, replaced = re.subn(rb"startxref\s+\d+\s+%%EOF", b"startxref\n0\n%%EOF", original.read_bytes())
        self.assertEqual(replaced, 1)
        original.write_bytes(data)
        self.assertEqual(self.compose(), {"status": "full"})

    def test_an_empty_picture_is_refused_so_a_lost_signature_is_never_sent_unsaid(self):
        self.run_worker("-c", "import pymupdf; p = pymupdf.Pixmap('mark-3.png'); p.clear_with(0); "
                        "p.set_alpha(bytes(p.width * p.height)); p.save('mark-3.png')")
        self.assertEqual(self.compose(), {"status": "bad_marks", "message": "The picture for page 3 has no marks on it."})

    def test_unreadable_password_page_count_and_aspect_ratio(self):
        self.assertEqual(self.compose(7)["status"], "bad_marks")
        for n in (1, 3, 4, 5):
            (self.scratch / f"mark-{n}.png").unlink()
        (self.scratch / "mark-2.png").rename(self.scratch / "mark-1.png")
        self.assertIn("aspect ratio", self.compose()["message"])
        (self.scratch / "locked.pdf").replace(self.scratch / "original.pdf")
        self.assertEqual(self.compose(), {"status": "unreadable", "message": "The PDF needs a password."})
        (self.scratch / "original.pdf").write_bytes(b"unreadable")
        self.assertEqual(self.compose()["status"], "unreadable")

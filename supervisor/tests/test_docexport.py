"""Word and Google Docs exports through the paired app and web routes."""
from __future__ import annotations

import io
import json
import subprocess
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from supervisor import core, docexport, docs, gdocs, google
from supervisor.tests import test_app_api

MARKDOWN = """# Export heading

**Bold text**

- List item

| Column |
| ------ |
| Table cell |

```python
print("code")
```
"""
DOCX_BYTES = b"PK\x03\x04test"
GOOGLE_URL = "https://docs.google.com/document/d/test-file/edit"


class DocxTest(unittest.TestCase):
    @unittest.skipUnless(Path("/usr/bin/textutil").is_file(), "/usr/bin/textutil is absent")
    def test_markdown_to_word(self):
        data = docexport.docx(MARKDOWN, "Export sample")
        self.assertTrue(data.startswith(b"PK\x03\x04"))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            xml = archive.read("word/document.xml")
        self.assertIn(b"Export heading", xml)
        self.assertIn(b"Table cell", xml)

    def test_textutil_failure_includes_exit_code_and_stderr(self):
        for code in (0, 7):
            with self.subTest(code=code), mock.patch.object(
                    docexport.subprocess, "run",
                    return_value=subprocess.CompletedProcess([], code, b"", b"conversion failed")) as run:
                with self.assertRaisesRegex(docexport.ConversionError, f"exit code {code}.*conversion failed"):
                    docexport.docx(MARKDOWN, "Export sample")
                self.assertEqual(run.call_args.kwargs["timeout"], 60)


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
        self.assertEqual(r.headers["Content-Disposition"], 'attachment; filename="Export sample.docx"')
        self.error(self.api(url + "?path=gone.md"), 404, "not_found")
        self.error(self.api(url), 400, "bad_request")
        self.error(self.api(url + "?path=../outside.md"), 409, "refused")
        with mock.patch.object(docs, "MAX_BYTES", 1):
            self.error(self.api(url + "?path=reports/Export%20sample.md"), 409, "too_big")
        self.convert.assert_called_once_with(MARKDOWN, "Export sample")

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

"""#57: browse and download current instance files through the paired web routes."""
import html
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, urlencode
from unittest import mock

from supervisor import actions, core, doc_comments, docs, web, web_chat, web_views
from supervisor.tests.test_web import ME, WebTest


class FilesTest(WebTest):
    def setUp(self):
        super().setUp()
        self.root = self.sup / "files-fixture"
        self.root.mkdir()
        for patch in (mock.patch.object(web, "_names", return_value=["wisp"]),
                      mock.patch.object(core, "instance_root", return_value=self.root),
                      mock.patch.object(docs, "instance_root", return_value=self.root),
                      mock.patch.object(web_chat, "SUP_DIR", self.sup)):
            patch.start()
            self.addCleanup(patch.stop)
        self.cookie = self.paired()

    def get(self, tab="files", path="", extra=""):
        return self.req(f"/i/wisp/{tab}?path={quote(path, safe='')}{extra}", cookie=self.cookie)

    def test_issue_57_download_bytes_and_utf8_filename(self):
        """Reverting #57 loses raw nested downloads, UTF-8 names and successful empty files."""
        (self.root / "notes" / "docs").mkdir(parents=True)
        for filename, data in (("caffè.md", b"# current\n"), ("empty.bin", b"")):
            path = "notes/docs/" + filename
            (self.root / path).write_bytes(data)
            r = self.get("file", path)
            self.assertEqual((r.status, r.body), (200, data))
            self.assertEqual(r.headers["Content-Disposition"], "attachment; filename*=UTF-8''" + quote(filename))
            self.assertEqual(r.headers["Content-Type"], "application/octet-stream")

    def test_issue_57_text_open_and_binary_download(self):
        """Reverting #57 prevents safe plain-text reading; active markup must never execute."""
        for filename, data in (("page.html", b"<script>alert(1)</script>"), ("image.png", b"\x89PNG\r\n\x1a\n")):
            (self.root / filename).write_bytes(data)
            r = self.get("file", filename, "&open=1")
            self.assertEqual((r.status, r.body), (200, data))
            self.assertEqual(r.headers["Content-Type"], "text/plain; charset=utf-8" if filename.endswith("html")
                             else "application/octet-stream")
            self.assertEqual(r.headers["Content-Security-Policy"], web.CSP)
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_issue_57_exclusions_traversal_and_links(self):
        """Reverting #57 removes explicit refusals and the filtered, link-safe listing."""
        for name in ("secrets", ".git", "mail", "gdrive", ".browser"):
            # Synthetic fixtures only, never the workspace's runtime directories.
            (self.root / name).mkdir()
            (self.root / name / "private.txt").write_text("private")
        (self.root / "config.env").write_text("private")
        (self.root / "escape").symlink_to(self.sup, target_is_directory=True)
        (self.root / "visible.txt").write_text("ok")
        (self.root / "alias").symlink_to(self.root / "visible.txt")
        (self.root / "nested").mkdir()
        (self.root / "nested" / "CONFIG.ENV").write_text("private")
        for path in ("secrets/private.txt", ".git/private.txt", "mail/private.txt", "gdrive/private.txt", ".browser/private.txt",
                     "config.env", "../outside", str(self.sup), "escape/outside", "alias", "x/../visible.txt",
                     "nested/CONFIG.ENV", "SECRETS/private.txt", "MAIL/private.txt", "GDRIVE/private.txt", ".GIT/private.txt",
                     ".BROWSER/private.txt"):
            for tab in ("file", "files"):
                with self.subTest(path=path, tab=tab):
                    r = self.get(tab, path)
                    self.assertEqual(r.status, 403)
                    self.assertTrue(r.body)
        listing = self.get().body.decode()
        self.assertIn("visible.txt", listing)
        for name in ("secrets", ".git", "mail", "gdrive", ".browser", "config.env", "escape", "alias"):
            self.assertNotIn(f'>{name}', listing)
        self.assertNotIn("CONFIG.ENV", self.get(path="nested/").body.decode())

    def test_issue_57_paging_navigation_and_metadata(self):
        """Reverting #57 loses bounded listings, folder-first order and bookmarkable navigation."""
        (self.root / "notes").mkdir()
        (self.root / "notes" / "z-folder").mkdir()
        for n in range(201):
            (self.root / "notes" / f"f{n:03}.txt").write_text("abc")
        first = self.get(path="notes/")
        self.assertEqual(first.status, 200)
        text = html.unescape(first.body.decode())
        self.assertIn("202 entries", text)
        self.assertEqual(text.count('>Download</a>'), 199)
        self.assertLess(text.index('>z-folder/</a>'), text.index('>f000.txt'))
        self.assertIn(">3 B<", text)                  # shorthand, not "3 bytes"
        self.assertIn(">—<", text)                    # a folder has no size of its own to show, not its inode's 4096
        self.assertRegex(text, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
        self.assertIn('/i/wisp/files?path=notes%2F&page=2', text)
        self.assertIn('>Up</a>', text)
        second = self.get(path="notes/", extra="&page=2").body.decode()
        self.assertEqual(second.count('>Download</a>'), 2)
        self.assertIn('>Previous</a>', second)
        self.assertIn('>Open</a>', second)

    def test_issue_57_unreadable_file_explains_refusal(self):
        """Reverting #57 loses a readable explanation when opening a file fails."""
        (self.root / "blocked.txt").write_text("x")
        with mock.patch.object(os, "open", side_effect=PermissionError(13, "Permission denied")):
            r = self.get("file", "blocked.txt")
        self.assertEqual(r.status, 403)
        self.assertIn(b"Permission denied", r.body)

    def test_issue_57_routes_keep_authentication(self):
        """Reverting #57 loses authorized access; both new routes must still reject unpaired visitors."""
        (self.root / "ok.txt").write_text("ok")
        for route in ("files", "file?path=ok.txt"):
            url = f"/i/wisp/{route}"
            self.assertEqual(self.req(url, cookie=self.cookie).status, 200)
            self.assertEqual(self.req(url).status, 403)
            self.assertEqual(self.req(url, cookie=self.cookie, login=None).status, 403)

    def test_issue_57_document_download_link(self):
        """Reverting #57 removes Download from current and archived open documents."""
        for archived in (False, True):
            text = str(web_views.docs_panel("wisp", [], "folder/a b.md", "saved", "abc", set(), archived=archived))
            self.assertIn('href="/i/wisp/file?path=notes%2Fdocs%2Ffolder%2Fa%20b.md"', text)
            self.assertIn('title="Download" aria-label="Download"><svg', text)

    def test_document_drawer_offers_popout_when_text_is_open(self):
        for archived in (False, True):
            for path, text in (("folder/a b.md", ""), ("folder/a b.md", None), ("", None)):
                with self.subTest(archived=archived, path=path, text=text):
                    cid = "web-old" if archived else ""
                    panel = web_views.docs_panel("wisp", [], path, text, "abc", set(), archived=archived, chat_id=cid)
                    self.assertNotIn("data-doc-zoom", panel)
                    if text is not None:
                        self.assertIn(f'href="/i/wisp/doc?path=folder%2Fa%20b.md&amp;cid={cid or "from"}"', panel)
                        self.assertIn('>Pop out</a>', panel)
                        self.assertIn("data-fullscreen-doc", panel)
                    else:
                        self.assertNotIn("data-popout", panel)

    def test_document_popout_renders_downloads_and_follows_the_file(self):
        doc = self.root / "notes/docs/folder/a b.md"
        doc.parent.mkdir(parents=True)
        doc.write_bytes(b"\n**Current**\n")
        page = self.get("doc", "folder/a b.md")
        self.assertEqual(page.status, 200, page.body)
        self.assertIn(b"<title>a b.md \xc2\xb7 SHAFT</title>", page.body)
        self.assertIn(b'<meta name="csrf"', page.body)
        self.assertNotIn(b"<nav", page.body)
        self.assertIn(b'<b>Current</b>', page.body)
        for control in (b'data-copy-doc', b'data-doc-mode-picker', b'data-comment-doc', b'data-doc-history',
                        b'data-post="/docs/wisp/delete"', b'data-post="/docs/wisp/save"'):
            self.assertIn(control, page.body)
        self.assertNotIn(b"data-edit-doc", page.body)
        zoom_controls = re.findall(rb'data-doc-zoom="([^"]+)"[^>]* title="([^"]+)" aria-label="\2">([^<]+)', page.body)
        self.assertEqual(zoom_controls, [(b"-1", b"Smaller text", "A−".encode()),
                                         (b"0", b"Actual size", b"100%"), (b"1", b"Larger text", b"A+")])
        [download] = re.findall(rb'href="([^"]+)" title="Download"', page.body)
        self.assertEqual(download, b"/i/wisp/file?path=notes%2Fdocs%2Ffolder%2Fa%20b.md")
        self.assertEqual(self.req(download.decode(), cookie=self.cookie).body, b"\n**Current**\n")
        [(url, tag)] = re.findall(rb'data-poll="([^"]+)" data-every="1500" data-etag="([^"]+)"', page.body)
        url = html.unescape(url.decode())
        self.assertEqual(url, "/fragment/docs/wisp?doc=folder%2Fa%20b.md&popout=1&cid=from")
        headers = {"if-none-match": html.unescape(tag.decode())}
        self.assertEqual(self.req(url, cookie=self.cookie, headers=headers).status, 304)
        doc.write_text("**Updated**")
        fragment = self.req(url, cookie=self.cookie, headers=headers)
        self.assertEqual(fragment.status, 200, fragment.body)
        self.assertTrue(fragment.body.startswith(b'<div class="docview" data-doc='), fragment.body)
        self.assertIn(b"<b>Updated</b>", fragment.body)
        self.assertEqual(fragment.body.count(b"data-doc-zoom"), 3)
        self.assertNotIn(b"data-poll", fragment.body)
        doc.unlink()
        for response in (self.req(url, cookie=self.cookie), self.get("doc", "folder/a b.md")):
            self.assertEqual(response.status, 200, response.body)
            self.assertIn(b"folder/a b.md is not there (any more).", response.body)

    def test_document_popout_refuses_paths_outside_the_documents_folder(self):
        outside = self.root / "outside.md"
        outside.write_text("outside document contents")
        for route in ("/i/wisp/doc", "/fragment/doc/wisp"):
            for path in ("../../outside.md", str(outside)):
                with self.subTest(route=route, path=path):
                    response = self.req(f"{route}?path={quote(path, safe='')}", cookie=self.cookie)
                    self.assertEqual(response.status, 400, response.body)
                    self.assertNotIn(b"outside document contents", response.body)
                    self.assertNotIn(b"download>Download", response.body)
        for route in ("/i/unknown/doc", "/fragment/doc/unknown"):
            self.assertEqual(self.req(f"{route}?path=outside.md", cookie=self.cookie).status, 404)

    def test_document_popout_offers_download_of_a_document_too_big_to_show(self):
        doc = self.root / "notes/docs/large.md"
        doc.parent.mkdir(parents=True)
        doc.write_bytes(b"x" * (docs.MAX_BYTES + 1))
        page = self.get("doc", "large.md")
        self.assertEqual(page.status, 200, page.body)
        self.assertIn(b"too big to show", page.body)
        self.assertIn(b'/i/wisp/file?path=notes%2Fdocs%2Flarge.md" download>Download large.md', page.body)
        self.assertNotIn(b"data-copy-doc", page.body)

    def _post_doc(self, route, **form):
        return self.req(f"/docs/wisp/{route}", "POST", cookie=self.cookie, body=urlencode(form).encode(),
                        headers={"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie),
                                 "content-type": "application/x-www-form-urlencoded"})

    @staticmethod
    def _write_doc(args, *, who):
        _, name, _, path, _, source, _, sha = args
        docs.write(name, path, Path(source).read_text(), sha)
        return True, "saved"

    def test_history_lists_versions_and_restore_checks_the_displayed_sha(self):
        old = "# First\n"
        new = "# Second\n"
        sha_old = docs.write("wisp", "plan.md", old, "none")["sha"]
        current = docs.write("wisp", "plan.md", new, sha_old)["sha"]
        cid = web_chat.new_thread("wisp", ME)["id"]
        url = f"/fragment/docs/wisp?doc=plan.md&id={cid}&history="
        versions = self.req(url + "list", cookie=self.cookie).body.decode()
        self.assertLess(versions.index('data-doc-history="2"'), versions.index('data-doc-history="1"'))
        self.assertIn("Current version", versions)
        self.assertIn("You · +1 −1 lines", versions)
        first = self.req(url + "1", cookie=self.cookie).body.decode()
        self.assertIn("<h2>First</h2>", first)
        self.assertIn('<summary>Changes</summary>', first)
        self.assertIn('data-confirm="Restore this version?"', first)
        self.assertIn(f'name="sha" value="{current}"', first)
        second = self.req(url + "2", cookie=self.cookie).body.decode()
        self.assertIn('<pre class="diff">--- before', second)
        self.assertIn("+# Second", second)
        self.assertNotIn('data-post="/docs/wisp/restore"', second)
        latest = docs.write("wisp", "plan.md", "Newer write\n", current)["sha"]
        with mock.patch.object(actions, "run_now", side_effect=self._write_doc) as write:
            stale = self._post_doc("restore", path="plan.md", id=1, sha=current, cid=cid)
            self.assertEqual(stale.status, 409)
            self.assertIn(b"changed since you looked", stale.body)
            self.assertIn(b"restore again to replace it", stale.body)
            self.assertEqual(stale.headers["X-Doc-Sha"], latest)     # or every later Restore was refused too
            self.assertEqual(docs.read("wisp", "plan.md")[1], latest)
            write.assert_not_called()
            self.assertEqual(self._post_doc("restore", path="plan.md", id=999, sha=latest, cid=cid).status, 409)
            restored = self._post_doc("restore", path="plan.md", id=1, sha=latest, cid=cid)
        self.assertEqual(restored.status, 200, restored.body)
        self.assertEqual(docs.read("wisp", "plan.md"), (old, sha_old))
        self.assertEqual(web_chat.load(cid)["saved_docs"]["plan.md"]["sha"], sha_old)

    def test_ignore_overwritten_in_the_open_thread_requires_csrf(self):
        path = "plan.md"
        cid = web_chat.new_thread("wisp", ME)["id"]
        with mock.patch.object(actions, "run_now", side_effect=self._write_doc):
            saved = self._post_doc("save", path=path, text="operator line\n", sha="none", cid=cid)
        self.assertEqual(saved.status, 200, saved.body)
        docs.write("wisp", path, "instance line\n", saved.headers["X-Doc-Sha"])
        pending = web_chat.load(cid)["pending_edits"]
        notice = b'class="overwritten warn"'
        page = self.get("doc", path, f"&cid={cid}")
        self.assertIn(notice, page.body)
        self.assertIn(b'data-post="/docs/wisp/overwritten" data-after="comment-saved"', page.body)
        self.assertIn(b'>Ignore</button>', page.body)

        denied = self.req("/docs/wisp/overwritten", "POST", cookie=self.cookie,
                          body=urlencode({"path": path, "cid": cid}).encode(),
                          headers={"sec-fetch-site": "same-origin", "content-type": "application/x-www-form-urlencoded"})
        self.assertEqual(denied.status, 403)
        self.assertIn(notice, self.get("doc", path, f"&cid={cid}").body)
        self.assertEqual(self._post_doc("overwritten", path="../plan.md", cid=cid).status, 409)
        for _ in range(2):
            ignored = self._post_doc("overwritten", path=path, cid=cid)
            self.assertEqual((ignored.status, ignored.body), (200, b"<p>ignored</p>"))
            page = self.get("doc", path, f"&cid={cid}")
            self.assertEqual(page.status, 200)
            self.assertNotIn(notice, page.body)
        self.assertEqual(web_chat.load(cid)["pending_edits"], pending)

    def test_popout_uses_thread_context_and_keeps_archives_read_only(self):
        docs.write("wisp", "plan.md", "# Plan", "none")
        chat = web_chat.new_thread("wisp", ME)
        cid = chat["id"]
        suffix = f"&cid={cid}"
        page = self.get("doc", "plan.md", suffix)
        self.assertIn(f'data-doc-popout="{cid}" data-chat-url="/i/wisp/chat?id={cid}"'.encode(), page.body)
        self.assertIn(b'data-comment-doc', page.body)
        chat["state"] = "ended"
        web_chat.save(chat)
        archived = self.get("doc", "plan.md", suffix + "&history=list")
        self.assertIn(b'data-read-only="1"', archived.body)
        self.assertEqual(archived.body.count(b"data-doc-zoom"), 3)
        for control in (b'data-edit-doc', b'data-comment-doc', b'data-doc-history', b'data-post='):
            self.assertNotIn(control, archived.body)
        self.assertEqual(self.get("doc", "plan.md", "&cid=web-missing").status, 404)

    def test_suggestion_routes_accept_reject_and_report_conflicts(self):
        self.enterContext(mock.patch.object(web_chat, "_sync_copies"))
        docs.write("wisp", "plan.md", "old\n", "none")
        chat = web_chat.new_thread("wisp", ME)
        cid = chat["id"]
        doc_comments.parse_answer("wisp", '### comment on notes/docs/plan.md: "old"\n'
                                  '```suggestion\n<<<<<<<\nold\n=======\nnew\n>>>>>>>\n```\n'
                                  '```suggestion\n<<<<<<<\nmissing\n=======\nnew\n>>>>>>>\n```', [])
        [thread] = doc_comments.threads("wisp", "plan.md")
        pid = thread["posts"][0]["pid"]

        def post(action, n):
            return self._post_doc("suggestion", doc="plan.md", action=action, cid=cid,
                                  items=json.dumps([{"pid": pid, "n": n}]))

        def newer_write(args, *, who):
            doc = self.root / "notes/docs/plan.md"
            doc.write_text(doc.read_text() + "unrelated\n")
            return False, "refused: changed during save"

        for query in (f"id={cid}", f"popout=1&cid={cid}"):
            body = self.req(f"/fragment/docs/wisp?doc=plan.md&{query}", cookie=self.cookie).body
            self.assertIn(b"2 suggestions", body)
            self.assertIn(b"The text has changed: ask for it again", body)
        self.assertEqual(post("accept", 1).status, 409)
        with mock.patch.object(actions, "run_now", side_effect=newer_write):
            stale = post("accept", 0)
        self.assertEqual(stale.status, 409)
        self.assertIn(b"changed during save", stale.body)
        self.assertEqual(doc_comments.get_post("wisp", pid)["suggestions"][0]["state"], "open")
        with mock.patch.object(actions, "run_now", side_effect=self._write_doc):
            accepted = post("accept", 0)
        self.assertEqual(accepted.status, 200, accepted.body)
        self.assertEqual(post("reject", 1).status, 200)
        self.assertEqual(post("reject", 0).status, 409)
        self.assertEqual(web_chat.load(cid)["saved_docs"]["plan.md"]["text"], "new\nunrelated\nunrelated\n")
        [resolved] = doc_comments.threads("wisp", "plan.md")
        self.assertEqual(resolved["state"], "resolved")

    # -- added after browser verification --
    def test_issue_57_a_file_over_the_cap_is_refused_in_words_not_read(self):
        """Downloads are read whole into the web service; wisp holds 100 MB+ binaries (Playwright's node). Without the
        cap one click could exhaust the service's memory."""
        (self.root / "big.bin").write_bytes(b"x" * 2048)
        with mock.patch.object(web, "FILE_MAX", 1024):
            r = self.get("file", "big.bin")
        self.assertEqual(r.status, 413)
        self.assertIn(b"copy it in a terminal", r.body)
        self.assertNotIn(b"xxxx", r.body)

    def test_issue_57_breadcrumb_is_not_a_nav_element(self):
        """Found in the browser: a <nav> breadcrumb took the sidebar's nav styles (100vh, sticky) and pushed the
        listing a screen down."""
        (self.root / "notes").mkdir()
        body = self.get("files", "notes/").body.decode()
        main = body.split("<main>", 1)[1]
        self.assertNotIn("<nav", main)
        self.assertIn('role="navigation" aria-label="File path"', main)

    def test_issue_57_a_refusal_names_no_host_path(self):
        """Found in the browser: a symlink refusal printed the instance folder's absolute path on the host."""
        (self.root / "notes").mkdir()
        os.symlink("/etc/hosts", self.root / "notes" / "escape")
        r = self.get("file", "notes/escape")
        self.assertEqual(r.status, 403)
        self.assertNotIn(str(self.root).encode(), r.body)
        self.assertNotIn(b"/etc", r.body)
        self.assertIn(b"Cannot open notes/escape:", r.body)

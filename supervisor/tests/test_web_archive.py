"""Archived threads, reopen route, and assistant model line through the production routes."""
import re
import shutil
from datetime import datetime, timezone
from unittest import mock
from urllib.parse import urlencode

from supervisor import actions, archive, archive_access, core, doc_comments, doc_history, docs, kill, web, web_actions, web_chat, web_views
from supervisor.tests.test_web_chat import ChatRoutesCase


class DocumentArchiveTest(ChatRoutesCase):
    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp"
        for path in (".git", "shaft", "notes/docs"):
            (self.root / path).mkdir(parents=True)
        self.start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)

    def add(self, path, text, *, name="wisp", minute=0):
        file = self.inst / name / docs.DIR / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        with mock.patch.object(doc_history, "datetime", wraps=datetime) as clock:
            clock.now.return_value = self.start.replace(minute=minute)
            return archive.add(name, path)

    def get(self, path, status=200):
        r = self.req(path, cookie=self.cookie)
        self.assertEqual(r.status, status, r.body)
        return r.body.decode()

    def post(self, url, status=200, **fields):
        r = self.req(url, "POST", cookie=self.cookie, body=urlencode(fields).encode(),
                     headers={"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie)})
        self.assertEqual(r.status, status, r.body)
        return r.body.decode()

    def test_a_section_says_who_else_sees_it(self):
        self.add("plan.md", "one\n")
        self.assertIn("Who else can see it: no instance", self.get("/archive"))
        archive_access.change_access("wisp", "*", "read")
        self.assertIn("Who else can see it: wisp (read)", self.get("/archive"))

    def test_labels_and_links_are_shown_and_a_citation_opens_its_version(self):
        from supervisor import archive_about
        a, b = self.add("plan.md", "one\n"), self.add("house.md", "the <roof> is red\n")
        archive_about.change_labels(a, [("tag", "<home>")], [])
        archive_about.link(a, b, "cites", archive.read(b)["sha"], {"exact": "is red"})
        self.assertIn("tag: &lt;home&gt;", self.get("/archive"))
        page = self.get(f"/archive?doc={a}")
        self.assertIn("<blockquote>is red</blockquote>", page)
        url = f"/archive?doc={b}&amp;history=1"
        self.assertIn(url, page)
        self.assertIn("is red", self.get(url.replace("&amp;", "&")))
        self.assertIn("Cited in", self.get(f"/archive?doc={b}"))

    def test_delete_review_and_token(self):
        url = "/archive/unsaved?instance=wisp"
        rows = [{"path": "<draft>.md", "why": "could not read <draft>", "sha": "abc"},
                {"path": "plan.md", "why": "is not in the archive", "sha": "def"}]
        token = archive.token(rows)
        old_token = archive.token([{**rows[0], "sha": "old"}, rows[1]])
        with (mock.patch.object(archive, "unsaved", return_value=rows),
              mock.patch.object(kill, "running", return_value=[]),
              mock.patch.object(actions, "run_detached") as detached):
            body = self.get(url)
            self.assertIn("<h1>Delete wisp</h1>", body)
            self.assertIn("These documents are not in the archive, or not up to date there. They will be lost:", body)
            self.assertRegex(body, r"&lt;draft&gt;\.md.*could not read &lt;draft&gt;")
            self.assertRegex(body, r"plan\.md.*is not in the archive")
            self.assertNotIn("<draft>", body)
            self.assertIn('data-post="/action/delete"', body)
            self.assertIn('data-confirm-type="wisp"', body)
            self.assertIn(f'name="unsaved" value="{token}"', body)
            self.assertIn("Delete all the same</button>", body)
            for fields in ({}, {"unsaved": old_token}):
                refused = self.post("/action/delete", 409, name="wisp", confirm="wisp", **fields)
                self.assertIn("2 documents of wisp are not in the archive, or not up to date there", refused)
                self.assertIn(url, refused)
            detached.assert_not_called()
            self.post("/action/delete", name="wisp", confirm="wisp", unsaved=token)
            detached.assert_called_once_with(["delete", "wisp", "--yes", "--unsaved", token], who="web")

    def test_delete_review_empty_and_unknown_instance(self):
        with (mock.patch.object(archive, "unsaved", return_value=[]) as unsaved,
              mock.patch.object(kill, "running", return_value=[]),
              mock.patch.object(actions, "run_detached") as detached):
            self.get("/archive/unsaved", 404)
            self.get("/archive/unsaved?instance=example", 404)
            unsaved.assert_not_called()
            body = self.get("/archive/unsaved?instance=wisp")
            self.assertIn("Everything the archive should keep of wisp is in it.", body)
            self.assertIn('data-confirm-type="wisp"', body)
            self.assertIn("Delete…</button>", body)
            self.assertNotIn('name="unsaved"', body)
            self.post("/action/delete", name="wisp", confirm="wisp")
            detached.assert_called_once_with(["delete", "wisp", "--yes"], who="web")

    def test_delete_refuses_when_archive_cannot_be_checked(self):
        with (mock.patch.object(archive, "unsaved", side_effect=archive.Unavailable("Archive <unavailable>.")),
              mock.patch.object(kill, "running", return_value=[]),
              mock.patch.object(actions, "run_detached") as detached):
            body = self.get("/archive/unsaved?instance=wisp", 503)
            self.assertIn("Archive &lt;unavailable&gt;.", body)
            self.assertNotIn('data-post="/action/delete"', body)
            body = self.post("/action/delete", 409, name="wisp", confirm="wisp")
            self.assertIn("Archive &lt;unavailable&gt;.", body)
            detached.assert_not_called()

    def test_delete_control_links_for_documents_folders_or_archive_refusal(self):
        inst = {"name": "wisp", "state": "idle"}
        link = '<a href="/archive/unsaved?instance=wisp">Delete…</a>'
        with mock.patch.object(archive, "keeps", return_value=False) as keeps:
            body = str(web_actions.instance_buttons(inst, delete=True))
            self.assertIn('data-post="/action/delete"', body)
            self.assertNotIn(link, body)
            keeps.return_value = True
            body = str(web_actions.instance_buttons(inst, delete=True))
            self.assertIn(link, body)
            self.assertNotIn('data-post="/action/delete"', body)
            keeps.side_effect = archive.Refused("Could not check the archive.")
            self.assertIn(link, str(web_actions.instance_buttons(inst, delete=True)))
            busy = str(web_actions.instance_buttons({**inst, "state": "in a cycle"}, delete=True))
            self.assertNotIn(link, busy)
            self.assertNotIn('data-post="/action/delete"', busy)
            self.assertIn('disabled title="wisp is in a cycle — kill it first"', busy)

    def test_listing_groups_recent_documents_and_shows_file_states(self):
        empty = self.get("/archive")
        self.assertIn('href="/archive" class="on" aria-current="page"', empty)
        self.assertIn("They enter by themselves, a few at a time.", empty)
        self.assertIn("Last good backup: none yet. Archive size: 0 B.", empty)
        old = self.add("old.md", "old")
        new = self.add("new.md", "new", minute=2)
        for path in (".git", "shaft"):
            (self.inst / "example" / path).mkdir(parents=True)
        deleted = self.add("lost.md", "lost", name="example", minute=1)
        shutil.rmtree(self.inst / "example")
        (self.root / docs.DIR / "new.md").rename(self.root / docs.DIR / "moved.md")
        archive._problem(new, "A <problem>.")
        backup = {"at": "2026-12-01T10:00:00+00:00", "kept": 1, "bytes": 2048}
        with mock.patch.object(archive, "backup_state", return_value=backup):
            body = self.get("/archive")
        self.assertLess(body.index(f"?doc={new}"), body.index(f"?doc={old}"))
        self.assertLess(body.index(f"?doc={old}"), body.index(f"?doc={deleted}"))
        self.assertEqual(body.count("<h2>wisp</h2>"), 1)
        self.assertIn("<h2>example</h2>", body)
        self.assertIn("wisp/new.md", body)
        self.assertIn("1 version</p>", body)
        self.assertIn("Its file is gone.", body)
        self.assertIn("Its instance was deleted.", body)
        self.assertIn("A &lt;problem&gt;.", body)
        self.assertIn("The same text is now at moved.md.", body)
        self.assertIn("It was moved</button>", body)
        self.assertRegex(body, r"Last good backup: <time[^>]+>[^<]+</time>\. Archive size: 2 KB\.")
        self.assertNotIn("Open the live document", self.get(f"/archive?doc={deleted}"))
        self.post("/archive/change", id=new, action="moved", path="moved.md")
        self.assertEqual(archive.read(new)["path"], "moved.md")

    def test_document_and_versions_share_read_only_rendering(self):
        path = "notes/plan A.md"
        doc = self.add(path, "Old line\n")
        text = "# Kept text\n\n**bold** <script>hostileBody</script>\n"
        docs.write("wisp", path, text, docs.read("wisp", path)[1])
        sha = docs.read("wisp", path)[1]
        docs.rename("wisp", path, '<img src=x onerror="hostileTitle">')
        doc_comments.add_thread("wisp", "p-1234567890abcdef", path, None, sha, "A **comment**")
        archive.sync("wisp")
        listing = self.get("/archive")
        body = self.get(f"/archive?doc={doc}")
        for page in (listing, body):
            self.assertIn("&lt;img src=x onerror=&quot;hostileTitle&quot;&gt;", page)
            self.assertNotIn('<img src=x onerror=', page)
            self.assertIn("2 versions · 1 open comment", page)
        self.assertIn("<b>bold</b>", body)
        self.assertIn("&lt;script&gt;hostileBody&lt;/script&gt;", body)
        self.assertNotIn("<script>hostileBody", body)
        self.assertIn("<b>comment</b>", body)
        self.assertIn('href="/i/wisp/chat?doc=notes%2Fplan%20A.md"', body)
        self.assertNotIn('data-post="/docs/', body)
        self.assertNotIn("data-reply-thread", body)
        self.assertNotIn("data-edit-post", body)
        self.assertLess(body.index("&amp;history=2"), body.index("&amp;history=1"))
        version = self.get(f"/archive?doc={doc}&history=2")
        self.assertIn('<pre class="diff">', version)
        self.assertIn("-Old line", version)
        self.assertIn("+**bold** &lt;script&gt;hostileBody&lt;/script&gt;", version)
        older = self.get(f"/archive?doc={doc}&history=1")
        self.assertIn("<p>Old line</p>", older)
        self.assertNotIn("Restore this version", older)
        self.get(f"/archive?doc={doc}&history=3", 404)

    def test_panel_add_uses_web_origin_and_token_and_is_hidden_in_ended_chats(self):
        file = self.root / docs.DIR / "plan.md"
        file.write_text("A plan")
        panel = "/fragment/docs/wisp?doc=plan.md"
        self.assertIn("Add to the archive</button>", self.get(panel))
        self.assertNotIn("Add to the archive</button>", self.get(panel + "&history=1"))   # held still there: it would stay
        post = {"cookie": self.cookie, "body": b"instance=wisp&path=plan.md"}
        for headers in ({"sec-fetch-site": "cross-site", "x-csrf-token": self.csrf(self.cookie)},
                        {"sec-fetch-site": "same-origin", "x-csrf-token": "wrong"}):
            self.assertEqual(self.req("/archive/add", "POST", headers=headers, **post).status, 403)
        self.assertEqual(archive.ids("wisp"), {})
        self.post("/archive/add", instance="wisp", path="plan.md")
        doc = archive.ids("wisp")["plan.md"]
        self.assertIn(f'href="/archive?doc={doc}">In the archive</a>', self.get(panel))
        ended = self.chat_with([], state="ended")["id"]
        for query in ("doc=plan.md", "list=1"):
            self.assertNotIn("/archive", self.get(f"/fragment/docs/wisp?{query}&id={ended}"))

    def test_keep_folder_then_stop(self):
        file = self.root / docs.DIR / "plans" / "first.md"
        file.parent.mkdir(parents=True)
        file.write_text("A plan")
        panel = "/fragment/docs/wisp?dir=plans"
        self.add("other.md", "Before anything entered by itself")
        keep, leave = "Let this folder&#x27;s documents enter the archive", "Leave this folder out of the archive"
        self.assertIn(keep, self.get(panel))
        self.assertIn('name="folder" value="plans"', self.get(panel))
        self.post("/archive/folder", instance="wisp", folder="plans", keep="1")
        self.assertIn(leave, self.get(panel))
        self.assertEqual(archive.folders("wisp"), ["", "plans"])
        self.assertIn("plans/first.md", archive.ids("wisp"))
        self.post("/archive/folder", instance="wisp", folder="plans", keep="0")
        self.assertEqual(archive.folders("wisp"), [""])
        self.assertFalse(archive.enters("wisp", "plans"))
        self.assertIn("plans/first.md", archive.ids("wisp"))

    def test_trash_restore_and_delete_for_good(self):
        doc = self.add("plan.md", "A plan")
        self.assertIn("Move to the trash</button>", self.get(f"/archive?doc={doc}"))
        self.post("/archive/change", 409, id=doc, action="delete")
        self.post("/archive/change", id=doc, action="trash")
        body = self.get("/archive")
        self.assertNotIn("<h2>wisp</h2>", body)
        self.assertIn('<details class="panel"><summary>Trash (1)</summary>', body)
        self.assertIn("Take out of the trash</button>", body)
        self.assertIn("Delete for good</button>", body)
        self.assertIn('data-confirm="Delete this document and all its versions for good? '
                      'Backups made before keep it until they expire, normally within four weeks."', body)
        self.post("/archive/change", id=doc, action="untrash")
        self.assertIn("<h2>wisp</h2>", self.get("/archive"))
        self.post("/archive/change", id=doc, action="trash")
        self.post("/archive/change", id=doc, action="delete")
        self.assertNotIn(f"?doc={doc}", self.get("/archive"))
        self.get(f"/archive?doc={doc}", 404)
        self.assertTrue((self.root / docs.DIR / "plan.md").is_file())

    def test_unavailable_archive_leaves_the_panel_usable(self):
        doc = self.add("plan.md", "A plan")
        (core.SUP_DIR / "archive" / "archive.db").write_bytes(b"not a database")
        for url in ("/archive", f"/archive?doc={doc}"):
            self.assertIn("the archive cannot be used", self.get(url, 503))
        self.assertIn("the archive cannot be used",
                      self.post("/archive/add", 503, instance="wisp", path="plan.md"))
        opened = self.get("/fragment/docs/wisp?doc=plan.md")
        self.assertIn("A plan", opened)
        self.assertNotIn("/archive", opened)
        self.assertNotIn("/archive", self.get("/fragment/docs/wisp?list=1"))


class ArchiveTest(ChatRoutesCase):
    def setUp(self):
        super().setUp()
        self.records = [{"id": f"web-{i:016x}", "instance": "wisp", "state": "ended",
                         "created": f"2026-09-{i:02d}T12:00:00", "ended": "2026-09-26T13:00:00",
                         "turns": [{"role": "user", "content": f"Topic {i} " + "x" * 100 + "\nHidden second line",
                                    "ts": "2026-09-25T12:00:00"},
                                   {"role": "assistant", "content": "Done", "ts": "2026-09-25T12:01:00",
                                    "docs": [{"path": "a b.md", "created": True}]}]}
                        for i in range(25, 0, -1)]
        self.current = {**self.records[0], "id": "web-ffffffffffffffff", "state": "idle"}
        for patch in [mock.patch("supervisor.web._names", return_value=["wisp"]),
                      mock.patch.object(web_chat, "chats", side_effect=lambda n: [self.current] + self.records),
                      mock.patch.object(web_chat, "load", side_effect=lambda cid: next(
                          (c for c in [self.current] + self.records if c["id"] == cid), None)),
                      mock.patch("supervisor.web._sent_during", return_value=[]),
                      mock.patch("supervisor.messages.history", return_value=[]),
                      mock.patch("supervisor.docs.listing", return_value=[{"path": "a b.md", "bytes": 10, "mtime": 1761400000.0,
                                                                         "sha": "ab"}]),
                      mock.patch("supervisor.docs.read", return_value=("Current replacement text", "sha")),
                      mock.patch("supervisor.docs.read_bytes", return_value=(b"Current replacement text", "sha")),
                      mock.patch("supervisor.doc_comments.threads", return_value=[]),
                      mock.patch("supervisor.doc_comments.open_counts", return_value={})]:
            patch.start()
            self.addCleanup(patch.stop)
        self.cookie = self.paired()

    def get(self, path):
        response = self.req(path, cookie=self.cookie)
        self.assertEqual(response.status, 200, response.body)
        return response.body.decode()

    def test_issue_8_quick_and_full_lists(self):
        """Reverting #8 hides history in tools, omits topics and makes the oldest five unreachable."""
        for path in ("/i/wisp/chat", "/fragment/chat/wisp/header"):
            body = self.get(path)
            self.assertRegex(body, r'data-key="earlier-chats"><summary data-focus="earlier"><svg[^>]*>.*?</svg> Archived threads'
                                   r'</summary>')
            self.assertIn("latest 20 of 25", body)
            self.assertIn('href="/i/wisp/chats"', body)
            quick = re.search(r'<details class="earliermenu"[^>]*>.*?</details>', body, re.S)
            self.assertIsNotNone(quick)
            self.assertEqual(len(re.findall(r'href="/i/wisp/chat\?id=', quick.group())), 20)
            self.assertNotIn(f'href="/i/wisp/chat?id={self.current["id"]}"', quick.group())
            self.assertIn(f'href="/i/wisp/chat?id={self.current["id"]}"', body)
        body = self.get("/i/wisp/chats")
        ids = re.findall(r'href="/i/wisp/chat\?id=([^"]+)', body)
        self.assertEqual(ids, [c["id"] for c in self.records])
        self.assertIn("Topic 1 " + "x" * 72 + "… · 1 message(s)", body)
        self.assertNotIn("Hidden second line", body)
        self.records[1]["created"] = self.records[0]["created"]
        body = self.get("/i/wisp/chats")
        self.assertIn("Topic 24", body)
        self.assertIn("Topic 25", body)

    def test_issue_8_empty_and_single_lists(self):
        """Reverting #8 loses the explicit empty state and count for short history lists."""
        self.records[:] = self.records[:1]
        self.assertIn("latest 1 of 1", self.get("/fragment/chat/wisp/header"))
        self.records.clear()
        self.assertIn("latest 0 of 0", self.get("/fragment/chat/wisp/header"))
        self.assertIn("No archived threads yet.", self.get("/i/wisp/chats"))

    def test_issue_8_archive_banner_and_bookmark(self):
        """Reverting #8 removes the archive date and direct return to the current chat."""
        path = "/i/wisp/chat?id=" + self.records[-1]["id"]
        for _ in range(2):
            body = self.get(path)
            self.assertIn("Archived 2026-09-26 13:00.", body)
            self.assertIn('data-post="/chat/wisp/reopen" data-after="open-thread"', body)
            self.assertIn(f'name="cid" value="{self.records[-1]["id"]}"', body)
            self.assertIn(">Reopen</button>", body)
            self.assertIn('href="/i/wisp/chat">Back to the current chat</a>', body)
            self.assertNotIn('class="composer"', body)
        self.assertIn('class="composer"', self.get("/i/wisp/chat"))

    def test_archive_banner_mentions_auto_archive_reason(self):
        cid = self.records[0]["id"]
        for why in ("meeting", "reminder"):
            with self.subTest(why=why):
                self.records[0]["ended_why"] = why
                body = self.get(f"/i/wisp/chat?id={cid}")
                self.assertIn(f"Archived 2026-09-26 13:00 on its own, after its {why}.", body)
        self.records[0].pop("ended_why", None)
        body = self.get(f"/i/wisp/chat?id={cid}")
        self.assertIn("Archived 2026-09-26 13:00.", body)
        self.assertNotIn("on its own", body)

    def test_issue_32_archive_footer(self):
        """Reverting #32 invites a next message in an archive with no composer.
        Since 2026-11-11 the untargeted fragment is Main; ended threads are always named archives."""
        cid = self.records[0]["id"]
        self.records[0]["pending_edits"] = {"a b.md": {}}
        for path in (f"/i/wisp/chat?id={cid}", f"/fragment/chat/wisp?id={cid}"):
            body = self.get(path)
            self.assertIn("Archived 2026-09-26 13:00. Reopen it to go on here.", body)
            self.assertNotIn("next message", body)
        self.current["state"] = "ended"
        self.assertIn("Archived 2026-09-26 13:00. Reopen it to go on here.",
                      self.get(f"/fragment/chat/wisp?id={cid}"))
        main = self.get("/fragment/chat/wisp")
        self.assertIn('class="emptychat" data-k="empty"', main)
        self.assertNotIn("Your next message starts a new conversation", main)

    def test_issue_15_archive_documents_and_cards(self):
        """Reverting #15 presents current files as historical and exposes mutation controls after polling."""
        cid = self.records[0]["id"]
        for path in (f"/i/wisp/chat?id={cid}&doc=a%20b.md",
                     f"/fragment/docs/wisp?id={cid}&doc=a%20b.md",
                     f"/fragment/docs/wisp?id={cid}&list=1"):
            body = self.get(path)
            self.assertIn("Current files — not as they were in this chat", body)
            self.assertIn("Open in the current chat to edit or comment", body)
            for control in ("data-edit-doc", "data-comment-doc", "New document", 'data-post="/docs/', "data-threads"):
                self.assertNotIn(control, body)
            if "list=1" not in path:
                self.assertIn("Current replacement text", body)
                self.assertIn('href="/i/wisp/chat?doc=a%20b.md"', body)
        body = self.get(f"/i/wisp/chat?id={cid}&doc=a%20b.md")
        self.assertIn(f'data-poll="/fragment/docs/wisp?doc=a%20b.md&amp;id={cid}"', body)
        card = re.search(r'<a class="doccard"[^>]+>', body).group()
        self.assertIn('href="/i/wisp/chat?doc=a%20b.md"', card)
        self.assertNotIn("data-open-doc", card)
        current = self.get("/i/wisp/chat?doc=a%20b.md")
        self.assertIn("data-edit-doc", current)
        self.assertIn("data-comment-doc", current)


class ReopenRouteAndModelLineTest(ChatRoutesCase):
    def setUp(self):
        super().setUp()
        self.cookie = self.paired()
        self.token = web.csrf_token(self.cookie.split(".", 1)[1])
        self.headers = {"sec-fetch-site": "same-origin", "x-csrf-token": self.token}

    def test_reopen_route_success_wrong_csrf_and_unknown_chat(self):
        chat = {"id": "web-0123456789abcdef", "instance": "wisp", "state": "ended",
                "created": "2026-09-25T12:00:00", "ended": "2026-09-26T13:00:00", "ended_why": "meeting",
                "turns": [{"role": "user", "content": "Hello", "ts": "2026-09-25T12:00:00"}]}
        web_chat.save(chat)
        bad_csrf = self.req("/chat/wisp/reopen", "POST", cookie=self.cookie,
                            headers={"sec-fetch-site": "same-origin", "x-csrf-token": "wrong"},
                            body=f"cid={chat['id']}".encode())
        self.assertEqual(bad_csrf.status, 403)
        self.assertEqual(web_chat.load(chat["id"])["state"], "ended")

        missing = self.req("/chat/wisp/reopen", "POST", cookie=self.cookie, headers=self.headers,
                           body=b"cid=web-ffffffffffffffff")
        self.assertEqual(missing.status, 409)
        self.assertIn(b"no such thread", missing.body)

        unknown_inst = self.req("/chat/ghost/reopen", "POST", cookie=self.cookie, headers=self.headers,
                                body=f"cid={chat['id']}".encode())
        self.assertEqual(unknown_inst.status, 404)

        ok = self.req("/chat/wisp/reopen", "POST", cookie=self.cookie, headers=self.headers,
                      body=f"cid={chat['id']}".encode())
        self.assertEqual(ok.status, 200, ok.body)
        body = ok.body.decode()
        self.assertIn(f'data-cid="{chat["id"]}"', body)
        self.assertIn(f'href="/i/wisp/chat?id={chat["id"]}"', body)
        self.assertIn("reopened: go on where you left off", body)
        reopened = web_chat.load(chat["id"])
        self.assertEqual(reopened["state"], "idle")
        self.assertNotIn("ended", reopened)
        self.assertNotIn("ended_why", reopened)

    def test_assistant_answer_model_line(self):
        chat = {"id": "web-aaaaaaaaaaaaaaaa", "instance": "wisp", "state": "idle",
                "created": "2026-09-25T12:00:00",
                "turns": [
                    {"role": "user", "content": "q1", "ts": "2026-09-25T12:00:00"},
                    {"role": "assistant", "content": "a1", "ts": "2026-09-25T12:00:05"},
                    {"role": "user", "content": "q2", "ts": "2026-09-25T12:01:00"},
                    {"role": "assistant", "content": "a2", "ts": "2026-09-25T12:01:05",
                     "model": {"model": "claude-deep", "effort": "max"}},
                    {"role": "user", "content": "q3", "ts": "2026-09-25T12:02:00"},
                    {"role": "assistant", "content": "a3", "ts": "2026-09-25T12:02:05",
                     "model": {"model": "claude-fast", "effort": None}},
                    {"role": "user", "content": "q4", "ts": "2026-09-25T12:03:00"},
                    {"role": "assistant", "content": "a4", "ts": "2026-09-25T12:03:05",
                     "model": {"model": "claude-deep", "effort": "high", "fallback": "claude-other"}},
                ]}
        rendered = str(web_views.chat_feed("wisp", chat, []))
        self.assertIn('<p class="dim answer-model">Answered by claude-deep · max</p>', rendered)
        self.assertIn('<p class="dim answer-model">Answered by claude-fast</p>', rendered)
        self.assertIn('<p class="dim answer-model">claude-deep was not available: answered by claude-other</p>', rendered)
        self.assertEqual(rendered.count("answer-model"), 3)

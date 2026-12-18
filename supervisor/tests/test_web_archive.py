"""Archived threads, reopen route, and assistant model line through the production routes."""
import re
from unittest import mock

from supervisor import web, web_chat, web_views
from supervisor.tests.test_web_chat import ChatRoutesCase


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

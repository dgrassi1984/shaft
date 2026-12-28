"""Comment POSTs through the paired-browser, login and CSRF gates; no API sockets."""
import json
import urllib.parse
from unittest import mock

from supervisor import core, doc_comments as comments, docs, surface, web, web_chat
from supervisor.tests.test_web import ME, WebTest


class CommentRoutesTest(WebTest):
    def setUp(self):
        super().setUp()
        self.root = self.sup / "mind" / "wisp"
        (self.root / "notes/docs").mkdir(parents=True)
        (self.root / "notes/docs/plan.md").write_text("a plan")
        for patcher in (mock.patch.object(core, "SUP_DIR", self.sup),
                        mock.patch.object(core, "instance_root", return_value=self.root),
                        mock.patch.object(docs, "instance_root", return_value=self.root),
                        mock.patch.object(web, "_names", return_value=["wisp"]),
                        mock.patch.object(web, "log")):
            patcher.start()
            self.addCleanup(patcher.stop)
        # The real one runs the CLI as a subprocess against the project's instances; record the calls instead.
        patcher = mock.patch.object(web_chat, "_sync_copies")
        self.sync = patcher.start()
        self.addCleanup(patcher.stop)
        self.cookie = self.paired()
        self.pid = "p-0000000000000001"

    def post(self, action="", *, name="wisp", csrf=True, **form):
        headers = {"sec-fetch-site": "same-origin", "content-type": "application/x-www-form-urlencoded"}
        if csrf:
            headers["x-csrf-token"] = self.csrf(self.cookie)
        return self.req(f"/docs/{name}/comment" + (f"/{action}" if action else ""), "POST",
                        cookie=self.cookie, body=urllib.parse.urlencode(form).encode(), headers=headers)

    def add(self, **fields):
        return self.post(**{"pid": self.pid, "doc": "plan.md", "anchor": "", "sha": "seen-sha",
                            "text": "Question", **fields})

    def sent(self, name, login, pid, **kwargs):
        comments.mark_sent(name, pid, "web-test#0")
        return {}, f"sent to {name}"

    def test_unticked_thread_is_stored_unsent_and_reply_uses_same_thread(self):
        with mock.patch.object(web_chat, "send_comment") as send:
            r = self.add()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers["X-Thread"], "c1")
            self.assertNotIn("X-Chat", r.headers)
            self.assertIn(b"kept, not sent: wisp sees it in notes/comments/", r.body)
            send.assert_not_called()
        # Bug 2026-10-20: an unsent comment never reached the instance's copy, so "review my comments" found nothing.
        self.sync.assert_called_once_with("wisp", ["plan.md"])
        thread = comments.threads("wisp")[0]
        self.assertEqual((thread["doc"], thread["sha"], thread["anchor"]), ("plan.md", "seen-sha", None))
        self.assertIsNone(thread["posts"][0]["sent"])
        self.assertEqual(thread["posts"][0]["by"], "operator")
        r = self.post(pid="p-0000000000000002", thread="c1", text="Reply")
        self.assertEqual((r.status, r.headers["X-Thread"]), (200, "c1"))
        self.assertEqual([p["text"] for p in comments.threads("wisp")[0]["posts"]], ["Question", "Reply"])

    def test_ticked_thread_sends_with_login_and_marks_post(self):
        anchor = {"exact": "plan", "prefix": "a ", "suffix": "", "start": 2}
        with mock.patch.object(web_chat, "send_comment", side_effect=self.sent) as send:
            r = self.add(send="1", anchor=json.dumps(anchor))
            send.assert_called_once_with("wisp", ME, self.pid, cid="", surface=surface.web(""))
        self.assertEqual(r.status, 200)
        self.assertIn(b"sent to wisp", r.body)
        self.assertEqual(comments.get_post("wisp", self.pid)["sent"], "web-test#0")
        self.assertEqual(comments.threads("wisp")[0]["anchor"], anchor)

    def test_artifact_comment_send_returns_the_dedicated_thread_header(self):
        from supervisor import artifacts

        def send(name, login, text, files, *, cid, mid, **kwargs):
            return {**web_chat.load(cid), "turns": [{"mid": mid}]}, f"sent to {name}"

        with mock.patch.object(artifacts, "summary", return_value={"title": "Plan"}), \
                mock.patch.object(web_chat, "SUP_DIR", self.sup), \
                mock.patch.object(web_chat, "send", side_effect=send):
            kept = self.add(doc="notes/artifacts/plan/")
            self.assertNotIn("X-Chat", kept.headers)
            response = self.post("send", pid=self.pid, cid="from")
            self.assertEqual(response.status, 200, response.body)
            self.assertEqual(response.headers["X-Thread"], "c1")
            cid = response.headers["X-Chat"]
            self.assertEqual(web_chat.load(cid)["artifact"], "plan")
            self.assertEqual(comments.get_post("wisp", self.pid)["sent"], f"{cid}#0")

    def test_unsent_edit_delete_and_sent_refusals(self):
        self.add()
        self.sync.reset_mock()
        r = self.post("edit", pid=self.pid, text="Edited")
        self.assertEqual((r.status, r.headers["X-Thread"]), (200, "c1"))
        self.assertEqual(comments.get_post("wisp", self.pid)["text"], "Edited")
        self.sync.assert_called_once_with("wisp", ["plan.md"])      # the copy shows the edited text
        comments.mark_sent("wisp", self.pid, "web-test#0")
        for action in ("edit", "delete"):
            r = self.post(action, pid=self.pid, text="No")
            self.assertEqual(r.status, 409)
            self.assertIn(b"refused:", r.body)
        self.assertEqual(comments.get_post("wisp", self.pid)["text"], "Edited")
        other = "p-0000000000000002"
        self.add(pid=other)
        self.sync.reset_mock()
        r = self.post("delete", pid=other)
        self.assertEqual((r.status, r.headers["X-Thread"]), (200, "c2"))
        self.sync.assert_called_once_with("wisp", ["plan.md"])      # and no longer holds a deleted one
        self.assertEqual([t["id"] for t in comments.threads("wisp")], ["c1"])

    def test_send_existing_post_and_resolve_queues_notice_and_syncs(self):
        self.add()
        with mock.patch.object(web_chat, "send_comment", side_effect=self.sent) as send:
            r = self.post("send", pid=self.pid)
            send.assert_called_once_with("wisp", ME, self.pid, cid="", surface=surface.web(""))
        self.assertEqual((r.status, r.headers["X-Thread"]), (200, "c1"))
        self.assertEqual(comments.get_post("wisp", self.pid)["sent"], "web-test#0")
        with mock.patch.object(web_chat, "_sync_copies") as sync:
            r = self.post("state", thread="c1", state="resolved")
            sync.assert_called_once_with("wisp", ["plan.md"])
        self.assertEqual((r.status, r.headers["X-Thread"]), (200, "c1"))
        self.assertEqual(comments.threads("wisp")[0]["state"], "resolved")
        self.assertEqual(comments.take_notices("wisp"), ["[The operator resolved c1 on notes/docs/plan.md]"])

    def test_invalid_inputs_and_missing_csrf_do_not_create_posts(self):
        for fields in ({"pid": "bad"}, {"doc": "../escape.md"}, {"anchor": "{"},
                       {"anchor": "[]"}, {"thread": "c999"}):
            with self.subTest(fields=fields):
                r = self.add(**fields)
                self.assertEqual(r.status, 409)
                self.assertIn(b"refused:", r.body)
        self.assertEqual(self.add(csrf=False).status, 403)
        self.assertEqual(self.add(name="missing").status, 404)
        self.assertEqual(comments.threads("wisp"), [])
        for action in ("edit", "delete", "send"):
            self.assertEqual(self.post(action, pid=self.pid, text="No").status, 409)
        self.assertEqual(self.post("state", thread="c999", state="resolved").status, 409)

    def test_suggest_json_requires_same_origin_and_csrf(self):
        route = "/docs/wisp/suggest"
        data = {"path": "plan.md", "sha": docs.sha(b"a plan"), "cid": "web-cafe",
                "suggestions": [{"old": "plan", "new": "draft", "anchor": None}]}
        headers = {"sec-fetch-site": "same-origin", "content-type": "application/json"}
        self.assertEqual(self.req(route, "POST", cookie=self.cookie, body=json.dumps(data).encode(),
                                  headers=headers).status, 403)
        headers["x-csrf-token"] = self.csrf(self.cookie)
        self.assertEqual(self.req(route, "POST", cookie=self.cookie, body=json.dumps(data).encode(),
                                  headers={**headers, "sec-fetch-site": "cross-site"}).status, 403)
        for payload, status in ((b"[]", 400), (json.dumps({**data, "sha": "stale"}).encode(), 409)):
            self.assertEqual(self.req(route, "POST", cookie=self.cookie, body=payload, headers=headers).status, status)
        self.assertEqual(comments.threads("wisp"), [])
        response = self.req(route, "POST", cookie=self.cookie, body=json.dumps(data).encode(), headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.body)["threads"], ["c1"])
        self.sync.assert_called_once_with("wisp", ["plan.md"])

    def test_send_failure_keeps_new_post_unsent_and_explicit_send_refuses(self):
        with mock.patch.object(web_chat, "send_comment", side_effect=web_chat.Refused("busy <now>")):
            r = self.add(send="1")
            self.assertEqual((r.status, r.headers["X-Thread"]), (200, "c1"))
            self.assertIn(b"saved, but not sent: busy &lt;now&gt;", r.body)
            self.assertIsNone(comments.get_post("wisp", self.pid)["sent"])
            self.assertEqual(self.post("send", pid=self.pid).status, 409)
        self.assertEqual(len(comments.threads("wisp")[0]["posts"]), 1)

import base64
import copy
import json
import urllib.parse
from datetime import datetime
from unittest import mock

from supervisor import broker, core, google, mail, mail_html, mail_preview
from supervisor.tests import test_app_api, test_mail

ADDRESS = "river+work@example.com"
THREAD = "abc123"
OLD = "abc124"
NEW = "abc125"
SENT = "abc126"
ROUTE = "/app/v1/chat/wisp/mail-preview"


class PreviewGmail(test_mail.FakeGmail):
    def __call__(self, req, timeout=0):
        url = urllib.parse.urlsplit(req.full_url)
        path = url.path.removeprefix(urllib.parse.urlsplit(mail.API).path).strip("/")
        if path.startswith("messages/") and path.count("/") == 1:
            params = dict(urllib.parse.parse_qsl(url.query))
            self.requests.append((req.get_method(), path, params))
            mid = path.split("/")[1]
            for tid, messages in self.threads.items():
                for msg in messages:
                    if msg["id"] == mid:
                        return self._answer({"id": mid, "threadId": tid})
            raise self._error(req.full_url, 404, {"error": {"message": "No such message"}})
        return super().__call__(req, timeout)


class MailPreviewTest(test_app_api.AppTest):
    def setUp(self):
        secrets = {"GMAIL_WORK_CLIENT_ID": "cid", "GMAIL_WORK_CLIENT_SECRET": "fake-secret"}
        patch = mock.patch.object(core, "secrets_env", return_value=secrets)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.gmail = PreviewGmail(ADDRESS)
        self.gmail.threads.clear()
        patch = mock.patch.object(google, "urlopen", self.gmail)
        patch.start()
        self.addCleanup(patch.stop)
        self.save_account("work", ADDRESS)
        self.save_account("personal", "river@example.org")
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.gmail.add(THREAD, [
            test_mail.msg(OLD, THREAD, [test_mail.TAG, "INBOX", "UNREAD"], 8,
                          "Alex Vale <alex@example.com>", "Garden plans", text="old body",
                          files=[("plans.pdf", b"pdf")]),
            test_mail.msg(NEW, THREAD, ["INBOX"], 10, "Morgan Vale <morgan@example.com>",
                          "Re: Garden plans", text="plain alternative", html="<p>new body</p>"),
            test_mail.msg(SENT, THREAD, ["SENT"], 11, "River Vale <RIVER@example.org>",
                          "Re: Garden plans", text="sent by the operator"),
        ])

    def save_account(self, alias, address, scope=google.GMAIL):
        google._save_account(alias, {"address": address, "client": "work", "refresh_token": "fake-token", "scope": scope})

    def request(self, url=None, **data):
        return self.api(ROUTE, "POST", {"url": url if url is not None else mail.gmail_link(ADDRESS, THREAD), **data})

    def shown(self, url=None, **data):
        response = self.request(url, **data)
        self.assertEqual(response.status, 200, response.body[:500])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return json.loads(response.body)["mail_preview"]

    def gmail_requests(self):
        return [r for r in self.gmail.requests if r[1] != "token"]

    def test_link_forms_canonical_url_and_newest_received_target(self):
        initial = copy.deepcopy(self.gmail.threads)
        for url in (
            "https://mail.google.com/mail/?authuser=RIVER%2BWORK%40example.com#all/%61bc123",
            "https://mail.google.com/mail/u/river%2Bwork%40EXAMPLE.com/#inbox/abc123",
            "https://mail.google.com/mail/u/2/#all/abc123",
            "https://mail.google.com/mail/#all/abc123",
        ):
            with self.subTest(url=url):
                got = self.shown(url)
                self.assertEqual({k: got[k] for k in ("account", "address", "thread", "subject", "target", "url")},
                                 {"account": "work", "address": ADDRESS, "thread": THREAD, "subject": "Garden plans",
                                  "target": NEW, "url": "https://mail.google.com/mail/?authuser=river%2Bwork%40example.com"
                                  "#all/abc123"})
                old, received, sent = got["messages"]
                self.assertEqual(old["from"], {"name": "Alex Vale", "address": "alex@example.com"})
                self.assertIsNotNone(datetime.fromisoformat(old["date"]).tzinfo)
                self.assertEqual(old["text"], "old body")
                self.assertEqual(old["attachments"], [{"name": "plans.pdf", "type": "application/pdf", "size": 3}])
                self.assertEqual(received["html"], "<p>new body</p>")
                self.assertIsNone(received["text"])
                self.assertTrue(sent["mine"])
        self.assertEqual(self.gmail.threads, initial)
        self.assertTrue(all(method == "GET" for method, _, _ in self.gmail_requests()))

    def test_message_id_lookup_and_thread_id_equal_to_first_message(self):
        got = self.shown(mail.gmail_link(ADDRESS, OLD))
        self.assertEqual(got["target"], OLD)
        self.assertEqual(self.gmail_requests(), [
            ("GET", "labels", {}), ("GET", f"threads/{OLD}", {"format": "full"}),
            ("GET", f"messages/{OLD}", {"format": "minimal"}), ("GET", f"threads/{THREAD}", {"format": "full"}),
        ])
        self.gmail.threads[THREAD][0]["id"] = THREAD
        self.assertEqual(self.shown()["target"], NEW)

    def test_invisible_messages_and_threads_share_an_error(self):
        threads = self.gmail.threads
        threads["bbb222"] = [test_mail.msg("bbb222", "bbb222", ["INBOX"], 8, "Alex <alex@example.com>",
                                           "Private subject", text="private body")]
        threads["ccc333"] = [test_mail.msg("ccc333", "ccc333", [test_mail.TAG, "TRASH"], 9,
                                           "Alex <alex@example.com>", "Private subject", text="private body")]
        threads[THREAD].append(test_mail.msg("ccc334", THREAD, [test_mail.TAG, "TRASH"], 9,
                                             "Alex <alex@example.com>", "Private subject", text="private body"))
        replies = []
        for key in ("bbb222", "ccc333", "ccc334", "ddd444"):
            reply = self.request(mail.gmail_link(ADDRESS, key))
            self.error(reply, 404, "not_found")
            replies.append(reply.body)
        self.assertEqual(len(set(replies)), 1)
        self.assertNotIn(b"private", replies[0].lower())
        self.assertNotIn(("GET", "messages/bbb222", {"format": "minimal"}), self.gmail_requests())

    def test_wrong_account_and_revoke_between_calls(self):
        self.shown()
        before = list(self.gmail.requests)
        reply = self.request(mail.gmail_link("river@example.org", THREAD))
        self.error(reply, 409, "refused")
        self.assertNotIn(b"Garden plans", reply.body)
        core.set_mail_grants("wisp", [])
        reply = self.request()
        self.error(reply, 409, "refused")
        self.assertNotIn(b"Garden plans", reply.body)
        self.assertEqual(before, self.gmail.requests)

    def test_account_failures_do_not_hide_a_success_or_turn_into_not_found(self):
        core.set_mail_grants("wisp", [{"account": "missing", "label": "AssistantAccess"},
                                      {"account": "work", "label": "AssistantAccess"}])
        self.assertEqual(self.shown("https://mail.google.com/mail/u/0/#all/abc123")["target"], NEW)
        reply = self.request("https://mail.google.com/mail/#all/fff999")
        err = self.error(reply, 409, "refused")
        self.assertIn("fix", err)
        self.save_account("work", ADDRESS, google.CALENDAR)
        err = self.error(self.request(), 409, "refused")
        self.assertIn("fix", err)

    def test_google_failure_in_one_account_still_tries_the_next(self):
        core.set_mail_grants("wisp", [{"account": "personal", "label": "AssistantAccess"},
                                      {"account": "work", "label": "AssistantAccess"}])
        labels = mail.labels

        def sometimes_unavailable(acct):
            if acct.alias == "personal":
                raise google.ApiError(503, "service unavailable")
            return labels(acct)

        with mock.patch.object(mail, "labels", side_effect=sometimes_unavailable):
            self.assertEqual(self.shown("https://mail.google.com/mail/u/0/#all/abc123")["account"], "work")
            self.error(self.request("https://mail.google.com/mail/#all/fff999"), 502, "unavailable")

    def test_google_error_and_renamed_labels(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": "Renamed"},
                                      {"account": "work", "label": "AssistantAccess"}])
        self.assertEqual(self.shown()["target"], NEW)
        del self.gmail.labels[test_mail.TAG]
        self.error(self.request(), 404, "not_found")
        with mock.patch.object(mail, "labels", side_effect=google.ApiError(503, "provider details")):
            reply = self.request()
        self.error(reply, 502, "unavailable")
        self.assertNotIn(b"provider details", reply.body)

    def add_image(self, mid, content, size=None):
        msg = next(msg for msg in self.gmail.threads[THREAD] if msg["id"] == mid)
        msg["payload"]["parts"].append({"mimeType": "image/png", "filename": "image.png",
                                        "headers": [{"name": "Content-ID", "value": "<image>"}],
                                        "body": {"attachmentId": "inline-image",
                                                 "size": len(content) if size is None else size}})
        self.gmail.files["inline-image"] = content
        return msg

    def test_brief_and_inline_attachment(self):
        msg = self.add_image(NEW, b"example image")
        msg["payload"]["parts"][1]["body"]["data"] = test_mail.b64(b'<img src="cid:image" alt="Diagram">')
        core.set_mail_grants("wisp", [{"account": "work", "label": mail.ALL}])
        [brief] = self.shown(brief=True)["messages"]
        self.assertEqual((brief["id"], brief["html"], brief["text"]), (NEW, None, None))
        self.assertEqual(brief["attachments"], [{"name": "image.png", "type": "image/png", "size": 13}])
        self.assertEqual(self.gmail_requests(), [("GET", f"threads/{THREAD}", {"format": "full"})])
        self.assertIn('src="data:image/png;base64,ZXhhbXBsZSBpbWFnZQ=="', self.shown()["messages"][1]["html"])
        msg["payload"]["parts"][-1]["body"]["size"] = mail_preview.ANSWER_BYTES + 1
        self.gmail.requests.clear()
        self.assertEqual(self.shown()["messages"][1]["html"], "Diagram")
        self.assertEqual(self.gmail_requests(), [("GET", f"threads/{THREAD}", {"format": "full"})])

    def test_encoding_caps_and_target_survives_the_message_limit(self):
        messages = self.gmail.threads[THREAD]
        messages[0]["payload"]["parts"][0].update(
            body={"data": test_mail.b64("Caffè".encode("iso-8859-1"))},
            headers=[{"name": "Content-Type", "value": "text/plain; charset=iso-8859-1"}])
        for i in range(32):
            # Reuse the encoded HTML in the fake; only the newest few bodies fit in a response.
            ms = test_mail.msg(f"a{i:05x}", THREAD, ["INBOX"], 11, "Alex <alex@example.com>", "Garden plans")
            messages.append(ms)
        encoded = test_mail.b64(("<p>" + "é" * mail_html.MESSAGE_BYTES + "</p>").encode())
        for msg in messages[-32:]:
            msg["payload"]["parts"].append({"mimeType": "text/html", "body": {"data": encoded}})
        got = self.shown(mail.gmail_link(ADDRESS, OLD))
        self.assertEqual((got["target"], got["omitted"], len(got["messages"])), (OLD, 5, 30))
        self.assertEqual(got["messages"][0]["text"], "Caffè")
        sizes = [len((msg["html"] or msg["text"] or "").encode()) for msg in got["messages"]]
        self.assertLessEqual(max(sizes), mail_html.MESSAGE_BYTES)
        self.assertLessEqual(sum(sizes), mail_preview.ANSWER_BYTES)
        self.assertTrue(got["messages"][-1]["cut"])
        self.assertEqual(got["messages"][1]["html"], "")
        self.assertTrue(got["messages"][1]["cut"])

    def test_a_text_split_around_an_attachment_is_shown_whole(self):
        """Apple Mail writes one HTML part before each attachment and one after: only the first was shown."""
        for kind, field, want in (("text/html", "html", "<p>first half</p>\n<p>second half</p>"),
                                  ("text/plain", "text", "first half\n\nsecond half")):
            with self.subTest(kind=kind):
                def part(text):
                    text = f"<p>{text}</p>" if kind == "text/html" else text
                    return {"mimeType": kind, "headers": [],
                            "body": {"data": base64.urlsafe_b64encode(text.encode()).decode()}}
                payload = self.gmail.threads[THREAD][1]["payload"]
                payload.pop("body", None)
                payload.update(mimeType="multipart/mixed", parts=[
                    part("first half"),
                    {"mimeType": "application/pdf", "filename": "plans.pdf", "body": {"attachmentId": "a", "size": 3}},
                    part("second half")])
                message = next(m for m in self.shown()["messages"] if m["id"] == NEW)
                self.assertEqual(message[field], want)
                self.assertEqual([a["name"] for a in message["attachments"]], ["plans.pdf"])

    def test_inline_images_are_limited_in_number(self):
        """One request each: an email with hundreds of tiny ones held the preview and spent the quota."""
        images = [{"mimeType": "image/png", "filename": f"{i}.png", "headers": [{"name": "Content-ID", "value": f"<i{i}>"}],
                   "body": {"attachmentId": f"image{i}", "size": 3}} for i in range(80)]
        source = "<p>hello</p>" + "".join(f'<img src="cid:i{i}" alt="pic{i}">' for i in range(80))
        self.gmail.threads[THREAD][1]["payload"].update(mimeType="multipart/related", body={}, parts=[
            {"mimeType": "text/html", "headers": [],
             "body": {"data": base64.urlsafe_b64encode(source.encode()).decode()}}, *images])
        with mock.patch.object(mail, "_part_bytes", wraps=lambda acct, msg, part: (
                mail._b64(part["body"]["data"]) if part["body"].get("data") else b"png")) as read:
            message = next(m for m in self.shown()["messages"] if m["id"] == NEW)
        fetched = [c for c in read.call_args_list if c.args[2]["body"].get("attachmentId")]
        self.assertEqual(len(fetched), mail_preview.FETCHES)
        self.assertEqual(message["html"].count("data:image/png"), mail_preview.FETCHES)
        self.assertIn("pic79", message["html"])
        self.assertTrue(message["cut"])

    def test_the_feed_says_when_the_mail_access_changes(self):
        def feed():
            return self.api("/app/v1/chat/wisp", "GET")
        first = json.loads(feed().body)
        self.assertTrue(first["mail_access"])
        self.assertEqual(json.loads(feed().body)["version"], first["version"])
        core.set_mail_grants("wisp", [{"account": "work", "label": "Other"}])
        second = json.loads(feed().body)
        self.assertNotEqual(second["mail_access"], first["mail_access"])
        self.assertNotEqual(second["version"], first["version"])
        core.set_mail_grants("wisp", [])
        self.assertNotIn("mail_access", json.loads(feed().body))

    def test_a_chat_of_an_instance_that_reads_mail_can_be_marked_seen(self):
        """`seen` compared the version with one that lacked the mail access: such a chat stayed unread for good."""
        shown = json.loads(self.api("/app/v1/chat/wisp", "GET").body)
        self.assertTrue(shown["mail_access"])
        self.assertEqual(self.api(f"/app/v1/chat/wisp?since={shown['version']}&live={shown['live']}&wait=0",
                                  "GET").status, 304)
        core.set_mail_grants("wisp", [{"account": "work", "label": "Other"}])   # what was drawn is still the same
        seen = self.api("/app/v1/chat/wisp/seen", "POST", {"version": shown["version"]})
        self.assertEqual(seen.status, 200, seen.body)
        stale = self.api("/app/v1/chat/wisp/seen", "POST", {"version": "0" * 16})
        self.assertEqual(stale.status, 409)

    def test_html_that_shows_nothing_falls_back_to_the_text(self):
        message = self.gmail.threads[THREAD][1]
        broken = test_mail.msg(NEW, THREAD, ["INBOX"], 10, "Morgan Vale <morgan@example.com>", "Re: Garden plans",
                               text="the plain words", html="<title>T<p>lost</p>")
        message["payload"] = broken["payload"]
        shown = next(m for m in self.shown()["messages"] if m["id"] == NEW)
        self.assertEqual((shown["html"], shown["text"]), (None, "the plain words"))

    def test_invalid_input_never_reaches_gmail(self):
        for url in (12, "", "x" * 2049, "https://example.com/mail/#all/abc123",
                    "https://mail.google.com/mail/#drafts/abc123", "https://mail.google.com/mail/#search/abcdef",
                    "https://mail.google.com/mail/?compose=new#all/abc123",
                    "https://mail.google.com/mail/?Compose=1#all/abc123", "https://mail.google.com/mail/?view=CM#all/abc123",
                    "https://mail.google.com/mail/extra#all/abc123", "https://mail.google.com/mail/#/abc123",
                    "https://mail.google.com/mail/#abc123"):
            with self.subTest(url=str(url)[:70]):
                self.error(self.request(url), 400, "bad_link")
        self.error(self.request(brief=1), 400, "bad_request")
        self.assertEqual(self.gmail.requests, [])

    def test_tool_link_lines_and_legacy_trial_listing(self):
        acct = google.Account("work", core.secrets_env()).require(google.GMAIL)
        rendered = mail.render(f"work/{THREAD}", ["AssistantAccess"], self.gmail.threads[THREAD], acct, "the operator")
        links = [line for line in rendered.splitlines() if line.startswith("Link: ")]
        self.assertEqual(links, [f"Link: {mail.gmail_link(ADDRESS, mid)}" for mid in (OLD, NEW, SENT)])
        saved = {"query": "", "account": "", "limit": 20, "rows": [],
                 "searched": ["work/AssistantAccess", "work/Other"], "failed": [], "remaining": {}}
        expected = "searched work/AssistantAccess, work/Other: no threads"
        self.assertEqual(broker.Broker._mail_listing(None, saved), expected)
        saved["addresses"] = {"work": ADDRESS, "personal": "river@example.org"}
        self.assertEqual(broker.Broker._mail_listing(None, saved), expected)   # nothing found: nothing to link
        saved["rows"] = [mail.row(f"work/{THREAD}", self.gmail.threads[THREAD])]
        hints = [line for line in broker.Broker._mail_listing(None, saved).splitlines() if line.startswith("To link")]
        self.assertEqual(hints, [f"To link a work thread, use {mail.gmail_link(ADDRESS, '<id>')} "
                                 "with the ID after work/."])

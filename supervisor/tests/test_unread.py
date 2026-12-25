"""Unread replies and bounded read marks through the native app API."""
import json
from unittest import mock

from supervisor import app_api, messages, web, web_chat, web_seen
from supervisor.tests.test_app_api import AppTest, CID, PNG, turn

NAME = "wisp"
PAIRED = "2026-11-03T14:00:00"
FIRST = "2026-11-03T14:01:00"
LAST = "2026-11-03T14:02:00"
LATER = "2026-11-03T14:03:00"
ROUTE = "/app/v1/unread"
READ = "/app/v1/unread/read"


def stopped(ts, content="", **extra):
    return turn("assistant", ts, content, note="stopped by you", note_kind="stopped",
                spoken={"text": "", "chars": 0, "exact": True, "why": "speech", "at": ts}, **extra)


class UnreadTest(AppTest):
    def setUp(self):
        super().setUp()
        devices = web.devices()
        devices[self.device]["created"] = LATER
        devices["earliest"] = {"created": PAIRED}
        web._write("devices.json", devices)

    def target(self, cid, at=LAST, name=NAME):
        return {"instance": name, "cid": cid, "last": app_api.stamp(at)}

    def test_voice_interruptions_leave_only_the_real_answer_unread(self):
        """Empty replies stopped by voice barge-in made blank Unread rows."""
        self.chat([
            turn("user", PAIRED, "Start", via="voice"), stopped(FIRST),
            turn("user", FIRST, "Keep going", via="voice"), stopped(LAST),
            turn("user", LAST, "Finish", via="voice"), turn("assistant", LATER, "The answer"),
        ])
        result = self.get(ROUTE)
        row, = result["conversations"]
        self.assertEqual(result["replies"], 1)
        self.assertEqual(row["replies"], [{"key": "a5", "ts": app_api.stamp(LATER), "text": "The answer", "attachments": []}])

    def test_only_empty_stops_leave_main_and_thread_read(self):
        """Empty stops made Main and threads unread with nothing to read."""
        self.chat([stopped(FIRST)], cid="web-main", kind="from")
        self.chat([turn("assistant", LAST, note="stopped by you")])
        self.assertEqual(self.get(ROUTE), {"conversations": [], "count": 0, "replies": 0})
        result = self.get("/app/v1/instances")
        sidebar, = result["instances"]
        self.assertEqual((sidebar["unread_main"], sidebar["unread_threads"], sidebar["unread"], result["badge"]),
                         (False, 0, False, 0))
        threads = self.get(f"/app/v1/threads/{NAME}")
        thread, = threads["threads"]
        self.assertFalse(thread["unread"])
        self.assertFalse(threads["from"]["unread"])
        self.assertIsNone(thread["last"])
        self.assertIsNone(threads["from"]["last"])

    def test_stopped_reply_keeps_partial_words(self):
        """Blank stopped rows buried partial answers that should stay unread."""
        self.chat([stopped(FIRST, "A partial answer"), stopped(LAST)])
        row, = self.get(ROUTE)["conversations"]
        self.assertEqual(row["replies"],
                         [{"key": "a0", "ts": app_api.stamp(FIRST), "text": "A partial answer", "attachments": []}])

    def test_empty_stop_does_not_count_toward_same_second_mark(self):
        """An empty stopped reply inflated the same-second seen count."""
        chat = self.chat([stopped(LAST), turn("assistant", LAST, "First answer")])
        self.get(READ, method="POST", data={"conversations": [self.target(CID)]})
        self.assertEqual(self.get(ROUTE)["count"], 0)
        chat["turns"].append(turn("assistant", LAST, "Second answer"))
        web_chat.save(chat)
        row, = self.get(ROUTE)["conversations"]
        self.assertEqual(row["replies"],
                         [{"key": "a2", "ts": app_api.stamp(LAST), "text": "Second answer", "attachments": []}])
        self.assertEqual(web_seen.shared_mark(NAME, CID)["last_count"], 1)

    def test_failed_empty_reply_shows_why(self):
        """Failures with no answer text appeared as blank Unread rows."""
        self.chat([turn("assistant", FIRST, note="Timed out", note_kind="model")])
        row, = self.get(ROUTE)["conversations"]
        reply, = row["replies"]
        self.assertEqual(reply["text"], "The model could not finish the reply.")

    def test_stopped_reply_with_only_docs_shows_what_changed(self):
        """A stopped reply that changed a document appeared blank in Unread."""
        self.chat([stopped(FIRST, docs=[{"path": "ledger [draft].md"}])])
        row, = self.get(ROUTE)["conversations"]
        reply, = row["replies"]
        self.assertEqual(reply["text"], r"[ledger \[draft\].md](notes/docs/ledger%20%5Bdraft%5D.md) — changed")

    def test_lists_main_and_thread_and_matches_sidebar(self):
        self.chat([
            turn("assistant", PAIRED, "Before unread"),
            turn("assistant", FIRST, "**Thread reply**\n\nFull text."),
            turn("user", LATER, "Operator message"),
        ], title="Plans")
        self.chat([turn("user", LATER, "No reply")], cid="web-user")
        self.chat([turn("assistant", LATER, "Failed", retried=True)], cid="web-retried")
        self.message(LAST, "cycle.md", "Main reply", talk=None)
        self.message(LATER, "operator.md", "Operator note", frm="operator", to=NAME,
                     talk=None, via=messages.BACKGROUND)

        response = self.api(ROUTE)
        self.assertEqual(response.status, 200, response.body)
        result = json.loads(response.body)
        self.assertEqual(result, {"conversations": [
            {"instance": NAME, "cid": "web-retried", "title": web_chat.title(web_chat.load("web-retried")),
             "kind": "topic", "last": app_api.stamp(LATER), "replies": [], "more": 0},
            {"instance": NAME, "cid": "from", "title": None, "kind": "main", "last": app_api.stamp(LAST),
             "replies": [{"key": "scycle.md", "ts": app_api.stamp(LAST), "text": "Main reply", "attachments": []}], "more": 0},
            {"instance": NAME, "cid": CID, "title": "Plans", "kind": "topic", "last": app_api.stamp(FIRST),
             "replies": [{"key": "a1", "ts": app_api.stamp(FIRST), "text": "**Thread reply**\n\nFull text.", "attachments": []}],
             "more": 0},
        ], "count": 3, "replies": 2})
        self.assertEqual(self.api(ROUTE, headers={"if-none-match": response.headers["ETag"]}).status, 304)
        sidebar, = self.get("/app/v1/instances")["instances"]
        threads = self.get(f"/app/v1/threads/{NAME}")["threads"]
        unread_threads = {(NAME, t["id"]) for t in threads if t["unread"]}
        self.assertEqual(sidebar["unread_threads"], len(unread_threads))
        sidebar_keys = unread_threads | ({(NAME, "from")} if sidebar["unread_main"] else set())
        self.assertEqual({(row["instance"], row["cid"]) for row in result["conversations"]}, sidebar_keys)

    def test_unread_attachments_match_the_feed_and_open_by_url(self):
        path = self.sup / "operator-inbox" / "attachments" / "example" / "x.png"
        path.parent.mkdir(parents=True)
        path.write_bytes(PNG)
        att = {"name": "x.png", "path": ".supervisor/operator-inbox/attachments/example/x.png",
               "rel": "attachments/example/x.png", "bytes": len(PNG)}
        text = "Here it is.\n\nAttachments: see above."
        self.message(FIRST, "picture.md", text + messages.attachment_lines([att], "path"),
                     attachments=[att], talk=None)
        self.message(LAST, "only-file.md", messages.attachment_lines([att], "rel").strip(),
                     attachments=[att], talk=None)
        self.chat([turn("assistant", LATER, "Screenshot", attachments=[att])])

        conversations = {c["cid"]: c["replies"] for c in self.get(ROUTE)["conversations"]}
        self.assertEqual([r["text"] for r in conversations["from"]], [text, ""])
        self.assertEqual([r["text"] for r in conversations[CID]], ["Screenshot"])
        self.assertEqual(web_chat.summary(NAME)["line"], "(a file)")
        self.assertEqual(self.get(f"/app/v1/threads/{NAME}")["from"]["line"], "(a file)")
        for cid, replies in conversations.items():
            route = f"/app/v1/chat/{NAME}" if cid == "from" else f"/app/v1/chat/{NAME}/{cid}"
            feed = self.get(route)["items"]
            for reply in replies:
                item = next(i for i in feed if i["key"] == reply["key"])
                self.assertEqual(reply["text"], item.get("text", item.get("content")))
                url = (f"/app/v1/file/chat/{CID}/0/0" if cid == CID else
                       f"/app/v1/file/message/{item['file']}/0")
                self.assertEqual(reply["attachments"], [{"name": "x.png", "bytes": len(PNG), "image": True,
                                                        "text": False, "url": url}])
                self.assertEqual(reply["attachments"], item["attachments"])
                response = self.api(url)
                self.assertEqual((response.status, response.body), (200, PNG))

    def test_only_the_exact_final_attachment_lines_are_removed(self):
        att = {"name": "x.png", "path": "some/x.png", "bytes": 72}
        suffix = messages.attachment_lines([att], "path")
        for text, expected in (("Attachments: my list", "Attachments: my list"),
                               ("Text" + suffix + "\nMore", "Text" + suffix + "\nMore"),
                               ("Text" + suffix + suffix, "Text" + suffix)):
            with self.subTest(text=text):
                row = {"from": NAME, "file": "picture.md", "ts": FIRST, "text": text, "attachments": [att]}
                self.assertEqual(web_chat.message_item(NAME, row, {})["text"], expected)

    def test_same_stamp_respects_last_count_and_seen_conversations_disappear(self):
        chat = self.chat([turn("assistant", LAST, "Read first")])
        shown, = self.get(ROUTE)["conversations"]
        target = {key: shown[key] for key in ("instance", "cid", "last")}
        with mock.patch.object(web_seen, "seen_until", wraps=web_seen.seen_until) as seen_until:
            self.assertEqual(self.get(READ, method="POST", data={"conversations": [target]}),
                             {"marked": 1, "skipped": [], "badge": 0})
            seen_until.assert_called_once_with(self.device, NAME, CID, LAST)
        self.assertEqual(self.get(ROUTE), {"conversations": [], "count": 0, "replies": 0})
        chat["turns"].extend([turn("user", LAST, "Operator"), turn("assistant", LAST, "New second")])
        web_chat.save(chat)
        row, = self.get(ROUTE)["conversations"]
        self.assertEqual(row["replies"], [{"key": "a2", "ts": app_api.stamp(LAST), "text": "New second", "attachments": []}])

    def test_returns_newest_twenty_and_counts_all_unread_from_whole_feed(self):
        count = web_chat.CHAT_WINDOW + 21
        self.chat([turn("assistant", FIRST, str(i)) for i in range(count)])
        result = self.get(ROUTE)
        row, = result["conversations"]
        self.assertEqual([r["text"] for r in row["replies"]], [str(i) for i in range(count - 20, count)])
        self.assertEqual((row["more"], result["replies"]), (count - 20, count))

    def test_read_marks_main_only_through_rendered_stamp_and_skips_unknown_targets(self):
        self.message(LAST, "first.md", "First", talk=None)
        shown, = self.get(ROUTE)["conversations"]
        next_second = "2026-11-03T14:02:01"
        self.message(next_second, "new.md", "New", talk=None)
        self.chat([], cid="web-foreign", instance="foreign")
        result = self.get(READ, method="POST", data={"conversations": [
            self.target("from", name="foreign"), self.target("web-foreign"),
            self.target("invalid"), {"instance": NAME, "cid": "from", "last": shown["last"]},
        ]})
        self.assertEqual(result, {"marked": 1, "skipped": ["foreign/from", "wisp/web-foreign", "wisp/invalid"],
                                  "badge": 1})
        row, = self.get(ROUTE)["conversations"]
        self.assertEqual(row["replies"], [{"key": "snew.md", "ts": app_api.stamp(next_second), "text": "New", "attachments": []}])

    def test_skips_unparseable_stamp_and_marks_other_targets(self):
        self.chat([turn("assistant", LAST, "Keep unread")])
        self.message(LAST, "cycle.md", "Mark read", talk=None)
        result = self.get(READ, method="POST", data={"conversations": [
            {**self.target(CID), "last": "invalid"}, self.target("from"),
        ]})
        self.assertEqual(result, {"marked": 1, "skipped": [f"{NAME}/{CID}"], "badge": 1})
        row, = self.get(ROUTE)["conversations"]
        self.assertEqual(row["cid"], CID)

    def test_rejects_bad_body_before_marking_any_target(self):
        self.chat([turn("assistant", LAST, "Keep unread")])
        for payload in ({}, {"conversations": {}}, {"conversations": [None]},
                        {"conversations": [self.target(CID), {"instance": NAME, "cid": CID, "last": 1}]}):
            with self.subTest(payload=payload):
                self.error(self.api(READ, "POST", payload), 400, "bad_request")
        self.error(self.api(READ, "POST", body=b"[]"), 400, "bad_request")
        self.assertEqual(self.get(ROUTE)["count"], 1)

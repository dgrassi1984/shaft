"""Unread replies and bounded read marks through the native app API."""
import json
from unittest import mock
from urllib.parse import urlencode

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

    def test_talk_live_starts_empty(self):
        """A Talk renewed by an earlier test made this one's voice answer heard, and Unread empty."""
        self.assertEqual(web_chat._talk_live, {})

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


class VoiceUnreadTest(AppTest):
    def setUp(self):
        super().setUp()
        devices = web.devices()
        devices[self.device]["created"] = PAIRED
        web._write("devices.json", devices)
        (self.inst / NAME / "config.env").write_text("VOICE_MODE=on\n")
        self.enterContext(mock.patch.object(web_chat, "_talk_live", {}))
        self.enterContext(mock.patch.object(web_chat, "_warm_requests", {}))
        self.enterContext(mock.patch.object(web_chat, "_run_voice_warm"))

    def voice(self, action, cid=CID, **fields):
        response = self.api(f"/app/v1/chat/{NAME}/voice/{action}", "POST", {"cid": cid, **fields})
        self.assertEqual(response.status, 202 if action == "warm" else 200, response.body)

    def heard(self, cid=CID):
        self.voice("heard", cid, mid="voice-1", turn_end_s=1, total_s=2)

    def exchange(self, *, asked=None, answer=None, before=(), after=(), **chat):
        return self.chat([*before, turn("user", FIRST, "Question", **{"via": "voice", "mid": "voice-1", **(asked or {})}),
                          turn("assistant", LAST, "One. Two.", reply_id="reply-1",
                               **{"talk_closed": "", **(answer or {})}), *after], **chat)

    def assert_unread(self, *keys, cid=CID):
        rows = self.get(ROUTE)["conversations"]
        sidebar, = (summary := self.get("/app/v1/instances"))["instances"]
        threads = self.get(f"/app/v1/threads/{NAME}")
        flags = {t["id"]: t["unread"] for t in threads["threads"]}
        self.assertEqual(flags.get(cid, threads["from"]["unread"]), bool(keys))
        self.assertEqual(sidebar["unread_main"], cid == "from" and bool(keys))
        self.assertEqual(sidebar["unread_threads"], int(cid != "from" and bool(keys)))
        self.assertEqual(sidebar["unread"], bool(keys))
        self.assertEqual(summary["badge"], int(bool(keys)))
        self.assertEqual(web_seen.unread_conversations("", NAME)[cid], bool(keys))
        self.assertEqual([row["cid"] for row in rows], [cid] if keys else [])
        if keys:
            self.assertEqual([reply["key"] for reply in rows[0]["replies"]], list(keys))
        return rows

    def test_close_after_first_sound(self):
        self.exchange()
        self.heard()
        self.voice("warm", over=True)
        self.assert_unread()
        rail = self.req("/fragment/rail", cookie=self.paired())
        self.assertEqual(rail.status, 200, rail.body)
        self.assertIn(b'data-unread-main="0" data-unread-threads="0"', rail.body)

    def test_close_after_first_sound_keeps_older_typed_reply_in_main(self):
        self.exchange(kind="from", before=[turn("user", PAIRED, "Typed"), turn("assistant", FIRST, "Written")])
        self.heard("from")
        self.voice("warm", "from", over=True)
        row, = self.assert_unread("a1", cid="from")
        self.assertEqual(row["last"], app_api.stamp(FIRST))

    def test_next_voice_turn_keeps_previous_reply_out_with_or_without_heard(self):
        for heard in (True, False):
            with self.subTest(heard=heard):
                self.exchange(after=[turn("user", LATER, "Hidden", hidden=True),
                                     turn("user", LATER, "Retried", retried=True)])
                if heard:
                    self.heard()
                response = self.send(text="Continue", mid="voice-2", voice="1", cid=CID)
                self.assertEqual(response.status, 200, response.body)
                self.assert_unread()

    def test_legacy_reply_requires_first_sound_even_with_spoken_followup(self):
        self.chat([turn("user", FIRST, "Question", via="voice", mid="voice-1"),
                   turn("assistant", LAST, "Saved before Talk closes were recorded"),
                   turn("user", LATER, "Continue", via="voice")])
        self.assert_unread("a1")
        self.heard()
        self.assert_unread()

    def test_finish_records_that_talk_was_open_for_the_spoken_reply(self):
        self.chat([turn("user", FIRST, "Question", via="voice", mid="voice-1")], state="replying",
                  reply={"started": FIRST, "turn_start": 1})
        with mock.patch.object(web_chat, "_now", return_value=LAST):
            web_chat._finish(web_chat.Relay(CID), "Answer", [], None, None)
        self.assertEqual(web_chat.load(CID)["turns"][1].get("talk_closed"), "")
        self.voice("warm", over=True)
        self.assertEqual(web_chat.load(CID)["turns"][1]["talk_closed"], "after")

    def test_close_without_first_sound(self):
        self.exchange()
        self.voice("warm")
        self.voice("warm", over=True)
        self.assert_unread("a1")

    def test_positions_before_close(self):
        for why, heard, expected in (("end", "One.", ("a1",)), ("end", "One. Two.", ()),
                                     ("sound", "One.", ("a1",)), ("speech", "One.", ()),
                                     ("speech", "", ("a1",)), ("stop", "One.", ())):
            with self.subTest(why=why, heard=heard):
                self.exchange()
                self.heard()
                self.voice("position", reply="reply-1", why=why, heard=heard, before="", cut="", cut_heard="")
                self.voice("warm", over=True)
                self.assert_unread(*expected)

    def test_close_during_reply_survives_reopen_and_followup(self):
        self.chat([turn("user", FIRST, "Question", via="voice", mid="voice-1")], state="replying",
                  reply={"started": FIRST, "turn_start": 1})
        relay = web_chat.Relay(CID)
        self.heard()
        self.voice("warm", over=True)
        self.voice("warm")
        response = self.send(mode="queue", text="Continue", mid="voice-2", voice="1", cid=CID)
        self.assertEqual(response.status, 200, response.body)
        with mock.patch.object(web_chat, "_now", return_value=LAST):
            web_chat._finish(relay, "First late answer", [], None, None)
            web_chat._finish(web_chat.Relay(CID), "Second late answer", [], None, None)
        self.assertEqual([t.get("talk_closed") for t in web_chat.load(CID)["turns"] if t["role"] == "assistant"],
                         ["before", "before"])
        with mock.patch.object(web_chat, "_now", return_value="2026-11-04T14:00:00"):
            response = self.send(text="Next day", mid="voice-3", voice="1", cid=CID)
            self.assertEqual(response.status, 200, response.body)
        self.assert_unread("a1", "a3")

    def test_close_during_the_next_reply_leaves_the_one_before_heard(self):
        """Closing Talk while the next reply ran marked the answer already spoken over as never heard."""
        self.exchange(after=[turn("user", LATER, "Go on", via="voice", mid="voice-2")], state="replying",
                      reply={"started": LATER, "turn_start": 3})
        self.voice("warm", over=True)
        self.assert_unread()

    def test_typed_interjection_does_not_hide_that_the_answer_was_heard(self):
        """The answer to a spoken question, with a typed message added while it ran, stayed unread."""
        self.chat([turn("user", FIRST, "Question", via="voice", mid="voice-1"),
                   turn("user", FIRST, "Typed", mid="typed", interjected=True),
                   turn("assistant", LAST, "Answer", talk_closed="")])
        self.heard()
        self.voice("warm", over=True)
        self.assert_unread()

    def test_message_too_late_for_a_reply_belongs_to_the_next(self):
        """Its answer is a second assistant turn in a row: both, heard, stayed unread."""
        late = turn("user", FIRST, "And that?", via="voice", mid="voice-1", interjected=True, after=2)
        self.chat([turn("user", FIRST, "Question", via="voice", mid="voice-0"), late,
                   turn("assistant", LAST, "First", talk_closed=""),
                   turn("assistant", LATER, "Second", talk_closed="")])
        self.voice("warm", over=True)
        self.assert_unread("a3")
        self.heard()
        self.assert_unread()

    def test_live_expiry_and_restart(self):
        self.exchange()
        with mock.patch.object(web_chat.time, "monotonic", return_value=500) as now:
            self.voice("warm")
            self.assert_unread()
            now.return_value = 620
            self.assert_unread("a1")
            self.voice("warm")
            with mock.patch.object(web_chat, "_talk_live", {}):
                self.assert_unread("a1")

    def mark_unread_read(self, row):
        target = {key: row[key] for key in ("instance", "cid", "last")}
        result = self.get(READ, method="POST", data={"conversations": [target]})
        self.assertEqual(result, {"marked": 1, "skipped": [], "badge": 0})

    def mark_past_live_reply(self, cid):
        if cid == "from":
            self.exchange(cid="web-main", kind="from")
        else:
            self.exchange()
        self.message(LATER, "cycle.md", "Newer sent message", talk=None, thread=None if cid == "from" else cid)
        self.voice("warm", cid)
        row, = self.assert_unread("scycle.md", cid=cid)
        self.mark_unread_read(row)
        self.assert_unread(cid=cid)
        return row

    def assert_live_reply_returns_on_expiry(self, cid):
        with mock.patch.object(web_chat.time, "monotonic", return_value=500) as now:
            row = self.mark_past_live_reply(cid)
            self.mark_unread_read(row)
            self.assert_unread(cid=cid)
            self.assertEqual(web_seen.shared_mark(NAME, cid)["unshown"], [1])
            now.return_value = 620
            reply, = self.assert_unread("a1", cid=cid)
            self.mark_unread_read(reply)
            self.assert_unread(cid=cid)
            mark = web_seen.shared_mark(NAME, cid)
            self.assertEqual((mark["last"], mark["last_count"]), (LATER, 1))
            self.assertNotIn("unshown", mark)

    def test_unread_list_preserves_live_reply_on_expiry(self):
        self.assert_live_reply_returns_on_expiry(CID)

    def test_unread_list_preserves_live_reply_in_main(self):
        self.assert_live_reply_returns_on_expiry("from")

    def test_heard_live_reply_stays_out_of_unread(self):
        self.mark_past_live_reply(CID)
        self.heard()
        self.voice("warm", over=True)
        self.assert_unread()

    def test_seen_chat_clears_live_reply_from_unread(self):
        with mock.patch.object(web_chat.time, "monotonic", return_value=500) as now:
            self.mark_past_live_reply(CID)
            route = f"/app/v1/chat/{NAME}"
            feed = self.get(f"{route}/{CID}")
            self.get(f"{route}/seen", method="POST", data={"cid": CID, "version": feed["version"]})
            now.return_value = 620
            self.assert_unread()

    def test_browser_seen_clears_live_reply_without_moving_mark_back(self):
        with mock.patch.object(web_chat.time, "monotonic", return_value=500) as now:
            self.mark_past_live_reply(CID)
            cookie = self.paired()
            headers = {"sec-fetch-site": "same-origin", "content-type": "application/x-www-form-urlencoded",
                       "x-csrf-token": self.csrf(cookie)}
            body = urlencode({"inst": NAME, "key": CID, "last": LAST, "count": 1}).encode()
            self.assertEqual(self.req("/seen", "POST", cookie=cookie, headers=headers, body=body).status, 200)
            now.return_value = 620
            self.assert_unread()
            self.assertEqual(web_seen.shared_mark(NAME, CID)["last"], LATER)

    def test_cowork_first_sound_notes_and_expiry(self):
        for delivery, heard in (("voice", True), ("note", True), ("voice", False)):
            with self.subTest(delivery=delivery, heard=heard):
                self.exchange(answer={"delivery": delivery}, cowork="2026-11-03")
                with mock.patch.object(web_chat.time, "monotonic", return_value=500) as now:
                    self.voice("warm", text="Question")
                    if heard:
                        self.heard()
                    self.assert_unread(*(("a1",) if delivery == "note" else ()))
                    now.return_value = 620
                    self.assert_unread(*(() if delivery == "voice" and heard else ("a1",)))

    def test_a_cowork_answer_follows_the_screen_it_was_spoken_from(self):
        """Bug guarded: an iPhone message typed while a Mac Co-work reply ran put its heard answer back in Unread."""
        spoken = {"role": "user", "content": "Question", "ts": LAST, "via": "voice", "heard": {"total_s": 1.0}}
        typed = {"role": "user", "content": "tomorrow", "ts": LAST, "interjected": True, "surface": {"on": "iphone"}}
        for on, more, answer, read in (("mac", [], {"delivery": "voice"}, True), ("mac", [typed], {"delivery": "voice"}, True),
                                       ("mac", [typed], {}, True), ("iphone", [], {}, False)):
            with self.subTest(on=on, more=len(more), answer=answer):
                turns = [{**spoken, "surface": {"on": on}}, *more, {"role": "assistant", "content": "Yes.", "ts": LATER, **answer}]
                chat = {"id": CID, "instance": NAME, "cowork": "2026-11-03", "turns": turns}
                self.assertEqual(web_chat.voice_heard_turns(chat, live=False), {len(turns) - 1} if read else set())

    def test_watch_requires_a_watch_receipt_after_expiry(self):
        with mock.patch.object(web_chat.time, "monotonic", return_value=500) as now:
            self.exchange(asked={"mids": ["watch-1"]})
            self.voice("warm")
            self.assert_unread()
            now.return_value = 620
            self.assert_unread("a1")
            receipt = {"cid": CID, "k": 1, "state": "shown"}
            route = f"/app/v1/receipts/{NAME}"
            self.assertEqual(self.api(route, "POST", {"events": [receipt]}).status, 200)
            self.assert_unread("a1")
            self.assertEqual(self.api(route, "POST", {"events": [{**receipt, "source": "watch"}]}).status, 200)
            self.assert_unread()

    def test_failure_and_sent_rows_stay_unread_and_ties_count_heard_turns(self):
        self.chat([turn("assistant", LAST, "Already read")])
        self.get(READ, method="POST", data={"conversations": [
            {"instance": NAME, "cid": CID, "last": app_api.stamp(LAST)}]})
        self.exchange(before=[turn("assistant", LAST, "Already read")])
        self.heard()
        self.voice("warm", over=True)
        self.assert_unread()
        self.get(READ, method="POST", data={"conversations": [
            {"instance": NAME, "cid": CID, "last": app_api.stamp(LAST)}]})
        chat = web_chat.load(CID)
        chat["turns"].extend([turn("user", LAST, "Try again", via="voice"),
                              turn("assistant", LAST, note="Timed out", note_kind="model", position_reported=True,
                                   talk_closed="")])
        web_chat.save(chat)
        self.message(LAST, "cycle.md", "Sent during Talk", thread=CID)
        self.assert_unread("a4", "scycle.md")
        self.assertEqual(web_seen.shared_mark(NAME, CID)["last_count"], 2)

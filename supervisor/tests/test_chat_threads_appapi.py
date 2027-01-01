"""Thread identity survives feed reads, seen marks and notification delivery."""
import time
from unittest import mock

from supervisor import apns, app_api, messages, web, web_alerts, web_chat, web_seen, webpush
from supervisor.tests.test_app_api import AppTest, turn


NOTIFY = webpush.notify


class ThreadsAppTest(AppTest):
    def setUp(self):
        super().setUp()
        self.paired_since("2026-11-03T12:00:00")
        self.a = self.chat([turn("assistant", "2026-11-03T14:00:00", "Answer A")],
                           cid="web-a", title="Topic A")
        self.b = self.chat([turn("assistant", "2026-11-03T14:01:00", "Answer B")],
                           cid="web-b", title="Topic B", created="2026-11-03T13:59:00", state="replying",
                           reply={"started": "2026-11-03T14:01:00", "waiting": "waiting for Topic A"})
        self.from_model = web_chat.build("wisp", None, [{
            "from": "wisp", "to": "operator", "file": "note.md", "text": "From a cycle",
            "ts": "2026-11-03T14:02:00", "attachments": [{"name": "a.txt", "bytes": 3}]}])
        last_mark = web_chat.last_mark
        for patch in (mock.patch.object(web_chat, "from_feed", create=True, return_value=self.from_model),
                      mock.patch.object(web_chat, "last_mark", side_effect=lambda n, c: last_mark(n, c) if c
                                        else self.from_model)):
            patch.start()
            self.addCleanup(patch.stop)

    def seen(self, cid):
        model = self.from_model if cid == "from" else web_chat.feed("wisp", cid)
        return self.get("/app/v1/chat/wisp/seen", method="POST", data={"cid": cid, "version": model["version"]})

    def test_open_reminder_thread_route(self):
        path = "/app/v1/reminders"
        self.assertIs(self.get(path)["can_open_thread"], True)
        own = self.get(path, method="POST", data={"title": "Review"})["reminder"]
        thread = f"{path}/{own['id']}/thread"
        for data in ({}, {"instance": None}, {"instance": 5}, {"instance": "../wisp"}, {"instance": "missing"}):
            with self.subTest(data=data):
                self.error(self.api(thread, "POST", data), 400, "bad_request")
        self.error(self.api(f"{path}/r-20261103-00000000/thread", "POST", {}), 409, "refused")
        with mock.patch.object(web_chat, "new_thread", side_effect=web_chat.Refused("no thread")):
            self.error(self.api(thread, "POST", {"instance": "wisp"}), 409, "refused")
        first = self.get(thread, method="POST", data={"instance": "wisp"})
        self.assertTrue(first["opened"])
        row = first["reminder"]
        self.assertIsNone(row["instance"])
        self.assertEqual(row["thread_instance"], "wisp")
        self.assertTrue(web_chat.empty("wisp", web_chat.load(row["thread_id"])))
        self.assertEqual((row["group"], row["group_by"]), (None, None))
        self.assertEqual(self.get(thread, method="POST", data={"instance": "wisp"}),
                         {"reminder": row, "opened": False})
        assigned = self.get(path, method="POST", data={"title": "Check", "instance": "wisp"})["reminder"]
        thread = f"{path}/{assigned['id']}/thread"
        with mock.patch.object(web, "_names", return_value=["wisp", "another"]):
            self.error(self.api(thread, "POST", {"instance": "another"}), 409, "refused")
        self.assertTrue(self.get(thread, method="POST", data={})["opened"])

    def test_threads_and_rail_include_each_open_thread_and_from(self):
        self.chat([], state="ended", cid="web-ended")
        got = self.get("/app/v1/threads/wisp")
        self.assertRegex(got.pop("threads_rev"), r"^[0-9a-f]{16}$")
        self.assertEqual(got, {"order": "updated", "groups": [], "threads": [
            {"id": "web-b", "title": "Topic B", "kind": "topic", "artifact": None, "group_id": None,
             "created": app_api.stamp(self.b["created"]), "pinned": False, "movable": True,
             "updated": app_api.stamp("2026-11-03T14:01:00"), "last": app_api.stamp("2026-11-03T14:01:00"), "line": "Answer B", "state": "replying",
             "waiting": "waiting for Topic A", "unread": True, "failed": False, "empty": False, "event": None},
            {"id": "web-a", "title": "Topic A", "kind": "topic", "artifact": None, "group_id": None,
             "created": app_api.stamp(self.a["created"]), "pinned": False, "movable": True,
             "updated": app_api.stamp("2026-11-03T14:00:00"), "last": app_api.stamp("2026-11-03T14:00:00"), "line": "Answer A", "state": "idle",
             "waiting": None, "unread": True, "failed": False, "empty": False, "event": None}],
            # From's state is its conversation's: idle before its first message (2026-11-11)
            "from": {"line": "From a cycle", "last": app_api.stamp("2026-11-03T14:02:00"), "unread": True,
                     "state": "idle", "waiting": None, "failed": False}})
        rail = self.get("/app/v1/instances")
        self.assertEqual((rail["instances"][0]["threads"], rail["instances"][0]["replying"], rail["badge"]), (2, True, 1))

    def test_a_thread_with_nothing_in_it_is_empty(self):
        # Bug 2026-11-25: the apps asked "End the conversation…? It writes up its journal" on closing a thread with
        # nothing in it. The row says it is empty, so they close it unasked; a thread with anything in it is not.
        self.chat([], cid="web-new", title="New thread", created="2026-11-03T14:03:00")
        rows = {c["id"]: c for c in self.get("/app/v1/threads/wisp")["threads"]}
        self.assertIs(rows["web-new"]["empty"], True)
        self.assertEqual((rows["web-a"]["empty"], rows["web-b"]["empty"]), (False, False))
        self.assertNotIn("empty", self.get("/app/v1/threads/wisp")["from"])   # Main never closes

    def test_an_instance_message_routed_into_a_thread_makes_it_not_empty(self):
        """Review of the fix: a thread with no turn but a message routed into it shows that message, so it asks."""
        chat = self.chat([], cid="web-routed", title="Routed", created="2026-11-03T14:03:00")
        with mock.patch.object(web_chat, "sent_during", return_value=[{
                "from": "wisp", "to": "operator", "file": "r.md", "text": "Into the thread", "ts": "2026-11-03T14:04:00"}]):
            row = next(c for c in self.get("/app/v1/threads/wisp")["threads"] if c["id"] == "web-routed")
            self.assertIs(row["empty"], False)
            self.assertFalse(web_chat.empty("wisp", chat))

    def test_closing_as_empty_is_refused_once_the_thread_has_a_turn(self):
        """A stale "empty" never ends a conversation unasked: the server checks it again under the lock."""
        self.chat([], cid="web-new", title="New thread", created="2026-11-03T14:03:00")
        with mock.patch.object(web_chat, "_post", return_value=(404, {"error": {"type": "not_found"}})):
            got = self.get("/app/v1/chat/wisp/end", method="POST", data={"cid": "web-new", "if_empty": True})
        self.assertEqual(got, {"said": "archived"})
        filled = self.chat([turn("user", "2026-11-03T14:05:00", "hello")], cid="web-full", title="Full")
        with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post:
            self.error(self.api("/app/v1/chat/wisp/end", "POST", {"cid": "web-full", "if_empty": True}),
                       409, "not_empty")
        post.assert_not_called()
        self.assertNotEqual(web_chat.load("web-full")["state"], "ended")
        self.assertEqual(filled["state"], "idle")

    def test_from_uses_the_feed_serializer_and_marks_only_from_watching(self):
        got = self.get("/app/v1/from/wisp")
        self.assertIsNone(got["chat"])
        self.assertEqual(got["items"][0]["ts"], app_api.stamp("2026-11-03T14:02:00"))
        self.assertEqual(got["items"][0]["attachments"][0]["url"], "/app/v1/file/message/note.md/0")
        self.assertNotIn("last_count", got)
        self.assertEqual(web_chat.watchers("wisp", "from"), {self.device})
        self.assertEqual(web_chat.watchers("wisp", "web-a"), set())

    def test_seen_marks_only_its_thread_and_badge_counts_instances(self):
        self.assertEqual(self.seen("web-a"), {"unread": False, "badge": 1})
        got = self.get("/app/v1/threads/wisp")
        self.assertEqual([c["unread"] for c in got["threads"]], [True, False])
        self.assertTrue(got["from"]["unread"])
        self.assertEqual(self.seen("web-b")["badge"], 1)
        self.assertEqual(self.seen("from")["badge"], 0)
        self.from_model["last_count"] += 1
        self.assertEqual(web_seen.badge(self.device), 1)

    def test_legacy_marks_merge_other_devices_into_shared_threads(self):
        mark = {"version": "old", "last": "2026-11-03T14:02:00", "last_count": 1}
        other = {"wisp": {"web-a": {"version": "other", "last": "2026-11-03T13:00:00"}}}
        web._write(web_seen.STORE, {self.device: {"wisp": mark}, "other-device": other})
        got = self.get("/app/v1/threads/wisp")
        # The legacy mark stood for the most recently active open thread, also shared with Main.
        self.assertEqual([c["unread"] for c in got["threads"]], [False, True])
        self.assertFalse(got["from"]["unread"])
        self.assertEqual(web._read(web_seen.STORE), {"operator": {"wisp": {"from": mark, "web-b": mark, **other["wisp"]}}})
        self.seen("web-a")
        self.assertEqual(set(web._read(web_seen.STORE)["operator"]["wisp"]), {"web-a", "web-b", "from"})
        self.assertNotIn("other-device", web._read(web_seen.STORE))

    def test_away_and_late_polls_are_scoped_to_the_thread(self):
        for cid in ("web-a", "web-b"):
            self.get(f"/app/v1/chat/wisp/{cid}?at=1000")
        self.get("/app/v1/chat/wisp/away", method="POST", data={"cid": "web-a", "at": 2000})
        self.get("/app/v1/chat/wisp/web-a?at=1500")
        self.assertEqual(web_chat.watchers("wisp", "web-a"), set())
        self.assertEqual(web_chat.watchers("wisp", "web-b"), {self.device})

    def test_reply_in_b_pushes_to_a_viewer_and_opens_b(self):
        self.get("/app/v1/chat/wisp/web-a")
        other, _ = self.pair_app("second")
        web_chat.watching("wisp", other, cid="web-b")
        relay = web_chat.Relay("web-b")
        with mock.patch.object(webpush, "notify", wraps=NOTIFY), \
                mock.patch.object(webpush, "subscriptions", return_value={self.device: {}, other: {}}), \
                mock.patch.object(webpush, "_wake"), mock.patch.object(apns, "_wake"):
            web_chat._finish(relay, "Done B", [], "test failure", 0)
        events = self.get("/app/v1/push/latest")["events"]
        self.assertEqual([(e["url"], e["cid"]) for e in events], [("/i/wisp/chat?id=web-b", "web-b")])
        self.assertNotIn(other, webpush._queue())

    def test_from_message_push_uses_from_watchers_and_routing_hook(self):
        row = {"from": "wisp", "to": "operator", "file": "one.md", "text": "Hello", "alert": "web", "talk": "talk-a"}
        web_chat.watching("wisp", self.device, cid="web-a")
        web_chat.watching("wisp", "other", cid="from")
        with mock.patch.object(messages, "appended", return_value=([(row, 1)], 1)), \
                mock.patch.object(webpush, "subscriptions", return_value={}):
            web_alerts.forward_new()
        event = webpush.notify.call_args.args[0]
        self.assertEqual((event["url"], event["cid"]), ("/i/wisp/chat", "from"))
        self.assertEqual(webpush.notify.call_args.kwargs["skip"], {"other"})

    def test_latest_filters_both_url_forms_and_retains_cid_and_other_instances(self):
        events = [web_chat.reply_event(self.a), web_alerts.event({"from": "wisp", "text": "Cycle", "file": "one.md"}),
                  web_chat.reply_event({**self.b, "instance": "other"})]
        webpush._save_queue({self.device: {"pending": [{**e, "at": time.time()} for e in events]}})
        got = self.get("/app/v1/push/latest?instance=wisp")
        self.assertEqual([(e["instance"], e["cid"]) for e in got["events"]], [("wisp", "web-a"), ("wisp", "from")])
        self.assertEqual(self.get("/app/v1/push/latest?instance=wisp")["events"][0]["cid"], "from")
        self.assertEqual(self.get("/app/v1/push/latest?instance=other")["events"][0]["cid"], "web-b")

    def test_seen_rejects_foreign_or_missing_threads_and_stale_from(self):
        web_chat.save({**self.a, "id": "web-foreign", "instance": "other"})
        for cid in ("web-missing", "web-foreign"):
            self.error(self.api("/app/v1/chat/wisp/seen", "POST", {"cid": cid, "version": "x"}), 404, "not_found")
        err = self.error(self.api("/app/v1/chat/wisp/seen", "POST", {"cid": "from", "version": "old"}), 409, "stale_version")
        self.assertEqual(err["version"], self.from_model["version"])

    def test_stream_selects_the_requested_thread(self):
        relay = web_chat.Relay("web-a")
        relay.emit("answer", text="A")
        relay.close_stream("A", None)
        with mock.patch.object(web_chat, "stream_of", side_effect=lambda cid: relay if cid == "web-a" else None):
            response = self.api("/app/v1/chat/wisp/stream?cid=web-a")
            self.assertEqual(response.status, 200, response.body)
            self.assertIn(b'"text": "A"', b"".join(response.stream))
        self.assertEqual(web_chat.watchers("wisp", "web-a"), {self.device})
        self.assertEqual(web_chat.watchers("wisp", "web-b"), set())

    def test_web_fragment_watches_only_the_explicit_thread(self):
        cookie = self.paired()
        device = web.device_from_cookie(cookie)[0]
        response = self.req("/fragment/chat/wisp?id=web-a", cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertEqual(web_chat.watchers("wisp", "web-a"), {device})
        self.assertEqual(web_chat.watchers("wisp", "web-b"), set())
        self.req("/fragment/chat/wisp?id=web-a&away=1&at=2000", cookie=cookie)
        self.assertEqual(web_chat.watchers("wisp", "web-a"), set())

    def test_omitted_cid_marks_only_main(self):
        """An app that names no conversation reads and marks Main (the instance's own conversation), not a thread."""
        feed = self.get("/app/v1/chat/wisp")
        self.get("/app/v1/chat/wisp/seen", method="POST", data={"version": feed["version"]})
        self.assertEqual(set(web._read(web_seen.STORE)["operator"]["wisp"]), {"from"})

    def test_threads_rows_report_kind_and_rev_changes_when_kind_changes(self):
        from supervisor import event_threads, reminder_threads
        self.chat([], cid="web-meet", title="Design review", created="2026-11-03T13:50:00")
        self.chat([], cid="web-rem", title="⏰ Pay rent", created="2026-11-03T13:51:00")
        with event_threads._locked("wisp") as st:
            st["events"]["ev-1|"] = {"cid": "web-meet", "title": "Design review",
                                     "start": "2026-11-03T15:00:00+00:00", "end": "2026-11-03T16:00:00+00:00",
                                     "cancelled": False, "link": None}
        with reminder_threads._locked("wisp") as entries:
            entries["rem-1"] = {"cid": "web-rem", "title": "Pay rent", "opened": "2026-11-03T13:51:00+00:00",
                                "fired": []}
        got = self.get("/app/v1/threads/wisp")
        rows = {c["id"]: c for c in got["threads"]}
        self.assertEqual(rows["web-meet"]["kind"], "meeting")
        self.assertIsNotNone(rows["web-meet"]["event"])
        self.assertEqual(rows["web-rem"]["kind"], "reminder")
        self.assertIsNone(rows["web-rem"]["event"])
        self.assertEqual(rows["web-a"]["kind"], "topic")
        self.assertNotIn("kind", got["from"])
        rev_before = got["threads_rev"]
        with reminder_threads._locked("wisp") as entries:
            entries["rem-2"] = {"cid": "web-a", "title": "Topic A", "opened": "2026-11-03T14:00:00+00:00", "fired": []}
        after = self.get("/app/v1/threads/wisp")
        self.assertEqual(next(c for c in after["threads"] if c["id"] == "web-a")["kind"], "reminder")
        self.assertNotEqual(after["threads_rev"], rev_before)

    def test_earlier_chats_report_title_kind_and_updated_for_all_kinds(self):
        from supervisor import event_threads, reminder_threads
        self.chat([turn("user", "2026-11-02T10:05:00", "notes", shown="Agenda notes")],
                  cid="web-meetend", title="Q4 sync", state="ended",
                  created="2026-11-02T10:00:00", ended="2026-11-02T12:00:00")
        self.chat([turn("user", "2026-11-02T11:02:00", "done", shown="Done")],
                  cid="web-remend", title="⏰ Renew pass", state="ended",
                  created="2026-11-02T11:00:00", ended="2026-11-02T23:00:00")
        self.chat([turn("user", "2026-11-02T13:00:00", "Check totals", shown="Check totals"),
                   turn("assistant", "2026-11-02T13:15:00", "All matched.")],
                  cid="web-topend", state="ended",
                  created="2026-11-02T12:55:00", ended="2026-11-02T14:00:00")
        with event_threads._locked("wisp") as st:
            st["events"]["ev-end|"] = {"cid": "web-meetend", "title": "Q4 sync", "closed": True,
                                       "start": "2026-11-02T10:00:00+00:00", "end": "2026-11-02T11:00:00+00:00"}
        with reminder_threads._locked("wisp") as entries:
            entries["rem-end"] = {"cid": "web-remend", "title": "Renew pass", "closed": "2026-11-02T23:00:00+00:00",
                                  "opened": "2026-11-02T11:00:00+00:00", "fired": []}
        rows = {c["id"]: c for c in self.get("/app/v1/chats/wisp")["chats"]}
        self.assertEqual(rows["web-meetend"], {
            "id": "web-meetend", "title": "Q4 sync", "kind": "meeting",
            "created": app_api.stamp("2026-11-02T10:00:00"), "ended": app_api.stamp("2026-11-02T12:00:00"),
            "updated": app_api.stamp("2026-11-02T10:05:00"), "excerpt": "Agenda notes", "messages": 1,
        })
        self.assertEqual(rows["web-remend"], {
            "id": "web-remend", "title": "⏰ Renew pass", "kind": "reminder",
            "created": app_api.stamp("2026-11-02T11:00:00"), "ended": app_api.stamp("2026-11-02T23:00:00"),
            "updated": app_api.stamp("2026-11-02T11:02:00"), "excerpt": "Done", "messages": 1,
        })
        self.assertEqual(rows["web-topend"], {
            "id": "web-topend", "title": "Check totals", "kind": "topic",
            "created": app_api.stamp("2026-11-02T12:55:00"), "ended": app_api.stamp("2026-11-02T14:00:00"),
            "updated": app_api.stamp("2026-11-02T13:15:00"), "excerpt": "Check totals", "messages": 1,
        })

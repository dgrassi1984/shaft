"""Receipt routes, shared feed state and the instance's record."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
import json
import re
import threading
import time
from urllib.parse import urlencode
from unittest import mock

from supervisor import app_api, broker, receipts, web, web_alerts, web_chat, webpush
from supervisor.tests import test_app_api as api

FEED = "/app/v1/chat/wisp"
ROUTE = "/app/v1/receipts/wisp"
FIRST = "2026-11-03T14:00:00"


class ReceiptsTest(api.AppTest):
    def setUp(self):
        super().setUp()
        self.paired_since("2026-11-03T12:00:00")
        self.chat([api.turn("assistant", FIRST, "First answer"),
                   api.turn("assistant", "2026-11-03T14:01:00", "Second answer")], kind="from")
        self.browser = self.paired()
        self.headers = {"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.browser)}

    def submit(self, *events, **kw):
        return self.get(ROUTE, method="POST", data={"events": list(events)}, **kw)["recorded"]

    def web_post(self, path, data, json_body=True):
        if json_body:
            body, content_type = json.dumps(data).encode(), "application/json"
        else:
            body, content_type = urlencode(data).encode(), "application/x-www-form-urlencoded"
        return self.req(path, "POST", cookie=self.browser, body=body,
                        headers={**self.headers, "content-type": content_type})

    def test_only_one_message_is_read_on_both_devices_and_retries_keep_first_time(self):
        dev, secret = self.pair_app("laptop-app", "macos")
        first = datetime.fromisoformat(FIRST).astimezone(timezone.utc) + timedelta(minutes=5)
        event = {"cid": "from", "k": 0, "state": "read", "at": first.isoformat()}
        self.assertEqual(self.submit(event), 1)
        retry = {**event, "cid": api.CID, "at": (first - timedelta(minutes=1)).isoformat()}
        self.assertEqual(self.submit(retry), 0)
        # Another source may add a row. The earliest event in the winning state still supplies the time and source.
        self.assertEqual(self.submit({**event, "cid": api.CID, "at": (first + timedelta(minutes=1)).isoformat()},
                                     bearer=f"Bearer {dev}.{secret}"), 1)
        for feed in (self.get(FEED), self.get(FEED + "/" + api.CID, bearer=f"Bearer {dev}.{secret}")):
            self.assertEqual(feed["items"][0]["receipt"], {"at": first.isoformat(), "source": "iphone"})
            self.assertNotIn("receipt", feed["items"][1])
        self.assertEqual(len(receipts._file().read_text().splitlines()), 2)
        html = self.req("/i/wisp/chat", cookie=self.browser).body
        self.assertEqual(html.count(b'data-mark-read'), 1)
        targets = [json.loads(unescape(t)) for t in re.findall(r'data-receipt-target="([^"]*)"', html.decode())]
        self.assertEqual(targets, [{"cid": api.CID, "k": 0}, {"cid": api.CID, "k": 1}])
        self.assertIn(b'class="dim small receipt-read">Read</span>', html)

    def test_shown_does_not_change_feed_or_wake_but_read_wakes_a_held_poll(self):
        model = self.get(FEED)
        inputs = web_chat.inputs("wisp", "from")
        event = {"cid": "from", "k": 0, "state": "shown"}
        with mock.patch("supervisor.reactions._wake_feeds") as wake:
            self.assertEqual(self.submit(event), 1)
            wake.assert_not_called()
        self.assertEqual(web_chat.inputs("wisp", "from"), inputs)
        self.assertEqual(self.get(FEED)["version"], model["version"])
        waiting = threading.Event()
        real_wait = web_chat.wait_change

        def wait(timeout):
            waiting.set()
            real_wait(timeout)

        path = f"{FEED}?since={model['version']}&live={model['live']}&wait=2"
        with ThreadPoolExecutor(max_workers=1) as pool, mock.patch.object(web_chat, "wait_change", side_effect=wait):
            held = pool.submit(self.get, path)
            self.assertTrue(waiting.wait(1))
            self.assertEqual(self.submit({**event, "state": "read"}), 1)
            result = held.result(timeout=3)
        self.assertNotEqual(web_chat.inputs("wisp", "from"), inputs)
        self.assertNotEqual(result["version"], model["version"])
        self.assertIn("receipt", result["items"][0])

    def test_conversation_marks_and_notification_fetch_do_not_mark_a_message_read(self):
        row = self.message("2026-11-03T14:03:00", "stable.md", "A note", talk=None)
        feed = self.get(FEED)
        seen = self.web_post("/seen", {"inst": "wisp", "key": "from", "last": feed["last"]}, json_body=False)
        self.assertEqual(seen.status, 200, seen.body)
        self.get("/app/v1/unread/read", method="POST", data={"conversations": [
            {"instance": "wisp", "cid": "from", "last": feed["last"]}]})
        dev, _ = web.device_from_cookie(self.browser)
        # Queue both kinds for both actual request routes.
        events = [{**event, "at": time.time()} for event in
                  (web_chat.reply_event(web_chat.load(api.CID)), web_alerts.event(row))]
        webpush._save_queue({self.device: {"pending": events}, dev: {"pending": events}})
        self.get("/app/v1/push/latest")
        browser_push = self.req("/push/latest", cookie=self.browser, headers={"sec-fetch-site": "same-origin"})
        self.assertEqual(browser_push.status, 200, browser_push.body)
        self.assertNotIn(b"_receipt", browser_push.body)
        self.assertEqual(self.get(FEED)["version"], feed["version"])
        self.assertTrue(all("receipt" not in item for item in self.get(FEED)["items"]))
        rows = [json.loads(line) for line in receipts._file().read_text().splitlines()]
        self.assertEqual({(r["target"], r["source"], r["state"], r["how"]) for r in rows},
                         {(target, source, "delivered", "notification")
                          for target in (f"chat:{api.CID}:1", "message:stable.md") for source in ("web", "iphone")})

    def test_only_ios_and_macos_can_relay_watch_receipts(self):
        event = {"cid": "from", "k": 0, "state": "shown", "source": "watch"}
        self.assertEqual(self.submit(event), 1)
        android, key = self.pair_app("android", "android")
        self.error(self.api(ROUTE, "POST", {"events": [event]}, bearer=f"Bearer {android}.{key}"), 400, "bad_request")
        self.assertEqual(self.web_post("/receipts/wisp", {"events": [event]}).status, 400)
        mac, key = self.pair_app("laptop-app", "macos")
        self.assertEqual(self.submit({**event, "k": 1}, bearer=f"Bearer {mac}.{key}"), 1)
        self.assertEqual(self.submit(event, bearer=f"Bearer {mac}.{key}"), 0)
        self.error(self.api(ROUTE, "POST", {"events": [{**event, "source": "iphone"}]}), 400, "bad_request")

    def test_targets_are_scoped_to_the_instance_and_the_writer(self):
        self.message(FIRST, "foreign.md", "Different sender", frm="tundra")
        self.message(FIRST, "private.md", "Different recipient", to="tundra")
        foreign = "web-c0ffee02"
        web_chat.save({**web_chat.load(api.CID), "id": foreign, "instance": "tundra"})
        targets = [{"file": "foreign.md"}, {"file": "private.md"}, {"cid": foreign, "k": 0}, {"cid": "from", "k": 99}]
        self.assertEqual(self.submit(*[{**target, "state": "read"} for target in targets]), 0)
        self.assertFalse(receipts._file().exists())

    def test_web_receipt_requires_csrf_and_invalid_times_use_the_server_clock(self):
        self.message(FIRST, "stable.md", "A note", talk=None)
        data = {"events": [{"file": "stable.md", "state": "read", "at": "2000-01-01T10:00:00+00:00"}]}
        refused = self.req("/receipts/wisp", "POST", cookie=self.browser, body=json.dumps(data).encode(),
                           headers={"sec-fetch-site": "same-origin"})
        self.assertEqual(refused.status, 403)
        start = datetime.now(timezone.utc)
        result = self.web_post("/receipts/wisp", data)
        self.assertEqual(json.loads(result.body), {"ok": True, "recorded": 1})
        item = next(item for item in self.get(FEED)["items"] if item.get("file") == "stable.md")
        self.assertIsInstance(item["read"], bool)          # the inbox flag stays: released apps require it
        self.assertEqual(item["receipt"]["source"], "web")
        self.assertTrue(start <= datetime.fromisoformat(item["receipt"]["at"]) <= datetime.now(timezone.utc))
        html = self.req("/messages/stable.md", cookie=self.browser).body
        self.assertIn(b'class="dim small receipt-read">Read</span>', html)

    def test_reply_reaction_and_feedback_only_mark_their_own_targets(self):
        self.message("2026-11-03T14:03:00", "stable.md", "A note", talk=None)
        self.assertEqual(self.send(mode="background", in_reply_to=f"chat:{api.CID}:0").status, 200)
        result = self.web_post("/feedback/wisp", {"op": "rate", "kind": "message", "file": "stable.md", "thumb": "up"},
                               json_body=False)
        self.assertEqual(result.status, 200, result.body)
        self.get("/app/v1/chat/wisp/react", method="POST", data={"cid": "from", "k": 1, "emoji": "👍"})
        rows = [json.loads(line) for line in receipts._file().read_text().splitlines()]
        self.assertEqual([(r["target"], r["source"], r["how"]) for r in rows],
                         [(f"chat:{api.CID}:0", "iphone", "reply"), ("message:stable.md", "web", "thumb"),
                          (f"chat:{api.CID}:1", "iphone", "reaction")])

    def test_question_answer_marks_the_card_read(self):
        options = [{"label": label, "detail": None} for label in ("One", "Two")]
        self.message("2026-11-03T14:03:00", "choice.md", "Which one?", kind="question", read=False,
                     choices={"multiple": False, "options": options})
        reply = self.api(FEED + "/answer", "POST",
                         {"cid": "from", "file": "choice.md", "mid": "choice-1", "picked": [0]})
        self.assertEqual(reply.status, 200, reply.body)
        row = json.loads(receipts._file().read_text())
        self.assertEqual((row["target"], row["how"], row["source"]), ("message:choice.md", "answer", "iphone"))

    def test_record_replay_cutoff_and_voice_playback(self):
        chat = web_chat.load(api.CID)
        chat["turns"][0]["reply_id"] = "reply-one"
        chat["turns"][1]["reply_id"] = "reply-two"
        web_chat.save(chat)
        position = {"cid": "from", "reply": "reply-one", "before": "", "heard": "",
                    "cut": "First answer", "cut_heard": "First", "why": "stop"}
        with mock.patch.object(web_chat, "_now", return_value="2026-11-03T14:02:00"):
            self.get(FEED + "/voice/position", method="POST", data=position)
            self.get(FEED + "/voice/position", method="POST", data={**position, "reply": "reply-two",
                         "cut": "Second answer", "cut_heard": "Second"})
        self.assertFalse(receipts._file().exists())
        first = datetime.fromisoformat(FIRST).astimezone(timezone.utc)
        shown, cut = first + timedelta(minutes=1), first + timedelta(minutes=2)
        self.submit({"cid": "from", "k": 0, "state": "shown", "at": shown.isoformat()},
                    {"cid": "from", "k": 0, "state": "read", "at": cut.isoformat()})
        replay = object.__new__(broker.ReplayBroker)
        replay.name, replay.as_of = "wisp", cut
        result = replay._record("receipts", thread="from", turn=0)
        self.assertIn(" | shown | ", result)
        self.assertNotIn("voice:", result)
        replay.as_of += timedelta(seconds=1)
        self.assertIn(" | read | ", replay._record("receipts", thread=api.CID, turn=0))
        self.assertNotIn("receipt", self.get(FEED)["items"][1])
        # A partial voice report on the second turn alone never supplies a receipt state.
        self.assertIn("unknown | — | — | voice: stopped part-way", replay._record("receipts", thread="from", turn=1))
        self.assertNotIn("receipt", self.get(FEED)["items"][1])
        (self.inst / "wisp" / "config.env").write_text("READING_PROGRESS=off\n")
        self.assertIn("nothing recorded", replay._record("receipts", thread="from", turn=0))

    def test_read_thread_prints_receipt_ids_for_turns_and_routed_messages(self):
        self.message(FIRST, "stable.md", "A note", talk=None)
        instance = object.__new__(broker.Broker)
        instance.name, instance.as_of, instance.thread_reads = "wisp", None, {}
        text = instance._read_thread("from")
        self.assertIn("[turn 0]", text)
        self.assertIn("[turn 1]", text)
        self.assertIn("[message_file stable.md]", text)

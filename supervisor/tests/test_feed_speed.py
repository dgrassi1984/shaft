"""The sidebar, Unread and the feeds read the record once, not once per thread (2026-12-18: Unread took 0.4 s of the
server's time and several seconds on a phone, with 37 threads each copying the whole message log)."""
import gzip
import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from unittest import mock

from supervisor import app_api, messages, panel, pinned_cards, questions, reactions, web, web_chat
from supervisor.tests.test_app_api import AppTest, turn

NAME = "wisp"


class FeedSpeedTest(AppTest):
    def setUp(self):
        super().setUp()
        self.log_path = self.sup / messages.LOG_NAME
        messages._cache.update(key=None, rows=[])

    def append(self, **row) -> None:
        with self.log_path.open("a") as f:
            f.write(json.dumps({"from": NAME, "to": "operator", "kind": "note", "talk": None, "text": "x", **row}) + "\n")

    def plain(self) -> list[dict]:
        """What the log says, read whole, in the order history() gives it."""
        return sorted(messages.logged_rows(self.log_path), key=lambda m: (m["ts"], m["file"]))

    def unmarked(self) -> list[dict]:
        return [{k: v for k, v in m.items() if k != "read"} for m in messages.history()]

    def test_an_appended_message_parses_only_itself_and_reads_as_the_whole_log_does(self):
        for i in range(5):
            self.append(ts=f"2026-11-03T14:00:0{i}", file=f"{i}.md")
        messages.history()
        with mock.patch.object(messages, "_fold", wraps=messages._fold) as fold:
            self.append(ts="2026-11-03T13:00:00", file="early.md")            # stamped before the others
            self.append(ts="2026-11-03T14:00:02", file="2.md", cancelled="2026-11-03T15:00:00")
            got = self.unmarked()
            self.assertEqual(len(fold.call_args.args[0].splitlines()), 2)
        self.assertEqual(got, self.plain())
        self.assertEqual(got[0]["file"], "early.md")
        self.assertEqual(next(m for m in got if m["file"] == "2.md")["cancelled"], "2026-11-03T15:00:00")

    def test_a_row_blanked_in_place_never_keeps_its_old_text(self):
        self.append(ts="2026-11-03T14:00:00", file="a.md", text="a secret transcript")
        self.append(ts="2026-11-03T14:00:01", file="b.md", text="kept")
        self.assertIn("secret", messages.history()[0]["text"])
        self.assertEqual(messages.blank(lambda m: m["file"] == "a.md", "gone"), 1)
        self.append(ts="2026-11-03T14:00:02", file="c.md")                    # and the log grew before the next look
        self.assertEqual([m["text"] for m in messages.history()], ["gone", "kept", "x"])

    def test_a_line_still_being_written_is_read_once_whole(self):
        self.append(ts="2026-11-03T14:00:00", file="a.md")
        row = json.dumps({"from": NAME, "to": "operator", "kind": "note", "talk": None, "text": "late",
                          "ts": "2026-11-03T14:00:01", "file": "b.md"}) + "\n"
        with self.log_path.open("a") as f:
            f.write(row[:20])
        self.assertEqual([m["file"] for m in messages.history()], ["a.md"])
        with self.log_path.open("a") as f:
            f.write(row[20:])
        self.assertEqual([m["file"] for m in messages.history()], ["a.md", "b.md"])

    def test_read_follows_the_inbox_without_a_new_message(self):
        with mock.patch.object(messages, "OPERATOR_INBOX", self.sup / "operator-inbox"):
            self.append(ts="2026-11-03T14:00:00", file="q.md")
            self.assertIs(messages.history()[0]["read"], True)
            messages.OPERATOR_INBOX.mkdir()
            (messages.OPERATOR_INBOX / "q.md").write_text("x")
            self.assertIs(messages.history()[0]["read"], False)
            (messages.OPERATOR_INBOX / "q.md").unlink()
            self.assertIs(messages.history()[0]["read"], True)

    def test_a_caller_of_history_changes_only_its_own_copy(self):
        self.append(ts="2026-11-03T14:00:00", file="a.md")
        messages.history()[0]["text"] = "changed"
        self.assertEqual(messages.history()[0]["text"], "x")

    def test_last_mark_is_what_the_feed_says(self):
        t1, t2, t3 = (f"2026-11-03T14:0{i}:00" for i in (1, 2, 3))
        cases = {"web-plain": self.chat([turn("user", t1, "q"), turn("assistant", t2, "a")], cid="web-plain"),
                 "web-routed": self.chat([turn("assistant", t1, "a")], cid="web-routed"),
                 "web-talks": self.chat([turn("assistant", t2, "a")], cid="web-talks", talks=["T1"]),
                 "web-cleared": self.chat([turn("assistant", t2, "a")], cid="web-cleared",
                                          clears=[{"at": t3, "turn": 1}]),
                 "web-ended": self.chat([turn("assistant", t1, "a")], cid="web-ended", state="ended", ended=t2),
                 "web-none": self.chat([turn("user", t1, "q")], cid="web-none")}
        self.append(ts=t3, file="r.md", thread="web-routed")
        self.append(ts=t2, file="same.md", talk="T1")                         # the same second as the answer
        self.append(ts=t3, file="cycle.md")
        for cid, chat in cases.items():
            model = web_chat.feed(NAME, cid)
            self.assertEqual(web_chat.last_mark(NAME, chat), {k: model[k] for k in ("last", "last_count")}, cid)
        self.assertEqual(web_chat.last_mark(NAME, web_chat.load("web-talks"))["last_count"], 2)
        for chat in (None, web_chat.from_chat(NAME, create=True)):
            model = web_chat.from_feed(NAME)
            self.assertEqual(web_chat.last_mark(NAME, chat), {k: model[k] for k in ("last", "last_count")})

    def test_the_sidebars_poll_builds_no_threads_feed(self):
        for i in range(6):
            self.chat([turn("assistant", f"2026-11-03T14:0{i}:00", "a")], cid=f"web-t{i}", title=f"T{i}")
        with mock.patch.object(web_chat, "feed", wraps=web_chat.feed) as feed:
            rows = self.get("/app/v1/instances")["instances"]
        self.assertEqual(rows[0]["threads"], 6)
        feed.assert_not_called()

    def test_the_chats_are_looked_through_again_only_when_one_changed(self):
        self.chat([turn("user", "2026-11-03T14:00:00", "q")], cid="web-one")
        web_chat._all_chats(NAME)
        with mock.patch.object(web_chat.Path, "glob", side_effect=AssertionError("looked again")):
            self.assertEqual([c["id"] for c in web_chat._all_chats(NAME)], ["web-one"])
        chat = web_chat.load("web-one")
        chat["title"] = "Renamed"
        web_chat.save(chat)
        self.assertEqual([c["title"] for c in web_chat._all_chats(NAME)], ["Renamed"])
        (web_chat._dir() / "web-one.json").unlink()
        self.assertEqual(web_chat._all_chats(NAME), [])

    def test_a_held_poll_builds_again_only_when_something_moved(self):
        self.chat([turn("assistant", "2026-11-03T14:00:00", "a")], cid="web-one")
        path = "/app/v1/chat/wisp/web-one"
        first = self.get(path)
        clock, looks = [0.0], []

        def wait(seconds):
            looks.append(seconds)
            clock[0] += seconds
        held = f"{path}?since={first['version']}&live=&wait=4"
        with mock.patch.object(app_api.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(web_chat, "wait_change", side_effect=wait), \
                mock.patch.object(web_chat, "feed", wraps=web_chat.feed) as feed:
            self.assertEqual(self.api(held).status, 304)
        self.assertEqual(len(looks), 8)
        self.assertEqual(feed.call_count, 2)                     # when it came, and before it says nothing changed

    def test_a_held_poll_sees_every_kind_of_change_at_its_next_look(self):
        chat = self.chat([turn("assistant", "2026-11-03T14:00:00", "a")], cid="web-one")
        path = "/app/v1/chat/wisp/web-one"
        with mock.patch.object(messages, "OPERATOR_INBOX", self.sup / "operator-inbox"):
            messages.OPERATOR_INBOX.mkdir(exist_ok=True)
            target = {"kind": "chat", "chat": "web-one", "k": 0}
            changes = {
                "message": lambda: self.append(ts="2026-11-03T14:01:00", file="m.md", thread="web-one", kind="question"),
                "left unread": lambda: (messages.OPERATOR_INBOX / "m.md").write_text("x"),
                "reaction": lambda: reactions.put(NAME, reactions.OPERATOR, target, "👍"),
                "answer": lambda: questions.save_answers({"m.md": {"answer": {"picked": [], "other": "yes", "ts": "2026-11-03T14:02:00"}}}),
                "card": lambda: pinned_cards.pin(NAME, chat["id"], "plan", "Plan", "First step"),
            }
            for what, change in changes.items():
                with self.subTest(what):
                    first = self.get(path)
                    looks = []

                    def wait(_seconds):
                        looks.append(1)
                        if len(looks) == 1:
                            change()
                    with mock.patch.object(web_chat, "wait_change", side_effect=wait):
                        r = self.api(f"{path}?since={first['version']}&live=&wait=4")
                    self.assertEqual((r.status, len(looks)), (200, 1))

    def test_an_appended_model_call_is_not_the_whole_ledger_again(self):
        path = self.sup / "cloud_usage.jsonl"
        path.write_text("".join(json.dumps({"ts": "2026-11-03T14:00:00", "n": i}) + "\n" for i in range(50)))
        self.assertEqual(len(panel.jsonl(path)), 50)
        with path.open("a") as f:
            f.write(json.dumps({"ts": "2026-11-03T14:00:01", "n": 50}) + "\n")
        with mock.patch.object(panel.jsonl_store._json, "loads", wraps=json.loads) as loads:
            self.assertEqual(panel.jsonl(path)[-1]["n"], 50)
        self.assertEqual(loads.call_count, 1)

    def test_a_large_answer_is_compressed_for_a_client_that_takes_it(self):
        body = json.dumps({"text": "the same words again " * 500}).encode()

        def answer(_req):
            return web.Response(200, body, {"Content-Type": "application/json; charset=utf-8"})
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with mock.patch.object(web, "respond", answer):
            got = {}
            for accepts in ("gzip, deflate", "gzip;q=0", "identity"):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
                self.addCleanup(conn.close)
                conn.request("GET", "/x", headers={"Accept-Encoding": accepts})
                r = conn.getresponse()
                got[accepts] = (r.getheader("Content-Encoding"), r.read())
        self.assertEqual(got["gzip, deflate"][0], "gzip")
        self.assertLess(len(got["gzip, deflate"][1]), len(body) // 4)
        self.assertEqual(gzip.decompress(got["gzip, deflate"][1]), body)
        self.assertEqual(got["gzip;q=0"], (None, body))
        self.assertEqual(got["identity"], (None, body))

    def test_a_stream_and_a_small_answer_stay_as_they_are(self):
        small = web.Response(200, b"{}", {"Content-Type": "application/json"})
        picture = web.Response(200, b"x" * 5000, {"Content-Type": "image/png"})
        stream = web.Response(200, b"", {"Content-Type": "text/event-stream"}, stream=iter([b"x"]))
        for r in (small, picture, stream):
            before = r.body
            web._compress(r, "gzip")
            self.assertEqual((r.body, "Content-Encoding" in r.headers), (before, False))


del AppTest

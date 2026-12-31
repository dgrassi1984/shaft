"""Voice turns, server side (M1-CONTRACT C1, C4, C5): a spoken send is recorded `via: voice` and the
API is told (`"voice": true`), a typed one neither; the reply's events reach the app's stream from the relay's memory
as the API writes them, not through the chat file written every SAVE_EVERY_S (up to 1.5 s added per piece: M0); the
stream replays after `after`, ends with `end`, refuses when nothing runs, notices a client that left, and holding it
silences the push for that chat; the voices routes map voices.Refused to 409. No network: the API is a loopback fake."""
from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import supervisor
from supervisor import app_api, core, web, web_chat, web_views, webpush
from supervisor.tests.test_app_api import CID, AppTest, turn
from supervisor.tests.test_web import HOST, ME

KEY = "sk-shaft-test"
REAL_START = web_chat._start                     # AppTest replaces it with a no-op: these tests run the real relay


def chunk(delta: dict | None = None, finish=None, **extra) -> bytes:
    return b"data: " + json.dumps({"choices": [{"delta": delta or {}, "finish_reason": finish}], **extra}).encode() + b"\n\n"


def event(kind: str, **fields) -> bytes:
    """A chunk carrying the API's shaft_event (C3), as on a voice turn."""
    return chunk(shaft_event={"type": kind, **fields})


DONE = b"data: [DONE]\n\n"


def voice_turn(hold: threading.Event | None = None) -> list:
    """What the API streams for a spoken question that needs a tool; `hold`: the API waits there for the test."""
    return [chunk({"reasoning_content": "🔧 read_file notes.md\n"}),
            event("status", phase="model", detail="thinking"),
            event("draft", text="Let me "), event("draft", text="look."),
            *([hold] if hold else []),
            event("step_end", answer=False),
            event("tool_start", name="read_file"), event("tool_end", name="read_file", ok=True),
            event("draft", text="It is sunny."), event("step_end", answer=True),
            chunk({"content": "It is sunny."}), chunk({}, "stop", interjections_heard=0), DONE]


class ScriptApi:
    """SHAFT's API as the relay sees it: each request's stream written piece by piece from `script` (a
    threading.Event in it: wait there until the test sets it), the time each piece went out kept in `written`."""

    def __init__(self):
        self.requests, self.script, self.written = [], [chunk({"content": "Typed answer."}), chunk({}, "stop"), DONE], {}
        self.warm_hold = threading.Event()
        self.warm_finished = threading.Event()
        self.warm_headers = None
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, body))
                if self.path in ("/v1/chat/interject", "/v1/chat/warm"):
                    warming = self.path.endswith("/warm")
                    if warming:
                        fake.warm_headers = self.headers
                        fake.warm_hold.wait(5)
                        fake.warm_finished.set()
                    data = b'{"warming": true}' if warming else b'{"interjected": true}'
                    self.send_response(200 if warming else 202)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    for k, piece in enumerate(list(fake.script)):
                        if isinstance(piece, threading.Event):
                            piece.wait(30)
                            continue
                        self.wfile.write(piece)
                        self.wfile.flush()
                        fake.written[k] = time.monotonic()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.warm_hold.set()
        for piece in self.script:
            if isinstance(piece, threading.Event):
                piece.set()
        self.server.shutdown()
        self.server.server_close()

    def bodies(self, route="/v1/chat/completions") -> list[dict]:
        return [b for p, b in self.requests if p == route]


class VoiceTest(AppTest):
    """The app API over a real relay to the fake API."""

    def setUp(self):
        super().setUp()
        self.fake = ScriptApi()
        self.addCleanup(self.fake.close)
        port = self.fake.server.server_address[1]
        for p in (mock.patch.object(web_chat, "_start", REAL_START),
                  mock.patch.object(web_chat, "_api_conn",
                                    lambda timeout: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)),
                  mock.patch("supervisor.core.secrets_env", return_value={"SHAFT_API_KEY": KEY}),
                  mock.patch.object(app_api, "KEEPALIVE_S", 0.1)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(web_chat._streams.clear)
        self.addCleanup(self.end_relays)             # last registered, first run: while the patches still hold

    def end_relays(self):
        for piece in self.fake.script:
            if isinstance(piece, threading.Event):
                piece.set()
        left = list(web_chat._relays.items())
        for _, relay in left:
            relay.stop()
        end = time.monotonic() + 10
        while any(web_chat._relays.get(cid) is relay for cid, relay in left) and time.monotonic() < end:
            time.sleep(0.05)

    def wait_idle(self, cid: str, timeout: float = 10) -> dict:
        end = time.monotonic() + timeout
        while True:                                  # checked once more after the deadline: a sleep that overran it
            past = time.monotonic() >= end           # must not fail a condition that came true meanwhile
            c = web_chat.load(cid)
            if c["state"] != "replying" and not web_chat.replying(cid):
                return c
            if past:
                self.fail(f"still replying: {c}")
            time.sleep(0.02)

    def wait_for(self, check, timeout: float = 5, what: str = "") -> None:
        end = time.monotonic() + timeout
        while True:                                  # as wait_idle: the last check comes after the deadline
            past = time.monotonic() >= end
            if check():
                return
            if past:
                self.fail(f"timed out waiting for {what or check}")
            time.sleep(0.01)

    def sent(self, r) -> str:
        """The chat id the send went to. A send naming no conversation goes to Main, which the answer names "from"
        (its public id, 2026-11-11); the record behind it is the From conversation's."""
        self.assertEqual(r.status, 200, r.body)
        cid = json.loads(r.body)["chat"]
        return web_chat.from_chat("wisp")["id"] if cid == "from" else cid

    def user_items(self) -> list[dict]:
        return [i for i in self.get("/app/v1/chat/wisp")["items"] if i["type"] == "user"]


class VoiceWarmAdmissionTest(AppTest):
    def test_typed_prepare_refuses_drafts_and_sends_only_the_real_typed_reply_settings(self):
        path = "/app/v1/chat/wisp/prepare"
        for body in ({"text": ""}, {"other": True}, {"cid": 42}):
            self.assertEqual(self.api(path, "POST", body).status, 400)
        self.assertEqual(self.api(path, "POST", {}).status, 200)
        chat = web_chat.new_thread("wisp", ME)
        called = threading.Event()
        with mock.patch.object(web_chat, "prepare_typed", side_effect=lambda *args: called.set()) as prepare:
            self.assertEqual(self.api(path, "POST", {"cid": chat["id"]}).status, 202)
            self.assertTrue(called.wait(2))
        chat, surface = prepare.call_args.args
        chat["cowork"] = True
        chat["model_once"] = {"model": "example"}
        warm = web_chat._reply_body(chat, surface, preparing=True)
        chat["reply"] = {"model": chat["model_once"]}
        reply = web_chat._reply_body(chat, surface)
        self.assertTrue(warm.pop("typed"))
        self.assertTrue(reply.pop("stream"))
        self.assertEqual(warm, reply)
        self.assertNotIn("text", warm)

    def test_voice_off_refuses_warming(self):
        """Bug guarded: the warm route starts a voice process even though voice is off."""
        with mock.patch.object(web_chat, "warm_voice") as warm:
            response = self.api("/app/v1/chat/wisp/voice/warm", "POST", {})
            self.assertEqual(response.status, 409, response.body)
            self.assertEqual(json.loads(response.body)["error"]["code"], "refused")
            warm.assert_not_called()

    def test_warming_missing_main_or_thread_does_not_create_one(self):
        """Bug guarded: opening voice on an empty Main falls back to another thread or creates a chat."""
        (self.inst / "wisp/config.env").write_text("VOICE_MODE=on\n")
        existing = web_chat.new_thread("wisp", ME)
        with mock.patch.object(web_chat, "warm_voice") as warm:
            for body in ({}, {"cid": "from"}, {"cid": "web-missing"}):
                with self.subTest(body=body):
                    response = self.api("/app/v1/chat/wisp/voice/warm", "POST", body)
                    self.assertEqual(response.status, 200, response.body)
                    self.assertEqual(json.loads(response.body), {"warming": False, "why": "there is no open chat"})
            warm.assert_not_called()
        self.assertIsNone(web_chat.from_chat("wisp"))
        self.assertEqual([chat["id"] for chat in web_chat.chats("wisp")], [existing["id"]])


class VoiceWarmTest(VoiceTest):
    def test_opening_voice_returns_before_warming_and_leaves_the_chat_untouched(self):
        """Bug guarded: opening voice waits for prompt construction, sends a turn or changes the chat."""
        (self.inst / "wisp/config.env").write_text("VOICE_MODE=on\n")
        chat = web_chat.new_thread("wisp", ME, "Voice")
        other = web_chat.new_thread("wisp", ME, "Other")
        cid = chat["id"]
        path = self.sup / "web" / "chats" / f"{cid}.json"
        before = path.read_bytes()
        api_headers = web_chat._headers(chat)
        try:
            response = self.api("/app/v1/chat/wisp/voice/warm", "POST", {"cid": cid})
            self.assertEqual(response.status, 202, response.body)
            self.assertEqual(json.loads(response.body), {"warming": True})
            self.wait_for(lambda: self.fake.warm_headers, what="the warm request")
            self.assertFalse(self.fake.warm_finished.is_set())
            self.assertEqual({k: self.fake.warm_headers[k] for k in api_headers}, api_headers)
            self.assertEqual(path.read_bytes(), before)
            self.assertIsNone(web_chat.stream_of(cid))
            self.assertFalse(web_chat.replying(cid))
            webpush.notify.assert_not_called()
        finally:
            self.fake.warm_hold.set()
        (warm,) = self.fake.bodies("/v1/chat/warm")
        self.assertEqual(warm["model"], "wisp")
        self.assertIn(other["id"], warm["messages"][0]["content"])
        self.sent(self.send(text="spoken", mid="warm-1", voice="1", cid=cid))
        self.wait_idle(cid)
        (turn,) = self.fake.bodies()
        self.assertEqual(warm["messages"], [m for m in turn["messages"] if m["role"] == "system"])


# -- C1: the voice flag ------------------------------------------------------------------------------------------------
class VoiceFlagTest(VoiceTest):
    def test_a_spoken_send_is_via_voice_and_tells_the_api(self):
        """The bug: the instance answers a spoken question as if it were typed (no `voice` to the API, so no spoken
        note and no voice effort), and the chat cannot show the message was transcribed speech."""
        self.fake.script = voice_turn()
        cid = self.sent(self.send(text="What's the weather?", mid="v-1", voice="1"))
        c = self.wait_idle(cid)
        self.assertEqual(c["turns"][0]["via"], "voice")
        self.assertIs(self.fake.bodies()[0]["voice"], True)
        self.assertEqual([i["via"] for i in self.user_items()], ["voice"])
        html = str(web_views.chat_feed("wisp", c, []))
        self.assertIn("· spoken", html)

    def test_a_typed_send_carries_neither(self):
        """The bug: a typed message flagged spoken (or recorded so) gets the spoken note and short answers."""
        cid = self.sent(self.send(text="typed", mid="t-1"))
        c = self.wait_idle(cid)
        self.assertNotIn("via", c["turns"][0])
        self.assertNotIn("voice", self.fake.bodies()[0])
        self.assertEqual([i["via"] for i in self.user_items()], [None])
        self.assertNotIn("· spoken", str(web_views.chat_feed("wisp", c, [])))
        self.sent(self.send(text="typed too", mid="t-2", voice="0"))
        self.wait_idle(cid)
        self.assertNotIn("voice", self.fake.bodies()[1])

    def test_the_flag_follows_the_last_message_not_the_first(self):
        """The bug: a typed message after a spoken one still told the API the operator is listening."""
        cid = self.sent(self.send(text="spoken", mid="v-1", voice="1"))
        self.wait_idle(cid)
        self.sent(self.send(text="typed", mid="t-1"))
        self.wait_idle(cid)
        bodies = self.fake.bodies()
        self.assertIs(bodies[0]["voice"], True)
        self.assertNotIn("voice", bodies[1])

    def test_a_spoken_interjection_carries_voice(self):
        """The bug: barge-in (a spoken sentence while it replies) reached the API as typed."""
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        cid = self.sent(self.send(text="start", mid="t-1"))
        self.wait_for(lambda: self.fake.written.get(3), what="the API's drafts")
        r = self.send(text="actually, tomorrow", mid="v-2", voice="1")
        self.assertEqual(json.loads(r.body)["said"], "wisp reads it at its next step")
        self.assertIs(self.fake.bodies("/v1/chat/interject")[0]["voice"], True)
        turns = web_chat.load(cid)["turns"]
        self.assertEqual((turns[-1]["interjected"], turns[-1]["via"]), (True, "voice"))
        hold.set()
        self.wait_idle(cid)

    def test_a_spoken_message_queued_is_spoken_when_it_goes(self):
        """The bug: a spoken message queued behind a reply went to the API as typed when the queue was flushed."""
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        cid = self.sent(self.send(text="start", mid="t-1"))
        self.wait_for(lambda: self.fake.written.get(3), what="the API's drafts")
        self.assertEqual(json.loads(self.send("queue", text="next", mid="v-3", voice="1").body)["said"],
                         "queued — sent when this reply ends")
        self.fake.script = [chunk({"content": "Next."}), chunk({}, "stop"), DONE]
        hold.set()
        self.wait_for(lambda: len(self.fake.bodies()) == 2, what="the queued reply")
        c = self.wait_idle(cid)
        self.assertIs(self.fake.bodies()[1]["voice"], True)
        self.assertEqual(c["turns"][2]["via"], "voice")

    def test_the_web_form_takes_voice_too(self):
        """The bug: the web's send form dropped the field, so only the app could send a spoken turn."""
        body = b"".join(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                        for k, v in (("text", "hi"), ("mid", "w-1"), ("voice", "1"))) + b"--B--\r\n"
        cookie = self.paired()
        r = self.req("/chat/wisp/send", "POST", body=body, cookie=cookie,
                     headers={"content-type": "multipart/form-data; boundary=B", "sec-fetch-site": "same-origin",
                              "x-csrf-token": self.csrf(cookie)})
        self.assertEqual(r.status, 200, r.body)
        c = self.wait_idle(web_chat.target("wisp", "", writing=False)["id"])
        self.assertEqual(c["turns"][0]["via"], "voice")
        self.assertIs(self.fake.bodies()[0]["voice"], True)

    def test_bad_voice_values_are_refused(self):
        """The bug: voice=true (or a spoken message for its next cycle) silently went as typed."""
        self.error(self.send(text="x", mid="b-1", voice="true"), 400, "bad_request")
        self.error(self.send("background", text="x", mid="b-2", voice="1"), 400, "bad_request")


# -- C4: the stream ----------------------------------------------------------------------------------------------------
def read_events(stream, until: str = "end", timeout: float = 20, *, count: int = 1) -> list[dict]:
    """Read whole batches until the expected events arrive, or report what arrived instead."""
    out, end = [], time.monotonic() + timeout
    for piece in stream:
        for block in piece.decode().split("\n\n"):
            data = [line[6:] for line in block.split("\n") if line.startswith("data: ")]
            if data:
                out.append(json.loads(data[0]))
        if sum(e["type"] == until for e in out) >= count:
            return out
        if time.monotonic() >= end:
            break
    raise AssertionError(f"expected {count} {until} event(s), got {out}")


class StreamTest(VoiceTest):
    def stream(self, query: str = "", **kw):
        r = self.api(f"/app/v1/chat/wisp/stream{query}", **kw)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(r.headers["Content-Type"], "text/event-stream; charset=utf-8")
        self.addCleanup(r.stream.close)
        return r.stream

    def reply_push_skip(self, body: str) -> set[str]:
        """Wait for this reply's push, which can come after the relay goes idle."""
        def matching_calls():
            return [call for call in webpush.notify.call_args_list
                    if call.args[0].get("tag") == "wisp" and call.args[0].get("body") == body]

        self.wait_for(matching_calls, timeout=20, what=f"the push for {body!r}")
        return matching_calls()[0].kwargs["skip"]

    def test_a_goodbye_closes_talk_and_the_mark_stays_out_of_live_and_saved_text(self):
        writing, answering = threading.Event(), threading.Event()
        self.addCleanup(writing.set)
        self.addCleanup(answering.set)
        marked = "Good night. [end talk]"
        self.fake.script = [event("writing", text="Checking. [end talk]"), writing,
                            event("said", text="Checking. [end talk]"),
                            *(event("draft", text=c) for c in marked), event("step_end", answer=True),
                            chunk({"content": marked}), answering, chunk({}, "stop", interjections_heard=0), DONE]
        with mock.patch.object(web_chat, "SAVE_EVERY_S", 0):
            cid = self.sent(self.send(text="Bye!", voice="1"))

            def running():
                return web_chat.load(cid)["reply"]

            self.wait_for(lambda: running().get("writing"))
            self.assertEqual(running()["writing"], "Checking.")
            self.assertEqual(web_chat.reply_of(web_chat.load(cid))["answer"], "Checking.")
            writing.set()
            self.wait_for(lambda: running().get("answer"))
            self.assertEqual(running()["answer"], "Good night.")
            self.assertEqual(running()["said"], ["Checking."])
            answering.set()
            got = read_events(self.stream())
        chat = self.wait_idle(cid)
        self.assertEqual("".join(e["text"] for e in got if e["type"] == "draft"), "Good night.")
        self.assertEqual((got[-2]["type"], got[-2]["text"]), ("answer", "Good night."))
        self.assertIs(got[-1]["closes_talk"], True)
        self.assertIsNone(got[-1]["failure"])
        self.assertEqual(chat["turns"][-1]["content"], "Good night.")
        self.assertEqual(chat["turns"][-1]["marked"], marked)
        self.assertIs(chat["turns"][-1]["closes_talk"], True)            # the watch reads its reply from the feed
        self.assertEqual(web_chat.reply_event(chat)["body"], "Good night.")
        item = next(i for i in reversed(self.get(f"/app/v1/chat/wisp/{cid}")["items"]) if i["type"] == "assistant")
        self.assertIs(item["closes_talk"], True)

    def test_typed_middle_working_line_failed_and_incomplete_replies_do_not_close_talk(self):
        marked = "Good night. [end talk]"
        for voice, working, answer, ending, clean, failure in (
                (None, "", marked, [DONE], marked, None),
                ("1", "", "One [end talk] more thing.", [DONE], "One more thing.", None),
                ("1", marked, "It is sunny.", [DONE], "It is sunny.", None),
                ("1", "", marked, [chunk(reply_error={"message": "failed"}), DONE], "Good night.", "error: failed"),
                ("1", "", "The range starts at [e", [DONE], "The range starts at [e", None),
                ("1", "", "Good night. [en", [chunk(reply_error={"message": "failed"}), DONE], "Good night.", "error: failed"),
                ("1", "", marked, [], "Good night.", "error: ConnectionResetError: API stream ended before [DONE]")):
            with self.subTest(voice=voice, working=working, answer=answer, ending=ending):
                self.fake.script = ([event("draft", text=working), event("step_end", answer=False),
                                     event("said", text=working)] if working else [])
                self.fake.script += [chunk({"content": answer}), *ending]
                cid = self.sent(self.send(text="Bye!", mid=f"v-{len(self.fake.bodies())}", voice=voice))
                self.wait_idle(cid)
                got = read_events(self.stream())
                self.assertEqual(got[-2]["text"], clean)
                self.assertEqual(got[-1]["failure"], failure)
                self.assertNotIn("closes_talk", got[-1])
                self.assertNotIn("closes_talk", web_chat.load(cid)["turns"][-1])
                if working:
                    self.assertEqual("".join(e["text"] for e in got if e["type"] == "draft"), "Good night.")

    def test_a_goodbye_does_not_close_talk_if_an_interjection_went_unheard(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        self.fake.script = [event("draft", text="Good night. [end talk]"), hold,
                            chunk({"content": "Good night. [end talk]"}), chunk({}, "stop", interjections_heard=0), DONE]
        cid = self.sent(self.send(text="Bye!", mid="v-1", voice="1"))
        stream = self.stream()
        read_events(stream, until="draft")
        interjection = self.send(text="One more thing", mid="v-2", voice="1")
        self.assertEqual(json.loads(interjection.body)["said"], "wisp reads it at its next step")
        self.assertTrue(self.fake.bodies("/v1/chat/interject"))
        self.fake.script = [chunk({"content": "Of course."}), DONE]
        hold.set()
        self.assertNotIn("closes_talk", read_events(stream)[-1])
        self.assertEqual(self.wait_idle(cid)["turns"][-1]["content"], "Of course.")

    def test_events_arrive_in_order_as_the_api_writes_them_not_with_the_chat_file(self):
        """The bug: a piece of the spoken reply reached the app only through the chat file, written
        every SAVE_EVERY_S. Both drafts must arrive while the API holds and periodic saves are disabled."""
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        with mock.patch.object(web_chat, "SAVE_EVERY_S", float("inf")):
            cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
            stream = self.stream()
            got = read_events(stream, until="draft", count=2)
            self.assertEqual(web_chat.load(cid)["state"], "replying")      # the API still holds the reply
            self.assertEqual(web_chat.load(cid)["reply"]["answer"], "")    # and the chat file never had it
            hold.set()
            got += read_events(stream)
        self.assertEqual([e["type"] for e in got],
                         ["status", "draft", "draft", "step_end", "tool_start", "tool_end", "draft", "step_end",
                          "answer", "end"])
        self.assertEqual([e["seq"] for e in got], list(range(1, 11)))
        self.assertEqual(got[0], {"seq": 1, "type": "status", "reply": got[0]["reply"], "phase": "model",
                                  "detail": "thinking"})
        self.assertEqual(got[3]["answer"], False)
        self.assertEqual(got[5], {"seq": 6, "type": "tool_end", "reply": got[0]["reply"], "name": "read_file", "ok": True})
        self.assertEqual(got[-2]["text"], "It is sunny.")
        self.assertIsNone(got[-1]["failure"])
        self.assertEqual(len({e["reply"] for e in got}), 1)
        self.assertEqual(list(stream), [])                                  # `end` closed it
        self.wait_idle(cid)

    def test_after_replays_and_a_newer_reply_replays_whole(self):
        """The bug: a reconnect replayed what the app had already spoken (after ignored), or skipped the start of a
        reply that began since (its `after` belonged to the previous reply)."""
        self.fake.script = voice_turn()
        cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        self.wait_idle(cid)
        whole = read_events(self.stream())
        reply = whole[0]["reply"]
        self.assertEqual([e["seq"] for e in read_events(self.stream("?after=7"))], [8, 9, 10])
        self.assertEqual([e["seq"] for e in read_events(self.stream(headers={"last-event-id": "8"}))], [9, 10])
        self.assertEqual([e["seq"] for e in read_events(self.stream(f"?after=9&reply={reply}"))], [10])
        self.assertEqual(len(read_events(self.stream("?after=9&reply=0000000000000000"))), 10)   # another reply's seq
        self.error(self.api("/app/v1/chat/wisp/stream?after=10"), 409, "not_replying")         # all of it seen
        self.error(self.api("/app/v1/chat/wisp/stream?after=-1"), 400, "bad_request")
        self.error(self.api("/app/v1/chat/wisp/stream?after=x"), 400, "bad_request")

    def test_409_when_nothing_runs_and_after_the_keep_window(self):
        """The bug: a stream with no reply to follow hung open (or answered 200 with nothing), and the app waited on
        silence instead of listening again."""
        self.error(self.api("/app/v1/chat/wisp/stream"), 409, "not_replying")      # no chat at all
        self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi")])
        self.error(self.api("/app/v1/chat/wisp/stream"), 409, "not_replying")      # a chat, no reply
        self.error(self.api("/app/v1/chat/ghost/stream"), 404, "not_found")
        self.fake.script = voice_turn()
        cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        self.wait_idle(cid)
        relay = web_chat.stream_of(cid)
        self.assertEqual(read_events(self.stream())[-1]["type"], "end")             # kept: a reconnect gets the end
        relay.ended -= web_chat.STREAM_KEEP_S + 1
        self.error(self.api("/app/v1/chat/wisp/stream"), 409, "not_replying")      # and then not any more
        self.assertIsNone(web_chat.stream_of(cid))

    def test_a_failed_or_stopped_reply_ends_the_stream_with_why(self):
        """The bug: a reply that failed or was stopped left the stream open, and the app spoke nothing, forever."""
        hold = threading.Event()
        marked = "Good night. [end talk]"
        self.fake.script = [chunk({"content": marked}), event("draft", text=marked), hold, DONE]
        cid = self.sent(self.send(text="Bye!", mid="v-1", voice="1"))
        stream = self.stream()
        read_events(stream, until="draft")
        stopped = json.loads(self.api("/app/v1/chat/wisp/stop", "POST", {"cid": cid}).body)
        self.assertEqual(stopped["said"], "stopping the reply")
        got = read_events(stream)
        self.assertEqual((got[-2]["type"], got[-1]["type"], got[-1]["failure"]), ("answer", "end", "stopped by you"))
        self.assertEqual(got[-2]["text"], "Good night.")
        self.assertNotIn("closes_talk", got[-1])
        self.assertEqual(stopped["reply"], got[-1]["reply"])          # the stop names the reply it stopped
        self.wait_idle(cid)

    def test_holding_the_stream_is_watching_and_no_push_goes_to_that_device(self):
        """The bug: the operator listening to the reply also got a push for it on the same phone."""
        self.sent(self.send(text="typed", mid="t-1"))
        self.assertNotIn(self.device, self.reply_push_skip("Typed answer."))
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        # This test drives the stream inline. Its watcher must not expire while the test thread is paused.
        with mock.patch.object(web_chat, "WATCH_S", float("inf")):
            stream = self.stream()
            read_events(stream, until="draft", count=2)
            self.assertIn(self.device, web_chat.watchers("wisp"))
            hold.set()
            read_events(stream)
            self.assertIn(self.device, self.reply_push_skip("It is sunny."))

    def test_a_stream_with_watch_0_never_marks_watching_so_the_push_still_comes(self):
        """The bug (review, 2026-11-14): the iPhone following a reply for the Apple Watch counted as listening, so the
        reply's push skipped it, and the notification the watch mirrors never came when the relay could not finish."""
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        with mock.patch.object(app_api, "WATCH_EVERY_S", 0.0), mock.patch.object(web_chat, "WATCH_S", float("inf")):
            stream = self.stream("?watch=0")
            read_events(stream, until="draft", count=2)
            self.assertEqual(next(stream), b": keepalive\n\n")
            self.assertNotIn(self.device, web_chat.watchers("wisp"))
            hold.set()
            read_events(stream)
            self.assertNotIn(self.device, self.reply_push_skip("It is sunny."))

    def test_the_stream_keeps_marking_watching_while_held(self):
        """The bug: a long reply outlived the first watching mark (WATCH_S, 6 s), and its end was pushed to the
        phone that was listening to it."""
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        stream = self.stream()
        read_events(stream, until="draft", count=2)
        with mock.patch.object(app_api, "WATCH_EVERY_S", 0.0), mock.patch.object(web_chat, "WATCH_S", float("inf")):
            web_chat._watched.clear()
            self.assertEqual(next(stream), b": keepalive\n\n")
            self.assertIn(self.device, web_chat.watchers("wisp"))
        hold.set()
        read_events(stream)
        self.reply_push_skip("It is sunny.")


def sse_events(sock: socket.socket, n: int) -> tuple[bytes, list[dict]]:
    """A streamed response read off `sock` until `n` whole events have come: (the response head, the events). Whole
    frames only — a read may end inside one, so counting `data: ` prefixes could stop before an event's text came."""
    raw = b""
    while True:
        head, sep, body = raw.partition(b"\r\n\r\n")
        frames = body.split(b"\n\n")[:-1] if sep else []  # the last piece is a frame still arriving (or b"")
        events = [json.loads(line[6:]) for f in frames for line in f.split(b"\n") if line.startswith(b"data: ")]
        if len(events) >= n:
            return head, events[:n]
        piece = sock.recv(65536)
        if not piece:
            raise AssertionError(f"the stream ended after {len(events)} of {n} events: {raw[-300:]!r}")
        raw += piece


class StreamServerTest(VoiceTest):
    """The stream through the real web server (web.Handler on a loopback port), as tailscale serve reaches it."""

    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def open(self, path: str) -> socket.socket:
        s = socket.create_connection(self.server.server_address, timeout=5)
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\nTailscale-User-Login: {ME}\r\n"
                  f"Authorization: Bearer {self.device}.{self.secret}\r\n\r\n".encode())
        return s

    def test_a_client_that_leaves_is_noticed_and_others_are_served_meanwhile(self):
        """The bugs: a held stream blocked every other request of the web server (one thread), or a client that left
        kept its stream — and its watching mark, silencing pushes — until the reply ended. The test's own bug (it
        failed now and then in the gate's 4 workers): it stopped reading at the third `data: ` prefix, which a read
        may deliver without that event's text, and it held the other request to a 2 s clock instead of to the fact
        that the reply was still held."""
        hold = threading.Event()
        self.fake.script = voice_turn(hold)
        cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        s = self.open("/app/v1/chat/wisp/stream")
        head, events = sse_events(s, 3)                     # status and both drafts, flushed as they came
        self.assertIn(b"200", head.split(b"\r\n")[0])
        self.assertIn(b"Content-Type: text/event-stream; charset=utf-8", head)
        self.assertNotIn(b"Content-Length", head)
        self.assertEqual([e["type"] for e in events], ["status", "draft", "draft"])
        self.assertEqual("".join(e["text"] for e in events[1:]), "Let me look.")
        self.assertEqual(app_api.held("wisp"), 1)
        # Meanwhile another request is answered: while the API still holds the reply, so the stream is still held. A
        # server that served one request at a time would answer it only after `hold` is set, which this test does
        # later; the socket's timeout (open) bounds the wait.
        with self.open("/app/v1/instances") as other:
            answer = b""
            try:
                while chunk_ := other.recv(65536):
                    answer += chunk_
            except TimeoutError:
                self.fail(f"another request waited on the held stream: {answer[:200]!r}")
        self.assertIn(b" 200 ", answer.split(b"\r\n")[0])
        self.assertFalse(hold.is_set())
        self.assertEqual(app_api.held("wisp"), 1)
        s.close()                                           # the phone locked, the network went
        self.wait_for(lambda: app_api.held("wisp") == 0, what="the server to notice the client left")
        hold.set()
        self.wait_idle(cid)

    def test_the_test_reads_whole_events_when_a_read_ends_inside_one(self):
        """The test's bug (a gate flake): reading stopped at the third `data: ` prefix, so a read that ended inside
        the third event left its text unread and `"text": "look."` was not found."""
        a, b = socket.socketpair()
        with a, b:
            first = (b"HTTP/1.0 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
                     b'id: 1\ndata: {"type": "status"}\n\nid: 2\ndata: {"type": "draft", "text": "Let me "}\n\n'
                     b'id: 3\ndata: {"type": "dr')
            b.sendall(first)
            threading.Timer(0.2, lambda: b.sendall(b'aft", "text": "look."}\n\n')).start()
            head, events = sse_events(a, 3)
            self.assertTrue(head.startswith(b"HTTP/1.0 200"))
            self.assertEqual(events[-1], {"type": "draft", "text": "look."})
            b.close()
            with self.assertRaisesRegex(AssertionError, "ended after 0 of 1"):
                sse_events(a, 1)                    # a stream that ends early fails, never loops on empty reads

    def test_a_closed_client_is_seen_before_a_write_fails(self):
        """The bug: a client that left was noticed only when a write failed — the first write after a close usually
        succeeds — so its stream, and its watching mark, outlived it by a keepalive or more."""
        a, b = socket.socketpair()
        with a:
            self.assertFalse(web._client_gone(a))
            b.close()
            self.assertTrue(web._client_gone(a))

    def test_the_whole_reply_arrives_over_http_and_the_connection_closes(self):
        """The bug: the SSE response never ended (or was buffered whole), so the app could not tell the reply was
        over."""
        self.fake.script = voice_turn()
        cid = self.sent(self.send(text="weather?", mid="v-1", voice="1"))
        self.wait_idle(cid)
        with self.open("/app/v1/chat/wisp/stream") as s:
            raw = b""
            while chunk_ := s.recv(65536):
                raw += chunk_
        events = [json.loads(line[6:]) for line in raw.decode().split("\n") if line.startswith("data: ")]
        self.assertEqual([e["type"] for e in events][-2:], ["answer", "end"])
        self.assertIn("id: 10\n", raw.decode())


# -- C2: the settings ------------------------------------------------------------------------------------------------
# (in test_app_api_settings.py, beside the other fields)

# -- C5: voices ------------------------------------------------------------------------------------------------------
class Refused(ValueError):
    pass


class VoicesTest(AppTest):
    """The app's voices routes over a stub of supervisor.voices (lane L4 writes the real one)."""

    def setUp(self):
        super().setUp()
        stub = types.ModuleType("supervisor.voices")
        stub.Refused = Refused
        stub.LANGUAGES = ("en", "it")
        self.calls = []
        held = {"en": {"identifier": "com.apple.voice.premium.en-US.Ava", "name": "Ava", "by": "operator",
                       "ts": "2026-11-09T10:00:00"}, "it": None}

        def record(name, result=None, refuse=None):
            def f(*args):
                self.calls.append((name, *args))
                if refuse and (why := refuse(*args)):
                    raise Refused(why)
                return result
            return f
        stub.get = record("get", held)
        stub.proposals = record("proposals", [{"id": "vp-1", "language": "it", "identifier": "it-voice",
                                               "name": "Alice", "why": "warm", "ts": "2026-11-09T10:05:00",
                                               "state": "open"}])
        stub.available = record("available", {"ios": [{"identifier": "it-voice", "name": "Alice", "language": "it-IT",
                                                      "quality": "enhanced"}], "macos": []})
        stub.assign = record("assign", {}, refuse=lambda n, lang, ident, by: ident == "taken" and "taken is Wisp's voice for it")
        stub.clear = record("clear")
        stub.decide = record("decide", {}, refuse=lambda n, pid, accept, reason: pid == "vp-gone" and "no open proposal vp-gone")
        stub.report = record("report", refuse=lambda platform, voices: any(v["identifier"] == "bad" for v in voices)
                             and "bad is not a voice")
        speeds = {}

        def stub_speed(n):
            self.calls.append(("speed", n))
            return speeds.get(n, 1.0)

        def stub_set_speed(n, value):
            self.calls.append(("set_speed", n, value))
            if not 0.5 <= value <= 2.0:
                raise Refused(f"speed {value} is outside 0.5..2.0")
            rounded = round(float(value), 2)
            if rounded == 1.0:
                speeds.pop(n, None)
            else:
                speeds[n] = rounded
            return rounded

        stub.emotion = lambda n: {"on": True, "available": False}
        hears = {}

        def stub_hears_manner(n):
            self.calls.append(("hears_manner", n))
            return hears.get(n, True)

        def stub_set_hears_manner(n, on):
            self.calls.append(("set_hears_manner", n, on))
            hears[n] = on

        stub.hears_manner = stub_hears_manner
        stub.set_hears_manner = stub_set_hears_manner
        stub.speed = stub_speed
        stub.set_speed = stub_set_speed
        for p in (mock.patch.dict(sys.modules, {"supervisor.voices": stub}),
                  mock.patch.object(supervisor, "voices", stub, create=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_get_shows_held_proposed_and_available_voices(self):
        """The bug: the app could not show which voice an instance has, what it proposed, or what is installed."""
        got = self.get("/app/v1/voices/wisp")
        self.assertEqual(got["voices"]["en"]["ts"], app_api.stamp("2026-11-09T10:00:00"))
        self.assertIsNone(got["voices"]["it"])
        self.assertEqual(got["proposals"][0]["id"], "vp-1")
        self.assertEqual(got["available"]["ios"][0]["identifier"], "it-voice")
        self.assertEqual(got["speed"], 1.0)
        self.assertEqual(got["emotion"], {"on": True, "available": False})
        self.assertIs(got["hears_manner"], True)
        toggled = self.get("/app/v1/voices/wisp", method="POST", data={"hears_manner": False})
        self.assertIs(toggled["hears_manner"], False)
        self.assertIn(("set_hears_manner", "wisp", False), self.calls)
        self.error(self.api("/app/v1/voices/wisp", "POST", {"hears_manner": "yes"}), 400, "bad_request")
        self.error(self.api("/app/v1/voices/ghost"), 404, "not_found")

    def test_speed_get_set_and_refused(self):
        """The bug: playback speed could not be read or updated through /voices/<n>, or out-of-range speeds answered 500."""
        self.assertEqual(self.get("/app/v1/voices/wisp")["speed"], 1.0)
        got = self.get("/app/v1/voices/wisp", method="POST", data={"speed": 1.5})
        self.assertEqual(got["speed"], 1.5)
        self.assertIn(("set_speed", "wisp", 1.5), self.calls)
        err = self.error(self.api("/app/v1/voices/wisp", "POST", {"speed": 3}), 409, "refused")
        self.assertIn("0.5", err["message"])
        for bad in ({"speed": "1.5"}, {"speed": True}, {"speed": 1.5, "language": "en"}):
            with self.subTest(bad=bad):
                self.error(self.api("/app/v1/voices/wisp", "POST", bad), 400, "bad_request")

    def test_assign_clear_and_refused_by_name(self):
        """The bug: a voice another instance holds was taken silently, or its refusal reached the app as a 500."""
        self.get("/app/v1/voices/wisp", method="POST", data={"language": "it", "identifier": "it-voice"})
        self.assertIn(("assign", "wisp", "it", "it-voice", "operator"), self.calls)
        err = self.error(self.api("/app/v1/voices/wisp", "POST", {"language": "it", "identifier": "taken"}),
                         409, "refused")
        self.assertEqual(err["message"], "taken is Wisp's voice for it")
        self.get("/app/v1/voices/wisp", method="POST", data={"language": "en", "clear": True})
        self.assertIn(("clear", "wisp", "en"), self.calls)
        for bad in ({"language": "it"}, {"language": "it", "identifier": 3}, {"language": "en", "clear": "yes"},
                    {"language": "it", "identifier": "x", "clear": True}):
            with self.subTest(bad=bad):
                self.error(self.api("/app/v1/voices/wisp", "POST", bad), 400, "bad_request")

    def test_a_proposal_is_decided_and_its_refusal_named(self):
        """The bug: deciding a proposal that is gone answered 500, or an accept that was not a bool passed as one."""
        self.get("/app/v1/voices/wisp/proposals/vp-1", method="POST", data={"accept": False, "reason": "too sharp"})
        self.assertIn(("decide", "wisp", "vp-1", False, "too sharp"), self.calls)
        self.error(self.api("/app/v1/voices/wisp/proposals/vp-gone", "POST", {"accept": True}), 409, "refused")
        self.error(self.api("/app/v1/voices/wisp/proposals/vp-1", "POST", {"accept": "yes"}), 400, "bad_request")

    def test_the_device_reports_its_voices(self):
        """The bug: the instance could only propose from a list nobody reported, or a malformed report was stored."""
        v = {"identifier": "it-voice", "name": "Alice", "language": "it-IT", "quality": "enhanced", "extra": 1}
        got = self.get("/app/v1/voices/report", method="POST", data={"platform": "ios", "voices": [v]})
        self.assertIn("available", got)
        self.assertIn(("report", "ios", [{k: v[k] for k in app_api.VOICE_FIELDS}]), self.calls)
        self.error(self.api("/app/v1/voices/report", "POST", {"platform": "ios", "voices": [{**v, "identifier": "bad"}]}),
                   409, "refused")
        self.error(self.api("/app/v1/voices/report", "POST", {"platform": "tvos", "voices": []}), 400, "bad_request")
        self.error(self.api("/app/v1/voices/report", "POST", {"platform": "ios", "voices": [{"name": 1}]}),
                   400, "bad_request")


class InstanceRowTest(AppTest):
    def test_the_chat_list_says_whether_voice_is_on(self):
        """The bug: the app had no way to know whether to show the Talk button for an instance (C2: only Tundra)."""
        self.assertEqual(self.get("/app/v1/instances")["instances"][0]["voice_mode"], "off")      # not set: off
        (self.inst / "wisp" / "config.env").write_text('VOICE_MODE="on"\n')
        self.assertEqual(self.get("/app/v1/instances")["instances"][0]["voice_mode"], "on")
        (self.inst / "wisp" / "config.env").write_text('VOICE_MODE="yes"\n')
        self.assertEqual(self.get("/app/v1/instances")["instances"][0]["voice_mode"], "off")


if __name__ == "__main__":
    unittest.main()


# -- Co-work: the Mac's always-listening mode (PLAN-cowork M2) ------------------------------------------------------
class CoworkTest(VoiceTest):
    def test_one_thread_a_day_and_reuse_when_empty(self):
        """Repeat requests keep the thread, and the next day reuses it if it is still empty."""
        from datetime import date
        first = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]
        again = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]
        self.assertEqual(first, again)
        self.assertTrue(first["title"].startswith("Co-work "))
        self.assertEqual(web_chat.load(first["id"])["cowork"], date.today().isoformat())
        day = date.fromordinal(date.today().toordinal() + 1)
        tomorrow = web_chat.cowork_thread("wisp", ME, day)
        self.assertEqual(tomorrow["id"], first["id"])
        self.assertEqual(tomorrow["cowork"], day.isoformat())

    def test_a_spoken_cowork_request_tells_the_api_and_the_tag_becomes_the_delivery(self):
        """The bug guarded: the instance not told it is in Co-work (it would answer every request aloud), or its tag
        read aloud / shown in the thread."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        self.fake.script = [chunk({"content": "[voice] You have a call at three. [end talk]"}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="Wisp, what's next today?", mid="c-1", voice="1", cid=cid))
        c = self.wait_idle(cid)
        body = self.fake.bodies()[0]
        self.assertIs(body["voice"], True)
        self.assertIs(body["cowork"], True)
        self.assertEqual((c["turns"][1]["content"], c["turns"][1]["delivery"]), ("You have a call at three.", "voice"))
        self.assertNotIn("closes_talk", web_chat.stream_of(cid).events[-1])
        item = [i for i in self.get(f"/app/v1/chat/wisp/{cid}")["items"] if i["type"] == "assistant"][0]
        self.assertEqual((item["content"], item["delivery"]), ("You have a call at three.", "voice"))

    def test_a_message_typed_meanwhile_leaves_the_answers_tag_a_delivery(self):
        """Bug guarded: a message typed while a spoken Co-work reply ran left "[voice]" in its text, and the Mac was
        not told to say it (Codex review, 2026-12-22)."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        hold = threading.Event()
        self.fake.script = [chunk({"role": "assistant", "content": ""}), hold, chunk({"content": "[voice] You are free."}),
                            chunk({}, "stop", interjections_heard=1), DONE]
        self.sent(self.send(text="Wisp, am I free?", mid="i-1", voice="1", cid=cid))
        self.wait_for(lambda: self.fake.written.get(0), what="the reply to start")
        self.send(text="tomorrow, I mean", mid="i-2", cid=cid)
        hold.set()
        answer = self.wait_idle(cid)["turns"][-1]
        self.assertEqual((answer["content"], answer.get("delivery")), ("You are free.", "voice"))

    def test_the_next_request_carries_the_answer_with_its_tag(self):
        """Bug guarded (2026-12-19): the history said "You have…" where the plan's model session held "[voice] You
        have…", so every Co-work turn after a tagged answer opened a new model session: 3.5 s to its first word
        against 1.5 s."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        for k, said in enumerate(("**[voce]** Hai una chiamata alle tre.", "A plain short answer.")):
            self.fake.script = [chunk({"content": said}), chunk({}, "stop"), DONE]
            self.sent(self.send(text="Wisp, and next?", mid=f"t-{k}", voice="1", cid=cid))
            self.wait_idle(cid)
        self.sent(self.send(text="Thanks", mid="t-9", voice="1", cid=cid))
        self.wait_idle(cid)
        said = [m["content"] for m in self.fake.bodies()[-1]["messages"] if m["role"] == "assistant"]
        self.assertEqual(said, ["**[voce]** Hai una chiamata alle tre.", "A plain short answer."])
        self.assertEqual(web_chat.load(cid)["turns"][1]["content"], "Hai una chiamata alle tre.")   # shown without it
        self.fake.script = [chunk({"content": "[done]"}), chunk({}, "stop"), DONE]      # a bare tag is an answer too
        self.sent(self.send(text="Good", mid="t-10", voice="1", cid=cid))
        self.wait_idle(cid)
        self.sent(self.send(text="Bye", mid="t-11", voice="1", cid=cid))
        self.wait_idle(cid)
        self.assertEqual(self.fake.bodies()[-1]["messages"][-2], {"role": "assistant", "content": "[done]"})

    def test_an_opening_sentence_is_shown_without_its_tag(self):
        """Bug guarded: "[voice] Guardo il calendario." read with its tag in the thread while the reply runs."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        hold = threading.Event()
        self.fake.script = [chunk({"reasoning_content": "[voice] Guardo il calendario.\n"}),
                            chunk({}, shaft_event={"type": "said", "text": "[voice] Guardo il calendario."}), hold,
                            chunk({"content": "[voice] Sei libero."}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="Wisp, am I free?", mid="o-1", voice="1", cid=cid))
        self.wait_for(lambda: (web_chat.load(cid).get("reply") or {}).get("said"), what="the opening sentence")
        reply = web_chat.reply_of(web_chat.load(cid))
        self.assertEqual(reply["said"], ["Guardo il calendario."])
        self.assertEqual(reply["activity"], ["Guardo il calendario."])
        hold.set()
        self.assertEqual(self.wait_idle(cid)["turns"][1]["content"], "Sei libero.")

    def test_cowork_is_prepared_with_the_words_being_said_whatever_the_voice_mode(self):
        """Bug guarded: a Co-work request always met a cold process (median 2.6 s of prompt, 4.4 s of memory), or
        its preparation was refused because Talk is off for the instance."""
        from supervisor import speech
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        self.fake.warm_hold.set()
        with mock.patch.object(speech, "warm") as engine, mock.patch.object(app_api, "_platform", return_value="macos"):
            r = self.api("/app/v1/chat/wisp/voice/warm", "POST", {"cid": cid, "text": " che impegni ho "})
        self.assertEqual(r.status, 202, r.body)
        self.wait_for(lambda: self.fake.bodies("/v1/chat/warm"), what="the warm request")
        (warm,) = self.fake.bodies("/v1/chat/warm")
        self.assertEqual((warm["text"], warm["cowork"]), ("che impegni ho", True))
        engine.assert_not_called()                       # a sample sentence would hold the engine the answer needs
        self.error(self.api("/app/v1/chat/wisp/voice/warm", "POST", {"cid": cid, "text": "x" * 4001}), 400, "bad_request")

    def test_how_long_a_spoken_turn_took_is_kept_and_shown_with_its_answer(self):
        """Bug guarded: nobody could say how long a spoken turn took from the operator's side: the server's times
        start at the send, and the wait before it was measured nowhere."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        self.fake.script = [chunk({"content": "[voice] Yes."}),
                            chunk({}, "stop", timing={"total_s": 3.0, "model_s": 2.0, "model_calls": 1}), DONE]
        self.sent(self.send(text="Wisp, ready?", mid="h-1", voice="1", cid=cid))
        self.wait_idle(cid)
        heard = {"cid": cid, "mid": "h-1", "turn_end_s": 1.21, "total_s": 3.94, "marks": {"text_s": 3.0}}
        self.assertEqual(self.api("/app/v1/chat/wisp/voice/heard", "POST", heard).status, 200)
        item = [i for i in self.get(f"/app/v1/chat/wisp/{cid}")["items"] if i["type"] == "assistant"][0]
        self.assertEqual(item["timing"]["lines"][0],
                         "3.9s from your last word to the first sound (1.2s to know you had finished, "
                         "0.9s from the first text to its voice)")
        (row,) = [json.loads(x) for x in (self.sup / web_chat.VOICE_TIMINGS).read_text().splitlines()]
        self.assertEqual((row["mid"], row["cowork"], row["total_s"]), ("h-1", True, 3.94))
        self.assertEqual(self.api("/app/v1/chat/wisp/voice/heard", "POST", {**heard, "total_s": 9}).status, 200)
        self.assertEqual(len((self.sup / web_chat.VOICE_TIMINGS).read_text().splitlines()), 1)     # the first counts
        self.error(self.api("/app/v1/chat/wisp/voice/heard", "POST", {**heard, "turn_end_s": 5}), 400, "bad_request")
        self.error(self.api("/app/v1/chat/wisp/voice/heard", "POST", {**heard, "marks": {"x": 1}}), 400, "bad_request")
        self.error(self.api("/app/v1/chat/wisp/voice/heard", "POST", {**heard, "mid": "none"}), 404, "not_found")
        self.error(self.api("/app/v1/chat/wisp/voice/heard", "POST", {**heard, "total_s": True}), 400, "bad_request")

    def test_talk_in_a_cowork_thread_away_from_the_mac_is_an_ordinary_talk(self):
        """Bug guarded (2026-12-28): Co-work opened on the iPhone told the instance both "he is working at his Mac" and
        "he sent this from his iPhone". The screen he speaks from decides, also for what is prepared before he speaks."""
        for on, at_mac in (("iphone", False), ("carplay", False), ("watch", False), ("mac", True), (None, True)):
            with self.subTest(on=on):
                cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
                self.fake.script = [chunk({"content": "You have a call at three."}), chunk({}, "stop"), DONE]
                self.sent(self.send(text="Wisp, what's next today?", mid=f"s-{on}", voice="1", cid=cid,
                                    **({"surface": json.dumps({"on": on, "can": []})} if on else {})))
                answer = self.wait_idle(cid)["turns"][-1]
                body = self.fake.bodies()[-1]
                self.assertIs(body["voice"], True)
                self.assertEqual(body["surface"]["on"], on or "unknown")
                self.assertEqual(body.get("cowork"), True if at_mac else None)
                self.assertEqual(answer.get("delivery"), "voice" if at_mac else None)

    def test_a_tag_in_an_answer_away_from_the_mac_is_not_shown(self):
        """The thread's earlier answers carry tags, and an instance may write one again where it was not asked to."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        self.fake.script = [chunk({"content": "[voice] You are free."}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="Wisp, am I free?", mid="s-1", voice="1", cid=cid, surface='{"on":"iphone"}'))
        answer = self.wait_idle(cid)["turns"][-1]
        self.assertEqual((answer["content"], answer.get("delivery")), ("You are free.", None))

    def test_a_cowork_thread_is_prepared_for_the_device_that_talks(self):
        """Bug guarded: prepared for Co-work and answered as Talk, the prompt would be written again at every turn."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        self.fake.warm_hold.set()
        for n, (platform, at_mac) in enumerate((("ios", None), ("android", None), ("macos", True)), 1):
            with self.subTest(platform=platform), mock.patch.object(app_api, "_platform", return_value=platform):
                r = self.api("/app/v1/chat/wisp/voice/warm", "POST", {"cid": cid, "text": "am I free"})
                self.assertEqual(r.status, 202, r.body)
                self.wait_for(lambda: len(self.fake.bodies("/v1/chat/warm")) == n, what="the warm request")
                self.assertEqual(self.fake.bodies("/v1/chat/warm")[-1].get("cowork"), at_mac)

    def test_an_interrupted_answer_prepares_again_for_the_screen_that_talks(self):
        """Bug guarded: a message typed on the Mac during an iPhone Talk prepared its next turn for Co-work."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        chat = web_chat.load(cid)
        chat["turns"] = [{**turn("user", "2026-12-28T10:00:00", "am I free?"), "via": "voice", "surface": {"on": "iphone"}},
                         {**turn("user", "2026-12-28T10:00:00", "tomorrow"), "interjected": True, "surface": {"on": "mac"}},
                         turn("assistant", "2026-12-28T10:00:00", "You are free.")]
        web_chat.save(chat)
        self.fake.warm_hold.set()
        web_chat._run_voice_warm(chat, web_chat._warm_requests.get(cid), turn_index=2)
        (warm,) = self.fake.bodies("/v1/chat/warm")
        self.assertIs(warm["changed"], True)
        self.assertNotIn("cowork", warm)

    def test_typed_in_cowork_or_spoken_elsewhere_carries_no_cowork(self):
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        self.sent(self.send(text="typed", mid="c-2", cid=cid))
        self.wait_idle(cid)
        self.assertNotIn("cowork", self.fake.bodies()[0])
        other = web_chat.new_thread("wisp", ME, "Other")["id"]
        self.sent(self.send(text="spoken", mid="c-3", voice="1", cid=other))
        self.wait_idle(other)
        self.assertNotIn("cowork", self.fake.bodies()[1])
        self.assertNotIn("delivery", web_chat.load(other)["turns"][1])

    def test_delivery_tags(self):
        self.assertEqual(web_chat.delivery("[done] Saved the reminder."), ("done", "Saved the reminder."))
        self.assertEqual(web_chat.delivery("  [NOTE]\nLong answer"), ("note", "Long answer"))
        # No tag (seen live 2026-12-14: never answered aloud): short plain speech is said, anything longer is a note.
        self.assertEqual(web_chat.delivery("Sì, Daniele, fatto."), ("voice", "Sì, Daniele, fatto."))
        self.assertEqual(web_chat.delivery("Text [voice] later"), ("voice", "Text [voice] later"))
        long = "Una frase. " * 40
        self.assertEqual(web_chat.delivery(long)[0], "note")
        for shaped in ("- one\n- two", "| a | b |\n|---|---|", "See [the doc](x.md).", "```\ncode\n```"):
            self.assertEqual(web_chat.delivery(shaped)[0], "note", shaped)
        self.assertEqual(web_chat.delivery("[voce] Ecco."), ("voice", "Ecco."))   # Italian tags
        self.assertEqual(web_chat.delivery("**[nota]** Lungo."), ("note", "Lungo."))
        self.assertEqual(web_chat.delivery("[Fatto] Salvato."), ("done", "Salvato."))
        self.assertEqual(web_chat.delivery("[voice]  "), ("done", ""))   # a bare tag: nothing to speak
        self.assertEqual(web_chat.delivery("Yes. [note] [Details](info.md)"), ("voice", "Yes. [Details](info.md)"))
        self.assertEqual(web_chat.delivery("[voice]\n[note] Details."), ("note", "Details."))
        self.assertEqual(web_chat.delivery("[note](info.md)"), ("note", "[note](info.md)"))

    def test_voice_and_note_reach_the_stream_feed_and_next_request(self):
        """Bug guarded: a written note was read in the draft and its tag leaked onto the screen."""
        cid = self.get("/app/v1/chat/wisp/cowork", method="POST", data={})["chat"]["id"]
        speech = "It is available."
        details = "**[Details](info.md)**\n\n- By appointment."
        shown = f"{speech}\n\n{details}"
        written = f"[voice] {speech}\n\n[note] {details}"
        self.fake.script = [event("draft", text=f"[tone: warm] [voice] {speech}\n\n[no"),
                            event("draft", text=f"te] {details}"), event("step_end", answer=True),
                            chunk({"content": written}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="Is it available?", mid="mix-1", voice="1", cid=cid))
        saved = self.wait_idle(cid)["turns"][-1]
        response = self.api(f"/app/v1/chat/wisp/stream?cid={cid}")
        self.assertEqual(response.status, 200, response.body)
        self.addCleanup(response.stream.close)
        events = read_events(response.stream)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "draft"), f"[voice] {speech}\n\n")
        self.assertEqual((events[-2]["text"], events[-2]["aloud"]), (shown, speech))
        self.assertEqual((saved["content"], saved["aloud"], saved["written"]), (shown, speech, written))
        item = next(i for i in self.get(f"/app/v1/chat/wisp/{cid}")["items"] if i["type"] == "assistant")
        self.assertEqual((item["content"], item["aloud"], item["delivery"]), (shown, speech, "voice"))

        self.fake.script = [chunk({"content": "Yes."}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="Thanks.", mid="mix-2", voice="1", cid=cid))
        self.wait_idle(cid)
        self.assertIn({"role": "assistant", "content": written}, self.fake.bodies()[-1]["messages"])

    def test_a_note_before_the_speech_is_not_streamed(self):
        """Bug guarded: an answer that began with its note was read aloud note first in Talk; one that is only a note
        must still be heard there."""
        for n, (written, streamed, delivery) in enumerate((
                ("[note] By appointment.\n\n[voice] It is available.", "[voice] It is available.", "voice"),
                ("[note] By appointment.", "[note] [note] By appointment.", "note"))):        # its step, then all of it
            cid = web_chat.new_thread("wisp", ME, "Other")["id"]
            with web_chat._lock(cid):
                chat = web_chat.load(cid)
                chat["cowork"] = f"2026-11-0{n + 1}"
                web_chat.save(chat)
            self.fake.script = [event("draft", text=written[:4]), event("draft", text=written[4:]),
                                event("step_end", answer=True), chunk({"content": written}), chunk({}, "stop"), DONE]
            self.sent(self.send(text="Is it available?", mid=f"first-{n}", voice="1", cid=cid))
            saved = self.wait_idle(cid)["turns"][-1]
            drafts = [e["text"] for e in web_chat.stream_of(cid).events if e["type"] == "draft"]
            self.assertEqual(("".join(drafts), saved["delivery"]), (streamed, delivery))
            self.assertNotIn("[", saved["content"])

    def test_a_note_is_said_only_as_the_whole_answer_of_a_reply_that_ended_well(self):
        """Bugs guarded: Talk read a note written before a tool call aloud, and half a note when the model failed on it;
        and it said "let me look" and nothing more when the answer was a note."""
        stopped = "I stopped before I could answer: I ran out of steps. Ask me to go on."
        failed = b'data: {"reply_error": {"message": "the model did not answer"}}\n\n'
        end, no, yes = [chunk({}, "stop"), DONE], event("step_end", answer=False), event("step_end", answer=True)
        look = [event("tool_start", name="look"), event("tool_end", name="look", ok=True)]
        tag, private, let_me = "[note] ", event("draft", text="[note] Private."), event("draft", text="[voice] Let me look.")
        note = [event("draft", text="[note] By app"), event("draft", text="ointment."), yes]
        said = chunk({"content": "[note] By appointment."})
        speech = [event("draft", text="[voice] Yes."), yes, chunk({"content": "[voice] Yes."})]
        mixed = "[note] By appointment.\n\n[voice] Yes."
        first = "[voice] Let me look."
        for name, script, streamed in (
                ("a note", [*note, said, *end], [tag, "[note] By appointment."]),
                ("let me look, a note", [let_me, no, *look, *note, said, *end], [first, tag, "[note] By appointment."]),
                ("a note, a note", [private, no, *look, *note, said, *end], [tag, tag, "[note] By appointment."]),
                ("a note, speech", [private, no, *look, *speech, *end], [tag, "[voice] Yes."]),
                ("both at the end", [let_me, no, *look, event("draft", text=mixed), yes, chunk({"content": mixed}), *end],
                 [first, "[voice] Yes."]),
                ("let me look, stopped", [let_me, no, *look, chunk({"content": stopped}), *end], [first, stopped]),
                ("a note, stopped", [private, no, *look, chunk({"content": stopped}), *end], [tag, stopped]),
                ("a note, stopped and said", [private, no, *look, event("draft", text=stopped), yes,
                                              chunk({"content": stopped}), *end], [tag, stopped]),
                ("a note, no answer", [private, no, *look, *end], [tag]),
                ("half a note, failed", [*note, said, failed, *end], [tag]),            # as the API ends one
                ("let me look, half a note, failed", [let_me, no, *look, *note, said, failed, *end], [first, tag]),
                ("half a note, cut", [*note[:2]], [tag]), ("half a note, its end, cut", [*note, said], [tag]),
                ("a note, an older API's error", [private, no, *look, chunk({"content": "[error: failed]"}), *end], [tag]),
                ("no draft", [said, *end], [])):                                        # the apps say the answer itself
            cid = web_chat.new_thread("wisp", ME, "Other")["id"]
            with web_chat._lock(cid):
                chat = web_chat.load(cid)
                chat["cowork"] = "2026-11-10"
                web_chat.save(chat)
            self.fake.script = script
            with self.subTest(name):
                self.sent(self.send(text="Is it available?", mid=name.replace(" ", "-").replace(",", "").replace("'", ""), voice="1", cid=cid))
                self.wait_idle(cid)
                self.assertEqual([e["text"] for e in web_chat.stream_of(cid).events if e["type"] == "draft"], streamed)

    def test_a_held_note_is_not_said_after_stop(self):
        """Bug guarded: a note held until the step's end went to the voice after Stop."""
        cid = self.get("/app/v1/chat/wisp/cowork", method="POST", data={})["chat"]["id"]
        hold = threading.Event()
        self.fake.script = [event("draft", text="[note] Private."), event("tool_end", name="look", ok=True), hold,
                            event("step_end", answer=True)]
        self.sent(self.send(text="Is it available?", mid="held-1", voice="1", cid=cid))
        relay = web_chat.stream_of(cid)
        self.wait_for(lambda: any(e["type"] == "tool_end" for e in relay.events), what="what follows the draft")
        self.get("/app/v1/chat/wisp/stop", method="POST", data={"cid": cid})
        self.wait_idle(cid)
        self.assertEqual([e for e in relay.events if e["type"] == "draft"], [])

    def test_typed_reply_cleans_the_live_and_saved_answer(self):
        """Bug guarded: a typed Co-work reply displayed delivery tags while streaming and after it was saved."""
        cid = self.get("/app/v1/chat/wisp/cowork", method="POST", data={})["chat"]["id"]
        hold = threading.Event()
        self.fake.script = [chunk({"content": "[voice] It is available.\n\n[no"}), hold,
                            chunk({"content": "te] By appointment."}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="Is it available?", mid="typed-1", cid=cid))
        self.wait_for(lambda: (web_chat.load(cid).get("reply") or {}).get("answer"), what="the typed draft")
        self.assertEqual(web_chat.reply_of(web_chat.load(cid))["answer"], "It is available.\n\n")
        hold.set()
        saved = self.wait_idle(cid)["turns"][-1]
        self.assertEqual(saved["content"], "It is available.\n\nBy appointment.")
        self.assertNotIn("delivery", saved)
        self.assertNotIn("aloud", saved)
        self.assertEqual(web_chat.stream_of(cid).events[-2]["text"], saved["content"])

    def test_stopped_reply_keeps_clean_partial_text(self):
        """Bug guarded: stopping a mixed Co-work reply left its tags in the partial answer."""
        cid = self.get("/app/v1/chat/wisp/cowork", method="POST", data={})["chat"]["id"]
        hold = threading.Event()
        written = "[voice] It is available.\n\n[note] By appointment."
        self.fake.script = [chunk({"content": written}), event("draft", text=written), hold]
        self.sent(self.send(text="Is it available?", mid="stopped-1", voice="1", cid=cid))
        relay = web_chat.stream_of(cid)
        self.wait_for(lambda: any(e["type"] == "draft" for e in relay.events), what="the spoken draft")
        self.get("/app/v1/chat/wisp/stop", method="POST", data={"cid": cid})
        saved = self.wait_idle(cid)["turns"][-1]
        self.assertEqual(saved["content"], "It is available.\n\nBy appointment.")
        self.assertNotIn("delivery", saved)
        self.assertEqual((relay.events[-2]["text"], relay.events[-2]["aloud"], relay.events[-1]["failure"]),
                         (saved["content"], "It is available.", "stopped by you"))

    def test_a_note_cut_short_leaves_nothing_to_say(self):
        """Bug guarded: a reply that failed or was stopped halfway through a note gave that half as its speech, and
        the watch, which speaks the saved answer, read it aloud."""
        error = {"choices": [], "reply_error": {"message": "The model stopped.", "tools_ran": False}}
        failed = [f"data: {json.dumps(error)}\n\n".encode(), DONE]
        whole = [chunk({}, "stop"), DONE]
        for n, (written, end, content, aloud) in enumerate((
                ("[note] The gate is", failed, "The gate is", ""),
                ("[note] The gate is", None, "The gate is", ""),                              # stopped
                ("[note] The gate is open.", whole, "The gate is open.", None),               # its whole answer: said
                ("[voice] It is open.\n\n[note] The ga", failed, "It is open.\n\nThe ga", "It is open."),
                ("[voice] The gate is", failed, "The gate is", None))):
            with self.subTest(written=written, end=end):
                cid = web_chat.new_thread("wisp", ME, "Other")["id"]
                with web_chat._lock(cid):
                    chat = web_chat.load(cid)
                    chat["cowork"] = f"2026-11-0{n + 1}"
                    web_chat.save(chat)
                hold = threading.Event()
                self.addCleanup(hold.set)
                self.fake.script = [event("draft", text=written), chunk({"content": written}),
                                    event("status", phase="wait", detail="x"), *(end or [hold])]
                self.sent(self.send(text="Is it open?", mid=f"cut-{n}", voice="1", cid=cid))
                relay = web_chat.stream_of(cid)
                if end is None:
                    self.wait_for(lambda: any(e["type"] == "status" for e in relay.events), what="the half note")
                    self.get("/app/v1/chat/wisp/stop", method="POST", data={"cid": cid})
                saved = self.wait_idle(cid)["turns"][-1]
                item = next(i for i in self.get(f"/app/v1/chat/wisp/{cid}")["items"] if i["type"] == "assistant")
                answer = next(e for e in relay.events if e["type"] == "answer")
                self.assertEqual((saved["content"], answer["text"]), (content, content))
                self.assertEqual([x.get("aloud") for x in (saved, item, answer)], [aloud] * 3)
                self.assertEqual(saved["note"], {id(failed): "error: The model stopped.", id(whole): ""}.get(id(end), "stopped by you"))

    def test_queued_requests_keep_their_ids_when_combined(self):
        """Review 2026-12-14: a Co-work request queued behind a reply lost its id when the queue became one turn, so
        the Mac never learned it was answered and kept it queued for ever."""
        cid = json.loads(self.api("/app/v1/chat/wisp/cowork", "POST", {}).body)["chat"]["id"]
        hold = threading.Event()
        self.fake.script = [hold, chunk({"content": "[done] One."}), chunk({}, "stop"), DONE]
        self.sent(self.send(text="first", mid="q-1", voice="1", cid=cid))
        self.wait_for(lambda: web_chat.load(cid)["state"] == "replying", what="the first reply")
        for mid in ("q-2", "q-3"):
            r = self.send(text=mid, mid=mid, voice="1", cid=cid, mode="queue")
            self.assertEqual(r.status, 200, r.body)
        self.fake.script = [chunk({"content": "[note] Both."}), chunk({}, "stop"), DONE]
        hold.set()
        self.wait_for(lambda: len(web_chat.load(cid)["turns"]) >= 4 and not web_chat.replying(cid), 10, "both replies")
        users = [i for i in self.get(f"/app/v1/chat/wisp/{cid}")["items"] if i["type"] == "user"]
        self.assertEqual(users[-1].get("mids"), ["q-2", "q-3"])

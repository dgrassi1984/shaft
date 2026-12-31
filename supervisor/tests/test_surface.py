import json
import unittest
import urllib.parse
import urllib.request
from unittest import mock

from supervisor import api, app_api, core, dictation, surface, web, web_chat
from supervisor.tests import test_api as api_base, test_app_api as app_base, test_voice_api


class ParseTest(unittest.TestCase):
    def test_bad_values_are_unknown(self):
        """#559: bad metadata could stop a send or put an arbitrary screen name in the turn."""
        for bad in (None, b'{"on":"mac"}', True, 1, [], "", "{", "null", "true", "1", "[]",
                    '"mac"', {}, {"on": None}, {"on": True}, {"on": 1}, {"on": []}, {"on": {}},
                    {"on": "Mac"}, {"on": "other"}, {"on": "unknown", "can": ["cards"]}, '{"on":"mac","can":[NaN]}',
                    {"on": "mac", "device": "é" * 512}, '{"on":"mac"}' + " " * 1024,
                    '{"on":"mac","device":"' + "é" * 512 + '"}'):
            with self.subTest(bad=repr(bad)[:70]):
                self.assertEqual(surface.parse(bad), {"on": "unknown"})
        self.assertEqual(surface.parse('{"on":"mac"}'.ljust(1024)), {"on": "mac"})

    def test_capabilities_are_optional_and_closed(self):
        """#559: unknown or repeated capabilities could reach the model, or absence could mean none."""
        for on in ("carplay", "watch", "iphone", "ipad", "mac", "android", "web", "web_phone"):
            self.assertEqual(surface.parse({"on": on}), {"on": on})
        for bad in (None, "cards", {}, True, 1):
            self.assertEqual(surface.parse({"on": "iphone", "can": bad}), {"on": "iphone"})
        self.assertEqual(surface.parse({"on": "watch", "can": []}), {"on": "watch", "can": []})
        self.assertEqual(surface.parse('{"on":"ipad","can":["directions",{},true,"unknown","cards","directions"],'
                                       '"device":"a name"}'), {"on": "ipad", "can": ["directions", "cards"]})

    def test_web_screen(self):
        """#559: a phone browser could be reported as a desktop or lose its capabilities."""
        for agent, on in (("Mozilla/5.0 Mobile Safari", "web_phone"), ("Mozilla/5.0", "web"), ("", "web"), (None, "web")):
            self.assertEqual(surface.web(agent), {"on": on, "can": ["cards", "documents", "directions"]})


class ChatSurfaceTest(app_base.AppTest):
    choice_question = app_base.ChoiceAnswerTest.choice_question
    answer_choice = app_base.ChoiceAnswerTest.answer_choice
    doc = app_base.DocsTest.doc

    def setUp(self):
        super().setUp()
        self.chat([])
        self.enterContext(mock.patch.dict(web_chat._relays, clear=True))
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={"SHAFT_API_KEY": "test-key"}))
        self.conn = self.enterContext(mock.patch.object(web_chat, "_api_conn")).return_value
        response = self.conn.getresponse.return_value
        response.status = 200
        response.getheader.return_value = None
        response.__iter__.side_effect = lambda: iter([
            b'data: {"choices":[{"delta":{"content":"All right."}}],"interjections_heard":1}\n',
            b"data: [DONE]\n",
        ])

    def reply(self, expected):
        relay = web_chat.Relay(app_base.CID)
        web_chat._relays[app_base.CID] = relay
        web_chat._run(relay)
        _, route, raw, _ = self.conn.request.call_args.args
        self.assertEqual(route, "/v1/chat/completions")
        body = json.loads(raw)
        self.assertEqual(body["surface"], expected)
        self.assertTrue(all("surface" not in msg for msg in body["messages"]))
        return body

    def send_from(self, mid, on=None, **fields):
        raw = json.dumps({"on": on}) if on is not None else fields.pop("surface", None)
        response = self.send(text=mid, mid=mid, cid=app_base.CID, surface=raw, **fields)
        self.assertEqual(response.status, 200, response.body)

    def test_switches_and_old_client_in_one_thread(self):
        """#559: replies could reuse the previous screen or drop the screen on typed messages."""
        for on in ("iphone", "carplay", "watch", "mac"):
            self.send_from(on, on, voice="1" if on in ("carplay", "watch") else "0")
            body = self.reply({"on": on})
            self.assertEqual(body.get("voice", False), on in ("carplay", "watch"))
        self.send_from("old")
        self.reply({"on": "unknown"})
        self.send_from("bad", surface="{")
        self.reply({"on": "unknown"})
        feed = self.get(f"/app/v1/chat/wisp/{app_base.CID}")
        self.assertNotIn('"surface"', json.dumps(feed))

    def test_interjections_and_queue(self):
        """#559: an interjection could inherit the running reply's screen, or a batch use its first screen."""
        self.send_from("start", "iphone")
        with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post:
            self.send_from("aside", "watch")
            self.send_from("first-queued", "carplay", mode="queue")
            self.send_from("last-queued", "mac", mode="queue")
        post.assert_called_once()
        self.assertEqual(post.call_args.args[1], "interject")
        self.assertEqual(post.call_args.args[2]["surface"], {"on": "watch"})
        self.reply({"on": "iphone"})
        body = self.reply({"on": "mac"})
        self.assertIn("first-queued\n\nlast-queued", body["messages"][-1]["content"])

    def test_unsure_words_are_marked_for_the_instance_and_not_shown(self):
        """A phrase said to the Watch that the speech model was unsure of reached the instance as if it were certain."""
        with mock.patch.object(dictation, "was_unsure", side_effect=lambda n, text, mid: text.startswith("unsure")) as asked:
            self.send_from("unsure-first", "watch", voice="1")
            with mock.patch.object(web_chat, "_post", return_value=(202, {})) as post:
                self.send_from("unsure-aside", "watch", voice="1")
                self.send_from("certain-aside", "watch", voice="1")
                self.send_from("unsure-typed", "iphone")
                self.send_from("unsure-queued", "watch", voice="1", mode="queue")
        self.assertNotIn("unsure-typed", [c.args[1] for c in asked.call_args_list])
        for call, marked in zip(post.call_args_list, (True, False, False), strict=True):
            self.assertEqual(web_chat.UNSURE_NOTE in call.args[2]["messages"][-1]["content"], marked)
        self.assertIn("unsure-first\n\n" + web_chat.UNSURE_NOTE, self.reply({"on": "watch"})["messages"][0]["content"])
        self.assertIn("unsure-queued\n\n" + web_chat.UNSURE_NOTE, self.reply({"on": "watch"})["messages"][-1]["content"])
        self.assertNotIn("speech model was unsure", json.dumps(self.get(f"/app/v1/chat/wisp/{app_base.CID}")))

    def test_unsure_words_corrected_or_sent_again(self):
        """Found in review: a queued message with the note could not be edited, and Retry dropped the note."""
        self.send_from("start", "watch")
        with mock.patch.object(dictation, "was_unsure", return_value=True):
            self.send_from("unsure", "watch", voice="1", mode="queue")
        web_chat.requeue("wisp", "unsure", "corrected", cid=app_base.CID)
        self.assertEqual(web_chat.load(app_base.CID)["queued"][0]["content"], "corrected")
        chat = web_chat.load(app_base.CID)
        chat.update(state="idle", queued=[], turns=[
            {"role": "user", "content": "buy bread\n\n" + web_chat.UNSURE_NOTE, "shown": "buy bread"},
            {"role": "assistant", "content": "", "note": "failed", "note_kind": "model", "note_retry": True,
             "retry_text": "buy bread", "asked": [0]}])
        web_chat.save(chat)
        web_chat._relays.clear()
        response = self.send(text="buy bread", mid="again", cid=app_base.CID, retry_of="1")
        self.assertEqual(response.status, 200, response.body)
        turns = web_chat.load(app_base.CID)["turns"]
        self.assertTrue(turns[0]["retried"])
        self.assertIn(web_chat.UNSURE_NOTE, turns[2]["content"])
        self.assertEqual(turns[2]["shown"], "buy bread")

    def test_a_photo_code_cannot_mark_a_retried_message_unsure(self):
        """Found in review: the note's words inside a photo's QR code marked the retried message as unsure."""
        self.send_from("start", "watch")
        chat = web_chat.load(app_base.CID)
        chat.update(state="idle", queued=[], turns=[
            {"role": "user", "content": f'scan\n\n- a.png (1 B)\n  QR code: "{web_chat.UNSURE_NOTE}"', "shown": "scan"},
            {"role": "assistant", "content": "", "note": "failed", "note_kind": "model", "note_retry": True,
             "retry_text": "scan", "asked": [0]}])
        web_chat.save(chat)
        web_chat._relays.clear()
        response = self.send(text="scan", mid="again", cid=app_base.CID, retry_of="1")
        self.assertEqual(response.status, 200, response.body)
        turns = web_chat.load(app_base.CID)["turns"]
        self.assertTrue(turns[0]["retried"])
        self.assertNotIn(web_chat.UNSURE_NOTE, turns[2]["content"])

    def test_refused_interjection_gets_its_own_surface_on_the_followup(self):
        """#559: the follow-up could report the earlier screen after a refused interjection."""
        self.send_from("start", "iphone")
        response = self.conn.getresponse.return_value

        def finish_after_interjection():
            with mock.patch.object(web_chat, "_post", return_value=(409, {})):
                self.send_from("late", "watch")
            return response

        self.conn.getresponse.side_effect = finish_after_interjection
        self.reply({"on": "iphone"})
        self.conn.getresponse.side_effect = None
        body = self.reply({"on": "watch"})
        self.assertIn("late", body["messages"][-1]["content"])

    def test_reply_includes_refused_turn_before_relay_reads_chat(self):
        """#559: a refused interjection already in the request could be skipped or a retried one could count."""
        self.send_from("start", "iphone")
        with mock.patch.object(web_chat, "_post", return_value=(409, {})):
            self.send_from("early", "watch")
            self.send_from("retried", "mac")
        chat = web_chat.load(app_base.CID)
        chat["turns"][-1]["retried"] = True
        self.assertEqual(web_chat._reply_surface(chat), {"on": "watch"})

    def test_app_answers_and_comments_use_the_send_screen(self):
        """#559: choice answers and comments could lose their screen or use the screen that saved the comment."""
        cid = app_base.CID
        self.choice_question()
        response = self.answer_choice(cid=cid, surface={"on": "ipad", "can": ["cards"]})
        self.assertEqual(response.status, 200, response.body)
        self.reply({"on": "ipad", "can": ["cards"]})
        self.choice_question(file="legacy.md")
        app_api.answer_question("wisp", "", {"cid": cid, "file": "legacy.md", "picked": [0],
                                             "mid": "legacy", "surface": {"on": "ipad"}})
        self.reply({"on": "unknown"})
        route = "/app/v1/docs/wisp/comment"
        doc = {"doc": "plan.md", "sha": self.doc("plan.md", "A plan")}
        self.get(route, method="POST", data={**doc, "pid": "p-0000000000000000", "text": "Now",
                                            "cid": cid, "send": "now", "surface": {"on": "iphone"}})
        self.reply({"on": "iphone"})
        self.get(route, method="POST", data={**doc, "pid": "p-1111111111111111", "text": "Later",
                                            "surface": {"on": "iphone"}})
        self.get(route + "/send", method="POST", data={"pid": "p-1111111111111111", "cid": cid, "when": "now",
                                                      "surface": {"on": "mac"}})
        self.reply({"on": "mac"})

    def test_web_routes_classify_the_browser(self):
        """#559: web sends, choices and comments could lose their screen or take it from a form field."""
        cid = app_base.CID
        self.choice_question()
        doc = {"doc": "plan.md", "sha": self.doc("plan.md", "A plan")}
        cases = [
            ("/chat/wisp/send", {"mid": "browser-send", "text": "Hello"}, "Mozilla Mobile", "web_phone"),
            ("/chat/wisp/answer", {"mid": "browser-answer", "file": "choice.md", "picked": "0"}, "Mozilla", "web"),
            ("/docs/wisp/comment", {**doc, "pid": "p-2222222222222222", "text": "Now", "send": "1"},
             "Mozilla Mobile", "web_phone"),
        ]
        for route, fields, agent, on in cases:
            fields = {**fields, "cid": cid, "surface": '{"on":"mac"}'}
            content_type = "application/x-www-form-urlencoded"
            form = urllib.parse.urlencode(fields).encode()
            if route.endswith("/send"):
                content_type = "multipart/form-data; boundary=B"
                form = b"".join(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                                for k, v in fields.items()) + b"--B--\r\n"
            response = web._post(web.Request("POST", route, {"user-agent": agent, "content-type": content_type}, form),
                                 self.device)
            self.assertEqual(response.status, 200, response.body)
            self.reply({"on": on, "can": ["cards", "documents", "directions"]})


class ApiSurfaceTest(unittest.TestCase):
    setUp = api_base.ApiTest.setUp
    req = api_base.ApiTest.req
    chat = test_voice_api.VoiceApiTest.chat

    def test_completions_and_interject_keep_surface_optional(self):
        """#559: the API could omit typed metadata, forward bad values, or add a field for other clients."""
        self.chat(surface={"on": "mac", "can": ["cards", "other"]})
        self.assertEqual(api_base.fake_run_agent.request["surface"], {"on": "mac", "can": ["cards"]})
        self.chat(voice=True, surface=None)
        self.assertEqual(api_base.fake_run_agent.request["surface"], {"on": "unknown"})
        self.chat()
        self.assertNotIn("surface", api_base.fake_run_agent.request)
        messages = [{"role": "user", "content": "Hello"}]
        talk_id = api.Handler.conversations.talk_id("wisp", messages)
        entry = api.Handler.live.begin("wisp", talk_id)
        self.addCleanup(api.Handler.live.end, entry)
        for fields, text in (({"surface": {"on": "watch", "can": []}}, "Held"), ({}, "Live"),
                             ({"surface": {"on": "new"}}, "Other")):
            with self.req("/chat/interject", {"model": "wisp", "messages": [
                    *messages, {"role": "user", "content": text}], **fields}) as response:
                self.assertEqual(response.status, 202)
            if text == "Held":
                api.Handler.live.started(entry)
        path = self.roots / "wisp" / ".tmp" / f"interject-{talk_id}.jsonl"
        self.assertEqual([json.loads(line) for line in path.read_text().splitlines()], [
            {"text": "Held", "surface": {"on": "watch", "can": []}},
            {"text": "Live"}, {"text": "Other", "surface": {"on": "unknown"}},
        ])

    def test_warm_endpoint_has_no_surface(self):
        """#559: warm-up could carry a screen before the operator sends a message."""
        voice = mock.Mock()
        session = voice.get.return_value
        session.reply.return_value = None
        holds = mock.Mock(holds=mock.Mock(return_value=True))
        with mock.patch.object(api.Handler, "voice", voice), mock.patch.object(api.Handler, "holds", holds), \
                mock.patch.object(api, "paused", return_value=False), mock.patch.object(api, "VOICE_SESSION_IDLE_S", 300):
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_base.KEY}",
                       "Tailscale-User-Login": api_base.ME, "X-Shaft-Conversation": "screen"}
            body = {"model": "wisp", "messages": [], "surface": {"on": "mac"}}
            req = urllib.request.Request(self.base + "/chat/warm", data=json.dumps(body).encode(), headers=headers)
            with urllib.request.urlopen(req, timeout=10) as response:
                self.assertTrue(json.load(response)["warming"])
        session.reply.assert_called_once()
        request = session.reply.call_args.args[0]
        self.assertEqual(request["type"], "warm")
        self.assertNotIn("surface", request)


class PrepareSurfaceTest(unittest.TestCase):
    def test_ready_again_drops_the_previous_surface(self):
        """#559: preparing after a reply could copy the previous screen into the warm request."""
        with mock.patch.object(api.Handler, "voice") as voice:
            handler = api.Handler.__new__(api.Handler)
            handler.holds = mock.Mock(holds=mock.Mock(return_value=True))
            handler._get_ready_again("wisp", "test", {"messages": [], "surface": {"on": "mac"}, "answer": "Yes."})
        reply = voice.get.return_value.reply
        reply.assert_called_once()
        request = reply.call_args.args[0]
        self.assertEqual(request["type"], "warm")
        self.assertNotIn("surface", request)

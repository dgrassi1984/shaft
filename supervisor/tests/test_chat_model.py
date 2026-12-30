"""A model picked in the chat: for one message or the conversation, never the instance's setting, the context kept."""
import json
import threading
from unittest import mock

from supervisor import api, app_api, chatmodel, opconfig, runner, web_chat
from supervisor.tests.test_app_api import AppTest, turn

FAST, DEEP = "claude-fast", "claude-deep"


class ChatModelTest(AppTest):
    def setUp(self):
        super().setUp()
        cfg = {"LLM_MODEL": "claude-own", "LLM_REASONING_EFFORT": "high", "LLM_BASE_URL": "broker"}
        efforts = {FAST: (), DEEP: ("low", "medium", "max"), "claude-own": ("low", "high")}
        self.started = []
        for patch in (mock.patch.object(chatmodel, "instance_config", return_value=cfg),
                      mock.patch.object(opconfig, "base_url_for",
                                        side_effect=lambda m: "broker" if m in efforts else opconfig.LOCAL_URL
                                        if m == "bonsai" else None),
                      mock.patch.object(opconfig, "backend", side_effect=lambda m: "local" if m == "bonsai" else "claude"),
                      mock.patch.object(opconfig, "model_efforts", side_effect=lambda m: (efforts.get(m, ()), None)),
                      mock.patch.object(opconfig, "effort_choices", side_effect=lambda root, m: efforts.get(m)),
                      mock.patch.object(web_chat, "_start", side_effect=self.started.append)):
            patch.start()
            self.addCleanup(patch.stop)
        self.chat([turn("user", "2026-11-03T14:00:00", "Earlier question"),
                   turn("assistant", "2026-11-03T14:00:05", "Earlier answer")], cid="web-a", title="Topic A")

    def pick(self, model, once=False, effort="", cid="web-a"):
        return self.get("/app/v1/chat/wisp/model", method="POST",
                        data={"cid": cid, "model": model, "effort": effort, "once": once})

    def send(self, text, **kw):
        return web_chat.send("wisp", "op@x", text, [], mid=f"m-{text}", cid="web-a", **kw)

    def finish(self, answer="done", **kw):
        relay = web_chat.Relay("web-a")
        for k in ("stopped", "fallback"):
            if k in kw:
                setattr(relay, k, kw.pop(k))
        web_chat._finish(relay, answer, [], kw.pop("error", None), 0, **kw)
        return web_chat.load("web-a")

    def body(self):
        """What the relay posts for the running reply."""
        chat = web_chat.load("web-a")
        return web_chat._model_body(chat["reply"].get("model")), web_chat._api_messages(chat)

    def test_one_message_then_back_with_the_whole_conversation(self):
        self.pick(DEEP, once=True, effort="max")
        feed = self.get("/app/v1/chat/wisp/web-a")
        self.assertEqual(feed["chat"]["model_once"], {"model": DEEP, "name": DEEP, "effort": "max", "once": True})
        self.send("Hard one")
        model, messages = self.body()
        self.assertEqual(model, {"shaft_model": {"model": DEEP, "effort": "max"}})
        said = " ".join(m["content"] for m in messages)
        self.assertIn("Earlier question", said)
        self.assertIn("Earlier answer", said)
        chat = self.finish()
        self.assertEqual(chat["turns"][-1]["model"]["model"], DEEP)
        self.assertNotIn("model_once", chat)
        self.send("Easy one")
        model, messages = self.body()
        self.assertEqual(model, {})                        # the instance's own again
        self.assertIn("done", " ".join(m["content"] for m in messages))
        self.assertNotIn("model", self.finish()["turns"][-1])

    def test_a_conversation_pick_stays_until_taken_back(self):
        self.pick(FAST)
        for text in ("one", "two"):
            self.send(text)
            self.assertEqual(self.body()[0], {"shaft_model": {"model": FAST, "effort": None}})
            self.finish()
        self.pick("")
        self.send("three")
        self.assertEqual(self.body()[0], {})

    def test_a_pick_during_a_reply_queues_the_message_for_its_own_reply(self):
        self.send("first")
        self.pick(DEEP, once=True)
        with mock.patch.object(web_chat, "_post") as post:
            _, said = self.send("second")
        post.assert_not_called()                           # never joined to the reply running on the other model
        self.assertIn(DEEP, said)
        self.send_queued("third")
        chat = self.finish()
        self.assertEqual((chat["state"], chat["reply"]["model"]["model"]), ("replying", DEEP))
        self.assertEqual([t["shown"] for t in chat["queued"]], ["third"])     # the own model's: not merged
        chat = self.finish()
        self.assertEqual((chat["state"], chat["turns"][-1]["shown"], chat["queued"]), ("replying", "third", []))
        self.assertNotIn("model", chat["reply"])

    def send_queued(self, text):
        return web_chat.queue("wisp", "op@x", text, [], mid=f"m-{text}", cid="web-a")

    def test_retry_of_a_one_message_pick_keeps_it_unless_another_was_picked_since(self):
        self.pick(DEEP, once=True)
        self.send("try")
        chat = self.finish("", error="no connection", exc=ConnectionRefusedError(), posted=False)
        k = len(chat["turns"]) - 1
        self.assertTrue(chat["turns"][k]["note_retry"], chat["turns"][k])
        web_chat.send("wisp", "op@x", "try", [], mid="m-again", cid="web-a", retry_of=str(k))
        self.assertEqual(self.body()[0]["shaft_model"]["model"], DEEP)
        chat = self.finish("", error="no connection", exc=ConnectionRefusedError(), posted=False)
        self.pick(FAST)
        web_chat.send("wisp", "op@x", "try", [], mid="m-third", cid="web-a", retry_of=str(len(chat["turns"]) - 1))
        self.assertEqual(self.body()[0]["shaft_model"]["model"], FAST)

    def test_a_pick_made_while_the_failed_reply_ran_wins_over_its_own(self):
        self.pick(DEEP, once=True)
        self.send("try")
        self.pick(FAST)
        chat = self.finish("", error="no connection", exc=ConnectionRefusedError(), posted=False)
        web_chat.send("wisp", "op@x", "try", [], mid="m-again", cid="web-a", retry_of=str(len(chat["turns"]) - 1))
        self.assertEqual(self.body()[0]["shaft_model"]["model"], FAST)

    def test_a_confirmed_retry_keeps_the_pick(self):
        self.pick(DEEP, once=True)
        self.send("try")
        chat = self.finish("", error="broke", tools=True)
        self.assertFalse(chat["turns"][-1]["note_retry"])
        web_chat.send("wisp", "op@x", "try", [], mid="m-again", cid="web-a")
        self.assertEqual(self.body()[0]["shaft_model"]["model"], DEEP)

    def test_a_message_joining_a_reply_on_the_same_model_uses_up_the_pick(self):
        self.pick(DEEP)
        self.send("one")
        self.pick(DEEP, once=True)
        with mock.patch.object(web_chat, "_post", return_value=(202, {})):
            self.send("two")
        self.assertNotIn("model_once", web_chat.load("web-a"))

    def test_a_saved_document_is_not_the_next_message(self):
        # Review 2026-12-18: it was queued with no id, and the feed could not be drawn until the reply ended
        self.send("one")
        self.pick(DEEP, once=True)
        with web_chat._lock("web-a"):
            chat = web_chat.load("web-a")
            chat["pending_edits"] = {"notes/a.md": {"old": "a", "new": "b"}}
            web_chat.save(chat)
        with mock.patch.object(web_chat, "_post", return_value=(202, {})), \
                mock.patch.object(web_chat, "_take_edits", return_value=("edited", ["notes/a.md"], [])):
            web_chat.send("wisp", "op@x", "", [], cid="web-a")
        chat = web_chat.load("web-a")
        self.assertEqual((chat["model_once"]["model"], chat.get("queued") or []), (DEEP, []))
        self.get("/app/v1/chat/wisp/web-a")

    def test_the_fallback_that_answered_is_shown(self):
        self.pick(DEEP)
        self.send("q")
        self.finish(fallback="claude-other")
        item = self.get("/app/v1/chat/wisp/web-a")["items"][-1]
        self.assertEqual(item["model"], {"model": DEEP, "name": DEEP, "effort": None, "fallback": "claude-other"})

    def test_what_cannot_be_picked_is_refused_with_the_reason(self):
        for model, effort, why in (("gone", "", "not a model"), (FAST, "high", "does not take"), ("bonsai", "", "own server")):
            got = self.api("/app/v1/chat/wisp/model", "POST", {"cid": "web-a", "model": model, "effort": effort})
            self.assertIn(why, self.error(got, 409, "refused")["message"])
        self.assertNotIn("model", web_chat.load("web-a"))

    def test_main_takes_a_pick_before_its_first_message(self):
        self.pick(FAST, cid="from")
        self.assertEqual(web_chat.from_chat("wisp")["model"]["model"], FAST)

    def test_the_environment_always_names_an_effort_the_model_takes(self):
        self.assertEqual(chatmodel.env("wisp", {"model": DEEP, "effort": "max"}),
                         {"LLM_MODEL": DEEP, "LLM_BASE_URL": "broker", "LLM_REASONING_EFFORT": "max",
                          "VOICE_REASONING_EFFORT": "max"})
        self.assertIn(chatmodel.env("wisp", {"model": DEEP})["LLM_REASONING_EFFORT"], ("low", "medium"))   # not "high"
        self.assertEqual(chatmodel.env("wisp", {"model": FAST})["LLM_REASONING_EFFORT"], "medium")         # never empty

    def test_the_process_gets_the_pick_and_config_env_is_not_written(self):
        from supervisor import protected
        with mock.patch.object(runner, "Broker", return_value=mock.Mock(unreadable="")), \
                mock.patch.object(runner, "secrets_env", return_value={}), \
                mock.patch.object(runner, "rebuild_env"), \
                mock.patch.object(protected, "make", return_value="/tree"), \
                mock.patch.object(runner.localmodel, "ensure") as local, \
                mock.patch.object(runner, "instance_config", return_value={"LLM_BASE_URL": opconfig.LOCAL_URL}), \
                mock.patch.object(opconfig, "set_values") as written, \
                mock.patch.object(runner, "agent_command", return_value=(["x"], {})) as command:
            runner._launch("wisp", None, "api", ["answer"], None, {"f": b""},
                           model={"model": DEEP, "effort": "max"})
            extra = command.call_args.args[-1]
            self.assertEqual((extra["LLM_MODEL"], extra["LLM_BASE_URL"], extra["LLM_REASONING_EFFORT"]),
                             (DEEP, "broker", "max"))
            local.assert_not_called()          # SHAFT's own server is not started for a reply that never asks it
            runner._launch("wisp", None, "api", ["answer"], None, {"f": b""})
            self.assertNotIn("LLM_MODEL", command.call_args.args[-1])
        written.assert_not_called()

    def test_a_voice_session_on_another_model_is_replaced(self):
        made = []

        class Session:
            def __init__(self, name, kind, args, talk, model=None):
                self.name, self.talk_id, self.model, self.closed, self.idle_s = name, talk, model, False, None
                made.append(self)

            def close(self, why, wait=True):
                self.closed = True
                return True
        sessions = api.VoiceSessions()
        sessions.sweeper = threading.current_thread()
        with mock.patch.object(api, "Warm", Session):
            own = sessions.get("wisp", "t")
            self.assertIs(sessions.get("wisp", "t"), own)
            deep = sessions.get("wisp", "t", pick={"model": DEEP, "effort": None})
            self.assertTrue(own.closed)
            self.assertIs(sessions.get("wisp", "t", pick={"model": DEEP, "effort": None}), deep)
            fast = sessions.get("wisp", "t", pick={"model": FAST, "effort": None})
            self.assertEqual((deep.closed, fast.model["model"]), (True, FAST))
        self.assertEqual(len(made), 3)

    def test_a_plan_that_failed_is_noted_on_the_pick(self):
        from supervisor import planchannel
        pick, broker = {"model": "codex/x", "effort": None}, mock.Mock(channel_down="signed out")
        with mock.patch.object(planchannel, "serves", return_value=True), \
                mock.patch.object(planchannel, "fallback_model", return_value="claude-other"):
            runner._note_fallback(pick, broker)
        self.assertEqual(pick["fallback"], "claude-other")


class ReopenTest(AppTest):
    def test_an_archived_thread_is_reopened_with_all_it_said(self):
        self.chat([turn("user", "2026-11-03T14:00:00", "Old question"), turn("assistant", "2026-11-03T14:00:05", "Old answer")],
                  cid="web-old", title="Old", state="ended", ended="2026-11-03T15:00:00", ended_why="meeting")
        feed = self.get("/app/v1/chat/wisp/web-old")
        self.assertTrue(feed["can_reopen"])
        self.assertEqual(feed["items"][-1]["why"], "meeting")
        self.assertEqual(self.get("/app/v1/chats/wisp")["chats"][0]["why"], "meeting")
        self.get("/app/v1/chat/wisp/reopen", method="POST", data={"cid": "web-old"})
        self.assertIn("web-old", [t["id"] for t in self.get("/app/v1/threads/wisp")["threads"]])
        self.assertEqual(self.get("/app/v1/chats/wisp")["chats"], [])
        # not folded under Older: an old thread just reopened is the latest to move
        self.assertEqual(web_chat.updated("wisp", web_chat.load("web-old")), web_chat.load("web-old")["reopened"])
        feed = self.get("/app/v1/chat/wisp/web-old")
        self.assertFalse(feed["can_reopen"] or feed["archived"])
        self.assertNotIn("ended", [i["type"] for i in feed["items"]])
        said = json.dumps(web_chat._api_messages(web_chat.load("web-old")))
        self.assertIn("Old question", said)
        self.assertEqual(self.get("/app/v1/chat/wisp/reopen", method="POST", data={"cid": "web-old"}), {"said": "already open"})

    def test_messages_sent_while_it_was_archived_stay_out_of_it(self):
        # Found driving the app, 2026-12-18: an old thread reopened showed two months of messages that were not its own
        from supervisor import messages
        self.chat([], cid="web-old", title="Old", state="ended", created="2026-10-01T10:00:00", ended="2026-10-02T10:00:00")
        web_chat.reopen("wisp", "web-old")
        row = {"from": "wisp", "to": "operator", "file": "m.md", "text": "x", "ts": "2026-10-03T10:00:00"}   # no `talk`
        with mock.patch.object(messages, "conversation", return_value=[row, {**row, "ts": "2026-10-01T11:00:00"}]):
            got = web_chat.sent_during("wisp", web_chat.load("web-old"))
        self.assertEqual([m["ts"] for m in got], ["2026-10-01T11:00:00"])

    def test_a_reopened_meeting_thread_is_not_archived_again(self):
        from supervisor import event_threads
        self.chat([], cid="web-m", title="Old meeting", reopened="2026-11-03T15:00:00")
        entry = {"cid": "web-m", "title": "Old meeting", "end": "2020-01-01T10:00:00+00:00"}
        with mock.patch.object(event_threads, "_over", return_value=event_threads.datetime(2020, 1, 1).astimezone()), \
                mock.patch.object(web_chat, "end") as end:
            event_threads._tidy("wisp", entry, event_threads.datetime.now().astimezone())
        end.assert_not_called()

    def test_an_artifact_keeps_one_open_thread(self):
        self.chat([], cid="web-1", title="Plan", state="ended", ended="2026-11-03T15:00:00", artifact="plan")
        self.chat([], cid="web-2", title="Plan", artifact="plan")
        self.error(self.api("/app/v1/chat/wisp/reopen", "POST", {"cid": "web-1"}), 409, "refused")

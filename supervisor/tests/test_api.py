"""The OpenAI-compatible API: who may use it, and that its output is what OpenAI clients expect."""
from __future__ import annotations

import contextlib
import subprocess
import io
import json
import shutil
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from supervisor import api, codexcli, core

KEY, ME = "sk-shaft-test", "operator@example.com"
EVENTS = [{"type": "ready", "name": "shaft"}, {"type": "status", "phase": "waiting for the model"},
          {"type": "tool_start", "name": "web_search", "args": '{"query": "teal"}'},
          {"type": "tool_end", "name": "web_search", "ok": True, "brief": "ok"},
          {"type": "content", "text": "Teal is "}, {"type": "content", "text": "blue-green."},
          {"type": "turn_end", "steps": 2, "ended_by": "answer"}]


class KeepingStringIO(io.StringIO):
    def close(self):              # the API closes the agent's stdin after the request; keep it readable
        self.kept = self.getvalue()
        super().close()


class FakeProc:
    def __init__(self):
        self.stdin = KeepingStringIO()
        self.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in EVENTS))
        self.pid = 0
        self.stderr = io.StringIO("")

    def poll(self):
        return 0


def fake_run_agent(name, kind, args, interactive, driver=None, **kw):
    fake_run_agent.args = args
    proc = FakeProc()
    driver(proc)
    fake_run_agent.request = json.loads(proc.stdin.kept)
    return 0


def failed_turn(events, *, stream=True, channel="api", warm=False, refusal=""):
    """Drive the real handler without a listening socket, with an agent that exits -15."""
    handler = api.Handler.__new__(api.Handler)
    handler.wfile = io.BytesIO()
    handler.headers = {}
    handler.conversations = mock.MagicMock()
    handler.conversations._key.return_value = "test"
    handler.conversations.talks = {"test": {}}
    handler.conversations.talk_id.return_value = "api-test"
    handler.live = mock.Mock()
    handler.reply_queue = api.ReplyQueue()
    handler.send_response, handler.send_header, handler.end_headers = mock.Mock(), mock.Mock(), mock.Mock()

    def run(*args, driver, **kwargs):
        proc = FakeProc()
        proc.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in events))
        proc.stderr = io.StringIO("terminated")
        driver(proc)
        return -15

    def reply(request, on_event, on_start, **kwargs):
        if refusal:
            return api.runner._refused("wisp", api.runner.RunRefused(refusal))
        on_start(mock.Mock())
        for ev in events:
            on_event(ev)
        return -15

    voice = mock.Mock() if warm else None
    if warm:
        voice.get.return_value.reply.side_effect = reply
        voice.get.return_value.stderr_tail.return_value = "terminated"
    with mock.patch.object(api, "run_agent", side_effect=run) as cold, \
            mock.patch.object(api, "Reply"), mock.patch.object(api, "busy_with", return_value=None), \
            mock.patch.object(api, "paused", return_value=False), mock.patch.object(api.Handler, "voice", voice), \
            mock.patch.object(api.runner, "log"), \
            mock.patch.object(api, "VOICE_SESSION_IDLE_S", 300), \
            mock.patch.object(api.Handler, "_timed", return_value=None):
        handler._chat("wisp", [{"role": "user", "content": "hi"}], stream, "test", channel=channel, voice=warm)
        if warm:
            cold.assert_not_called()
            voice.get.return_value.reply.assert_called_once()
    raw = handler.wfile.getvalue()
    if stream:
        return [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b"data: {")]
    return handler.send_response.call_args.args[0], json.loads(raw)


class InterruptedReplyTest(unittest.TestCase):
    def test_warm_chat_says_why_settings_refused_the_start(self):
        """Bug guarded: a refusal caused by unreadable settings was reported as a problem with the instance's code."""
        reason = "the operator's tool settings cannot be read (wisp.json: expected a JSON object)"
        error = failed_turn([], channel="web", warm=True, refusal=reason)[-1]["reply_error"]
        self.assertEqual(error["message"], f"the supervisor refused to start wisp's run: {reason}")

    def test_death_after_narration_is_not_an_answer(self):
        """Bug guarded (2026-12-22): narration before a tool hid a killed agent's missing answer."""
        events = ApiTest.NARRATED[:7]
        expected = "wisp stopped without answering (exit -15): terminated"
        chunks = failed_turn(events)
        self.assertEqual(chunks[-1]["reply_error"], {"message": expected, "tools_ran": True, "kind": "interrupted"})
        status, body = failed_turn(events, stream=False)
        self.assertEqual(status, 502)
        self.assertEqual(body["error"]["message"], expected)

    def test_death_during_answer_preserves_partial_and_error(self):
        """Bug guarded (2026-12-22): a killed agent's unfinished answer looked complete to every client."""
        events = [{"type": "content", "text": "Half an answer"}]
        for channel in ("api", "web"):
            with self.subTest(channel=channel):
                chunks = failed_turn(events, channel=channel)
                error = chunks[-1]["reply_error"]
                self.assertEqual(error["kind"], "interrupted")
                self.assertIs(error["tools_ran"], False)
                self.assertIn("(exit -15): terminated", error["message"])
                expected = "Half an answer" + (f"\n\n[error: {error['message']}]" if channel != "web" else "")
                self.assertEqual("".join(c["choices"][0]["delta"].get("content", "") for c in chunks), expected)
                status, body = failed_turn(events, channel=channel, stream=False)
                self.assertEqual(status, 200)
                self.assertEqual(body["choices"][0]["message"]["content"], expected)

    def test_partial_with_agent_error_keeps_first_cause(self):
        """Bug guarded (2026-12-22): partial content hid an agent's own error from non-web clients."""
        events = [{"type": "content", "text": "Half"}, {"type": "error", "message": "first"},
                  {"type": "error", "message": "later", "interrupted": True}]
        chunks = failed_turn(events)
        self.assertEqual(chunks[-1]["reply_error"], {"message": "first", "tools_ran": False})
        self.assertEqual("".join(c["choices"][0]["delta"].get("content", "") for c in chunks), "Half\n\n[error: first]")
        status, body = failed_turn(events, stream=False)
        self.assertEqual(status, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], "Half\n\n[error: first]")


class ReplyAdmissionTest(unittest.TestCase):
    def test_existing_talk_refuses_messages_until_restart_finishes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            sup = Path(tmp)
            with mock.patch.object(core, "SUP_DIR", sup), mock.patch.object(api, "TALKS", sup / "api_talks.json"):
                talks = api.Conversations()
                first = [{"role": "user", "content": "hi"}]
                talk_id = talks.talk_id("alpha", first, "thread")
                before = (sup / "api_talks.json").read_text()
                with core.restart_barrier():
                    self.assertEqual(talks.talk_id("alpha", [], "thread"), talk_id)  # voice warm-up
                    with self.assertRaisesRegex(core.Restarting, core.RESTARTING_SAID):
                        talks.talk_id("alpha", first, "thread")
                    self.assertEqual((sup / "api_talks.json").read_text(), before)
                self.assertEqual(talks.talk_id("alpha", first, "thread"), talk_id)

    def test_reply_refused_at_registration_cleans_up(self):
        import tempfile
        from supervisor import runner
        with tempfile.TemporaryDirectory() as tmp:
            sup = Path(tmp)
            with mock.patch.object(core, "SUP_DIR", sup), mock.patch.object(runner, "SUP_DIR", sup), \
                    mock.patch.object(api, "TALKS", sup / "api_talks.json"), \
                    mock.patch.object(api, "instance_root", return_value=sup), \
                    mock.patch.object(api, "log"), mock.patch.object(api, "run_agent") as run:
                handler = mock.Mock()
                handler.conversations = api.Conversations()
                handler.live = api.Live()
                handler.reply_queue = api.ReplyQueue()
                handler.headers = {}
                handler._request = api.Handler._request
                handler.wfile = io.BytesIO()
                real_begin = handler.live.begin

                def begin(*args):
                    entry = real_begin(*args)
                    stack.enter_context(core.restart_barrier())   # admitted message, but reply not yet registered
                    return entry

                reply = runner.Reply("alpha", "api")
                with contextlib.ExitStack() as stack, mock.patch.object(handler.live, "begin", side_effect=begin), \
                        mock.patch.object(api, "Reply", return_value=reply):
                    api.Handler._chat(handler, "alpha", [{"role": "user", "content": "hi"}], True, "test")
                handler._error.assert_called_once_with(503, core.RESTARTING_SAID, "server_error")
                self.assertEqual(handler.wfile.getvalue(), b"")     # refused before anything was accepted
                self.assertIsNone(reply.f)
                run.assert_not_called()
                self.assertEqual(runner.replying("alpha"), [])
                self.assertEqual(handler.reply_queue.queues, {})
                self.assertEqual(handler.reply_queue.running, {})
                self.assertEqual(handler.live.running(), set())


class ApiTest(unittest.TestCase):
    def setUp(self):
        patches = [mock.patch.object(api, "secrets_env", return_value={"SHAFT_API_KEY": KEY, "SHAFT_API_LOGINS": ME}),
                   mock.patch.object(api, "instance_names", return_value=["shaft", "wisp"]),
                   mock.patch.object(api, "run_agent", fake_run_agent),
                   mock.patch.object(api, "busy_with", return_value=None),
                   mock.patch.object(api, "instance_root", lambda n: self.roots / n),
                   mock.patch.object(api, "log", lambda *_: None),
                   mock.patch.dict("os.environ", {"SHAFT_API_LOGINS": ""})]
        import tempfile
        from pathlib import Path
        self.roots = Path(tempfile.mkdtemp(prefix="shaft-api-")).resolve()
        self.addCleanup(shutil.rmtree, self.roots, True)
        for n in ("shaft", "wisp"):
            (self.roots / n).mkdir()
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        api.Handler.conversations = api.Conversations()
        api.Handler.live = api.Live()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def req(self, path, body=None, key=KEY, login=ME):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if login:
            headers["Tailscale-User-Login"] = login
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body else None, headers=headers)
        return urllib.request.urlopen(r, timeout=10)

    def test_a_reply_stays_registered_until_its_answer_is_kept(self):
        """Review of 2026-12-18: a restart between the two lost the answer, and the client's retry ran it again."""
        from supervisor import runner
        seen = []

        class Kept:
            get = staticmethod(lambda model, rid: None)
            put = staticmethod(lambda model, rid, answer: seen.append(runner.replying(model)))
        with mock.patch.object(api.Handler, "answered", Kept()), mock.patch.object(runner, "SUP_DIR", self.roots / "sup"):
            req = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(
                {"model": "wisp", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}",
                         "Tailscale-User-Login": ME, "X-Shaft-Request-Id": "r1"})
            with urllib.request.urlopen(req, timeout=10) as response:
                response.read()
            self.assertEqual([len(r) for r in seen], [1])
            for _ in range(100):                        # and is let go right after
                if not runner.replying("wisp"):
                    break
                threading.Event().wait(0.02)
            self.assertEqual(runner.replying("wisp"), [])

    def test_an_agents_own_done_event_never_ends_the_reply(self):
        """Review of 2026-12-18: "done" is how the supervisor tells the handler the run is over and settled."""
        with mock.patch(__name__ + ".EVENTS", [EVENTS[0], {"type": "done"}, [], *EVENTS[1:]]):
            with self.req("/chat/completions", {"model": "shaft", "messages": [{"role": "user", "content": "hi"}]}) as r:
                got = json.loads(r.read())["choices"][0]["message"]["content"]
        with self.req("/chat/completions", {"model": "shaft", "messages": [{"role": "user", "content": "hi"}]}) as r:
            self.assertEqual(got, json.loads(r.read())["choices"][0]["message"]["content"])
        self.assertTrue(got)

    def test_planned_status_reaches_stream_activity_and_telegram(self):
        """Guard planned status being lost by the API stream or Telegram's non-streaming reply path."""
        from supervisor import telegram
        detail = "up to 8 calls / 200 s: Read sources"
        events = [*EVENTS[:1], dict(type="status", phase="planned", detail=detail), *EVENTS[1:]]
        with mock.patch(__name__ + ".EVENTS", events), mock.patch.object(telegram, "_planned") as planned:
            with self.req("/chat/completions", {"model": "shaft", "stream": True,
                          "messages": [{"role": "user", "content": "Read sources"}]}) as response:
                chunks = [json.loads(line[6:]) for line in response.read().decode().splitlines()
                          if line.startswith("data: {")]
                notes = "".join(c["choices"][0]["delta"].get("reasoning_content", "") for c in chunks)
                self.assertIn("planned · " + detail, notes)
            planned.assert_not_called()
            req = urllib.request.Request(self.base + "/chat/completions",
                data=json.dumps({"model": "wisp", "messages": [
                    {"role": "user", "content": "Read sources"}]}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}",
                         "Tailscale-User-Login": ME, "X-Shaft-Channel": "telegram"})
            with urllib.request.urlopen(req, timeout=10) as response:
                self.assertIn("planned · " + detail, json.loads(response.read())["choices"][0]["message"]["reasoning_content"])
            planned.assert_called_once_with("wisp", detail)

    def test_a_new_conversation_is_refused_while_a_deploy_restarts_the_services(self):
        """`shaft deploy` holds core.restart_barrier from its look at the replies until the old API process is
        gone: both a new conversation and a message in an existing one are refused with 503 "try again"."""
        sup = self.roots / ".sup-barrier"
        with mock.patch.object(core, "SUP_DIR", sup), mock.patch.object(api, "TALKS", sup / "api_talks.json"):
            api.Handler.conversations = api.Conversations()
            going_on = [{"role": "user", "content": "already talking"}]
            self.req("/chat/completions", {"model": "shaft", "messages": going_on}).read()
            with core.restart_barrier(wait_s=1):
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    self.req("/chat/completions", {"model": "shaft", "messages": [{"role": "user", "content": "new"}]})
                self.assertEqual(refused.exception.code, 503)
                self.assertIn(core.RESTARTING_SAID, refused.exception.read().decode())
                refused.exception.close()
                more = {"model": "shaft", "messages": going_on + [
                    {"role": "assistant", "content": "reply"}, {"role": "user", "content": "more"}]}
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    self.req("/chat/completions", more)
                self.assertEqual(refused.exception.code, 503)
                self.assertIn(core.RESTARTING_SAID, refused.exception.read().decode())
                refused.exception.close()
            self.req("/chat/completions", more).read()
            talks = json.loads((sup / "api_talks.json").read_text())
            self.assertEqual(len(talks), 1)                     # the refused one was never registered
            self.req("/chat/completions", {"model": "shaft", "messages": [{"role": "user", "content": "new"}]}).read()
            self.assertEqual(len(json.loads((sup / "api_talks.json").read_text())), 2)

    def test_only_the_owner_with_the_key_gets_in(self):
        for key, login, code in ((None, ME, 401), ("wrong", ME, 401), (KEY, "someone@example.com", 403), (KEY, None, 403)):
            with self.subTest(key=key, login=login):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self.req("/models", key=key, login=login)
                self.assertEqual(ctx.exception.code, code)
        models = json.load(self.req("/models"))
        self.assertEqual([m["id"] for m in models["data"]], ["shaft", "wisp"])

    def test_streamed_chat_is_openai_shaped(self):
        body = {"model": "shaft", "stream": True, "messages": [{"role": "system", "content": "be nice"},
                                                               {"role": "user", "content": "what is teal?"}]}
        raw = self.req("/chat/completions", body).read().decode()
        chunks = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: {")]
        self.assertTrue(raw.rstrip().endswith("data: [DONE]"))
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        notes = "".join(c["choices"][0]["delta"].get("reasoning_content", "") for c in chunks)
        self.assertEqual(text, "Teal is blue-green.")
        self.assertIn("⚙ web_search", notes)
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(fake_run_agent.request["messages"][-1]["content"], "what is teal?")
        self.assertTrue(fake_run_agent.request["talk_id"].startswith("api-"))

    def test_a_request_sent_again_with_its_id_is_answered_without_running_again(self):
        """Codex on e77d5e5: Telegram replays an update after a restart, and its request ran a second reply. With
        X-Shaft-Request-Id the API answers a request it has answered already from that answer."""
        import tempfile
        from pathlib import Path
        folder = Path(tempfile.mkdtemp(prefix="shaft-api-ans-"))
        self.addCleanup(shutil.rmtree, folder, True)
        p = mock.patch.object(api, "ANSWERED", folder / "answered.json", create=True)
        p.start()
        self.addCleanup(p.stop)
        api.Handler.answered = None
        runs = []

        def counting(*a, **k):
            runs.append(1)
            return fake_run_agent(*a, **k)

        def ask(rid):
            body = {"model": "shaft", "messages": [{"role": "user", "content": "what is teal?"}]}
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}",
                       "Tailscale-User-Login": ME, "X-Shaft-Request-Id": rid, "X-Shaft-Channel": "telegram"}
            r = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(), headers=headers)
            return json.load(urllib.request.urlopen(r, timeout=10))
        with mock.patch.object(api, "run_agent", counting):
            first, again = ask("telegram-shaft-7"), ask("telegram-shaft-7")
            other = ask("telegram-shaft-8")
        self.assertEqual(len(runs), 2, "the replayed request ran again")
        self.assertEqual(again["choices"][0]["message"]["content"], first["choices"][0]["message"]["content"])
        self.assertEqual(other["choices"][0]["message"]["content"], "Teal is blue-green.")

    NARRATED = [{"type": "ready", "name": "wisp"}, {"type": "status", "phase": "waiting for the model"},
                {"type": "content", "text": "Let me check my notes "}, {"type": "content", "text": "on teal first."},
                {"type": "usage", "prompt_tokens": 9, "completion_tokens": 3},
                {"type": "tool_start", "name": "search_memory", "args": '{"query": "teal"}'},
                {"type": "tool_end", "name": "search_memory", "ok": True, "brief": "ok"},
                {"type": "content", "text": "Teal is "}, {"type": "content", "text": "blue-green."},
                {"type": "turn_end", "steps": 2, "ended_by": "answer"}]

    def test_only_the_last_step_is_the_reply_narration_goes_to_reasoning(self):
        # Regression (the operator, 2026-10-14: "on Telegram I get more than what he actually says"): every step's text
        # was joined into the reply, so what the instance wrote before calling a tool reached Telegram as if said.
        with mock.patch(f"{__name__}.EVENTS", self.NARRATED):
            out = json.load(self.req("/chat/completions", {"model": "wisp", "messages": [{"role": "user", "content": "teal?"}]}))
        msg = out["choices"][0]["message"]
        self.assertEqual(msg["content"], "Teal is blue-green.")             # what Telegram sends: the answer only
        self.assertNotIn("Let me check", msg["content"])
        self.assertIn("Let me check my notes on teal first.", msg["reasoning_content"])
        self.assertIn("⚙ search_memory", msg["reasoning_content"])

    def test_streamed_narration_is_reasoning_and_the_answer_is_content(self):
        with mock.patch(f"{__name__}.EVENTS", self.NARRATED):
            raw = self.req("/chat/completions", {"model": "wisp", "stream": True,
                                                 "messages": [{"role": "user", "content": "teal?"}]}).read().decode()
        chunks = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: {")]
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        notes = "".join(c["choices"][0]["delta"].get("reasoning_content", "") for c in chunks)
        self.assertEqual(text, "Teal is blue-green.")
        self.assertIn("Let me check my notes on teal first.", notes)

    def test_the_instance_is_told_only_its_last_step_reaches_the_operator(self):
        # Regression (2026-10-22/23, "your message got cut off"): never told the rule above, instances wrote the answer
        # alongside a tool call (remember, append_file) and ended with "Stored." or "." — all the operator got.
        system = [{"role": "system", "content": "be nice"}]
        body = {"model": "wisp", "messages": [*system, {"role": "user", "content": "teal?"}]}
        self.req("/chat/completions", body).read()
        first = fake_run_agent.request
        rules = [m["content"] for m in first["messages"] if m["role"] == "system"]
        self.assertEqual(rules[0], "be nice")                                # the app's own rules come first, kept
        self.assertEqual(rules[1:], [api.LAST_STEP_NOTE])
        self.assertEqual(first["messages"][-1], {"role": "user", "content": "teal?"})
        body["messages"] += [{"role": "assistant", "content": "blue-green"}, {"role": "user", "content": "sure?"}]
        self.req("/chat/completions", body).read()
        self.assertEqual(fake_run_agent.request["talk_id"], first["talk_id"])   # still the same conversation
        self.assertEqual([m["content"] for m in fake_run_agent.request["messages"] if m["role"] == "system"],
                         ["be nice", api.LAST_STEP_NOTE])                    # once, every turn

    def test_a_reply_that_stops_before_answering_says_so(self):
        cases = {
            "steps": "I stopped before I could answer: I ran out of steps. Ask me to go on.",
            "repeating": ("I stopped before I could answer: I kept making the same request and got nowhere. "
                          "Ask me again, or tell me what to do differently."),
        }
        for ended_by, expected in cases.items():
            events = self.NARRATED[:7] + [{"type": "turn_end", "steps": 30, "ended_by": ended_by}]
            with self.subTest(ended_by=ended_by), mock.patch(f"{__name__}.EVENTS", events):
                out = json.load(self.req("/chat/completions", {"model": "wisp",
                                                               "messages": [{"role": "user", "content": "teal?"}]}))
                content = out["choices"][0]["message"]["content"]
                self.assertEqual(content, expected)
                self.assertNotIn("repeating", content)
                self.assertNotIn("30", content)
                self.assertNotIn("Let me check", content)                   # the narration is not passed off as one

    def test_what_was_said_before_a_refused_call_is_not_the_answer(self):
        """Bug guarded: a call that is not run starts no tool, so "I will look again" was kept as the answer."""
        for ended_by in ("repeating", "steps"):
            events = self.NARRATED[:7] + [{"type": "content", "text": "I will look again."},
                                          {"type": "turn_end", "steps": 4, "ended_by": ended_by}]
            with self.subTest(ended_by), mock.patch(f"{__name__}.EVENTS", events):
                out = json.load(self.req("/chat/completions", {"model": "wisp",
                                                               "messages": [{"role": "user", "content": "teal?"}]}))
                self.assertEqual(out["choices"][0]["message"]["content"], api.no_answer({"ended_by": ended_by}))
                self.assertIn("I will look again.", out["choices"][0]["message"]["reasoning_content"])

    CUT_THEN_ASKED_AGAIN = [{"type": "ready", "name": "wisp"}, {"type": "content", "text": "Teal is a dark cy"},
                            {"type": "retry", "old": 16384, "new": 32768},
                            {"type": "content", "text": "Teal is "}, {"type": "content", "text": "blue-green."},
                            {"type": "turn_end", "steps": 1, "ended_by": "answer"}]

    def test_a_reply_cut_off_and_asked_again_answers_with_the_second_call_only(self):
        """Bug guarded (found 2026-11-09): llm._answer discards a call cut off at max_tokens and asks
        again, and the agent records only the second call's text; the API kept the cut call's text in the step, so
        the operator got "Teal is a dark cyTeal is blue-green." while the instance's record said "Teal is blue-green."."""
        for stream in (False, True):
            with self.subTest(stream=stream), mock.patch(f"{__name__}.EVENTS", self.CUT_THEN_ASKED_AGAIN):
                with self.req("/chat/completions", {"model": "wisp", "stream": stream,
                                                     "messages": [{"role": "user", "content": "teal?"}]}) as r:
                    raw = r.read().decode()
                if stream:
                    chunks = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: {")]
                    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
                else:
                    text = json.loads(raw)["choices"][0]["message"]["content"]
                self.assertEqual(text, "Teal is blue-green.")

    def test_tundra_error_overwrite_2026_10_28(self):
        message = "talk: reply cut off at max_tokens=16384 twice (completion_tokens=16384); nothing saved"

        def run_agent(name, kind, args, interactive, driver=None, **kw):
            proc = FakeProc()
            proc.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in errors))
            proc.stderr = io.StringIO("")
            driver(proc)
            return 0

        for stream in (True, False):
            for later_error in (False, True):
                with self.subTest(stream=stream, later_error=later_error):
                    errors = [{"type": "error", "message": message}]
                    if later_error:
                        errors.append({"type": "error", "message": "later failure"})
                    body = {"model": "shaft", "stream": stream, "messages": [{"role": "user", "content": "hi"}]}
                    with mock.patch.object(api, "run_agent", run_agent):
                        if stream:
                            raw = self.req("/chat/completions", body).read().decode()
                        else:
                            with self.assertRaises(urllib.error.HTTPError) as ctx:
                                self.req("/chat/completions", body)
                            self.assertEqual(ctx.exception.code, 502)
                            raw = ctx.exception.read().decode()
                    self.assertIn("cut off at max_tokens=16384 twice", raw)
                    self.assertNotIn("stopped without answering", raw)
                    self.assertNotIn("later failure", raw)

    def test_agent_without_content_or_error_still_says_stopped_without_answering(self):
        def run_agent(name, kind, args, interactive, driver=None, **kw):
            proc = FakeProc()
            proc.stdout = io.StringIO("")
            proc.stderr = io.StringIO("")
            driver(proc)
            return 0

        for stream in (True, False):
            with self.subTest(stream=stream), mock.patch.object(api, "run_agent", run_agent):
                body = {"model": "shaft", "stream": stream, "messages": [{"role": "user", "content": "hi"}]}
                if stream:
                    raw = self.req("/chat/completions", body).read().decode()
                else:
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        self.req("/chat/completions", body)
                    self.assertEqual(ctx.exception.code, 502)
                    raw = ctx.exception.read().decode()
                self.assertIn("shaft stopped without answering (exit 0)", raw)

    def test_plain_chat_and_same_conversation_keeps_its_id(self):
        body = {"model": "shaft", "messages": [{"role": "user", "content": "hi"}]}
        out = json.load(self.req("/chat/completions", body))
        self.assertEqual(out["choices"][0]["message"]["content"], "Teal is blue-green.")
        first = fake_run_agent.request["talk_id"]
        body["messages"] += [{"role": "assistant", "content": "hello"}, {"role": "user", "content": "more"}]
        self.req("/chat/completions", body).read()
        self.assertEqual(fake_run_agent.request["talk_id"], first)

    def test_waiting_for_recovery_explains_the_write_up(self):
        with mock.patch.object(api, "busy_with", side_effect=["recover since 22:04", None]), \
             mock.patch.object(api, "request_yield") as yielded:
            with self.req("/chat/completions", {"model": "shaft", "stream": True,
                          "messages": [{"role": "user", "content": "hi"}]}) as response:
                raw = response.read().decode()
            self.assertIn("waiting: shaft is writing up an earlier conversation; it stops for you (recover since 22:04)", raw)
            yielded.assert_called_once_with(["shaft"])

    def test_request_whose_client_left_while_waiting_never_runs(self):
        # Regression: my test request waited behind the operator's conversation; after the client gave up,
        # the queued run would still have happened later, with nobody listening.
        import http.client
        import time
        busy = {"value": "talk since 22:04"}
        calls = []
        with mock.patch.object(api, "busy_with", side_effect=lambda n: busy["value"]), \
             mock.patch.object(api, "run_agent", side_effect=lambda *a, **k: calls.append(1)):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
            conn.request("POST", "/v1/chat/completions", json.dumps(
                {"model": "shaft", "stream": True, "messages": [{"role": "user", "content": "hi"}]}),
                {"Authorization": f"Bearer {KEY}", "Tailscale-User-Login": ME, "Content-Type": "application/json"})
            resp = conn.getresponse()
            first = resp.fp.readline() + resp.fp.readline()        # role chunk
            status = b""
            while b"waiting" not in status:
                status += resp.fp.readline()
            self.assertIn(b"another conversation", status)
            resp.close()                                           # the client gives up
            conn.close()
            time.sleep(3)                                          # noticed within a second
            busy["value"] = None                                   # the conversation ends
            time.sleep(2.5)
        self.assertEqual(calls, [])

    def test_the_agent_accepts_the_arguments_the_api_sends(self):
        # Regression: the API ran `answer --json`, the agent's parser rejected --json (exit 2), and clients
        # got "the model returned an empty response". The fake agent above hid it; ask the real parser.
        import subprocess
        import sys
        from pathlib import Path
        self.req("/chat/completions", {"model": "shaft", "messages": [{"role": "user", "content": "x"}]}).read()
        import tempfile
        template = Path(__file__).resolve().parents[2] / "template"
        empty = tempfile.mkdtemp(prefix="shaft-args-")      # no config: it stops after parsing the arguments
        self.addCleanup(shutil.rmtree, empty, True)
        r = subprocess.run([sys.executable, "-E", "-s", "-m", "shaft", *fake_run_agent.args], cwd=template,
                           env={"SHAFT_ROOT": empty, "PATH": "/usr/bin:/bin"}, input="{}",
                           capture_output=True, text=True)
        for rejection in ("unrecognized arguments", "invalid choice", "the following arguments are required"):
            self.assertNotIn(rejection, r.stderr)
        self.assertIn("config error", r.stderr)               # it got past argument parsing

    def test_unknown_model_is_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.req("/chat/completions", {"model": "nobody", "messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(ctx.exception.code, 404)


class InterjectTest(unittest.TestCase):
    """the operator, 2026-10-16: "When I send a message via telegram while the instance is still working on my previous
    message, it should be injected immediately into it." Before, the second message waited for the whole first reply
    and then got a reply of its own; the reply in progress never saw it."""

    WAIT = object()

    req = ApiTest.req

    def setUp(self):
        ApiTest.setUp(self)
        self.pre, self.mid, self.go = threading.Event(), threading.Event(), threading.Event()
        self.seen_file = []
        test = self

        class Lines:                             # the agent's stdout, stopping at WAIT until the test says go
            def __init__(self, events):
                self.events = events

            def __iter__(self):
                for e in self.events:
                    if e is test.WAIT:
                        test.mid.set()
                        test.go.wait(10)
                        continue
                    yield json.dumps(e) + "\n"

        def run_agent(name, kind, args, interactive, driver=None, **kw):
            self.pre.wait(10)                    # still waiting for the instance (another conversation)
            proc = FakeProc()
            proc.stdout = Lines(self.events)
            driver(proc)
            path = self.roots / name / ".tmp"
            self.seen_file += [l for f in path.glob("interject-*.jsonl") for l in f.read_text().splitlines()]
            return 0

        p = mock.patch.object(api, "run_agent", run_agent)
        p.start()
        self.addCleanup(p.stop)
        self.events = [{"type": "ready"}, {"type": "tool_start", "name": "calendar", "args": "{}"}, self.WAIT,
                       {"type": "tool_end", "name": "calendar", "ok": True, "brief": "ok"},
                       {"type": "heard", "text": "one"}, {"type": "heard", "text": "two"},
                       {"type": "content", "text": "Both done."}, {"type": "turn_end", "steps": 2, "ended_by": "answer"}]

    def chat(self, out):
        body = {"model": "wisp", "messages": [{"role": "user", "content": "check my calendar"}]}
        out.append(json.load(self.req("/chat/completions", body)))

    def interject(self, text):
        return self.req("/chat/interject", {"model": "wisp", "messages": [
            {"role": "user", "content": "check my calendar"}, {"role": "user", "content": text}]})

    def test_a_message_during_the_reply_reaches_the_running_agent_in_order(self):
        out = []
        t = threading.Thread(target=self.chat, args=(out,))
        t.start()
        for _ in range(100):                     # the reply is registered before its agent starts
            if api.Handler.live.replies:
                break
            import time
            time.sleep(0.05)
        self.assertEqual(self.interject("one").status, 202)        # held: the agent has not started yet
        self.pre.set()
        self.assertTrue(self.mid.wait(10))
        self.assertEqual(self.interject("two").status, 202)        # written while it runs
        talk_id = next(iter(api.Handler.live.replies))
        lines = (self.roots / "wisp" / ".tmp" / f"interject-{talk_id}.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(l)["text"] for l in lines], ["one", "two"])
        self.go.set()
        t.join(10)
        msg = out[0]["choices"][0]["message"]
        self.assertEqual(msg["content"], "Both done.")
        self.assertEqual(out[0]["interjections_heard"], 2)          # Telegram puts both before the answer
        self.assertIn("read your new message: one", msg["reasoning_content"])
        self.assertEqual(list((self.roots / "wisp" / ".tmp").glob("interject-*")), [])   # removed with the reply
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.interject("three")                                 # nothing running: the client sends it anew
        self.assertEqual(ctx.exception.code, 409)

    def test_no_reply_running_is_409_and_an_empty_message_is_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.interject("hello?")
        self.assertEqual(ctx.exception.code, 409)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.interject("   ")
        self.assertEqual(ctx.exception.code, 400)

    def test_a_crashed_runs_leftover_file_is_not_read_by_the_next_reply(self):
        self.pre.set()
        self.go.set()
        body = {"model": "wisp", "messages": [{"role": "user", "content": "check my calendar"}]}
        talk_id = api.Handler.conversations.talk_id("wisp", body["messages"])
        stale = self.roots / "wisp" / ".tmp" / f"interject-{talk_id}.jsonl"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text(json.dumps({"text": "from a reply that crashed"}) + "\n")
        json.load(self.req("/chat/completions", body))
        self.assertEqual(self.seen_file, [])


class LongReplyTest(unittest.TestCase):
    """B12 and B19 (review 2026-10-24): the idle write-up counted from the request alone, and two requests in one talk
    deleted each other's interjections."""

    MESSAGES = [{"role": "user", "content": "run the long job"}]

    def setUp(self):
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp(prefix="shaft-api-long-")).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "wisp" / ".tmp").mkdir(parents=True)
        self.recovered = []
        for p in (mock.patch.object(api, "TALKS", tmp / "api_talks.json"),
                  mock.patch.object(api, "instance_names", return_value=["wisp"]),
                  mock.patch.object(api, "instance_root", lambda n: tmp / n),
                  mock.patch.object(api, "spawn_recover", self.recovered.append),
                  mock.patch.object(api, "log", lambda *_: None)):
            p.start()
            self.addCleanup(p.stop)
        self.file = tmp / "wisp" / ".tmp"
        self.conversations, self.live = api.Conversations(), api.Live()

    def talk(self) -> dict:
        return next(iter(self.conversations.talks.values()))

    def test_a_reply_longer_than_the_idle_time_is_not_written_up_under_it(self):
        talk_id = self.conversations.talk_id("wisp", self.MESSAGES)
        entry = self.live.begin("wisp", talk_id)
        self.talk()["last"] -= api.IDLE_MINUTES * 60 + 5             # the request came in longer ago than that
        self.conversations.write_up_idle(self.live.running)
        self.assertFalse(self.talk()["written"], "written up while its reply was still running")
        self.conversations.replied(talk_id)                         # the reply ends now (work()'s finally)
        self.live.end(entry)
        self.conversations.write_up_idle(self.live.running)
        self.assertFalse(self.talk()["written"], "the quiet time must start when the reply ended")
        self.assertEqual(self.recovered, [])
        self.talk()["ended"] -= api.IDLE_MINUTES * 60 + 5            # then quiet for SHAFT_IDLE_MINUTES: written up
        self.conversations.write_up_idle(self.live.running)
        self.assertTrue(self.talk()["written"])
        self.assertEqual(self.recovered, ["wisp"])

    def lines(self, talk_id: str) -> list[str]:
        f = self.file / f"interject-{talk_id}.jsonl"
        return [json.loads(l)["text"] for l in f.read_text().splitlines()] if f.exists() else []

    def test_overlapping_requests_in_one_talk_keep_each_others_messages(self):
        talk_id = self.conversations.talk_id("wisp", self.MESSAGES)
        first = self.live.begin("wisp", talk_id)
        self.live.started(first)
        self.assertTrue(self.live.interject(talk_id, "one"))
        second = self.live.begin("wisp", talk_id)                   # waits for the instance while the first replies
        self.assertEqual(self.lines(talk_id), ["one"], "the second request deleted them")
        self.assertTrue(self.live.interject(talk_id, "two"))         # the reply running now hears it
        self.assertEqual(self.lines(talk_id), ["one", "two"])
        self.live.started(second)          # the run lock passed on: the first's agent is gone, its client resends
        self.assertTrue(self.live.interject(talk_id, "three"))
        self.live.end(first)                                        # its request ends after the second started
        self.assertEqual(self.lines(talk_id), ["three"], "the first request's end deleted them")
        self.live.end(second)
        self.assertEqual(self.lines(talk_id), [])

    def test_a_cancelled_newer_request_leaves_the_running_reply_registered(self):
        """Codex on e77d5e5: A replies; B, a retry in the same talk, waits and its client hangs up. end(B) removed the
        registration (B was the newest) and the file while A still ran: running() was empty, the janitor could
        close A's conversation, and A's interjections were gone."""
        talk_id = self.conversations.talk_id("wisp", self.MESSAGES)
        first = self.live.begin("wisp", talk_id)
        self.live.started(first)
        self.assertTrue(self.live.interject(talk_id, "one"))
        second = self.live.begin("wisp", talk_id)
        self.live.end(second)                                       # cancelled while it waited
        self.assertEqual(self.live.running(), {talk_id})
        self.assertEqual(self.lines(talk_id), ["one"])
        self.assertTrue(self.live.interject(talk_id, "two"))
        self.assertEqual(self.lines(talk_id), ["one", "two"])
        self.talk()["last"] -= api.IDLE_MINUTES * 60 + 5
        self.conversations.write_up_idle(self.live.running)
        self.assertFalse(self.talk()["written"], "written up under the reply still running")
        self.live.end(first)
        self.assertEqual((self.live.running(), self.lines(talk_id)), (set(), []))

    def test_messages_sent_before_any_agent_starts_reach_the_one_that_does(self):
        talk_id = self.conversations.talk_id("wisp", self.MESSAGES)
        first, second = self.live.begin("wisp", talk_id), self.live.begin("wisp", talk_id)
        self.assertTrue(self.live.interject(talk_id, "x"))
        self.live.end(first)                                        # cancelled before it started: "x" is not lost
        self.assertTrue(self.live.interject(talk_id, "y"))
        self.live.started(second)
        self.assertEqual(self.lines(talk_id), ["x", "y"])
        self.live.end(second)
        older, newer = self.live.begin("wisp", talk_id), self.live.begin("wisp", talk_id)   # twins, equal as dicts
        self.live.end(newer)                                        # the newer one cancelled, not the older
        self.live.started(older)
        self.live.end(older)
        self.assertEqual(self.live.running(), set(), "the older request was the one removed")


INBOX_KEY = "sk-shaft-inbox-test"


class InboxDoorbellTest(unittest.TestCase):
    """POST /v1/inbox/<instance> (wisp's "doorbell", the operator 2026-10-13): anything that can POST on the tailnet
    drops a message in an instance's inbox, marked as outside content, rate-limited, optionally waking it."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from supervisor import autonomy, messages
        self.project = Path(tempfile.mkdtemp(prefix="shaft-inbox-")).resolve()
        self.addCleanup(shutil.rmtree, self.project, True)
        self.sup = self.project / ".supervisor"
        self.sup.mkdir()
        for n in ("shaft", "wisp"):
            (self.project / "instances" / n / "inbox").mkdir(parents=True)
        self.wakes = []
        env = {"SHAFT_API_KEY": KEY, "SHAFT_API_LOGINS": ME, "SHAFT_INBOX_KEY": INBOX_KEY}
        patches = [mock.patch.object(api, "secrets_env", return_value=env),
                   mock.patch.object(api, "instance_names", return_value=["shaft", "wisp"]),
                   mock.patch.object(api, "SUP_DIR", self.sup),
                   mock.patch.object(messages, "SUP_DIR", self.sup),
                   mock.patch.object(messages, "INSTANCES", self.project / "instances"),
                   mock.patch.object(messages, "instance_root", lambda n: self.project / "instances" / n),
                   mock.patch.object(messages, "log", lambda *_: None),
                   mock.patch.object(api, "log", lambda *_: None),
                   mock.patch.object(autonomy, "start_wake", self._wake),
                   mock.patch.dict("os.environ", {"SHAFT_API_LOGINS": ""})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        messages._cache.update(key=None, rows=[])
        api.Handler.conversations = api.Conversations()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.busy = ""

    def _wake(self, name):
        if self.busy:
            raise RuntimeError(f"{name} is already awake ({self.busy})")
        self.wakes.append(name)
        return f"started a cycle for {name}"

    def post(self, name, body, key=INBOX_KEY, headers=None, raw=False):
        h = {"Content-Type": "text/plain" if raw else "application/json", **(headers or {})}
        if key:
            h["Authorization"] = f"Bearer {key}"
        data = body.encode() if raw else json.dumps(body).encode()
        return json.load(urllib.request.urlopen(urllib.request.Request(f"{self.base}/inbox/{name}", data=data,
                                                                       headers=h), timeout=10))

    def inbox(self, name="wisp"):
        return [p.read_text() for p in sorted((self.project / "instances" / name / "inbox").glob("*.md"))]

    def test_the_inbox_key_drops_a_marked_message_and_nothing_else(self):
        r = self.post("wisp", {"text": "CI on main is red", "source": "ci"})
        self.assertEqual((r["instance"], r["source"]), ("wisp", "ci"))
        (msg,) = self.inbox()
        self.assertIn("From: ci (outside SHAFT", msg)
        self.assertIn("Trust: outside content", msg)
        self.assertIn("CI on main is red", msg)
        from supervisor import messages
        self.assertEqual([(m["from"], m["to"], m["kind"]) for m in messages.history()], [("ci", "wisp", "external")])
        # the inbox key cannot chat with or list the instances
        for path, body in (("/models", None), ("/chat/completions", {"model": "wisp", "messages": [
                {"role": "user", "content": "x"}]})):
            r = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body else None,
                                       headers={"Authorization": f"Bearer {INBOX_KEY}", "Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(r, timeout=10)
            self.assertEqual(ctx.exception.code, 401)

    def test_no_key_or_a_wrong_one_writes_nothing(self):
        for key in (None, "wrong", KEY):            # the chat key needs an allowed tailnet login as well
            with self.subTest(key=key):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self.post("wisp", {"text": "hi"}, key=key)
                self.assertIn(ctx.exception.code, (401, 403))
        self.assertEqual(self.inbox(), [])
        r = self.post("wisp", {"text": "from me"}, key=KEY, headers={"Tailscale-User-Login": ME})
        self.assertEqual(r["source"], "outside")

    def test_any_body_is_kept_and_github_names_itself(self):
        self.post("wisp", {"action": "opened", "issue": {"title": "Crash on start"}},
                  headers={"X-GitHub-Event": "issues"})
        self.post("wisp", "plain text from a shortcut", raw=True, headers={"X-Shaft-Source": "phone"})
        a, b = self.inbox()
        self.assertIn("From: github:issues", a)
        self.assertIn('"title": "Crash on start"', a)
        self.assertIn("From: phone", b)

    def test_bad_requests(self):
        for name, body, code in (("nobody", {"text": "x"}, 404), ("wisp", {"text": "  "}, 400),
                                 ("wisp", {"text": "x", "source": "../../etc"}, 400)):
            with self.subTest(name=name, body=body):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self.post(name, body)
                self.assertEqual(ctx.exception.code, code)
        self.assertEqual(self.inbox(), [])

    def test_a_long_message_is_cut(self):
        from supervisor import messages
        self.post("wisp", {"text": "x" * (messages.EXTERNAL_MAX_CHARS + 500)})
        self.assertIn(f"[… cut at {messages.EXTERNAL_MAX_CHARS} characters]", self.inbox()[0])

    def test_wake_now_if_idle_and_within_the_hourly_limit(self):
        self.assertEqual(self.post("wisp", {"text": "a"})["wake"][:15], "not asked to wa")
        self.assertEqual(self.post("wisp", {"text": "b", "wake": True})["wake"], "started a cycle for wisp")
        self.busy = "live since 21:00"
        self.assertIn("already awake", self.post("wisp", {"text": "c", "wake": True})["wake"])
        self.busy = ""
        with mock.patch.object(api, "INBOX_WAKES_PER_HOUR", 2):
            self.assertEqual(self.post("wisp", {"text": "d"}, headers={"X-Shaft-Wake": "1"})["wake"],
                             "started a cycle for wisp")
            self.assertIn("2 doorbell wakes in the last hour", self.post("wisp", {"text": "e", "wake": True})["wake"])
        self.assertEqual(self.wakes, ["wisp", "wisp"])
        self.assertEqual(len(self.inbox()), 5)                  # every message delivered, woken or not

    def test_messages_per_hour_are_limited(self):
        with mock.patch.object(api, "INBOX_PER_HOUR", 2):
            self.post("wisp", {"text": "1"})
            self.post("wisp", {"text": "2"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.post("wisp", {"text": "3"})
            self.assertEqual(ctx.exception.code, 429)
            self.post("shaft", {"text": "other instance, own limit"})
        self.assertEqual(len(self.inbox()), 2)

    def test_inbox_key_command_creates_the_key_once(self):
        """Also the bug where the old api._set_secret used SUP_DIR without importing it (NameError on a first `api on`)."""
        env = {}
        with mock.patch.object(api, "secrets_env", lambda: env), mock.patch.object(api, "url", return_value="u/v1"), \
                mock.patch.object(core, "PROJECT", self.project), mock.patch.object(core, "SUP_DIR", self.sup), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out, mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(api.command("inbox-key"), 0)
        key = out.getvalue().strip()
        self.assertTrue(key.startswith("sk-shaft-inbox-"))
        self.assertIn(f"SHAFT_INBOX_KEY={key}", (self.project / ".env").read_text())
        self.assertEqual(oct((self.project / ".env").stat().st_mode & 0o777), "0o600")




class ConversationIdTest(unittest.TestCase):
    """X-Shaft-Conversation and /v1/chat/end: a client that names its conversations never has two
    merged because they opened the same way, and can close one now."""
    setUp = ApiTest.setUp                                        # its server, not its tests

    def post(self, path, body, cid=None):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}", "Tailscale-User-Login": ME}
        if cid:
            headers["X-Shaft-Conversation"] = cid
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def chat(self, cid=None, text="hi"):
        status, _ = self.post("/chat/completions", {"model": "wisp", "messages": [{"role": "user", "content": text}]},
                              cid)
        self.assertEqual(status, 200)
        return fake_run_agent.request["talk_id"]

    def test_two_named_chats_that_open_alike_are_two_conversations(self):
        a, b = self.chat("web-a"), self.chat("web-b")
        self.assertNotEqual(a, b)
        self.assertEqual(self.chat("web-a"), a)                 # the same name: the same conversation
        self.assertNotIn(self.chat(None), (a, b))                # unnamed: keyed by its first message, as before

    def test_end_closes_that_conversation_and_writes_it_up(self):
        a, b = self.chat("web-a"), self.chat("web-b")
        with mock.patch.object(api, "spawn_recover") as recover:
            status, body = self.post("/chat/end", {"model": "wisp"}, "web-a")
        self.assertEqual((status, body["ended"]), (202, a))
        recover.assert_called_once_with("wisp")
        self.assertNotEqual(self.chat("web-a"), a)               # its next message starts a new conversation
        self.assertEqual(self.chat("web-b"), b)                  # the other is untouched
        with mock.patch.object(api, "spawn_recover"):
            self.assertEqual(self.post("/chat/end", {"model": "wisp"}, "nobody")[0], 404)

    def test_end_is_refused_while_it_replies(self):
        a = self.chat("web-a")
        api.Handler.live.replies[a] = {"model": "wisp", "talk_id": a, "held": [], "started": True}
        self.addCleanup(api.Handler.live.replies.pop, a, None)
        with mock.patch.object(api, "spawn_recover") as recover:
            status, body = self.post("/chat/end", {"model": "wisp"}, "web-a")
        self.assertEqual(status, 409)
        self.assertIn("still replying", body["error"]["message"])
        recover.assert_not_called()

    def test_a_malformed_name_is_refused(self):
        status, _ = self.post("/chat/completions", {"model": "wisp", "messages": [{"role": "user", "content": "x"}]},
                              "../../etc")
        self.assertEqual(status, 400)


class StreamHeardTest(unittest.TestCase):
    setUp = ApiTest.setUp

    def test_the_last_stream_chunk_says_how_many_interjections_were_heard(self):
        body = {"model": "wisp", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
        r = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}",
                                            "Tailscale-User-Login": ME})
        with urllib.request.urlopen(r, timeout=10) as resp:
            chunks = [json.loads(l[6:]) for l in resp.read().decode().splitlines()
                      if l.startswith("data: {")]
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(chunks[-1]["interjections_heard"], 0)


class TailscaleLookupTest(unittest.TestCase):
    def test_issue_39_tailscale_in_home_applications(self):
        home_apps = Path("/Users/example/Applications")
        exe = home_apps / "Tailscale.app/Contents/MacOS/Tailscale"
        status = [str(exe), "status", "--json"]
        with mock.patch("shutil.which", return_value=None), \
                mock.patch.object(codexcli, "APP_FOLDERS", (Path("/Applications"), home_apps)), \
                mock.patch.object(Path, "is_file", autospec=True, side_effect=lambda path: path == exe), \
                mock.patch.object(api.os, "access", return_value=True), \
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(status, 0)) as run:
            self.assertEqual(api._tailscale("status", "--json").returncode, 0)
        run.assert_called_once_with(status, capture_output=True, text=True)


class OutsideTheGuiSessionTest(unittest.TestCase):
    """The Mac app's Tailscale CLI exits 0 and prints this on stdout outside the GUI session, where launchd jobs run."""
    REFUSED = ("The Tailscale GUI failed to start: The operation couldn’t be completed. "
               "(Tailscale.CLIError error 3.)\n")
    STATUS = json.dumps({"Self": {"DNSName": "mac.example.ts.net."}})

    def answers(self, *a):
        return subprocess.CompletedProcess(a, 0, stdout=self.REFUSED, stderr="")

    def test_api_on_outside_the_gui_session_does_not_crash_after_restarting_20261105(self):
        """The app's Restart API restarted it, then `url()` died parsing this message: a working restart read as failed."""
        out = io.StringIO()
        with mock.patch.object(api, "_tailscale", side_effect=self.answers), \
                mock.patch.object(api, "secrets_env", return_value={
                    "SHAFT_API_KEY": "k", "SHAFT_INBOX_KEY": "i", "SHAFT_API_LOGINS": "me"}), \
                mock.patch("supervisor.autonomy.service", return_value=0) as service, \
                mock.patch("supervisor.autonomy.running", return_value=True), \
                mock.patch.object(api, "log") as logged, contextlib.redirect_stdout(out):
            self.assertEqual(api.command("on"), 0)
        service.assert_called_once_with("api", "on")
        said = " ".join(str(c.args[0]) for c in logged.call_args_list)
        self.assertNotIn("api exposed", said)
        self.assertIn("left as it was", said)
        self.assertIn("API restarted", out.getvalue())

    def test_a_first_start_outside_the_gui_session_is_not_reported_as_exposed(self):
        err = io.StringIO()
        with mock.patch.object(api, "_tailscale", side_effect=self.answers), \
                mock.patch.object(api, "secrets_env", return_value={
                    "SHAFT_API_KEY": "k", "SHAFT_INBOX_KEY": "i", "SHAFT_API_LOGINS": "me"}), \
                mock.patch("supervisor.autonomy.running", return_value=False), \
                mock.patch("supervisor.autonomy.service", return_value=0) as service, \
                mock.patch.object(api, "log") as logged, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(api.command("on"), 1)
        service.assert_called_once_with("api", "on")
        self.assertIn("API started but is not exposed on the tailnet", err.getvalue())
        self.assertIn("CLI refuses to run outside the GUI session", err.getvalue())
        self.assertIn("shaft api on", err.getvalue())
        self.assertIn("terminal of the logged-in session", err.getvalue())
        logged.assert_called_once_with(err.getvalue().strip())

    def test_url_with_tailscales_refusal_says_so(self):
        with mock.patch.object(api, "_tailscale", side_effect=self.answers):
            self.assertEqual(api.url(), "(the tailnet address is not available from this session)")

    def test_a_normal_status_still_gives_the_address_and_exposes_it(self):
        def answers(*a):
            return subprocess.CompletedProcess(a, 0, stdout=self.STATUS if "status" in a else "", stderr="")
        with mock.patch.object(api, "_tailscale", side_effect=answers), \
                mock.patch.object(api, "secrets_env", return_value={
                    "SHAFT_API_KEY": "k", "SHAFT_INBOX_KEY": "i", "SHAFT_API_LOGINS": "me"}), \
                mock.patch("supervisor.autonomy.service", return_value=0), \
                mock.patch("supervisor.autonomy.running", return_value=False), \
                mock.patch.object(api, "allowed_logins", return_value={"me"}), \
                mock.patch.object(api, "log") as logged, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(api.command("on"), 0)
            self.assertEqual(api.url(), f"https://mac.example.ts.net:{api.HTTPS_PORT}/v1")
        self.assertIn("api exposed", " ".join(str(c.args[0]) for c in logged.call_args_list))

    def test_garbage_that_is_not_the_refusal_is_not_swallowed(self):
        def answers(*a):
            return subprocess.CompletedProcess(a, 0, stdout="not json", stderr="")
        with mock.patch.object(api, "_tailscale", side_effect=answers), self.assertRaises(ValueError):
            api.url()


if __name__ == "__main__":
    unittest.main()

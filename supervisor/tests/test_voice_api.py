"""Lane L2: a spoken turn through the API — the flag reaches the instance, the stream gains its own
events on voice requests only, and a judge reading a spoken turn is told it is transcribed speech."""
from __future__ import annotations

import json
import tempfile
import unittest
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import api, judge, metrics
from supervisor.tests import test_api as base   # the module, not its classes: their tests must not run twice

# A reply that narrates, checks the weather with a tool, and answers.
WEATHER = [{"type": "ready", "name": "wisp"}, {"type": "status", "phase": "waiting for the model", "detail": ""},
           {"type": "content", "text": "Let me check "}, {"type": "content", "text": "the weather."},
           {"type": "tool_start", "name": "get_weather", "args": '{"city": "Rome"}'},
           {"type": "tool_end", "name": "get_weather", "ok": True, "brief": "sunny"},
           {"type": "status", "phase": "waiting for the model", "detail": ""},
           {"type": "content", "text": "It is "}, {"type": "content", "text": "sunny."},
           {"type": "turn_end", "steps": 2, "ended_by": "answer"}]

# The typed stream of WEATHER as the API wrote it before voice existed (captured on main, 2026-11-09): delta,
# finish_reason, top-level extras.
TYPED = [[{"role": "assistant", "content": ""}, None, {}],
         [{"reasoning_content": "waiting for the model\n"}, None, {}],
         [{"reasoning_content": "Let me check the weather.\n"}, None, {}],
         [{"reasoning_content": "⚙ get_weather {\"city\": \"Rome\"}\n"}, None, {}],
         [{"reasoning_content": "✓ get_weather\n"}, None, {}],
         [{"reasoning_content": "waiting for the model\n"}, None, {}],
         [{"content": "It is sunny."}, None, {}],
         [{}, "stop", {"interjections_heard": 0}],
         "[DONE]"]


def untimed(stream: list) -> list:
    """The web chat's stream without the reply's time breakdown (api.Timing) its last chunk carries, which must be
    there: its numbers are this run's own."""
    last = stream[-2][2]
    assert isinstance(last.pop("timing", None), dict), "the web chat's last chunk carries no timing"
    return stream


def event(**e):
    return [{}, None, {"shaft_event": e}]


STARTED = event(type="status", phase="started", detail="")
SAID = event(type="said", text="Let me check the weather.")      # the working line, whole, after its activity lines
TYPED_STATUS = [TYPED[0], STARTED, TYPED[1], event(type="status", phase="waiting for the model", detail=""),
                TYPED[2], TYPED[3], SAID, *TYPED[4:6], event(type="status", phase="waiting for the model", detail=""), *TYPED[6:]]

# ... with the text as it is written (SHAFT_LIVE_TEXT), before anyone knows whether it is a working line
TYPED_LIVE = [*TYPED_STATUS[:4], event(type="writing", text="Let me check "), event(type="writing", text="the weather."),
              event(type="writing", text="", again=True), *TYPED_STATUS[4:10], event(type="writing", text="It is "), event(type="writing", text="sunny."),
              *TYPED_STATUS[10:]]

VOICE = [TYPED[0], STARTED, TYPED[1], event(type="status", phase="waiting for the model", detail=""),
         event(type="draft", text="Let me check "), event(type="draft", text="the weather."),
         event(type="step_end", answer=False),
         TYPED[2], TYPED[3], SAID, event(type="tool_start", name="get_weather"),
         TYPED[4], event(type="tool_end", name="get_weather", ok=True),
         TYPED[5], event(type="status", phase="waiting for the model", detail=""),
         event(type="draft", text="It is "), event(type="draft", text="sunny."),
         event(type="step_end", answer=True),
         TYPED[6], TYPED[7], TYPED[8]]


class InterruptedWarmReplyTest(unittest.TestCase):
    def test_warm_death_after_narration_is_not_an_answer(self):
        """Bug guarded (2026-12-22): a warm agent killed after narration left a successful empty reply."""
        chunks = base.failed_turn(WEATHER[:6], channel="web", warm=True)
        self.assertEqual(chunks[-1]["reply_error"], {
            "message": "wisp stopped without answering (exit -15): terminated", "tools_ran": True,
            "kind": "interrupted"})

    def test_warm_death_during_answer_keeps_spoken_content_clean(self):
        """Bug guarded (2026-12-22): a warm agent's partial spoken answer lacked an interruption notice."""
        chunks = base.failed_turn([{"type": "content", "text": "Half"}], warm=True)
        self.assertEqual(chunks[-1]["reply_error"]["kind"], "interrupted")
        self.assertIs(chunks[-1]["reply_error"]["tools_ran"], False)
        self.assertEqual("".join(c["choices"][0]["delta"].get("content", "") for c in chunks), "Half")


class VoiceApiTest(unittest.TestCase):
    setUp = base.ApiTest.setUp
    req = base.ApiTest.req

    def chat(self, events=WEATHER, channel="", **extra):
        body = {"model": "wisp", "stream": True, "messages": [{"role": "user", "content": "weather in Rome?"}], **extra}
        real = urllib.request.Request

        def request(*a, headers=None, **k):   # the web UI names its channel; every other client does not
            return real(*a, headers={**(headers or {}), **({"X-Shaft-Channel": channel} if channel else {})}, **k)
        with mock.patch.object(base, "EVENTS", events), mock.patch("urllib.request.Request", request):
            with self.req("/chat/completions", body) as response:
                raw = response.read().decode()
        out = []
        for block in raw.split("\n\n"):
            if block.startswith("data: {"):
                chunk = json.loads(block[6:])
                choice = chunk.pop("choices")[0]
                for k in ("id", "object", "created", "model"):
                    chunk.pop(k)
                out.append([choice["delta"], choice["finish_reason"], chunk])
            elif block.startswith("data: "):
                out.append(block[6:])
        return out

    def test_a_voice_request_tells_the_talk_process_and_a_typed_one_does_not(self):
        """Bug guarded: the app's voice flag stopped at the API, so the instance never knew it was heard aloud (no
        note, no voice effort, no `voice` on its records); or a typed request was marked spoken."""
        self.chat(voice=True)
        self.assertIs(base.fake_run_agent.request["voice"], True)
        for extra in ({}, {"voice": False}, {"voice": "true"}, {"voice": 1}):   # only a JSON true is spoken
            with self.subTest(extra=extra):
                self.chat(**extra)
                self.assertNotIn("voice", base.fake_run_agent.request)

    def test_a_typed_request_streams_exactly_as_before_voice(self):
        """Bug guarded: voice events leaking into typed streams (Telegram, OpenAI clients) or the voice change
        reordering their chunks. The chunk sequence is the one captured before voice existed."""
        for extra in ({}, {"voice": False}, {"voice": "1"}):
            with self.subTest(extra=extra):
                self.assertEqual(self.chat(**extra), TYPED)

    def test_only_the_web_chats_typed_stream_carries_status_events(self):
        """Threads: the web chat learns from status events that its reply waits for another thread and when it starts
        (its document snapshot is taken again then), and from the last chunk where the reply's time went (Timing).
        Other typed clients keep the stream captured before voice."""
        with mock.patch.object(api, "LIVE_TEXT", False):
            web = self.chat(channel="web")
        timing = web[-2][2].pop("timing")
        self.assertEqual(timing["model_calls"], 0)       # WEATHER reports no usage; the breakdown is there all the same
        self.assertEqual([t["name"] for t in timing["tools"]], ["get_weather"])
        self.assertEqual(web, TYPED_STATUS)

    def test_a_working_line_whose_call_was_skipped_is_not_the_answer(self):
        """Bug guarded (review): the agent skips a call it repeats, with no tool_start: the line before it came joined to
        the answer, typed and spoken."""
        usage = {"type": "usage", "prompt_tokens": 1, "completion_tokens": 1, "seconds": 1}
        skipped = [{"type": "ready", "name": "wisp"}, {"type": "content", "text": "I will "}, {"type": "content", "text": "look."},
                   usage, {"type": "content", "text": "It is "}, {"type": "content", "text": "sunny."}, usage,
                   {"type": "turn_end", "steps": 2, "ended_by": "answer"}]
        for extra in ({}, {"channel": "web"}, {"voice": True}):
            with self.subTest(extra=extra):
                got = self.chat(skipped, **extra)
                self.assertEqual("".join(d.get("content", "") for d, *_ in got[:-1]), "It is sunny.")
        web = [e["shaft_event"] for _, _, e in self.chat(skipped, channel="web")[:-1] if "shaft_event" in e]
        self.assertEqual([e for e in web if e["type"] in ("said", "writing")][2:4],
                         [{"type": "writing", "text": "", "again": True}, {"type": "said", "text": "I will look."}])

    def test_the_web_chats_typed_stream_carries_the_text_as_it_is_written(self):
        """Bug guarded: a typed answer was held until its last word, tens of seconds after its first. Only the web chat
        gets the pieces; the answer itself still comes whole, once."""
        self.assertEqual(untimed(self.chat(channel="web")), TYPED_LIVE)
        self.assertEqual(self.chat(channel="telegram")[:1], TYPED[:1])
        self.assertNotIn("writing", json.dumps(self.chat(channel="telegram")))
        self.assertNotIn("writing", json.dumps(self.chat(channel="web", voice=True)))
        got = self.chat(base.ApiTest.CUT_THEN_ASKED_AGAIN, channel="web")
        self.assertEqual([e["shaft_event"]["text"] or "again" for _, _, e in got[:-1]
                          if e.get("shaft_event", {}).get("type") == "writing"],
                         ["Teal is a dark cy", "again", "Teal is ", "blue-green."])
        self.assertEqual("".join(d.get("content", "") for d, *_ in got[:-1]), "Teal is blue-green.")
        self.assertEqual(got[-1], "[DONE]")

    def test_a_typed_turn_where_working_lines_show_is_told_to_say_what_it_will_do(self):
        """Chat working lines: a typed turn from the apps or Telegram is told its narration shows while it works (so
        it says what it is about to check, as in voice); any other client keeps the rule that only the last message
        reaches the operator, and a spoken turn has its own (below). Bug guarded: the instance never told it narrates, so the app showed
        minutes of "replying" with nothing in its own words; or an OpenAI client told lines show that it never shows."""
        def note():
            return [m["content"] for m in base.fake_run_agent.request["messages"] if m["role"] == "system"][-1]
        for channel in ("web", "telegram"):
            with self.subTest(channel=channel):
                self.chat(channel=channel)
                self.assertEqual(note(), api.INTERIM_NOTE)
                self.chat(channel=channel, voice=True)
                self.assertTrue(note().startswith(api.VOICE_STEP_NOTE))
                self.assertEqual("[end talk]" in note(), channel == "web")
        self.chat(channel="web", voice=True, cowork=True)
        self.assertEqual(note(), api.VOICE_STEP_NOTE)
        self.chat()
        self.assertEqual(note(), api.LAST_STEP_NOTE)
        self.assertIn("first write one short, natural sentence", api.INTERIM_NOTE)
        self.assertIn("Only your last message", api.INTERIM_NOTE)

    def test_a_spoken_turn_is_told_its_opening_is_heard_and_not_to_say_it_again(self):
        """#542: a spoken turn was told that text beside a tool call "is never shown" and to put it all in the last
        message again, while the app had read it aloud: he heard "Buongiorno" and the opening twice. With
        LAST_STEP_NOTE back on spoken turns this fails. The chat keeps the last message alone: still the whole answer."""
        for channel in ("web", "telegram", None):
            with self.subTest(channel=channel):
                self.chat(voice=True, **({"channel": channel} if channel else {}))
                notes = [m["content"] for m in base.fake_run_agent.request["messages"] if m["role"] == "system"]
                self.assertEqual(len(notes), 1)
                self.assertTrue(notes[0].startswith(api.VOICE_STEP_NOTE))
                self.assertEqual("[end talk]" in notes[0], channel == "web")
        self.assertNotIn("never shown", api.VOICE_STEP_NOTE)
        for rule in ("do not greet him again", "read alone in the chat", "holds the whole answer", "say plainly that you correct"):
            self.assertIn(rule, api.VOICE_STEP_NOTE)

    def test_telegram_shows_working_lines_as_one_quiet_message_and_removes_it(self):
        """Telegram working lines: each narration line goes to telegram.Interim, which is closed when the reply ends
        (its answer follows as a message of its own). Bug guarded: lines never reaching Telegram, or the message left
        behind beside the answer."""
        made = []

        class Fake:
            def __init__(self, name):
                self.name, self.lines, self.closed = name, [], False
                made.append(self)

            def add(self, line):
                self.lines.append(line)

            def close(self):
                self.closed = True
        from supervisor import telegram
        with mock.patch.object(telegram, "Interim", Fake):
            self.chat(channel="telegram")
            self.assertEqual([(f.name, f.lines, f.closed) for f in made], [("wisp", ["Let me check the weather."], True)])
            made.clear()
            self.chat(channel="web")
            self.chat(channel="telegram", events=[e for e in WEATHER if e["type"] != "content" or "sunny" in e["text"]])
        self.assertEqual(made, [])         # not on the web, nor a reply that said nothing before its tools
        self.assertEqual(self.chat(channel="telegram"), TYPED)

    def test_a_voice_request_streams_drafts_and_step_ends_around_the_typed_stream(self):
        """Bug guarded: the answer held back until the step ended (M0: no model streamed its answer to the app), or
        narration before a tool call passed off as the answer. Drafts arrive as written, `step_end{answer:false}`
        closes the narration before the tool starts, and `content` is what a typed request gets."""
        got = self.chat(voice=True)
        self.assertEqual(got, VOICE)
        self.assertEqual([c for c in got if not (isinstance(c, list) and "shaft_event" in c[2])], TYPED)
        kinds = [c[2]["shaft_event"]["type"] if isinstance(c, list) and "shaft_event" in c[2] else
                 "content" if isinstance(c, list) and c[0].get("content") else None for c in got]
        self.assertLess(kinds.index("draft"), kinds.index("step_end"))
        narration_end = kinds.index("step_end")
        self.assertIs(got[narration_end][2]["shaft_event"]["answer"], False)
        self.assertLess(narration_end, kinds.index("tool_start"))
        self.assertLess(max(i for i, k in enumerate(kinds) if k == "draft"), kinds.index("content"))
        for c in got:
            if isinstance(c, list) and "shaft_event" in c[2]:
                self.assertEqual((c[0], c[1]), ({}, None), "an event chunk must carry nothing an OpenAI client shows")

    def test_a_voice_reply_cut_short_still_closes_its_drafts(self):
        """Bug guarded: a voice reply that ended without turn_end (interrupted) left its drafts open: the app could not
        tell whether what it spoke was the answer. The text so far is the content, as for a typed reply."""
        cut = [e for e in WEATHER if e["type"] != "turn_end"]
        got = self.chat(cut, voice=True)
        self.assertEqual(got[-4:-2], [event(type="step_end", answer=True), [{"content": "It is sunny."}, None, {}]])
        self.assertEqual(got[-2][2]["reply_error"], {"message": "wisp stopped without answering (exit 0)",
                                                     "tools_ran": True, "kind": "interrupted"})

    def test_a_spoken_reply_that_stops_before_answering_says_so_aloud(self):
        """Bug guarded: the app says drafts, and not the answer after them: the operator heard "I will look again" and
        never that the reply had stopped."""
        for said in ([], [{"type": "content", "text": "I will look again."}]):
            for ended_by in ("repeating", "steps"):
                with self.subTest(said=bool(said), ended_by=ended_by):
                    words = base.api.no_answer({"ended_by": ended_by})
                    got = self.chat([*WEATHER[:6], *said, {"type": "turn_end", "steps": 4, "ended_by": ended_by}], voice=True)
                    at = got.index(event(type="draft", text=words))
                    self.assertEqual(got[at + 1:at + 3], [event(type="step_end", answer=True), [{"content": words}, None, {}]])
                    self.assertEqual(got.count(event(type="step_end", answer=True)), 1)

    def test_drafts_of_a_call_cut_off_and_asked_again_are_closed_as_not_the_answer(self):
        """Bug guarded: the drafts of a model call cut off at max_tokens (discarded by llm._answer) left open, so the
        app took them for the start of the answer the second call then wrote again."""
        got = self.chat(base.ApiTest.CUT_THEN_ASKED_AGAIN, voice=True)
        self.assertEqual(got[2:8], [event(type="draft", text="Teal is a dark cy"), event(type="step_end", answer=False),
                                    [{"reasoning_content": "reply cut off at 16384 tokens — asking again with 32768\n"},
                                     None, {}],
                                    event(type="draft", text="Teal is "), event(type="draft", text="blue-green."),
                                    event(type="step_end", answer=True)])
        self.assertEqual(got[8], [{"content": "Teal is blue-green."}, None, {}])

    def test_a_spoken_interjection_is_marked_for_the_agent_and_the_reply_scoring(self):
        """Bug guarded: a spoken interjection recorded as typed (C1.3), so its talk episode and the reply-prediction
        judge treated recognition errors as the operator's words."""
        talk_id = api.Handler.conversations.talk_id("wisp", [{"role": "user", "content": "weather?"}])
        entry = api.Handler.live.begin("wisp", talk_id)
        api.Handler.live.interject(talk_id, "held, spoken", True)          # before the agent starts: held
        api.Handler.live.started(entry)
        api.Handler.live.interject(talk_id, "typed", False)
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {base.KEY}",
                   "Tailscale-User-Login": base.ME}
        body = {"model": "wisp", "voice": True, "messages": [{"role": "user", "content": "weather?"},
                                                              {"role": "user", "content": "and tomorrow"}]}
        with urllib.request.urlopen(urllib.request.Request(self.base + "/chat/interject",
                                                           data=json.dumps(body).encode(), headers=headers),
                                    timeout=10) as response:
            self.assertEqual(json.load(response)["talk_id"], talk_id)
        lines = [json.loads(l) for l in (self.roots / "wisp" / ".tmp" / f"interject-{talk_id}.jsonl")
                 .read_text().splitlines()]
        self.assertEqual(lines, [{"text": "held, spoken", "voice": True}, {"text": "typed"},
                                 {"text": "and tomorrow", "voice": True}])
        api.Handler.live.end(entry)

    def test_manner_travels_on_voice_completions_and_interject_only(self):
        """body['manner'] reaches the agent's request and Live.interject line on voice turns, leaves message text
        untouched, is ignored without voice, and rejects non-strings or >4000 chars with 400."""
        import urllib.error
        note = "- «va bene»: after a pause of 1.2 s; the pitch rises at the end (+4.1 semitones)"
        self.chat(voice=True, manner=note)
        self.assertEqual(base.fake_run_agent.request["manner"], note)
        self.assertEqual(base.fake_run_agent.request["messages"][-1]["content"], "weather in Rome?")

        # Ignored without voice=True.
        self.chat(manner=note)
        self.assertNotIn("manner", base.fake_run_agent.request)
        self.chat(voice=False, manner=note)
        self.assertNotIn("manner", base.fake_run_agent.request)

        # Bad types or >4000 characters return 400 on both completions and interject.
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {base.KEY}",
                   "Tailscale-User-Login": base.ME}
        for route in ("/chat/completions", "/chat/interject"):
            for bad in (123, True, ["a"], {"a": 1}, None, "x" * 4001):
                with self.subTest(route=route, bad=type(bad).__name__):
                    body = {"model": "wisp", "voice": True, "manner": bad,
                            "messages": [{"role": "user", "content": "hi"}]}
                    req = urllib.request.Request(self.base + route, data=json.dumps(body).encode(), headers=headers)
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(req, timeout=10)
                    self.assertEqual(ctx.exception.code, 400)

        # Interject: held and live carry manner when voice=True, omit when not voice; text stays untouched.
        talk_id = api.Handler.conversations.talk_id("wisp", [{"role": "user", "content": "hi"}])
        entry = api.Handler.live.begin("wisp", talk_id)
        api.Handler.live.interject(talk_id, "held spoken", True, note)
        api.Handler.live.interject(talk_id, "held typed", False, note)
        api.Handler.live.started(entry)
        for extra in ({"voice": True, "manner": note}, {"voice": False, "manner": note}):
            body = {"model": "wisp", "messages": [{"role": "user", "content": "hi"},
                                                  {"role": "user", "content": "add this"}], **extra}
            req = urllib.request.Request(self.base + "/chat/interject", data=json.dumps(body).encode(), headers=headers)
            with urllib.request.urlopen(req, timeout=10) as response:
                self.assertEqual(response.status, 202)
        lines = [json.loads(l) for l in (self.roots / "wisp" / ".tmp" / f"interject-{talk_id}.jsonl")
                 .read_text().splitlines()]
        self.assertEqual(lines, [
            {"text": "held spoken", "voice": True, "manner": note},
            {"text": "held typed"},
            {"text": "add this", "voice": True, "manner": note},
            {"text": "add this"},
        ])
        api.Handler.live.end(entry)

        # _get_ready_again does not copy the previous turn's manner into the warm request.
        req_dict = api.Handler._request([{"role": "user", "content": "hi"}], "t-1", "app", voice=True, manner=note)
        self.assertEqual(req_dict["manner"], note)
        seen_warm = []

        class FakeSession:
            def reply(self, req, on_event, cancelled=None):
                seen_warm.append(req)
                return None

        handler = api.Handler.__new__(api.Handler)
        handler.holds = mock.Mock(holds=mock.Mock(return_value=True))
        with mock.patch.object(api.Handler, "voice", mock.Mock(get=mock.Mock(return_value=FakeSession()))):
            handler._get_ready_again("wisp", "t-1", {**req_dict, "answer": "ok"})
        self.assertEqual(len(seen_warm), 1)
        self.assertNotIn("manner", seen_warm[0])


class SpokenTurnJudgeTest(unittest.TestCase):
    """Bug guarded: a judge read transcribed speech as the operator's exact words ("music" for "mutex", M0)."""

    def test_the_origin_judge_is_told_a_spoken_turn_is_transcribed(self):
        at = datetime(2026, 11, 9, 12, 0)
        turns = [{"kind": "talk", "role": "user", "ts": (at - timedelta(hours=1)).isoformat(), "content": "fix the music",
                  "voice": True},
                 {"kind": "talk", "role": "user", "ts": (at - timedelta(minutes=30)).isoformat(), "content": "typed"}]
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        days = base / "instances/wisp/memory/episodes"
        days.mkdir(parents=True)
        (days / "2026-11-09.jsonl").write_text("".join(json.dumps(t) + "\n" for t in turns))
        with mock.patch.object(metrics, "INSTANCES", base / "instances"), mock.patch.object(metrics, "SUP_DIR", base / "sup"):
            for read in ("the day itself", "its index"):     # the index must keep that the turn was spoken
                with self.subTest(read=read), mock.patch.object(metrics, "_parse_episode_file",
                                                                wraps=metrics._parse_episode_file) as parse:
                    text = metrics._provenance_evidence("wisp", {"ts": at.isoformat()})
                    self.assertEqual(parse.call_count, read == "the day itself")
                    lines = [l for l in text.splitlines() if l.startswith("- ")]
                    self.assertEqual(len(lines), 2)
                    self.assertIn(f"operator ({judge.SPOKEN}): fix the music", lines[0])
                    self.assertIn("operator: typed", lines[1])
        self.assertIn("recognition errors", judge.SPOKEN)


if __name__ == "__main__":
    unittest.main()


class CoworkIdleTest(unittest.TestCase):
    def test_a_cowork_session_stays_up_longer_than_a_voice_one(self):
        """Co-work requests come minutes apart: with the voice limit (300 s) almost every one started cold (~6 s)."""
        import time
        from supervisor import api
        from supervisor.runner import Warm
        sessions = api.VoiceSessions()
        s = Warm.__new__(Warm)
        s.name, s.talk_id, s.closed, s.started, s.idle_s = "wisp", "t", False, 0, None
        s.broker, s.typed = None, False
        s.last = time.monotonic() - api.VOICE_SESSION_IDLE_S - 10
        with mock.patch.object(api, "paused", return_value=False):
            self.assertIn("no turn for", sessions.why_end(s, {"wisp"}))
            s.idle_s = api.COWORK_SESSION_IDLE_S
            self.assertIsNone(sessions.why_end(s, {"wisp"}))
        self.assertGreater(api.COWORK_SESSION_IDLE_S, api.VOICE_SESSION_IDLE_S)

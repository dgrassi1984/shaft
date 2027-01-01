"""Lane L6, the instance's side of the warm voice session (§7): `answer --loop` answers each request of
one conversation in one process, keeps one system prompt for all of them (so the supervisor's Codex channel keeps one
model session), and brings what changed between turns with each message instead."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import commitments, config, projects, surprises, talk   # noqa: E402
from shaft.llm import Client, Reply     # noqa: E402
from shaft.state import State    # noqa: E402

from supervisor.tests import test_codexcli as codex_fixtures   # noqa: E402
from supervisor.tests.fakellm import FakeLLM                   # noqa: E402

TEMPLATE = Path(__file__).resolve().parents[2] / "template"
ASKED = [{"role": "user", "content": "Weather in Rome?"}]
KEPT = {"shaft_session": "kept"}      # what a plan's channel says of every call it answers
AGAIN = ASKED + [{"role": "assistant", "content": "Sunny."}, {"role": "user", "content": "And tomorrow?"}]


def request(messages: list[dict]) -> dict:
    """What the API writes for a spoken turn of the web chat (api._chat)."""
    return {"talk_id": "api-voice1", "client": "shaft-web", "voice": True,
            "messages": [{"role": "system", "content": "Only your last message reaches the operator."}, *messages]}


def cycle_in_the_pause(root: Path, state: State) -> None:
    """What a cycle leaves that each message brings: a journal entry and an inbox message."""
    state.append_journal("Cycle: watered the orchard", "The north row needed twice the water: ORCHARD-NOTE.")
    (root / "inbox" / "20261109-101500-from-wisp.md").write_text("From: wisp\n\nThe weather API is back.\n")


def two_turns(held: dict | None, pause=cycle_in_the_pause, orders: list[str] | None = None,
              again: list[dict] | None = None, first: str = "Sunny.", spoken: bool = True,
              before=None) -> tuple[list[dict], list[dict]]:
    """Two spoken turns of one conversation, with `pause` changing the instance between them (by default a cycle's
    journal entry and an inbox message). Returns (the model request bodies, the talk episodes). held=None: two one-reply
    processes, as cold. `orders`: the standing orders the supervisor's record_order tool shows (a fake broker)."""
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="shaft-warm-")))
        for folder in ("self", "memory", "inbox"):
            (root / folder).mkdir()
        cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
        stack.enter_context(mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}, clear=True))
        if orders is not None:                     # the broker's tool list, read again by each reply's Toolbox
            from shaft import broker
            from shaft.tools import _spec
            stack.enter_context(mock.patch.object(broker, "available", return_value=True))
            stack.enter_context(mock.patch.object(broker, "tools", side_effect=lambda: [_spec(
                "record_order", "Record a standing order. Orders in force: " + "; ".join(orders), {})]))
        stack.enter_context(mock.patch("sys.stderr", new_callable=io.StringIO))
        stack.enter_context(mock.patch("sys.stdout", new_callable=io.StringIO))
        state = State(root)
        state.append_journal("Cycle: pruned the reading list", "Dropped three stale links.")
        fake = FakeLLM([{"content": text, "usage": KEPT} for text in (first, "Cloudy.")])
        stack.callback(fake.close)
        client = Client(fake.url, "m", "", 30, root / "usage.jsonl")
        if before is not None:
            before(cfg, state)
        talk.answer(cfg, state, client, {**request(ASKED), "voice": spoken}, held)
        pause(root, state)                         # the instance is free between turns: a cycle, the operator
        talk.answer(cfg, state, client, {**request(again or AGAIN), "voice": spoken}, held)
        episodes = [json.loads(line) for p in sorted(state.episodes_dir.glob("*.jsonl"))
                    for line in p.read_text().splitlines()]
        return fake.requests, [e for e in episodes if e.get("kind") == "talk"]


class WarmPromptTest(unittest.TestCase):
    def test_a_voice_session_keeps_one_system_prompt_and_says_what_changed_in_the_message(self):
        """Bug guarded: the system prompt rebuilt at every turn (its clock, the journal a cycle wrote in the pause, the
        unwritten conversations) changed the Codex session's key, so every spoken turn opened a new model session
        (M0: 5.8-9.8 s for a new session's first word against ~2-4 s); or, kept, the instance never heard what changed
        in the pause."""
        bodies, episodes = two_turns({})
        system = [b["messages"][0]["content"] for b in bodies]
        self.assertEqual(system[0], system[1])
        self.assertEqual(bodies[0]["tools"], bodies[1]["tools"])
        for dynamic in ("It is now", "ORCHARD-NOTE", "Since your last conversation"):
            self.assertNotIn(dynamic, system[0])
        first, second = bodies[0]["messages"][-1]["content"], bodies[1]["messages"][-1]["content"]
        self.assertIn("It is now", first)
        self.assertIn("Cycle: pruned the reading list", first)              # what I did since my last conversation
        self.assertTrue(first.endswith("[the operator]\n\nWeather in Rome?"), first[-80:])   # theirs, last
        self.assertIn("It is now", second)
        self.assertIn("ORCHARD-NOTE", second)                               # the cycle's entry, read again
        self.assertIn("20261109-101500-from-wisp.md", second)               # the message that came in the pause
        self.assertNotIn("Cycle: pruned the reading list", second)          # said once, at the turn it was new
        self.assertIn("And tomorrow?", second)
        self.assertEqual(bodies[1]["messages"][1], {"role": "user", "content": "Weather in Rome?"})   # as resent
        self.assertEqual([(e["role"], e["content"]) for e in episodes if e["role"] == "user"],
                         [("user", "Weather in Rome?"), ("user", "And tomorrow?")])   # the operator's words only
        self.assertTrue(all(e.get("voice") is True for e in episodes))

    def test_the_first_reply_after_a_preparation_hears_what_a_cycle_wrote_in_between(self):
        """Bug guarded (review): the prepared prompt had the old journal, and the first reply told only the new titles."""
        for spoken in (True, False):
            held = {}

            def prepared_then_a_cycle(cfg, state):
                held.update(talk.prepare(cfg, state, {**request([]), "voice": spoken}, held))
                cycle_in_the_pause(state.root, state)
            bodies, _ = two_turns(held, before=prepared_then_a_cycle, spoken=spoken)
            first, second = (b["messages"][-1]["content"] for b in bodies)
            self.assertNotIn("ORCHARD-NOTE", bodies[0]["messages"][0]["content"])
            self.assertIn("ORCHARD-NOTE", first)
            self.assertIn("20261109-101500-from-wisp.md", first)
            self.assertEqual(second.count("ORCHARD-NOTE"), 1)    # the second cycle's own entry

    def test_one_reply_per_process_still_builds_its_prompt_each_time(self):
        """Control for the test above, and bug guarded: the warm mode leaking into the one-reply path (typed turns,
        Telegram), whose prompt must still carry what changed — there, in the system prompt."""
        bodies, _ = two_turns(None)
        system = [b["messages"][0]["content"] for b in bodies]
        self.assertNotEqual(system[0], system[1])
        self.assertIn("ORCHARD-NOTE", system[1])
        self.assertNotIn("It is now", bodies[1]["messages"][-1]["content"])
        self.assertEqual(bodies[1]["messages"][-1]["content"].split("\n\n")[0], "And tomorrow?")


class WarmPreparationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="shaft-warm-prep-")))
        for folder in ("self", "memory/episodes", "inbox"):
            (self.root / folder).mkdir(parents=True)
        self.at = datetime(2026, 12, 10, 12)
        self.enterContext(mock.patch.dict(os.environ, {"SHAFT_ROOT": str(self.root)}, clear=True))
        self.enterContext(mock.patch.dict(surprises._SLIM, clear=True))
        self.enterContext(mock.patch.object(talk.clock, "now", return_value=self.at))
        self.out = self.enterContext(mock.patch("sys.stdout", new_callable=io.StringIO))
        self.err = self.enterContext(mock.patch("sys.stderr", new_callable=io.StringIO))
        self.respond = self.enterContext(mock.patch.object(talk, "_respond", return_value=None))
        self.client = mock.Mock(spec=Client)
        self.cfg = config.load(self.root, {"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
        self.state = State(self.root)

    def write_day(self, day, *rows):
        path = self.state.episodes_dir / f"{day}.jsonl"
        path.write_text("".join(json.dumps({"ts": day + "T10:00:00", **row}) + "\n" for row in rows))
        return path

    def events(self):
        return [json.loads(line)["type"] for line in self.out.getvalue().splitlines()]

    def prepared(self):
        return [event for event in map(json.loads, self.out.getvalue().splitlines()) if event["type"] == "prepared"]

    def replies(self, *replies):
        remaining = iter(replies)

        def respond(client, cfg, toolbox, *args, **kwargs):
            toolbox.reply_plan = {}
            toolbox.loop_guard = mock.Mock(**{"record.return_value": {}})
            return next(remaining)

        self.respond.side_effect = respond

    def test_typed_prepare_never_opens_a_model_or_hides_a_change_before_send(self):
        from supervisor import runner
        self.assertIn(runner.TYPED_PREPARE, Path(talk.__file__).read_bytes())
        typed = {**request([]), "voice": False}
        with mock.patch.object(talk, "_open") as opened, \
                mock.patch.object(talk.memory, "search") as search, \
                mock.patch.object(talk.recovery, "unwritten_context") as read:
            held = talk.prepare(self.cfg, self.state, typed, {}, self.client)
            opened.assert_not_called()
            search.assert_called_once()
            read.assert_called_once()
        (self.root / "memory/facts.md").write_text("The orchard is in Rome.")
        self.replies(Reply("Sunny."))
        talk.answer(self.cfg, self.state, self.client, {**request(ASKED), "voice": False}, held)
        self.assertIn("The orchard is in Rome.", str(self.respond.call_args.args[3]))

    def test_typed_replies_keep_their_prompt_across_minutes_and_see_a_change_at_once(self):
        """Bug guarded: the clock written in a typed reply's kept prompt, so that a reply a minute later opened a new
        model session; or a change missed because the prompt had been checked a moment before."""
        self.replies(Reply("Sunny."), Reply("Cloudy."), Reply("Rain."))
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "Sunday?"}]
        held = {}
        with mock.patch.object(talk, "SESSION_CHANNELS", ("fake",)):
            for minute, messages in enumerate((ASKED, AGAIN, third)):
                if messages is third:
                    (self.root / "memory/facts.md").write_text("The orchard is in Rome.")
                with mock.patch.object(talk.clock, "now", return_value=datetime(2026, 12, 10, 12, minute)):
                    talk.answer(self.cfg, self.state, self.client, {**request(messages), "voice": False}, held)
        calls = self.respond.call_args_list
        self.assertEqual(len({c.args[3][0]["content"] for c in calls}), 1)
        self.assertNotIn(talk.prompts.VOICE_NOTE, calls[0].args[3][0]["content"])
        self.assertFalse(any(c.kwargs.get("effort") for c in calls))
        for minute, c in enumerate(calls):
            self.assertIn(f"12:0{minute}", c.args[3][-1]["content"])
        self.assertIn("The orchard is in Rome.", calls[-1].args[3][-1]["content"])

    def test_kept_turn_has_no_loss(self):
        self.replies(Reply("Sunny."), Reply("Cloudy."))
        with mock.patch.object(talk, "SESSION_CHANNELS", ("fake",)):
            inp = io.StringIO("".join(json.dumps(request(messages)) + "\n" for messages in (ASKED, AGAIN)))
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        first, second = self.prepared()
        self.assertNotIn("lost", first)
        self.assertNotIn("lost", second)

    def test_stopped_reply_is_reported_once_on_the_next_spoken_turn(self):
        self.replies(None, Reply("Cloudy."), Reply("Rain."))
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "And Sunday?"}]
        warm = {**request(AGAIN[:-1]), "type": "warm", "text": "And tomorrow?"}
        turns = (request(ASKED), warm, request(AGAIN), request(third))
        inp = io.StringIO("".join(json.dumps(turn) + "\n" for turn in turns))
        with mock.patch.object(talk, "SESSION_CHANNELS", ("fake",)):
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        first, second, third = self.prepared()
        self.assertNotIn("lost", first)
        self.assertEqual(second["lost"], [{"reason": "stopped"}])
        self.assertNotIn("lost", third)

    def test_changed_app_rules_are_reported_without_their_text(self):
        self.replies(Reply("Sunny."), Reply("Cloudy."))
        first, second = request(ASKED), request(AGAIN)
        old_rules = first["messages"][0]["content"]
        new_rules = "Mention apricots."
        second["messages"][0]["content"] = new_rules
        warm = {**second, "type": "warm", "messages": second["messages"][:-1], "text": "And tomorrow?"}
        inp = io.StringIO("".join(json.dumps(turn) + "\n" for turn in (first, warm, warm, second)))
        with mock.patch.object(talk, "SESSION_CHANNELS", ("fake",)), \
                mock.patch.object(talk.memory, "search", side_effect=[RuntimeError("index failed"), []]), \
                mock.patch.object(talk.memory, "recall", return_value=""):
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        _, prepared = self.prepared()
        self.assertEqual(prepared["lost"], [{"reason": "asked", "app_rules": True, "old_rules_len": len(old_rules),
                                             "new_rules_len": len(new_rules)}])
        for word in ("operator", "apricots", "Weather", "Sunny", "tomorrow"):
            self.assertNotIn(word, json.dumps(prepared))

    def test_slim_history_preserves_the_prompt_fingerprint_and_unwritten_context(self):
        """Bug guarded: dropping episode fields changes the displayed history or invalidates the kept prompt."""
        opened = datetime(2026, 12, 9, 9)
        project = projects.open_project(self.root, {"name": "Orchard map", "success": "Map the north row",
                                                     "deadline": "2026-12-12"}, opened).split()[1]
        delivery = commitments.DELIVERED + " " + "x" * 800
        self.write_day("2026-12-09",
                       {"kind": "live", "reasoning": "private trace", "intent": {"project": project},
                        "project_usage": {"calls": 2, "usd": 0.1},
                        "finish": {"surprises": [{"observed": "Orchard frost"}]},
                        "tools": [{"tool": "run", "result": "ERROR extra payload"},
                                  {"tool": "send_message", "result": "ERROR no delivery"},
                                  {"tool": "send_message", "result": delivery, "args": "extra payload"}]},
                       {"kind": "sleep"},
                       {"kind": "talk", "talk_id": "closed", "role": "assistant", "content": "Already written up"},
                       {"kind": "talk_summary", "talk_id": "closed"},
                       {"kind": "talk", "talk_id": "open", "role": "assistant", "content": "Unwritten transcript"})
        (self.root / commitments.FILE).write_text(json.dumps({
            "event": "made", "id": "c1209-0930-1", "at": "2026-12-09T09:30:00", "due": "2026-12-12T12:00:00",
            "source": "cycle", "sourced": True, "made_to": "operator", "promise": "Send the map",
            "criterion": "The operator has the map",
        }) + "\n")
        req = request(ASKED)
        toolbox = talk._answer_toolbox(self.cfg, self.state, req["talk_id"])
        rendered = []
        for keep in (False, True):
            held = {}
            with surprises.parsed_once(keep=keep):
                system = talk._answer_prompt(self.cfg, self.state, toolbox, req, held)
                user_context = talk._turn_context(self.cfg, self.state, req["talk_id"], held)
                with surprises.parsed_once():
                    live = surprises.episodes(self.root)[0]
                if keep:
                    self.assertNotIn("reasoning", live)
                    self.assertEqual(live["tools"], [{"tool": "send_message", "result": delivery[:300]}])
                    live["kind"] = "changed"
                    self.assertEqual(surprises.episodes(self.root)[0]["kind"], "live")
            rendered.append((system, held["kept"], user_context))
        self.assertEqual(*rendered)
        system, kept, user_context = rendered[1]
        for marker in ("Orchard map", "calls 2/", "Orchard frost", "(to operator,", "Send the map"):
            self.assertIn(marker, system)
            self.assertIn(marker, "".join(kept[1].values()))
        self.assertIn("Unwritten transcript", user_context)
        self.assertNotIn("Already written up", user_context)
        self.assertEqual(surprises.episodes(self.root)[0]["reasoning"], "private trace")

    def test_second_spoken_turn_reads_only_the_changed_day_and_forgets_deleted_days(self):
        """Bug guarded: every spoken turn opens all days again, or deleted days stay in the warm cache."""
        old = self.write_day("2026-12-08", {"kind": "sleep"})
        removed = self.write_day("2026-12-09", {"kind": "sleep"})
        changed = self.write_day("2026-12-10", {"kind": "sleep"})
        read_bytes = Path.read_bytes
        reads = []

        def read(path):
            if path.parent == self.state.episodes_dir:
                reads.append(path)
            return read_bytes(path)

        held = {}
        with mock.patch.object(Path, "read_bytes", read):
            talk.answer(self.cfg, self.state, self.client, request(ASKED), held)
            self.assertEqual(set(reads), {old, removed, changed})
            removed.unlink()
            reads.clear()
            talk.answer(self.cfg, self.state, self.client, request(AGAIN), held)
        self.assertEqual(set(reads), {changed})
        self.assertNotIn(removed, surprises._SLIM)

    def test_cold_typed_answer_keeps_no_episode_parse_and_voice_note_is_spoken_only(self):
        """Bug guarded: cold typed replies keep the warm parse or get the spoken opening instruction."""
        self.write_day("2026-12-09", {"kind": "sleep"})
        talk.answer(self.cfg, self.state, self.client, {**request(ASKED), "voice": False})
        self.assertEqual((surprises._REUSING, surprises._PARSED, surprises._SLIM), (0, {}, {}))
        typed = self.respond.call_args.args[3][0]["content"]
        talk.answer(self.cfg, self.state, self.client, request(ASKED), {})
        spoken = self.respond.call_args.args[3][0]["content"]
        self.assertNotIn(talk.prompts.VOICE_NOTE, typed)
        self.assertIn(talk.prompts.VOICE_NOTE, spoken)

    def test_warm_builds_once_without_replying_or_consuming_first_turn_context(self):
        """Bug guarded: warm starts a model reply, rebuilds on the first turn, or consumes first-turn context."""
        self.state.append_journal("Cycle: checked the orchard", "Pruned two trees.")
        inbox = self.root / "inbox" / "example.md"
        inbox.write_text("From: operator\n\nCheck the orchard.")
        past = self.write_day("2026-12-09",
                              {"kind": "talk", "talk_id": "prior", "role": "assistant", "content": "Unwritten reply"})
        with mock.patch.object(talk.prompts, "system_prompt", wraps=talk.prompts.system_prompt) as build, \
                mock.patch.object(talk.memory, "search", wraps=talk.memory.search) as search, \
                mock.patch.object(talk.prompts, "location_line", return_value="The operator is in Rome.") as location:
            def lines():
                warm = json.dumps({**request([]), "type": "warm"})
                yield warm
                self.assertEqual(self.events(), ["request_done"])
                self.respond.assert_not_called()
                self.assertEqual(self.client.mock_calls, [])
                self.assertEqual(list(self.state.episodes_dir.glob("*.jsonl")), [past])
                self.assertEqual(len(self.state.journal_entries()), 1)
                self.assertTrue(inbox.is_file())
                location.assert_not_called()
                search.assert_called_once_with(self.root, "conversation")
                yield warm
                self.assertEqual(search.call_count, 2)     # its prompt is kept: only looked at again
                yield json.dumps(request(ASKED))
                yield ""

            talk.answer_loop(self.cfg, self.state, self.client, mock.Mock(readline=mock.Mock(side_effect=lines())))
        build.assert_called_once()
        self.respond.assert_called_once()
        first = self.respond.call_args.args[3][-1]["content"]
        for marker in ("Cycle: checked the orchard", "You have 1 unread message(s)", "Unwritten reply",
                       "The operator is in Rome."):
            self.assertIn(marker, first)

    def test_memory_searched_while_speaking_is_not_searched_again_by_the_reply(self):
        """Bug guarded: the reply's own record of the message was written before its searches, so it made what had been
        ranked while the operator spoke stale, and everything was ranked again after he finished."""
        self.state.append_journal("Cycle: checked the orchard", "Pruned two trees in the north row.")
        heard = {**request([]), "type": "warm", "text": "how is the orchard"}
        asked = [{"role": "user", "content": "How is the orchard?"}]
        inp = io.StringIO("".join(json.dumps(item) + "\n" for item in (heard, request(asked))))
        with mock.patch.object(talk.memory, "_bm25", wraps=talk.memory._bm25) as words, \
                mock.patch.object(talk.memory, "_embed", side_effect=lambda texts, query: [[1.0, 0.0] for _ in texts]):
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        self.assertEqual(words.call_count, 1)
        self.assertIn("north row", self.respond.call_args.args[3][-1]["content"])       # and the reply has it
        talks = [r for day in self.state.episodes_dir.glob("*.jsonl") for r in map(json.loads, day.read_text().splitlines())]
        self.assertEqual([(r["role"], r["content"]) for r in talks], [("user", "How is the orchard?")])

    def test_a_ranking_is_kept_for_the_same_words_only(self):
        """Bug guarded (Codex review): "C#" answered with what was ranked for "C++", since only letters were compared."""
        (self.root / "memory" / "facts.md").write_text("- [2026-12-01] Uses C++ at work (src: a)\n")
        with mock.patch.object(talk.memory, "_bm25", wraps=talk.memory._bm25) as words, \
                mock.patch.object(talk.memory, "_embed", side_effect=lambda texts, query: [[1.0, 0.0] for _ in texts]):
            counts = []
            for query in ("what about C++", "What about C++?", "what about C#"):
                talk.memory.search(self.root, query)
                counts.append(words.call_count)
        self.assertEqual(counts, [1, 1, 2])

    def test_a_prompt_just_prepared_is_not_read_again_by_its_reply_only(self):
        """Bug guarded (2026-12-19): the reply read every file of its prompt again, a second after the operator's last
        word; and a prompt taken as it is for longer than its reply would go stale."""
        heard = {**request([]), "type": "warm", "text": "how is the orchard"}
        inp = io.StringIO("".join(json.dumps(item) + "\n" for item in (heard, request(ASKED), request(AGAIN))))
        with mock.patch.object(talk.prompts, "sources", wraps=talk.prompts.sources) as read:
            counts = []
            self.respond.side_effect = lambda *a, **k: counts.append(read.call_count)
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        self.assertEqual(counts[0], 1)                # by the preparation
        self.assertGreater(counts[1], counts[0])      # the next turn looks again

    def test_the_model_session_is_opened_before_the_operator_speaks(self):
        """Bug guarded (2026-12-19): the first turn of a spoken conversation, and any turn after the prompt changed,
        made the model read the whole prompt after the operator's last word: 4.3 s to its first word against 1.9 s."""
        from types import SimpleNamespace
        said = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello."}]
        opened = []

        def stream(messages, *a, **kw):
            opened.append((messages, kw["tools"]))
            return SimpleNamespace(content="ok", tool_calls=[])
        self.client.stream.side_effect = stream
        self.cfg.LLM_MODEL = "codex/gpt-6-astra"
        warm = {**request(said), "type": "warm"}
        asked = request([*said, {"role": "user", "content": "Weather in Rome?"}])
        inp = io.StringIO("".join(json.dumps(item) + "\n" for item in (warm, {**warm, "again": True}, asked)))
        talk.answer_loop(self.cfg, self.state, self.client, inp)
        ((messages, tools),) = opened                 # once: the prompt did not change
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        turn = self.respond.call_args.args[3]
        self.assertEqual(turn[:4], messages)          # the request goes on from the very session opened
        self.assertEqual(turn[4], {"role": "assistant", "content": "ok"})
        self.assertIn("Weather in Rome?", turn[5]["content"])
        self.assertEqual(len(turn), 6)
        self.assertIn("plan_reply", [t["function"]["name"] for t in tools])      # the same tools, or it is another session

    def test_a_session_opened_before_something_else_was_said_is_not_gone_on_from(self):
        """Bug guarded (Codex review): a typed message and its answer after the opening reached no one: the session
        went on from its opening with the spoken message alone."""
        from types import SimpleNamespace
        self.client.stream.side_effect = lambda *a, **kw: SimpleNamespace(content="ok", tool_calls=[])
        self.cfg.LLM_MODEL = "codex/gpt-6-astra"
        typed = [{"role": "user", "content": "The code is 42"}, {"role": "assistant", "content": "Noted."}]
        asked = request([*typed, {"role": "user", "content": "What is the code?"}])
        inp = io.StringIO("".join(json.dumps(item) + "\n" for item in ({**request([]), "type": "warm"}, asked)))
        talk.answer_loop(self.cfg, self.state, self.client, inp)
        turn = self.respond.call_args.args[3]
        self.assertEqual([m["role"] for m in turn], ["system", "user", "assistant", "user"])
        self.assertEqual(turn[2]["content"], "Noted.")
        (prepared,) = self.prepared()
        self.assertEqual(prepared["lost"], [{"reason": "opening_differs", "same_first": 0, "old_items": 0, "new_items": 2,
                                             "old_role": "none", "new_role": "user", "old_len": 0, "new_len": 14,
                                             "only_spaces": False}])
        for word in ("Noted", "The code is 42", "What is the code?"):
            self.assertNotIn(word, json.dumps(prepared))

    def test_a_model_without_sessions_is_not_asked_to_open_one(self):
        talk.answer_loop(self.cfg, self.state, self.client, io.StringIO(json.dumps({**request([]), "type": "warm"}) + "\n"))
        self.client.stream.assert_not_called()

    def test_a_session_that_cannot_be_opened_costs_the_preparation_nothing(self):
        self.cfg.LLM_MODEL = "codex/gpt-6-astra"
        self.client.stream.side_effect = RuntimeError("plan busy")
        inp = io.StringIO("".join(json.dumps(item) + "\n" for item in ({**request([]), "type": "warm"}, request(ASKED))))
        with mock.patch.object(talk.prompts, "system_prompt", wraps=talk.prompts.system_prompt) as build:
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        build.assert_called_once()
        self.assertEqual(len(self.respond.call_args.args[3]), 2)
        (prepared,) = self.prepared()
        self.assertEqual(prepared["lost"], [{"reason": "opening_error"}])

    def test_the_message_is_recorded_even_when_its_search_fails(self):
        """Bug guarded: recording the message after the searches loses it when one of them breaks."""
        with mock.patch.object(talk.memory, "recall", side_effect=RuntimeError("index failed")), \
                self.assertRaises(RuntimeError):
            talk.answer_loop(self.cfg, self.state, self.client, io.StringIO(json.dumps(request(ASKED)) + "\n"))
        (day,) = self.state.episodes_dir.glob("*.jsonl")
        self.assertIn("Weather in Rome?", day.read_text())

    def test_failed_or_interrupted_warm_can_retry_without_a_partial_prompt(self):
        """Bug guarded: failed warm kills the process, misses request_done, or skips preparation on retry."""
        warm = {**request([]), "type": "warm"}
        inp = io.StringIO("".join(json.dumps(item) + "\n" for item in (warm, warm, warm, request(ASKED))))
        with mock.patch.object(talk.memory, "search", side_effect=[RuntimeError("index failed"),
                                                                  KeyboardInterrupt, [], []]) as search:
            talk.answer_loop(self.cfg, self.state, self.client, inp)
        self.assertIn("index failed", self.err.getvalue())
        self.assertEqual(self.events(), ["error", "request_done", "interrupted", "request_done", "request_done",
                                         "ready", "prepared", "request_done"])
        self.assertEqual(search.call_count, 4)
        self.respond.assert_called_once()


class KeptPromptFreshnessTest(unittest.TestCase):
    """What the kept prompt shows must not go stale while the voice conversation lasts (coordinator's follow-up)."""

    @staticmethod
    def systems(bodies) -> list[str]:
        return [b["messages"][0]["content"] for b in bodies]

    def test_goals_changed_in_the_pause_are_in_the_next_turns_prompt(self):
        """Bug guarded: the kept system prompt keyed only on the app, its rules, voice and the tool names, so goals a
        cycle (or the operator) rewrote in a pause were never shown until the session restarted — the instance
        answered by voice with its old goals."""
        def new_goals(root, state):
            (root / "self" / "goals.md").write_text("# Goals\n\n## Now\n\n- GOAL-MARKER: finish the orchard map\n")
        bodies, _ = two_turns({}, new_goals)
        first, second = self.systems(bodies)
        self.assertNotIn("GOAL-MARKER", first)
        self.assertIn("GOAL-MARKER", second)

    def test_facts_and_corrections_changed_in_the_pause_are_in_the_next_turns_prompt(self):
        """Bug guarded: as above, for the other files the prompt shows (prompts.sources), facts and drive.md here."""
        def change(root, state):
            (root / "memory" / "facts.md").write_text("- FACT-MARKER: the orchard has 40 trees\n")
            (root / "drive.md").write_text("DRIVE-MARKER: keep the orchard alive.\n")
        _, second = self.systems(two_turns({}, change)[0])
        self.assertIn("FACT-MARKER", second)
        self.assertIn("DRIVE-MARKER", second)

    def test_a_standing_order_given_in_the_pause_reaches_the_next_turn(self):
        """Bug guarded: an order recorded in a pause (shaft orders, or record_order in another conversation) missing
        from the next spoken turn. The orders in force are shown in record_order's description (broker), so the
        next turn's tools must carry it — and the kept prompt is written again with them (its key holds the specs)."""
        orders = ["reply in Italian"]

        def order(root, state):
            orders.append("ORDER-MARKER: never book before 9am")
        bodies, _ = two_turns({}, order, orders)
        described = [json.dumps(b["tools"]) for b in bodies]
        self.assertNotIn("ORDER-MARKER", described[0])
        self.assertIn("ORDER-MARKER", described[1])

    def test_another_thread_moving_keeps_the_prompt_and_is_told_with_the_message(self):
        """Bug guarded (2026-12-19): the digest of the other open threads sat in the kept prompt, so any answer in
        another thread cost the next spoken reply its prompt and its model session."""
        from supervisor import web_chat
        self.assertEqual(talk.THREADS_DIGEST, web_chat.THREADS_DIGEST)      # two programs, one spelling
        held: dict = {}

        def rules(digest):
            return talk._app_rules({"messages": [{"role": "system", "content": digest}, {"role": "system", "content": "Be brief."}]}, held)
        one, two = rules(talk.THREADS_DIGEST + "- a (last moved 10:00)"), rules(talk.THREADS_DIGEST + "- a (last moved 10:05)")
        self.assertEqual((one[0], two[0]), ("Be brief.", "Be brief."))
        self.assertNotEqual(one[1], two[1])
        held = None
        self.assertIn("10:00", rules(talk.THREADS_DIGEST + "- a (last moved 10:00)")[0])   # one reply: in its prompt

    def test_the_digest_comes_with_every_message(self):
        """Bug guarded (Codex review): told only when it changed, it was lost from the second message on by a model
        that is sent the whole conversation each time, without what was added to the earlier messages."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(talk.recovery, "unwritten_context", return_value=""), \
                mock.patch.object(talk.prompts, "location_line", return_value=""):
            root = Path(tmp)
            (root / "memory").mkdir()
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
            held: dict = {}
            said = [talk._turn_context(cfg, State(root), "t", held, d) for d in ("Other: A", "Other: A", "")]
        self.assertEqual(["Other: " in s for s in said], [True, True, False])

    def test_a_journal_entry_or_new_stats_alone_keep_the_prompt(self):
        """Bug guarded the other way: a prompt written again for what each message already brings (a journal entry)
        or for the supervisor's per-cycle stats, which would restart the Codex session after nearly every pause."""
        def cycle(root, state):
            state.append_journal("Cycle: watered the orchard", "ORCHARD-NOTE.")
            (root / "self" / "stats.md").write_text("STATS-MARKER: 12 cycles, 9 useful\n")
        bodies, _ = two_turns({}, cycle)
        first, second = self.systems(bodies)
        self.assertEqual(first, second)
        self.assertIn("ORCHARD-NOTE", bodies[1]["messages"][-1]["content"])

    def test_a_kept_prompt_tells_its_own_time_from_the_turns(self):
        """Bug guarded: the kept prompt's "Now" section still stating the session's start as the current time while
        each message said "It is now …": two different nows in one prompt."""
        from shaft import prompts
        bodies, _ = two_turns({})
        now = self.systems(bodies)[0].split("## Now\n\n", 1)[1]
        self.assertIn(prompts.KEPT_NOW, now)
        self.assertIn("when this prompt was written", now)
        self.assertIn("It is now", bodies[1]["messages"][-1]["content"])
        cold = self.systems(two_turns(None)[0])[0].split("## Now\n\n", 1)[1]
        self.assertNotIn(prompts.KEPT_NOW, cold)                   # one reply: its Now is the reply's, as before


class OpenSessionTest(unittest.TestCase):
    """2026-12-26: about six spoken turns in ten made the model read everything again (5.1 s to its first word, 2.1 s
    in an open session), because a file the prompt shows had changed or the app showed the last answer otherwise."""

    def two(self, held, pause, again=None):
        with mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}):
            return two_turns(held, pause, again=again)[0]

    def test_what_changed_comes_with_the_message_and_the_prompt_stays(self):
        def change(root, state):
            (root / "self" / "goals.md").write_text("# Goals\n\n- GOAL-MARKER: finish the map\n")
            (root / "memory" / "facts.md").write_text("- FACT-MARKER: the orchard has 40 trees\n")
            (root / "drive.md").write_text("DRIVE-MARKER: keep the orchard alive.\n")
        bodies = self.two({}, change)
        self.assertEqual(bodies[0]["messages"][0], bodies[1]["messages"][0])
        said = bodies[1]["messages"][-1]["content"]
        for marker in ("GOAL-MARKER", "FACT-MARKER", "DRIVE-MARKER", "replaces the one there"):
            self.assertIn(marker, said)

    def test_what_a_message_told_is_told_again_to_a_new_session(self):
        """Bug guarded (Codex review): the plan's session was opened again in the middle of a conversation, from the
        conversation alone. Only the location was said again: the journal, the inbox and the conversations not yet
        written up, told by an earlier message, were counted as said and never came back."""
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "Sunday?"}]
        fourth = [*third, {"role": "assistant", "content": "Rain."}, {"role": "user", "content": "Monday?"}]
        fifth = [*fourth, {"role": "assistant", "content": "Snow."}, {"role": "user", "content": "Tuesday?"}]
        for usage in ({"shaft_session": "ended"}, {"shaft_session": "kept", "shaft_session_unheard": True}):
            with self.subTest(**usage), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch.object(talk.recovery, "unwritten_context", return_value="UNWRITTEN-MARKER"):
                root = Path(folder)
                for name in ("self", "memory", "inbox"):
                    (root / name).mkdir()
                cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
                fake = FakeLLM([{"content": "Sunny.", "usage": {"shaft_session": "new"}}, {"content": "Cloudy.", "usage": KEPT},
                                {"content": "Rain.", "usage": usage}, {"content": "Snow.", "usage": KEPT},
                                {"content": "Hail.", "usage": KEPT}])
                self.addCleanup(fake.close)
                state, client, held = State(root), Client(fake.url, "m", "", 30, root / "usage.jsonl"), {}
                state.append_journal("Cycle: pruned the reading list", "Dropped three stale links.")
                talk.answer(cfg, state, client, request(ASKED), held)
                cycle_in_the_pause(root, state)
                for messages in (AGAIN, third, fourth, fifth):
                    talk.answer(cfg, state, client, request(messages), held)
                said = [body["messages"][-1]["content"] for body in fake.requests]
                for marker, turns in (("ORCHARD-NOTE", [1, 3]), ("from-wisp.md", [1, 3]), ("UNWRITTEN-MARKER", [0, 3]),
                                      ("Mention what is worth mentioning", [0])):      # asked again, it repeats itself
                    self.assertEqual([i for i, text in enumerate(said) if marker in text], turns, marker)

    def test_what_a_message_told_is_told_again_to_a_session_opened_ahead(self):
        """Bug guarded (review): the session was lost and `prepare` opened the next one before he spoke, from the
        conversation alone. The reply after it went on in that one ("kept"), so nothing told before came back."""
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "Sunday?"}]
        elsewhere = [*AGAIN[:1], {"role": "assistant", "content": "Said otherwise."}, *third[2:]]
        for name, messages, finish in (("cut", third, "length"), ("reads otherwise", elsewhere, "stop")):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch.object(talk.recovery, "unwritten_context", return_value="UNWRITTEN-MARKER"):
                root = Path(folder)
                for sub in ("self", "memory", "inbox"):
                    (root / sub).mkdir()
                cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
                fake = FakeLLM([{"content": "Sunny.", "usage": KEPT}, {"content": "Cloudy.", "usage": KEPT},
                                {"content": "ok", "usage": {"shaft_session": "new"}}, {"content": "Rain.", "usage": KEPT}])
                self.addCleanup(fake.close)
                state, client, held = State(root), Client(fake.url, "m", "", 30, root / "usage.jsonl"), {}
                talk.answer(cfg, state, client, request(ASKED), held)
                cycle_in_the_pause(root, state)
                talk.answer(cfg, state, client, request(AGAIN), held)
                if finish == "length":          # as answer leaves it after a reply that was cut
                    held["open"] = None
                    held.pop("thread", None)
                held = talk.prepare(cfg, state, request(messages[:-1]), held, client)
                talk.answer(cfg, state, client, request(messages), held)
                self.assertEqual(len(fake.requests), 4)
                self.assertEqual(fake.requests[2]["messages"][-1]["content"], talk.OPENING)
                whole = json.dumps(fake.requests[3]["messages"])
                for marker in ("ORCHARD-NOTE", "from-wisp.md", "UNWRITTEN-MARKER"):
                    self.assertIn(marker, whole)

    def test_a_stop_while_the_answer_is_kept_loses_nothing_told(self):
        """Bug guarded (Codex review): stopped there, the next message starts another session, and what the earlier
        messages had told was still counted as said."""
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "Sunday?"}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            root = Path(folder)
            for name in ("self", "memory", "inbox"):
                (root / name).mkdir()
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
            fake = FakeLLM([{"content": text, "usage": KEPT} for text in ("Sunny.", "Cloudy.", "Rain.")])
            self.addCleanup(fake.close)
            state, client, held = State(root), Client(fake.url, "m", "", 30, root / "usage.jsonl"), {}
            talk.answer(cfg, state, client, request(ASKED), held)
            cycle_in_the_pause(root, state)
            with mock.patch.object(talk, "archive_read_inbox", side_effect=KeyboardInterrupt):
                talk.answer_loop(cfg, state, client, io.StringIO(json.dumps(request(AGAIN)) + "\n"), held)
            talk.answer(cfg, state, client, request(third), held)
        for body in fake.requests[1:]:
            self.assertIn("ORCHARD-NOTE", body["messages"][-1]["content"])
            self.assertIn("from-wisp.md", body["messages"][-1]["content"])

    def test_what_a_message_told_is_known_to_a_model_without_the_session(self):
        """Bug guarded: the plan failed in a spoken conversation and another model went on with it. It is
        sent the conversation without what each message had told (my cycle's journal, what changed), and my side still
        counted that as said: it knew less at each turn, and repeated itself."""
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "Sunday?"}]
        fourth = [*third, {"role": "assistant", "content": "Rain."}, {"role": "user", "content": "Monday?"}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}), \
                mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch.object(talk.prompts, "location_line", return_value="PLACE-MARKER"), \
                mock.patch.object(talk.prompts, "location_key", side_effect=lambda where: where):
            root = Path(folder)
            for name in ("self", "memory", "inbox"):
                (root / name).mkdir()
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
            fake = FakeLLM([{"content": "Sunny.", "usage": KEPT}, {"content": "Cloudy."}, {"content": "Rain."},
                            {"content": "Snow.", "usage": {"shaft_session": "new"}}])
            self.addCleanup(fake.close)
            state, client, held = State(root), Client(fake.url, "m", "", 30, root / "usage.jsonl"), {}
            talk.answer(cfg, state, client, request(ASKED), held)
            cycle_in_the_pause(root, state)
            (root / "memory" / "facts.md").write_text("- FACT-MARKER\n")
            for messages in (AGAIN, third, fourth):
                talk.answer(cfg, state, client, request(messages), held)
        # The second was written for the plan, which failed on it: nobody knew yet. From the next one on, all is there.
        for turn, body in enumerate(fake.requests[2:], 3):
            whole = json.dumps(body["messages"])
            for marker in ("ORCHARD-NOTE", "FACT-MARKER", "PLACE-MARKER", "from-wisp.md"):
                with self.subTest(turn=turn, marker=marker):
                    self.assertIn(marker, whole)

    def test_a_lost_session_writes_the_prompt_again(self):
        held = {}

        def change(root, state):
            (root / "memory" / "facts.md").write_text("- FACT-MARKER\n")
            held["open"] = None
        bodies = self.two(held, change)
        self.assertIn("FACT-MARKER", bodies[1]["messages"][0]["content"])
        self.assertNotIn("replaces the one there", bodies[1]["messages"][-1]["content"])

    def test_an_answer_shown_otherwise_keeps_the_sessions_own_words(self):
        cut = "Sun\n\n[Interrupted here: the operator talked over me.]"
        again = [ASKED[0], {"role": "assistant", "content": cut}, AGAIN[-1]]
        sent = self.two({}, lambda root, state: None, again)[1]["messages"]
        self.assertEqual([m["role"] for m in sent], ["system", "user", "assistant", "user"])
        self.assertEqual(sent[2]["content"], "Sunny.")
        self.assertIn(cut, sent[3]["content"])
        self.assertTrue(sent[3]["content"].endswith("And tomorrow?"))

    def test_a_kept_and_a_new_process_both_read_that_an_answer_was_cut_off(self):
        """Bug guarded (review): after a Stop the half sentence read as the whole answer."""
        from supervisor import web_chat
        cut = "Sun\n\n" + web_chat._cut_off({"note": "stopped by you", "note_kind": "stopped"})
        again = [ASKED[0], {"role": "assistant", "content": cut}, AGAIN[-1]]
        kept = self.two({}, lambda root, state: None, again)[1]["messages"]
        self.assertEqual(kept[2]["content"], "Sunny.")                # its session's own words, then how it reads now
        self.assertIn(cut, kept[3]["content"])
        new = two_turns(None, lambda root, state: None, again=again, spoken=False)[0][1]["messages"]
        self.assertEqual(new[2]["content"], cut)

    def test_a_typed_exchange_after_the_answer_is_told(self):
        again = [*AGAIN[:2], {"role": "user", "content": "The code is 42"}, {"role": "assistant", "content": "Noted."}, AGAIN[-1]]
        sent = self.two({}, lambda root, state: None, again)[1]["messages"]
        self.assertEqual(sent[2]["content"], "Sunny.")
        self.assertIn("The code is 42", sent[3]["content"])
        self.assertIn("Noted.", sent[3]["content"])

    def test_an_answer_shown_without_its_tones_is_not_told_again(self):
        """Bug guarded (2026-12-26): the app shows an answer without the marks of its tones, so each next message told
        the whole answer again, as reading now without them: a longer context, and a lesson to use none."""
        own = "[tone: happy] Sunny! [tone: calm] Take a hat, alle09:30."
        typed = [{"role": "user", "content": "The code is 42"}, {"role": "assistant", "content": "Noted."}]
        for after in ([], typed):
            again = [ASKED[0], {"role": "assistant", "content": "Sunny! Take a hat, alle09:30."}, *after, AGAIN[-1]]
            with self.subTest(after=after), mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}):
                held = {}
                bodies = two_turns(held, lambda root, state: talk._goes_on(held, again[:-1]), again=again, first=own)[0]
                sent = bodies[1]["messages"]
                self.assertEqual(bodies[0]["messages"][0], sent[0])         # the session is still the same one
                self.assertEqual([m["content"] for m in sent[1:3]], [ASKED[0]["content"], own])
                self.assertNotIn("Take a hat", sent[3]["content"])
                self.assertEqual("The code is 42" in sent[3]["content"], bool(after))
                self.assertEqual("how this conversation reads now" in sent[3]["content"], bool(after))

    def test_the_sessions_own_words_are_the_unrepaired_ones(self):
        """The reply's text is respaced after the model gave it; the channel compares with what the model gave."""
        with mock.patch("shaft.llm.respace", side_effect=lambda text: text.replace("Sunny", "Sun ny")):
            again = [ASKED[0], {"role": "assistant", "content": "Sun [cut]"}, AGAIN[-1]]
            sent = self.two({}, lambda root, state: None, again)[1]["messages"]
        self.assertEqual(sent[2]["content"], "Sunny.")

    def test_a_model_without_a_session_gets_the_conversation_as_shown(self):
        again = [ASKED[0], {"role": "assistant", "content": "Sun [cut]"}, AGAIN[-1]]
        sent = two_turns({}, lambda root, state: None, again=again)[0][1]["messages"]
        self.assertEqual(sent[2]["content"], "Sun [cut]")
        self.assertNotIn("how this conversation reads now", sent[3]["content"])

    def test_a_stopped_reply_forgets_what_it_was_told(self):
        """Bug guarded: told in a reply that was stopped, a change beside a cycle was never said again."""
        held = {"changed_said": {"facts": "x"}}
        with mock.patch.object(talk, "_respond", return_value=None):
            self.two(held, lambda root, state: self.assertNotIn("changed_said", held))
        self.assertIsNone(held["open"])

    def test_a_place_told_in_a_stopped_message_is_told_or_withdrawn_in_the_next(self):
        """Bug guarded (Codex review): shared in the stopped message and switched off before the next, the place stayed
        current for the session, which had read it."""
        gone = talk.prompts.LOCATION_GONE.format(operator="")[-40:]
        for before, during, after, told in (("", "Rome", "", gone), ("Rome", "Milan", "Rome", "Rome"), ("", "", "", None), (None, "", "", None),
                                            ("Rome", "Rome", "Rome", "Rome")):
            with self.subTest((before, during, after)), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}), \
                    mock.patch("sys.stdout", new_callable=io.StringIO), \
                    mock.patch.object(talk.prompts, "location_line", side_effect=lambda _: place), \
                    mock.patch.object(talk.prompts, "location_key", side_effect=lambda where: where):
                root = Path(folder)
                for name in ("self", "memory", "inbox"):
                    (root / name).mkdir()
                cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
                held, place = {} if before is None else {"location": before}, during
                with mock.patch.object(talk, "_respond", return_value=None):
                    talk.answer(cfg, State(root), None, request(ASKED), held)
                    talk.answer(cfg, State(root), None, request(ASKED), held)      # two stops in a row
                place = after
                said = talk._turn_context(cfg, State(root), "api-voice1", held)
                if told:
                    self.assertIn(told, said)
                else:
                    self.assertNotIn("Rome", said)
                    self.assertNotIn(gone, said)

    def test_what_changed_is_told_before_a_message_with_an_image_too(self):
        """Bug guarded (Codex review): the note was added to the message's text as if it had no image: a TypeError."""
        parts = [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:,"}}]
        dialogue = [*AGAIN[:1], {"role": "assistant", "content": "Sun"}, {"role": "user", "content": parts}]
        noted = talk._own_words([("user", "Weather in Rome?"), ("assistant", "Sunny.")], None, dialogue)[-1]["content"]
        self.assertEqual(noted[1:], parts)
        self.assertIn("how this conversation reads now", noted[0]["text"])
        self.assertEqual(talk._mark(parts), codex_fixtures.codex.planchannel.asked_mark("look"))

    def test_the_client_names_the_stopped_message_to_the_supervisor(self):
        fake = FakeLLM([{"content": "Rain."}, {"content": "Rain."}])
        self.addCleanup(fake.close)
        with tempfile.TemporaryDirectory() as folder:
            client = Client(fake.url, "m", "", 30, Path(folder) / "usage.jsonl")
            client.stream(ASKED, 100, "talk", stopped="abc", fresh=True)
            client.stream(ASKED, 100, "talk")
        self.assertEqual([r.get("shaft_stopped") for r in fake.requests], ["abc", None])
        self.assertEqual([r.get("shaft_fresh") for r in fake.requests], [True, None])

    def test_a_fact_changed_back_is_said_again(self):
        """The message said the new text replaces the prompt's: unsaid, the model would go on believing it."""
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(talk.__dict__, {"SESSION_CHANNELS": ("fake",)}):
            root = Path(folder)
            (root / "memory").mkdir()
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
            state, facts, held = State(root), root / "memory" / "facts.md", {"open": 1}
            tools = mock.Mock(**{"specs.return_value": [], "describe.return_value": ""})

            def turn(text):
                facts.write_text(text)
                system = talk._answer_prompt(cfg, state, tools, request(ASKED), held)
                return system, talk._turn_context(cfg, state, "api-voice1", held)
            first, _ = turn("- FACT-ONE\n")
            for text, told in (("- FACT-TWO\n", True), ("- FACT-TWO\n", False), ("- FACT-ONE\n", True), ("- FACT-ONE\n", False)):
                system, said = turn(text)
                self.assertEqual(system, first)
                self.assertEqual(text.strip() in said, told, (text, said))

    def test_a_conversation_the_session_cannot_go_on_from_gets_a_new_prompt(self):
        again = [{"role": "user", "content": "Weather in Milan?"}, *AGAIN[1:]]
        bodies = self.two({}, lambda root, state: (root / "memory" / "facts.md").write_text("- FACT-MARKER\n"), again)
        self.assertIn("FACT-MARKER", bodies[1]["messages"][0]["content"])
        self.assertNotIn("replaces the one there", bodies[1]["messages"][-1]["content"])

    def test_an_earlier_change_is_read_all_again(self):
        again = [{"role": "user", "content": "Weather in Milan?"}, *AGAIN[1:]]
        sent = self.two({}, lambda root, state: None, again)[1]["messages"]
        self.assertEqual(sent[1]["content"], "Weather in Milan?")
        self.assertNotIn("how this conversation reads now", sent[3]["content"])


class WarmCodexSessionTest(unittest.TestCase):
    """The same turns through the supervisor's Codex plan channel (the fake app-server of test_codexcli)."""
    setUp = codex_fixtures.ChannelTest.setUp
    use = codex_fixtures.ChannelTest.use
    requests = codex_fixtures.ChannelTest.requests
    rows = codex_fixtures.ChannelTest.rows

    def through_codex(self, bodies: list[dict]) -> None:
        self.use([[{"text": "Sunny."}], [{"text": "Cloudy."}]])
        for b in bodies:
            self.channel.complete({"model": "codex/gpt-6-astra", "messages": b["messages"], "tools": b["tools"]})

    def test_two_turns_of_a_voice_session_are_one_codex_session(self):
        """Bug guarded: a warm process whose broker (and Codex channel) stayed up still re-opened the model session at
        every turn, because planchannel._select keys it on (model, system prompt, tools): the session's second turn
        must extend the first, never rebuild it."""
        bodies, _ = two_turns({})
        self.through_codex(bodies)
        self.assertEqual(len(self.requests("thread/start")), 1)
        self.assertEqual((self.channel.stats["rebuilds"], self.channel.stats["extends"]), (1, 1))
        sent = self.requests("turn/start")[1]["params"]["input"][0]["text"]
        self.assertIn("And tomorrow?", sent)                     # only the new message went to the kept session
        self.assertNotIn("Weather in Rome?", sent)

    def test_the_channel_says_whether_it_kept_the_session_or_why_not(self):
        self.use([[{"text": "One."}], [{"text": "Two."}], [{"text": "Three."}], [{"text": "Four."}], [{"text": "Five."}]])
        user, seen = (lambda t: {"role": "user", "content": t}), []

        def ask(system, messages, tools=()):
            seen.append(self.channel.complete({"model": "codex/gpt-6-astra", "tools": list(tools), "messages": [
                {"role": "system", "content": system}, *messages]})["usage"]["shaft_session"])
        first = [user("a"), {"role": "assistant", "content": "One."}, user("b")]
        ask("S", first[:1])
        ask("S", first)
        second = [*first, {"role": "assistant", "content": "Two."}, user("c")]
        ask("S2", second)
        ask("S2", [*second, {"role": "assistant", "content": "Three, cut"}, user("d")])
        tool = {"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}
        ask("S2", [*second, {"role": "assistant", "content": "Four."}, user("e")], [tool])
        self.assertEqual(seen, ["new", "kept", "prompt", "history", "tools"])

    def test_typed_turns_keep_the_session_and_say_what_changed(self):
        self.use([[{"text": "Sunny."}], [{"text": "Cloudy."}], [{"text": "Rain."}]])
        third = [*AGAIN, {"role": "assistant", "content": "Cloudy."}, {"role": "user", "content": "Sunday?"}]

        def change(root, state):
            (root / "memory/facts.md").write_text("- The orchard is in Rome.")

        seen, sent = self.spoken([(ASKED, False, None), (AGAIN, False, None), (third, False, change)], typed=True)
        self.assertEqual(seen, ["new", "kept", "kept"])
        self.assertEqual(len(self.requests("thread/start")), 1)
        self.assertIn("The orchard is in Rome.", sent[-1]["messages"][-1]["content"])

    def spoken(self, turns, opened=False, typed=False):
        """Spoken turns of one conversation, the instance's side and the plan's channel together. Each: (the messages,
        whether it is stopped while the model answers, what changes before it). Returns (sessions, bodies sent)."""
        channel, seen, sent = self.channel, [], []

        class Plan:
            stop = False

            def stream(self, messages, max_tokens, purpose, tools=None, stopped="", fresh=False, **_):
                body = {"model": "codex/gpt-6-astra", "messages": json.loads(json.dumps(messages)), "tools": tools or [],
                        **({"shaft_stopped": stopped} if stopped else {}), **({"shaft_fresh": True} if fresh else {})}
                sent.append(body)
                if self.stop == "on its way":
                    raise KeyboardInterrupt
                if self.stop == "answering its tools" and messages[-1]["role"] == "tool" or self.stop is True:
                    channel._select(body)
                    raise KeyboardInterrupt
                done = channel.complete(body)
                if purpose == "talk":
                    seen.append(done["usage"]["shaft_session"])
                return Reply(content=done["choices"][0]["message"]["content"],
                             tool_calls=[{"id": c["id"], **c["function"]} for c in done["choices"][0]["message"].get("tool_calls") or []], max_tokens=max_tokens, usage=done["usage"])

        with tempfile.TemporaryDirectory(prefix="shaft-stop-") as folder, \
                mock.patch("sys.stdout", new_callable=io.StringIO), mock.patch("sys.stderr", new_callable=io.StringIO):
            root = Path(folder)
            for name in ("self", "memory", "inbox"):
                (root / name).mkdir()
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "codex/gpt-6-astra"})
            with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}, clear=True):
                state, plan, held = State(root), Plan(), {}
                if opened:
                    held = talk.prepare(cfg, state, request(turns[0][0][:-1]), held, plan)
                for messages, stop, change in turns:
                    if change:
                        change(root, state)
                    plan.stop = stop
                    if typed:
                        talk.answer(cfg, state, plan, {**request(messages), "voice": False}, held)
                        continue
                    held = talk.prepare(cfg, state, {**request(messages[:-1]), "text": "and"}, held, plan)
                    if isinstance(stop, str) and stop.startswith("shaft."):     # stopped there, before the model was asked: as answer_loop does
                        with mock.patch(stop, side_effect=KeyboardInterrupt):
                            talk.answer_loop(cfg, state, plan, io.StringIO(json.dumps(request(messages)) + "\n"), held)
                        continue
                    talk.answer(cfg, state, plan, request(messages), held)
        return seen, sent

    STOPPED = [{"role": "user", "content": "And tomorrow?"},
               {"role": "assistant", "content": "[Interrupted here: the operator talked over me before any of it was heard.]"}]

    def test_he_goes_on_speaking_after_his_message_was_sent(self):
        """Bug guarded: the reply stopped a second after it began, and his next words made the model read the whole
        conversation again (2026-12-27)."""
        self.use([[{"text": "Sunny."}], [{"text": "Unheard."}], [{"text": "Unheard too."}], [{"text": "Rain."}], [{"text": "Bye."}]])
        first = [*ASKED, {"role": "assistant", "content": "Sunny."}]
        third = [*first, *self.STOPPED, {"role": "user", "content": "I mean in Milan"}]
        fourth = [*third, self.STOPPED[1], {"role": "user", "content": "on Sunday"}]
        fifth = [*fourth, {"role": "assistant", "content": "Rain."}, {"role": "user", "content": "Thanks"}]
        facts = lambda root, state: (root / "memory" / "facts.md").write_text("- FACT-MARKER\n")   # noqa: E731
        seen, sent = self.spoken([(ASKED, False, None), ([*first, self.STOPPED[0]], True, facts), (third, True, None),
                                  (fourth, False, None), (fifth, False, None)])
        self.assertEqual(seen, ["new", "kept", "kept"])
        self.assertEqual(len(self.requests("thread/start")), 1)
        said = self.requests("turn/start")[3]["params"]["input"][0]["text"]
        for words in ("[operator]\nAnd tomorrow?", "before any of it was heard", "[operator]\nI mean in Milan", "on Sunday",
                      "FACT-MARKER"):                 # what the stopped message was the first to say is said again
            self.assertIn(words, said)
        self.assertNotIn("Weather in Rome?", said)
        self.assertNotIn("how this conversation reads now", self.requests("turn/start")[4]["params"]["input"][0]["text"])

    def test_the_same_answer_after_another_question_is_another_conversation(self):
        self.use([[{"text": "OK"}], [{"text": "Rain."}]])
        other = [{"role": "user", "content": "Weather in Milan?"}, {"role": "assistant", "content": "OK"}, AGAIN[-1]]
        seen, _ = self.spoken([(ASKED, False, None), (other, False, None)])
        self.assertEqual(len(self.requests("thread/start")), 2)
        self.assertIn("Weather in Milan?", str(self.requests("turn/start")[-1]))

    def test_a_changed_conversation_stopped_on_its_way_is_still_read_all_again(self):
        """Bug guarded: the request that said the conversation had changed was stopped before it came here, the next one
        said only that it came after a stop, and with the same last answer the old session went on, never told."""
        other = [{"role": "user", "content": "Weather in Milan?"}, {"role": "assistant", "content": "OK"}, self.STOPPED[0]]
        third = [*other, self.STOPPED[1], {"role": "user", "content": "at noon"}]
        for arrives in (False, True):       # when it did come, the session it opened goes on
            with self.subTest(arrives=arrives):
                self.use([[{"text": "OK"}], *([[{"text": "Unheard."}]] if arrives else []), [{"text": "Rain."}]])
                seen, _ = self.spoken([(ASKED, False, None), (other, True if arrives else "on its way", None), (third, False, None)])
                self.assertEqual(len(self.requests("thread/start")), 2)
                self.assertEqual(seen[-1], "kept" if arrives else "history")
                self.assertIn("Weather in Milan?", str(self.requests("turn/start")[1:]))
                self.doCleanups()
                self.setUp()

    def test_stopped_while_its_answer_was_being_kept(self):
        """Bug guarded (Codex review): what the finished reply had told the model counted as never said, and with an
        answer in the same words as the one before the session went on: a fact changed back was never told."""
        self.use([[{"text": "OK"}], [{"text": "OK"}], [{"text": "Rain."}]])
        first = [*ASKED, {"role": "assistant", "content": "OK"}]
        third = [*first, self.STOPPED[0], {"role": "assistant", "content": "OK"}, {"role": "user", "content": "in Milan"}]
        fact = lambda text: lambda root, state: (root / "memory" / "facts.md").write_text(text)   # noqa: E731
        seen, sent = self.spoken([(ASKED, False, fact("- ONE\n")), ([*first, self.STOPPED[0]], "shaft.talk.background.said", fact("- TWO\n")),
                                  (third, False, fact("- ONE\n"))])
        self.assertEqual(len(self.requests("thread/start")), 2)
        self.assertNotIn("TWO", str(sent[-1]))

    def test_stopped_while_it_answers_what_its_tools_found(self):
        self.use([[{"text": "Sunny."}], [{"call": 1, "tool": "list_files", "arguments": {"path": "."}}], [{"text": "Half"}],
                  [{"text": "Rain."}]])
        first = [*ASKED, {"role": "assistant", "content": "Sunny."}]
        seen, sent = self.spoken([(ASKED, False, None), ([*first, self.STOPPED[0]], "answering its tools", None),
                                  ([*first, *self.STOPPED, {"role": "user", "content": "in Milan"}], False, None)])
        self.assertEqual([m["role"] for m in sent[2]["messages"]][-2:], ["assistant", "tool"])
        self.assertEqual((seen[0], seen[-1]), ("new", "kept"))
        self.assertEqual(len(self.requests("thread/start")), 1)

    def test_stopped_before_the_model_was_asked(self):
        """Bug guarded: most of a day's stops came while memory was searched, and each cost the next message its session
        and what this one would have been the first to say (2026-12-27)."""
        for where in ("shaft.talk.recovery.unwritten_context", "shaft.talk._opened", "shaft.talk.agent.run"):
            with self.subTest(where):
                self.use([[{"text": "Sunny."}], [{"text": "Rain."}]])
                first = [*ASKED, {"role": "assistant", "content": "Sunny."}]
                facts = lambda root, state: (root / "memory" / "facts.md").write_text("- FACT-MARKER\n")   # noqa: E731
                seen, _ = self.spoken([(ASKED, False, None), ([*first, self.STOPPED[0]], where, facts),
                                       ([*first, *self.STOPPED, {"role": "user", "content": "in Milan"}], False, None)])
                self.assertEqual(seen, ["new", "kept"])
                said = self.requests("turn/start")[-1]["params"]["input"][0]["text"]
                self.assertIn("[operator]\nAnd tomorrow?", said)
                self.assertIn("FACT-MARKER", said)
                self.doCleanups()
                self.setUp()

    def test_stopped_right_after_the_session_was_opened(self):
        self.use([[{"text": "ok"}], [{"text": "Unheard."}], [{"text": "Rain."}], [{"text": "Bye."}]])
        begun = [*ASKED, {"role": "assistant", "content": "Sunny."}]
        third = [*begun, *self.STOPPED, {"role": "user", "content": "in Milan"}]
        seen, _ = self.spoken([([*begun, self.STOPPED[0]], True, None), (third, False, None),
                               ([*third, {"role": "assistant", "content": "Rain."}, {"role": "user", "content": "Thanks"}], False, None)],
                              opened=True)
        self.assertEqual(seen, ["kept", "kept"])
        self.assertEqual(len(self.requests("thread/start")), 1)

    def test_a_stopped_message_the_conversation_no_longer_has_starts_afresh(self):
        """The session heard words that were taken back: nothing in the request would tell it so."""
        self.use([[{"text": "Sunny."}], [{"text": "Unheard."}], [{"text": "Rain."}]])
        first = [*ASKED, {"role": "assistant", "content": "Sunny."}]
        seen, sent = self.spoken([(ASKED, False, None), ([*first, self.STOPPED[0]], True, None),
                                  ([*first, {"role": "user", "content": "And Milan?"}], False, None)])
        self.assertEqual(seen, ["new", "history"])
        self.assertNotIn("shaft_stopped", sent[-1])

    def test_rebuilt_prompts_open_a_new_codex_session_each_turn(self):
        """Control: the measuring instrument of the test above sees the bug when it is there (cold prompts)."""
        bodies, _ = two_turns(None)
        self.through_codex(bodies)
        self.assertEqual(len(self.requests("thread/start")), 2)


class AnswerLoopTest(unittest.TestCase):
    def test_each_request_is_answered_and_closed_by_its_own_marker(self):
        """Bug guarded: the supervisor waiting forever on a turn of the warm process (no end marker), a marker that
        arrives before the turn's events, or a request after an `end` line still answered."""
        answered = []

        def answer(cfg, state, client, req, held):
            answered.append((req["messages"][-1]["content"], id(held)))
            talk.JsonView().content_chunk(f"reply {len(answered)}")
            talk.JsonView().turn_end(1, "answer")

        lines = "".join(json.dumps(r) + "\n" for r in (request(ASKED), "not a request", request(AGAIN),
                                                        {"type": "end"}, request(ASKED)))
        out = io.StringIO()
        with mock.patch.object(talk, "answer", answer), mock.patch("sys.stdout", out):
            talk.answer_loop(None, None, None, io.StringIO(lines))
        events = [json.loads(line)["type"] for line in out.getvalue().splitlines()]
        self.assertEqual(events, ["content", "turn_end", "request_done", "content", "turn_end", "request_done"])
        self.assertEqual([a[0] for a in answered], ["Weather in Rome?", "And tomorrow?"])
        self.assertEqual(answered[0][1], answered[1][1])          # one `held` for the whole session

    def test_a_numbered_request_is_acknowledged_before_anything_else(self):
        """Bug guarded: the supervisor could not tell whether the agent had read a request, so a Stop sent before that was
        dropped (2026-12-28). An older supervisor numbers nothing and gets no event it does not know."""
        def answer(cfg, state, client, req, held):
            talk.JsonView().turn_end(1, "answer")

        out = io.StringIO()
        with mock.patch.object(talk, "answer", answer), mock.patch("sys.stdout", out):
            talk.answer_loop(None, None, None, io.StringIO(json.dumps({**request(ASKED), "request": 7}) + "\n"
                                                           + json.dumps(request(AGAIN)) + "\n"))
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(events[0], {"type": "request_taken", "request": 7})
        self.assertEqual([e["type"] for e in events], ["request_taken", "turn_end", "request_done", "turn_end",
                                                       "request_done"])

    def test_a_stop_ends_the_reply_not_the_process(self):
        """Bug guarded: the client's Stop (SIGINT to the agent) ending the warm process, or leaving its turn unclosed
        so the supervisor waited WARM_STOP_GRACE_S and then killed it."""
        calls = []

        def answer(cfg, state, client, req, held):
            calls.append(1)
            if len(calls) == 1:
                raise KeyboardInterrupt
            talk.JsonView().turn_end(1, "answer")

        out = io.StringIO()
        with mock.patch.object(talk, "answer", answer), mock.patch("sys.stdout", out):
            talk.answer_loop(None, None, None, io.StringIO(json.dumps(request(ASKED)) + "\n"
                                                           + json.dumps(request(AGAIN)) + "\n"))
        events = [json.loads(line)["type"] for line in out.getvalue().splitlines()]
        self.assertEqual(events, ["interrupted", "request_done", "turn_end", "request_done"])

    def test_the_real_agent_answers_two_turns_and_a_stop_in_one_process(self):
        """Bug guarded: `python -m shaft answer --loop` itself (not a stand-in) ending after one reply, dying on the
        client's Stop (SIGINT to its group), or answering the turn after a Stop with the stopped reply's leftovers."""
        import signal
        root = Path(tempfile.mkdtemp(prefix="shaft-loop-"))
        self.addCleanup(__import__("shutil").rmtree, root, True)
        for folder in ("self", "memory", "inbox", ".tmp"):
            (root / folder).mkdir()
        fake = FakeLLM([{"content": "x" * 400, "delay": 0.05}, {"content": "Cloudy."}])
        self.addCleanup(fake.close)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "SHAFT_ROOT": str(root), "LLM_BASE_URL": fake.url,
               "LLM_MODEL": "fake"}
        agent = subprocess.Popen([sys.executable, "-E", "-s", "-m", "shaft", "answer", "--loop"], cwd=TEMPLATE, env=env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 bufsize=1, start_new_session=True)
        self.addCleanup(lambda: agent.poll() is None and agent.kill())

        def turn(messages, stop_at_content=False) -> list:
            agent.stdin.write(json.dumps(request(messages)) + "\n")
            agent.stdin.flush()
            got = []
            while True:
                ev = json.loads(agent.stdout.readline())
                got.append((ev["type"], ev.get("text")))
                if ev["type"] == "content" and stop_at_content and len(got) < 50:
                    stop_at_content = False
                    os.killpg(agent.pid, signal.SIGINT)              # the client's Stop, as the API sends it
                if ev["type"] == "request_done":
                    return got
        first = [t for t, _ in turn(ASKED, stop_at_content=True)]
        self.assertEqual(first[-2:], ["interrupted", "request_done"])
        self.assertNotIn("turn_end", first)
        second = turn(AGAIN)
        self.assertEqual([t for t in second if t[0] == "content"], [("content", "Cloudy.")])
        self.assertEqual(second[-2:], [("turn_end", None), ("request_done", None)])
        self.assertIsNone(agent.poll())                                    # still up between turns
        agent.stdin.close()
        self.assertEqual(agent.wait(10), 0)                                # EOF ends it, cleanly
        self.assertEqual(fake.requests[0]["messages"][0]["content"], fake.requests[1]["messages"][0]["content"])

    def test_the_agent_accepts_the_loop_argument_the_api_sends(self):
        """Bug guarded (as test_api's for `answer`): the API starting `answer --loop` and the agent's parser rejecting
        it, every voice turn then failing with exit 2."""
        empty = tempfile.mkdtemp(prefix="shaft-args-")       # no config: it stops after parsing the arguments
        self.addCleanup(shutil.rmtree, empty, True)
        r = subprocess.run([sys.executable, "-E", "-s", "-m", "shaft", "answer", "--loop"], cwd=TEMPLATE,
                           env={"SHAFT_ROOT": empty, "PATH": "/usr/bin:/bin"}, input="", capture_output=True, text=True)
        for rejection in ("unrecognized arguments", "invalid choice"):
            self.assertNotIn(rejection, r.stderr)
        self.assertIn("config error", r.stderr)


if __name__ == "__main__":
    unittest.main()

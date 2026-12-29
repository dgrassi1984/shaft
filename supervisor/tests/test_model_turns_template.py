"""Plan-channel tool continuations must not spend the instance's model-turn budget."""
from __future__ import annotations

import copy
import io
import json
import os
import threading
import unittest
from unittest import mock

from supervisor import cloudllm, planchannel
from supervisor.tests.test_autonomy_gaps_template import InstanceFixture
from shaft import agent, pausing
from shaft.llm import Client, Reply
from shaft.tools import Toolbox, _spec


class ModelTurnsTest(InstanceFixture, unittest.TestCase):
    def run_flags(self, flags, limit, *, pause_at=None):
        channel = planchannel.Channel.__new__(planchannel.Channel)
        channel._cv = threading.Condition()
        channel._closed = False
        seen, selected = [], []

        def select(body):
            seen.append(copy.deepcopy(body))
            if pause_at is not None and len(seen) == pause_at:
                raise pausing.Paused()
            i = len(selected)
            step = planchannel.Step("codex/fake", "anchor")
            step.calls = [{"id": str(i), "type": "function", "function": {"name": "tick", "arguments": "{}"}}]
            step.finish = "tool_calls"
            step.usage_received = not flags[i]
            step.event.set()
            selected.append(step)
            return step

        channel._select = select

        def call(messages, tools=None):
            data = channel.complete({"messages": messages, "tools": tools})
            reply = Reply("")
            Client._read_stream(io.BytesIO(cloudllm.as_sse(data)), reply, None, None)
            return reply

        out = agent.run(None, [{"role": "user", "content": "work"}], Toolbox(self.root),
                        max_tokens=100, purpose="test", max_steps=limit, call=call,
                        controls={"tick": agent.Control(_spec("tick", "tick", {}), lambda _: "ok", repeatable=True)},
                        wrap_up="Finish now.")
        return out, seen

    def test_twelve_codex_replies_spend_three_model_turns(self):
        out, seen = self.run_flags([True, True, True, False] * 3, 3)
        self.assertEqual((out.steps, out.ended_by, len(seen), len(out.transcript)), (3, "steps", 12, 12))
        ledgers = [m["content"] for b in seen for m in b["messages"][-1:] if m["role"] == "tool"]
        for n in (1, 2, 3):
            self.assertTrue(any(f"step {n} of 3" in s for s in ledgers))
        self.assertEqual(sum(m["content"].startswith("[supervisor] You have")
                             for m in seen[-1]["messages"] if m["role"] == "user"), 1)
        self.assertEqual(out.wrapped_up, "steps")

    def test_provider_without_same_turn_flag_counts_each_reply(self):
        calls = []
        def call(messages, tools=None):
            calls.append(1)
            return Reply("", tool_calls=[{"id": str(len(calls)), "name": "tick", "arguments": "{}"}])
        out = agent.run(None, [], Toolbox(self.root), max_tokens=100, purpose="test", max_steps=3, call=call,
                        controls={"tick": agent.Control(_spec("tick", "tick", {}), lambda _: "ok", repeatable=True)})
        self.assertEqual((out.steps, len(calls)), (3, 3))

    def test_eleven_flagged_replies_force_one_counted_step(self):
        out, seen = self.run_flags([True] * 11, 1)
        self.assertEqual((out.steps, len(seen)), (1, 11))

    def test_pause_redoes_continuation_without_spending_step(self):
        with mock.patch.object(pausing, "wait_while_paused"):
            out, seen = self.run_flags([True, False], 1, pause_at=2)
        self.assertEqual((out.steps, len(seen), len(out.transcript)), (1, 3, 2))

    def _paused_batch(self, max_steps, again=(2,)):
        """Three calls in one step, a pause requested while the first runs: (outcome, what ran, messages)."""
        pause = self.root / ".tmp" / f"pause-{os.getpid()}"
        ack = self.root / ".tmp" / f"paused-{os.getpid()}"
        ran, messages = [], []

        def tick(args):
            ran.append(args["n"])
            if args["n"] == 1 and not ack.exists() and len(ran) == 1:
                pause.write_text("now")
            return f"result {args['n']}"

        def resume(_):
            self.assertTrue(ack.exists())
            self.assertEqual(ran, [1])             # acknowledged before the second call
            self.assertEqual(json.loads((self.root / ".tmp" / "cycle.json").read_text())["phase"], "paused")
            pause.unlink()

        def batch(*ns):
            return Reply("", tool_calls=[{"id": f"{n}", "name": "tick", "arguments": json.dumps({"n": n})} for n in ns])
        call = mock.Mock(side_effect=[batch(1, 2, 3), batch(*again), Reply("done")])
        with mock.patch.dict(pausing._state, installed=True, cycle=True, requested=False, in_call=False), \
             mock.patch.object(pausing.time, "sleep", side_effect=resume) as wait:
            out = agent.run(None, messages, Toolbox(self.root), max_tokens=100, purpose="test", max_steps=max_steps,
                            call=call,
                            controls={"tick": agent.Control(_spec("tick", "tick", {"n": {"type": "integer"}}), tick)})
        wait.assert_called_once()
        return out, ran, [m["content"] for m in messages if m["role"] == "tool"]

    def test_pause_between_tool_calls_in_one_step_2026_12_18(self):
        """2026-12-18: a step's seven calls all ran before the pause was seen, six minutes with the operator waiting.
        The calls left were chosen before the conversation: they are answered, not run, and chosen again."""
        out, ran, results = self._paused_batch(max_steps=5)
        self.assertEqual(out.ended_by, "answer")
        self.assertEqual(ran, [1, 2])              # 2 asked again by the next step, 3 not
        self.assertEqual(len(results), 4)          # every call has its result
        self.assertEqual(results[1], agent.OVERTAKEN)
        self.assertTrue(results[2].startswith(agent.OVERTAKEN))   # the step's last result also carries the ledger

    def test_the_same_call_runs_again_after_a_pause(self):
        """A file read before the conversation may read differently after it: it is no repetition."""
        out, ran, _ = self._paused_batch(max_steps=5, again=(1,))
        self.assertEqual((out.ended_by, ran), ("answer", [1, 1]))

    def test_a_pause_in_the_last_turn_still_runs_what_was_chosen(self):
        """No later step could ask for finish_cycle again."""
        _, ran, results = self._paused_batch(max_steps=1)
        self.assertEqual(ran, [1, 2, 3])
        self.assertFalse(any(r.startswith(agent.OVERTAKEN) for r in results))

    def test_warning_counts_model_turns_including_current_continuation(self):
        out, seen = self.run_flags([False] * 8 + [True, False, False, False], 11)
        for body in seen[8:10]:
            self.assertIn("3 turns left", body["messages"][-1]["content"])
        self.assertEqual(out.steps, 11)

    def test_same_turn_flag_parsed_from_nonstream_reply(self):
        data = {"choices": [{"message": {"content": "", "tool_calls": [
            {"id": "1", "function": {"name": "tick", "arguments": "{}"}}]}, "finish_reason": "tool_calls"}],
                "shaft_same_turn": True}
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
            reply = Client("http://fake/v1", "m", "", 1, self.root / "usage.jsonl").complete([], 100, "test")
        self.assertIs(reply.same_turn, True)
        self.assertEqual(reply.tool_calls[0]["name"], "tick")

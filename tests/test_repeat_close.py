"""A live cycle that makes the kept making the same call in a row still gets a turn to finish."""
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global agent, Reply, Toolbox
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent = importlib.import_module("shaft.agent")
    Reply = importlib.import_module("shaft.llm").Reply
    Toolbox = importlib.import_module("shaft.tools").Toolbox


ADD = ("append_file", {"path": "notes/a.md", "content": "x\n"})   # it acts: a repeat is never run
FINISH = ("finish_cycle", {})


class RepeatCloseTest(unittest.TestCase):
    def cycle(self, *turns, same_turns=0, **args):
        """Run turns of calls; returns the outcome, the tools offered per turn and the messages of the last turn."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        turns, self.offered, self.told, self.finished = list(turns), [], [], []

        def call(messages, tools=None):
            self.offered.append({t["function"]["name"] for t in tools} if tools else None)
            self.told.append([dict(m) for m in messages])
            calls = turns.pop(0)
            return Reply("", same_turn=len(self.offered) <= same_turns, tool_calls=[{"id": f"{len(turns)}-{i}", "name": n, "arguments": json.dumps(a)}
                                         for i, (n, a) in enumerate(calls)])

        spec = {"type": "function", "function": {"name": "finish_cycle", "parameters": {"type": "object",
                                                                                        "properties": {}}}}
        control = agent.Control(spec, lambda a: self.finished.append(a) or "finished", stops=True)
        self.box = Toolbox(root)
        return agent.run(None, [{"role": "user", "content": "go"}], self.box, max_tokens=100, purpose="live",
                         max_steps=20, controls={"finish_cycle": control}, call=call, wrap_up="Finish now.", **args)

    def test_the_third_identical_call_leaves_one_turn_to_finish(self):
        out = self.cycle([ADD], [ADD], [ADD, ("read_file", {"path": "a"})], [FINISH], close_on_repeat=True)
        self.assertEqual((out.ended_by, out.wrapped_up), ("control", "repeating"))
        self.assertEqual(len(self.finished), 1)
        self.assertEqual(self.offered[-1], {"finish_cycle"})   # nothing else can be called
        self.assertIn("kept making the same call", self.told[-1][-1]["content"])
        self.assertEqual([e["result"] for e in self.box.log if e["tool"] == "read_file"], [])
        asked = {c["id"] for m in self.told[-1] for c in m.get("tool_calls", [])}
        answered = [m["tool_call_id"] for m in self.told[-1] if m["role"] == "tool"]
        self.assertEqual(sorted(asked), sorted(answered))      # every call has one answer, or a provider refuses

    def test_repeating_again_in_that_turn_ends_as_repeating(self):
        for last in ([ADD], []):
            with self.subTest(last=last):
                out = self.cycle([ADD], [ADD], [ADD], last, [FINISH], close_on_repeat=True)
                self.assertEqual(len(self.offered), 4)
                self.assertEqual(self.finished, [])
                self.assertEqual(out.ended_by, "repeating" if last else "answer")

    def test_a_finish_before_the_repeat_still_counts(self):
        out = self.cycle([ADD], [ADD], [ADD], [FINISH, ADD], close_on_repeat=True)
        self.assertEqual(out.ended_by, "control")

    def test_after_an_unfinished_plan_turn_the_closing_turn_is_a_new_one(self):
        out = self.cycle([ADD], [ADD], [ADD], [FINISH], same_turns=3, close_on_repeat=True)
        self.assertEqual((out.ended_by, out.steps), ("control", 2))

    def test_without_it_the_third_call_ends_the_run(self):   # a sleep: the supervisor runs it again
        out = self.cycle([ADD], [ADD], [ADD], [FINISH])
        self.assertEqual((out.ended_by, len(self.offered)), ("repeating", 3))


if __name__ == "__main__":
    unittest.main()

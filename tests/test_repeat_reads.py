"""The same call again: one that reads returns the real result, one that acts is never run twice, and a conversation
that keeps repeating still gets an answer."""
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global agent, loopguard, Reply, Toolbox
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent = importlib.import_module("shaft.agent")
    loopguard = importlib.import_module("shaft.loopguard")
    Reply = importlib.import_module("shaft.llm").Reply
    Toolbox = importlib.import_module("shaft.tools").Toolbox


READ = ("read_file", {"path": "notes/shed.md"})
STATUS = ("cloud_read", {"device": "mower"})
ANSWER = "The note is up to date."


class RepeatReadsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "notes").mkdir()
        (self.root / "notes" / "shed.md").write_text("- [ ] paint the door\n")

    def reply(self, *turns, results=None, **args):
        """Run a conversation's turns (a call, a list of calls, or words). `results`: what each run call returns, in
        place of the tools'. Returns the outcome, with what each model turn was offered and told."""
        turns, self.offered, self.told = list(turns), [], []

        def call(messages, tools=None):
            self.offered.append([] if tools == [] else "all" if tools is None else tools)
            self.told.append([dict(m) for m in messages])
            now = turns.pop(0)
            if isinstance(now, Reply):
                return now
            if isinstance(now, str):
                return Reply(now)
            now = [now] if isinstance(now, tuple) else now
            return Reply("", tool_calls=[{"id": f"{len(turns)}-{i}", "name": n, "arguments": json.dumps(a)}
                                         for i, (n, a) in enumerate(now)])

        self.box = Toolbox(self.root)
        self.messages = [{"role": "user", "content": "go"}]
        if results is not None:
            self.enterContext(mock.patch.object(self.box, "_dispatch", side_effect=results))
        return agent.run(None, self.messages, self.box, max_tokens=100, purpose="talk", call=call,
                         **{"answer_on_repeat": "Answer now.", "max_steps": 0, "ledger": False, **args})

    def results(self):
        return [m["content"] for m in self.messages if m["role"] == "tool"]

    def test_a_document_of_the_archive_is_read_again_and_a_change_to_it_is_not_made_twice(self):
        for name, times in (("archive_find", 2), ("archive_read", 2), ("archive_save", 1), ("archive_label", 1), ("archive_link", 1)):
            with self.subTest(name):
                self.assertEqual(name in loopguard.READS, times == 2)

    def test_the_prompt_tells_of_the_archive_only_with_its_tools(self):
        prompts = importlib.import_module("shaft.prompts")
        config, state = (importlib.import_module(f"shaft.{m}") for m in ("config", "state"))
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        cfg, state = config.Config(self.root, {**values, "NAME": "wisp", "CONTEXT_CHARS": 0}), state.State(self.root)
        for tools, finds, saves in (("read_file", False, False), ("archive_find, archive_read", True, False),
                                    ("archive_find, archive_read, archive_save", True, True)):
            text = prompts.system_prompt(state, cfg, "", tools)
            self.assertEqual(("with archive_find and archive_read" in text, "archive_save makes" in text), (finds, saves))
            self.assertNotIn("archive_label", text)
        self.assertIn("archive_label puts", prompts.system_prompt(state, cfg, "", "archive_find, archive_save, archive_label, archive_link"))

    def test_a_note_read_three_times_is_returned_each_time_and_the_reply_goes_on(self):
        out = self.reply(READ, READ, READ, ANSWER)
        self.assertEqual((out.ended_by, out.reply.content), ("answer", ANSWER))
        self.assertEqual(self.results(), ["- [ ] paint the door\n"] * 3)   # what a script reads is what it may save

    def test_a_status_asked_for_again_shows_the_change(self):
        out = self.reply(STATUS, STATUS, STATUS, "It runs.", results=["starting", "starting", "running"])
        self.assertEqual((out.ended_by, self.results()), ("answer", ["starting", "starting", "running"]))

    def test_a_read_that_never_changes_is_a_loop_and_is_still_answered(self):
        runs = agent.SAME_READ_LIMIT + 1
        out = self.reply(*[READ] * (runs + 1), ANSWER)
        self.assertEqual((out.ended_by, out.reply.content, out.wrapped_up), ("answer", ANSWER, "repeating"))
        self.assertEqual(self.offered[-1], [])                              # words only
        self.assertEqual(self.told[-1][-1]["content"], "[runtime] Answer now.")
        self.assertEqual([e["result"] for e in self.box.log].count(agent.NOT_RUN), 1)
        self.assertEqual(len(self.box.log), runs + 1)

    def test_a_loop_of_changing_reads_ends_too(self):
        many = [str(n) for n in range(100)]
        self.reply(*[STATUS] * (agent.READ_AGAIN_LIMIT + 2), ANSWER, results=many)
        self.assertEqual(len(self.results()), agent.READ_AGAIN_LIMIT + 2)
        self.assertEqual(self.results()[-1], agent.REPEATED_STOP)

    def test_times_ids_and_the_name_of_a_saved_result_are_no_change(self):
        same = loopguard.same_result
        self.assertTrue(same("on at 2026-01-02T10:00:00", "on at 2026-01-02T10:00:09"))
        self.assertTrue(same("saved to .tmp/outputs/output-ab_1.txt", "saved to .tmp/outputs/output-zz9.txt"))
        self.assertFalse(same("on", "off"))
        self.assertFalse(same(None, "on"))

    def test_a_call_that_acts_is_run_once_and_the_reply_is_still_answered(self):
        for act in (("append_file", {"path": "notes/shed.md", "content": "x\n"}),
                    ("send_message", {"to": "operator", "text": "hi"}),
                    ("http_request", {"method": "post", "url": "https://example.com/orders"}),
                    ("http_request", {"url": "https://example.com/a", "save_to": "notes/a"}),
                    ("history", {"path": "notes/shed.md", "save_as": "notes/old.md"}),
                    ("a_tool_nobody_named", {})):
            with self.subTest(act=act[0]):
                out = self.reply(act, act, act, ANSWER, results=["done", "RAN TWICE", "RAN TWICE"])
                self.assertEqual((out.ended_by, out.reply.content), ("answer", ANSWER))
                self.assertEqual(self.results()[0], "done")
                self.assertNotIn("RAN TWICE", self.results())

    def test_a_plugin_named_like_a_read_may_act(self):
        folder = self.root / "plugins" / "mail_read"
        folder.mkdir(parents=True)
        (folder / "plugin.json").write_text(json.dumps({"name": "mail_read", "description": "Mine."}))
        self.reply(("mail_read", {}), ("mail_read", {}), ANSWER, results=["done", "RAN TWICE"])
        self.assertNotIn("RAN TWICE", self.results())

    def test_what_is_called_in_the_answering_turn_is_not_run(self):
        act = ("append_file", {"path": "notes/shed.md", "content": "x\n"})
        other = ("append_file", {"path": "notes/shed.md", "content": "y\n"})
        out = self.reply(act, act, act, [other, READ])
        self.assertEqual(out.ended_by, "repeating")
        self.assertEqual((self.root / "notes" / "shed.md").read_text(), "- [ ] paint the door\nx\n")
        asked = [c["id"] for m in self.messages for c in m.get("tool_calls", [])]
        self.assertEqual(asked, [m["tool_call_id"] for m in self.messages if m["role"] == "tool"])

    def test_silence_in_the_answering_turn_is_not_an_answer(self):
        act = ("append_file", {"path": "notes/shed.md", "content": "x\n"})
        self.assertEqual(self.reply(act, act, act, " ").ended_by, "repeating")

    def test_nothing_is_added_to_a_note_read_again(self):
        # The loop guard's advice and the ledger join a result: a script that saves what it read would save them.
        self.reply(*[READ] * agent.SAME_READ_LIMIT, ANSWER, ledger=True)
        given = [[m["content"] for m in told if m["role"] == "tool"][-1] for told in self.told[1:]]
        self.assertIn("[runtime]", given[0])
        self.assertEqual(set(given[1:]), {"- [ ] paint the door\n"})

    def test_a_note_that_starts_like_a_held_call_does_not_switch_the_guard_off(self):
        (self.root / "notes" / "shed.md").write_text("(held, not run yet) paint\n")
        self.reply(*[READ] * (agent.SAME_READ_LIMIT + 2), ANSWER)
        self.assertEqual(self.results()[-1], agent.REPEATED_STOP)

    def test_at_the_last_step_it_still_answers_and_every_call_has_a_result(self):
        act = ("append_file", {"path": "notes/shed.md", "content": "x\n"})
        out = self.reply(act, act, [act, READ], ANSWER, max_steps=3)
        self.assertEqual((out.ended_by, out.reply.content), ("answer", ANSWER))
        asked = [c["id"] for m in self.messages for c in m.get("tool_calls", [])]
        self.assertEqual(asked, [m["tool_call_id"] for m in self.messages if m["role"] == "tool"])

    def test_paid_searches_and_reads_that_file_something_are_not_run_again(self):
        for name in ("web_search", "remarkable_read", "describe_image", "ssh_approved", "run"):
            self.assertFalse(loopguard.only_reads(name, "{}"), name)

    def test_the_loop_guards_advice_is_not_added_to_a_note_read_again(self):
        guard = loopguard.Guard("on", 2)
        with mock.patch.object(guard, "observe", return_value="\nADVICE"), \
                mock.patch.object(loopguard, "Guard", return_value=guard):
            self.reply(READ, READ, READ, ANSWER)
        self.assertEqual(self.results(), ["- [ ] paint the door\n\nADVICE"] + ["- [ ] paint the door\n"] * 2)

    def test_a_change_starts_the_count_of_unchanged_reads_again(self):
        same = agent.SAME_READ_LIMIT
        seen = ["starting"] * same + ["running"] * same
        out = self.reply(*[STATUS] * len(seen), "It runs.", results=seen)
        self.assertEqual((out.ended_by, self.results()), ("answer", seen))

    def test_another_call_in_between_starts_the_count_again(self):
        again = [READ] * agent.SAME_READ_LIMIT
        out = self.reply(*again, STATUS, *again, ANSWER, results=["same"] * (len(again) * 2 + 1))
        self.assertEqual((out.ended_by, set(self.results())), ("answer", {"same"}))

    def test_a_cycle_closes_on_a_loop_of_reads_and_a_sleep_ends(self):
        loop = [READ] * (agent.SAME_READ_LIMIT + 2)
        out = self.reply(*loop, "Report.", answer_on_repeat="", close_on_repeat=True, wrap_up="Finish now.",
                         max_steps=50)
        self.assertEqual((out.wrapped_up, out.reply.content), ("repeating", "Report."))
        out = self.reply(*loop, answer_on_repeat="")
        self.assertEqual((out.ended_by, self.results()[-1]), ("repeating", agent.REPEATED_STOP))

    def test_words_beside_a_call_in_the_answering_turn_are_not_the_answer(self):
        act = ("append_file", {"path": "notes/shed.md", "content": "x\n"})
        call = Reply("Let me look.", tool_calls=[{"id": "z", "name": "read_file", "arguments": "{}"}])
        self.assertEqual(self.reply(act, act, act, call).ended_by, "repeating")

    def test_which_calls_only_read(self):
        for name, args in (("http_request", '{"url": "https://example.com"}'), ("http_request", '{"method": "head"}'),
                           ("history", '{"path": "notes/shed.md"}'), ("read_file", "{}")):
            self.assertTrue(loopguard.only_reads(name, args), (name, args))
        for args in ("{bad", "[]"):
            self.assertFalse(loopguard.only_reads("http_request", args), args)


if __name__ == "__main__":
    unittest.main()

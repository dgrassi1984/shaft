"""A rewrite chosen before the newest read came back never overwrites what another run of mine wrote in between."""
import importlib
import itertools
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global agent, background, talk, LLMError, Reply, Toolbox
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent, background, talk, llm = (importlib.import_module(f"shaft.{n}") for n in ("agent", "background", "talk", "llm"))
    LLMError, Reply = llm.LLMError, llm.Reply
    Toolbox = importlib.import_module("shaft.tools").Toolbox


OLD = "- paint the door\n"
EDITED = OLD + "- oil the lock\n"            # a reply added the lock
STALE = "- paint the door: done\n"
MERGED = STALE + "- oil the lock\n"
NOTES = ("notes/shed.md", "notes/docs/shed.md")


class RereadAndRewriteTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(background, "overlapped", return_value=True))   # another run was at work

    def work(self, path, *answers, first=OLD, then=EDITED, prompt=False, controls=None):
        """Run a cycle whose model gives these answers: lists of calls, each (tool, arguments), or "edit" where a
        reply edits the file. A tuple of lists is one answer handed over call by call, as a script's calls are."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = root / path
        self.file.parent.mkdir(parents=True)
        self.file.write_text(first)
        (root / "memory").mkdir(exist_ok=True)
        (root / "memory" / "journal.md").write_text("## 2026-01-02 10:00 — Live cycle\n\nPainted.\n")
        self.box = Toolbox(root)
        if prompt:                # my prompt shows the file as it is now
            self.box.saw_mind()
        steps = []
        for answer in answers:
            parts = answer if isinstance(answer, tuple) else (answer,)
            steps += [(part, part != "edit" and i > 0) for i, part in enumerate(parts)]

        def call(messages, tools=None):
            while steps and steps[0][0] == "edit":
                steps.pop(0)
                self.file.write_text(then)
            if not steps:
                return Reply("done")
            calls, goes_on = steps.pop(0)
            return Reply("", same_turn=goes_on, tool_calls=[
                {"id": f"{len(steps)}-{i}", "name": name, "arguments": json.dumps(args)} for i, (name, args) in enumerate(calls)])
        agent.run(None, [{"role": "user", "content": "go"}], self.box, max_tokens=9, purpose="live", max_steps=0, call=call,
                  controls=controls)
        return [e["result"] for e in self.box.log]

    def calls(self, path):
        return (("read_file", {"path": path}), ("list_files", {"path": "notes"}),
                lambda text: ("write_file", {"path": path, "content": text, "replace": True}))

    def test_read_and_rewrite_in_one_answer(self):
        for path in NOTES:
            read, other, write = self.calls(path)
            for between in ([], [[other]]):
                with self.subTest(path, between=bool(between)):
                    results = self.work(path, [read], *between, "edit", [read, write(STALE)])
                    self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                    self.assertIn("in your next step", results[-1])
                    self.assertEqual(self.file.read_text(), EDITED)

    def test_the_next_answer_can_write(self):
        for path in NOTES:
            read, other, write = self.calls(path)
            for again in ([write(MERGED)], [read, write(MERGED)], ([read], [write(MERGED)])):
                with self.subTest(path, again=again):
                    results = self.work(path, [read], [other], "edit", [read, write(STALE)], again)
                    self.assertTrue(results[-1].startswith("wrote"), results[-1])
                    self.assertEqual(self.file.read_text(), MERGED)

    def test_a_script_whose_calls_come_one_by_one(self):
        for path in NOTES:
            read, other, write = self.calls(path)
            with self.subTest(path):
                results = self.work(path, [read], [other], "edit", ([read], [other], [write(STALE)]))
                self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                self.assertEqual(self.file.read_text(), EDITED)
                results = self.work(path, [read], [other], "edit", ([read], [write(STALE)]), ([read], [write(MERGED)]))
                self.assertEqual(self.file.read_text(), MERGED)

    def test_a_long_script_does_not_wear_the_check_out(self):
        for path in NOTES:
            read, other, write = self.calls(path)
            many = [[other], [("list_files", {"path": "."})]] * 8
            with self.subTest(path):
                results = self.work(path, [read], [other], "edit", ([read], *many, [write(STALE)]))
                self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                self.assertEqual(self.file.read_text(), EDITED)
                # a channel that never says an answer is over does not refuse it for good
                self.work(path, [read], [other], "edit", ([read], [write(STALE)], *many, [write(MERGED)]))
                self.assertEqual(self.file.read_text(), MERGED)

    def test_the_same_write_runs_once_its_read_was_seen(self):
        """A script merged the edit rightly; its write is refused, and the next answer sends the very same one."""
        for path in NOTES:
            read, other, write = self.calls(path)
            with self.subTest(path):
                results = self.work(path, [read], [other], "edit", ([read], [write(MERGED)], [write(MERGED)]), [write(MERGED)])
                self.assertTrue(results[-3].startswith("ERROR: not written. "), results[-3])
                self.assertNotIn("wrote", results[-2])          # the same call again in the same answer is still not run
                self.assertTrue(results[-1].startswith("wrote"), results[-1])
                self.assertEqual(self.file.read_text(), MERGED)

    def test_a_first_read_beside_its_rewrite(self):
        """I may know the file from my prompt: with another run at work, what I chose may be older than what I read."""
        read, _, write = self.calls(NOTES[0])
        self.assertTrue(self.work(NOTES[0], [read, write(STALE)])[-1].startswith("ERROR: not written. "))
        with mock.patch.object(background, "overlapped", return_value=False):       # alone: nobody else can have written
            self.assertTrue(self.work(NOTES[0], [read, write(STALE)])[-1].startswith("wrote"))

    def test_a_conversation_i_waited_for_may_have_written(self):
        read, other, write = self.calls(NOTES[0])
        pauses = iter([False] * 4 + [True])
        with mock.patch.object(background, "overlapped", return_value=False), \
                mock.patch.object(agent.pausing, "requested", lambda: next(pauses, False)), \
                mock.patch.object(agent.pausing, "wait_while_paused", lambda: None):
            results = self.work(NOTES[0], [read], [other], "edit", [read, write(STALE)])
        self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
        self.assertEqual(self.file.read_text(), EDITED)

    def test_a_file_changed_again_after_the_read_is_read_again(self):
        read, _, write = self.calls(NOTES[0])
        self.work(NOTES[0], [read])
        self.file.write_text(EDITED)
        self.box.begin_step(2)
        self.box.run("read_file", json.dumps(read[1]))
        self.file.write_text(EDITED + "- sweep\n")
        result = self.box.run("write_file", json.dumps(write(STALE)[1]))
        self.assertIn("Read it with read_file", result)

    def test_a_newer_edit_is_refused_anew(self):
        """The count that ends a refusal is of one version: a second edit, read just before it ran out, starts another."""
        read, _, write = self.calls(NOTES[0])
        self.work(NOTES[0], [read])
        step = lambda call: (self.box.begin_step(1, goes_on=True), self.box.run(call[0], json.dumps(call[1])))[1]   # noqa: E731
        self.file.write_text(EDITED)
        step(read)
        self.assertTrue(step(write(STALE)).startswith("ERROR"))
        for _ in range(8):
            step(("list_files", {}))
        self.file.write_text(EDITED + "- sweep\n")
        step(read)
        for _ in range(3):
            self.assertTrue(step(write(MERGED)).startswith("ERROR: not written. "))

    def test_reading_and_writing_by_turns_is_not_refused_for_good(self):
        read, _, write = self.calls(NOTES[0])
        self.work(NOTES[0], [read])
        self.file.write_text(EDITED)
        for _ in range(8):
            for call in (read, write(MERGED)):
                self.box.begin_step(1, goes_on=True)
                result = self.box.run(call[0], json.dumps(call[1]))
        self.assertEqual(self.file.read_text(), MERGED, result)

    def test_the_same_write_of_a_deleted_document_runs_when_asked_again(self):
        path = NOTES[1]
        read, _, write = self.calls(path)
        delete = mock.Mock(side_effect=lambda **_: self.file.unlink() or "ok")
        with mock.patch.object(Toolbox, "_t_list_files", lambda box, **a: delete()):
            results = self.work(path, [read], [("list_files", {})], [write(STALE)], [write(STALE)])
        self.assertIn("is gone", results[-2])
        self.assertTrue(results[-1].startswith("wrote"), results[-1])

    def test_what_a_dropped_reply_read_is_not_seen(self):
        """The model failed after the read: the conversation goes on without that turn, and does not know the edit."""
        read, _, write = self.calls(NOTES[0])
        self.work(NOTES[0], [read])
        self.file.write_text(EDITED)
        call = {"id": "1", "name": read[0], "arguments": json.dumps(read[1])}
        client = mock.Mock()
        client.stream.side_effect = [Reply("", tool_calls=[call]), Reply("", tool_calls=[{**call, "id": "2", "name": "list_files",
                                     "arguments": "{}"}]), LLMError("no answer")]
        cfg = mock.Mock(MAX_TOKENS_TALK=9, MAX_STEPS_TALK=0, TALK_REPLY_CALLS=0, TALK_REPLY_S=0, LOOP_GUARD="off",
                        LOOP_EFFECT_ROUNDS=9, RESULTS_KEEP_TURNS=0)
        self.assertIsNone(talk._respond(client, cfg, self.box, [{"role": "user", "content": "go"}], mock.Mock()))
        self.assertEqual(client.stream.call_count, 3)
        self.box.begin_step(1)
        self.assertTrue(self.box.run("write_file", json.dumps(write(STALE)[1])).startswith("ERROR: not written. "))

    def test_another_write_after_a_refused_one_is_not_run_twice(self):
        path = NOTES[1]
        read, _, write = self.calls(path)
        add = ("append_file", {"path": "notes/log.md", "content": "- swept"})
        with mock.patch.object(Toolbox, "_t_list_files", lambda box, **a: self.file.unlink() or "ok"):
            self.work(path, [read], [("list_files", {})], [write(STALE), add], [add])
        self.assertEqual((self.file.parents[2] / "notes/log.md").read_text(), "- swept\n")

    def test_no_action_after_a_refused_write_runs_twice(self):
        """Bug guarded: a task queued in the answer of a refused write, and asked for again at the start of the next, was
        queued twice."""
        path = NOTES[0]
        read, other, write = self.calls(path)
        for repeatable in (False, True):
            ran = []
            spec = {"type": "function", "function": {"name": "queue", "parameters": {"type": "object", "properties": {}}}}
            controls = {"queue": agent.Control(spec, lambda a: ran.append("queue") or "queued"),
                        "plan": agent.Control({**spec, "function": {**spec["function"], "name": "plan"}}, lambda a: "planned",
                                              repeatable=repeatable)}
            queue = ("queue", {"task": "oil the lock"})
            for step in ([read, write(STALE), queue], ([read], [write(STALE)], [queue]), [read, write(STALE), ("plan", {}), queue]):
                ran.clear()
                with self.subTest(step=len(step), repeatable=repeatable):
                    self.work(path, [read], [other], "edit", step, [queue], controls=controls)
                    self.assertEqual(ran, ["queue"])
        with mock.patch.object(Toolbox, "_run_plugin", lambda *_: ran.append("plugin") or "ERROR: not written, but sent"):
            ran.clear()
            real = Toolbox._discover_plugins
            with mock.patch.object(Toolbox, "_discover_plugins", lambda box: {**real(box), "clip": {**spec, "function": {**spec["function"], "name": "clip"}}}):
                self.work(path, [read], [other], "edit", [read, write(STALE), ("clip", {})], [("clip", {})])
            self.assertEqual(ran, ["plugin"])

    @classmethod
    def setUpClass(cls):
        size = importlib.import_module("shaft.tools").MAX_RESULT_CHARS           # an instance may read more at once
        lines = (f"- line {i} of the shed's long list\n" for i in itertools.count())
        cls.LONG = ""
        while len(cls.LONG) < 2.9 * size:                                        # read in more than two parts
            cls.LONG += next(lines)
        cls.LONGER = cls.LONG + "- oil the lock\n"

    def parts(self, path):
        """The calls that read all of it, as each part's marker says."""
        tools = importlib.import_module("shaft.tools")
        step, at, calls = tools.MAX_RESULT_CHARS - tools.READ_MARKER_ROOM, 0, []
        while True:
            calls.append(("read_file", {"path": path, **({"offset": at} if at else {})}))
            if len(self.LONGER) - at <= tools.MAX_RESULT_CHARS:
                return calls
            at += step

    def test_the_first_part_is_not_the_whole_file(self):
        """Bug guarded: a read that was cut counted as the whole file, and an edit further down was overwritten."""
        for path in NOTES:
            read, other, write = self.calls(path)
            parts = self.parts(path)
            self.assertGreater(len(parts), 2)
            known = [[p] for p in parts]
            for before in (known, [[read]], []):             # I knew all of it, its first part, nothing
                for seen in ([[parts[0]]], [[parts[0]], [parts[-1]]], [[p] for p in parts[:-1]]):
                    with self.subTest(path, before=len(before), seen=len(seen)):
                        results = self.work(path, *before, [other], "edit", *seen, [write(STALE)], first=self.LONG, then=self.LONGER)
                        self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                        self.assertEqual(self.file.read_text(), self.LONGER)
                self.assertIn(f"offset={parts[-1][1]['offset']}", results[-1])            # where to read on

    def test_a_long_file_read_in_parts_can_be_rewritten(self):
        for path in NOTES:
            _, other, write = self.calls(path)
            parts = self.parts(path)
            for steps in ([[p] for p in parts], [parts], [tuple([p] for p in parts)]):
                for before in ([], steps):
                    with self.subTest(path, steps=len(steps), before=bool(before)):
                        results = self.work(path, *before, [other], "edit", *steps, [write(MERGED)], first=self.LONG, then=self.LONGER)
                        self.assertTrue(results[-1].startswith("wrote"), results[-1])
            # a script reads all of it, then writes
            self.work(path, (*([p] for p in parts), [write(MERGED)]), first=self.LONGER)
            self.assertEqual(self.file.read_text(), MERGED)
            # a look at its start again takes nothing away
            results = self.work(path, *([p] for p in parts), [parts[0]], [write(MERGED)], first=self.LONGER)
            self.assertTrue(results[-1].startswith("wrote"), results[-1])

    def test_a_file_i_wrote_without_reading_it(self):
        """What I wrote is the version I know: a reply's edit after it is not overwritten."""
        for path in NOTES[:1]:
            _, _, write = self.calls(path)
            new = "notes/new.md"
            for first in (("write_file", {"path": new, "content": OLD}), ("append_file", {"path": new, "content": OLD})):
                with self.subTest(first[0]):
                    self.work(path, [first])
                    (self.box.root / new).write_text(EDITED)
                    self.box.begin_step(1)
                    result = self.box.run("write_file", json.dumps({"path": new, "content": STALE, "replace": True}))
                    self.assertTrue(result.startswith("ERROR: not written. "), result)
                    self.work(path, [first])                   # nobody else changed it: mine to rewrite
                    result = self.box.run("write_file", json.dumps({"path": new, "content": STALE, "replace": True}))
                    self.assertTrue(result.startswith("wrote"), result)

    def test_what_i_read_before_my_own_write_is_no_longer_the_newest(self):
        read, _, write = self.calls(NOTES[0])
        with mock.patch.object(background, "overlapped", return_value=False):       # alone: both writes are made
            self.work(NOTES[0], [read], "edit", [read, write(MERGED)])
        self.box.begin_step(1)
        result = self.box.run("write_file", json.dumps(write(STALE)[1]))            # beside another run: still my version
        self.assertTrue(result.startswith("wrote"), result)

    def test_a_part_of_an_older_version_is_remembered(self):
        """Bug guarded: a script that read the new version to its end could write at once what was chosen from the old one."""
        for path in NOTES:
            _, _, write = self.calls(path)
            parts = self.parts(path)
            tail = ("read_file", {"path": path, "offset": -10})
            for before in ([parts[0]], [tail]):
                with self.subTest(path, before=before[0][1]):
                    results = self.work(path, before, "edit", (*([p] for p in parts), [write(STALE)]), first=self.LONG, then=self.LONGER)
                    self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                    self.assertEqual(self.file.read_text(), self.LONGER)
                    results = self.work(path, before, "edit", *([p] for p in parts), [write(MERGED)], first=self.LONG, then=self.LONGER)
                    self.assertTrue(results[-1].startswith("wrote"), results[-1])

    def test_a_file_i_only_added_to_or_saw_the_end_of(self):
        """Bug guarded: neither left a trace, and an edit made after it was overwritten."""
        for path in NOTES:
            read, _, write = self.calls(path)
            for first in (("append_file", {"path": path, "content": "- a nail"}), ("read_file", {"path": path, "offset": -10})):
                with self.subTest(path, first=first[0]):
                    results = self.work(path, [first], "edit", [write(STALE)])
                    self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                    self.assertEqual(self.file.read_text(), EDITED)
                    results = self.work(path, [first], "edit", [write(STALE)], [read], [write(MERGED)])
                    self.assertTrue(results[-1].startswith("wrote"), results[-1])

    def test_a_deleted_document_does_not_come_back_in_the_same_answer(self):
        """Bug guarded: a second write with other words, sent before the refusal was read, made it again."""
        path = next(p for p in NOTES if p.startswith("notes/docs/"))
        _, _, write = self.calls(path)
        for script in (False, True):
            with self.subTest(script=script):
                self.work(path, [("read_file", {"path": path})])
                self.file.unlink()
                for i, text in enumerate((STALE, MERGED)):
                    if script or not i:
                        self.box.begin_step(1 if script else 2, goes_on=bool(i))
                    result = self.box.run(*[f(x) for f, x in zip((str, json.dumps), write(text))])
                    self.assertTrue(result.startswith("ERROR: not written. "), result)
                    self.assertFalse(self.file.exists())
                self.assertTrue(self.box.begin_step(1))
                self.assertTrue(self.box.run("write_file", json.dumps(write(MERGED)[1])).startswith("wrote"))
        self.file.unlink()                      # an answer that is never said to be over does not refuse it for good
        self.box.begin_step(1)
        for _ in range(12):
            self.box.run("write_file", json.dumps(write(STALE)[1]))
            self.box.begin_step(1, goes_on=True)
        self.assertTrue(self.file.exists())

    def test_a_deleted_document_that_came_back(self):
        """Bug guarded: the refusal forgot that I had known it, and what a script read of it anew counted at once."""
        path = next(p for p in NOTES if p.startswith("notes/docs/"))
        read, _, write = self.calls(path)
        self.work(path, [read])
        self.file.unlink()
        self.box.begin_step(1)
        self.box.run("write_file", json.dumps(write(STALE)[1]))
        self.file.write_text(EDITED)
        for name, args in (read, write(STALE)):
            self.box.begin_step(1, goes_on=True)
            result = self.box.run(name, json.dumps(args))
        self.assertTrue(result.startswith("ERROR: not written. "), result)
        self.assertEqual(self.file.read_text(), EDITED)

    def test_nor_does_an_addition_make_a_deleted_document_again(self):
        path = next(p for p in NOTES if p.startswith("notes/docs/"))
        read, _, write = self.calls(path)
        add = ("append_file", {"path": path, "content": "- a nail"})
        for step in ([add], [write(STALE), add]):
            with self.subTest(step=len(step)):
                self.work(path, [read])
                self.file.unlink()
                self.box.begin_step(len(step))
                for name, args in step:
                    result = self.box.run(name, json.dumps(args))
                    self.assertTrue(result.startswith("ERROR: not written. "), result)
                self.assertFalse(self.file.exists())
                self.box.begin_step(1)
                self.assertTrue(self.box.run(add[0], json.dumps(add[1])).startswith("appended"))
        self.assertIn("append_file", importlib.import_module("shaft.tools").CHECKED_WRITES)     # the same one may run again

    def test_two_looks_at_the_end_of_two_versions(self):
        path = NOTES[0]
        parts, (_, _, write) = self.parts(path), self.calls(path)
        tail = ("read_file", {"path": path, "offset": -10})
        self.work(path, [tail], "edit", [tail], first=self.LONG, then=self.LONGER)
        self.file.write_text(self.LONG)              # changed back
        with mock.patch.object(background, "overlapped", return_value=True):
            for i, (name, args) in enumerate((*parts, write(STALE))):
                self.box.begin_step(1, goes_on=bool(i))
                result = self.box.run(name, json.dumps(args))
        self.assertTrue(result.startswith("ERROR: not written. "), result)

    def test_an_addition_starts_the_count_anew(self):
        read, _, write = self.calls(NOTES[0])
        self.work(NOTES[0], [read])
        self.file.write_text(EDITED)
        step = lambda call: (self.box.begin_step(1, goes_on=True), self.box.run(call[0], json.dumps(call[1])))[1]   # noqa: E731
        step(read)
        self.assertTrue(step(write(STALE)).startswith("ERROR"))
        for _ in range(9):
            step(("list_files", {}))
        step(("append_file", {"path": NOTES[0], "content": "- sweep"}))
        self.assertTrue(step(write(MERGED)).startswith("ERROR: not written. "))

    def test_a_dropped_reply_keeps_what_the_one_before_read(self):
        self.box = Toolbox(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.box.just_read = {"a": ("digest", 1)}
        client = mock.Mock()
        client.stream.side_effect = LLMError("no answer")
        cfg = mock.Mock(MAX_TOKENS_TALK=9, MAX_STEPS_TALK=0, TALK_REPLY_CALLS=0, TALK_REPLY_S=0, LOOP_GUARD="off",
                        LOOP_EFFECT_ROUNDS=9, RESULTS_KEEP_TURNS=0)
        self.assertIsNone(talk._respond(client, cfg, self.box, [{"role": "user", "content": "go"}], mock.Mock()))
        self.assertEqual(self.box.just_read, {"a": ("digest", 1)})

    def test_a_deleted_document_is_said_once(self):
        read, _, write = self.calls(NOTES[1])
        self.work(NOTES[1])
        self.box.begin_step(2)
        self.box.run("read_file", json.dumps(read[1]))
        self.file.unlink()
        self.assertIn("is gone", self.box.run("write_file", json.dumps(write(STALE)[1])))
        self.box.begin_step(1)
        self.assertTrue(self.box.run("write_file", json.dumps(write(STALE)[1])).startswith("wrote"))

    def test_an_edit_made_while_i_append_is_not_seen(self):
        read, _, write = self.calls(NOTES[1])
        self.work(NOTES[1], [read])
        real = Path.open

        def beside(path, mode="r", *a, **k):
            if mode == "a":
                path.write_text(EDITED)
            return real(path, mode, *a, **k)
        with mock.patch.object(Path, "open", beside):
            self.box.run("append_file", json.dumps({"path": NOTES[1], "content": "- sweep"}))
        self.assertTrue(self.box.run("write_file", json.dumps(write(STALE)[1])).startswith("ERROR: not written. "))

    def test_a_script_that_reads_a_file_for_the_first_time_may_rewrite_it(self):
        for path in NOTES:
            read, _, write = self.calls(path)
            with self.subTest(path):
                self.work(path, ([read], [write(STALE)], [read], [write(MERGED)]))
                self.assertEqual(self.file.read_text(), MERGED)

    def test_a_document_never_read_before_is_not_rewritten_unseen(self):
        read, _, write = self.calls(NOTES[1])
        self.assertTrue(self.work(NOTES[1], [read, write(STALE)])[-1].startswith("ERROR: not written. "))
        self.assertEqual(self.file.read_text(), OLD)

    def test_my_own_changes_in_one_answer_are_not_another_runs(self):
        for path in NOTES:
            read, _, write = self.calls(path)
            add = ("append_file", {"path": path, "content": "- sweep"})
            for step in ([read, add], [add, read], [write(MERGED), read]):
                with self.subTest(path, step=[c[0] for c in step]):
                    results = self.work(path, [read], step, [write(STALE)])
                    self.assertTrue(results[-1].startswith("wrote"), results[-1])

    def test_an_addition_keeps_the_edit(self):
        read, other, _ = self.calls(NOTES[0])
        self.work(NOTES[0], [read], [other], "edit", [read, ("append_file", {"path": NOTES[0], "content": "- sweep"})])
        self.assertEqual(self.file.read_text(), EDITED + "- sweep\n")

    def test_the_pages_of_a_long_document_read_in_one_answer(self):
        read, other, _ = self.calls(NOTES[1])
        page = ("read_file", {"path": NOTES[1], "offset": 5})
        results = self.work(NOTES[1], [read], [other], "edit", [read, page])
        self.assertEqual(results[-1], EDITED[5:])

    MIND = (   # a file my prompt shows, what a reply adds to it, the tool that rewrites it: from the old text, from the new
        ("memory/facts.md", "# Facts I have learned\n\n- [2026-01-02 10:00] the shed is red\n", "- [2026-01-02 10:05] the lock sticks\n",
         ("rewrite_facts", {"facts": "- [2026-01-02 10:00] the shed is dark red"}),
         ("rewrite_facts", {"facts": "- [2026-01-02 10:00] the shed is dark red\n- [2026-01-02 10:05] the lock sticks"})),
        ("self/self.md", "# Me\n\n" + "I look after a shed and what is in it. " * 12 + "\n", "The lock sticks.\n",
         ("update_self_model", {"text": "# Me\n\n" + "I look after a red shed and what is in it. " * 12}),
         ("update_self_model", {"text": "# Me\n\n" + "I look after a red shed and what is in it. " * 12 + "\nThe lock sticks."})),
        ("self/personality.md", "# Personality\n\n## Core\n\n- calm [2026-01-02 10:00]\n", "- the lock sticks [2026-01-02 10:00]\n",
         ("update_personality", {"layer": "core", "text": "- calm, and tidy [2026-01-02 10:00]"}),
         ("update_personality", {"layer": "core", "text": "- calm, and tidy [2026-01-02 10:00]\n- the lock sticks [2026-01-02 10:00]"})),
    )

    def test_what_my_prompt_shows_is_not_rewritten_from_an_older_version(self):
        for path, first, added, stale, merged in self.MIND:
            read = ("read_file", {"path": path})
            for step in ([stale], [read, stale], ([read], [stale])):          # without a read, with one at once, in a script
                with self.subTest(path, step=step):
                    results = self.work(path, "edit", step, first=first, then=first + added, prompt=True)
                    self.assertTrue(results[-1].startswith("ERROR: not written. "), results[-1])
                    self.assertEqual(self.file.read_text(), first + added)
            for steps in ([[read, stale], [merged]], [[merged], [read], [merged]]):
                with self.subTest(path, then=len(steps)):
                    results = self.work(path, "edit", *steps, first=first, then=first + added, prompt=True)
                    self.assertFalse(results[-1].startswith("ERROR"), results[-1])
                    self.assertIn("lock sticks", self.file.read_text())

    def test_my_own_change_of_what_my_prompt_shows_is_no_other_runs(self):
        for path, first, _, stale, merged in self.MIND:
            read = ("read_file", {"path": path})
            for steps in ([[merged], [stale]], [[read, merged], [stale]], [[merged, stale]]):
                with self.subTest(path, steps=len(steps)):
                    results = self.work(path, *steps, first=first, prompt=True)
                    self.assertFalse(results[-1].startswith("ERROR"), results[-1])

    def test_what_i_add_to_a_version_just_read_is_mine(self):
        path, first, added, _, merged = self.MIND[0]
        fact = ("remember", {"fact": "the roof leaks", "source": "inferred"})
        results = self.work(path, "edit", [("read_file", {"path": path}), fact], [merged], first=first, then=first + added, prompt=True)
        self.assertFalse(results[-1].startswith("ERROR"), results[-1])

    def test_a_personality_kept_elsewhere(self):
        """self/personality.md may be a link: read_file and the check know the file it leads to."""
        path, first, added, stale, _ = self.MIND[2]
        self.work(path, first=first)
        real = self.file.with_name("kept.md")
        self.file.rename(real)
        self.file.symlink_to(real)
        self.box.saw_mind()
        real.write_text(first + added)
        self.assertTrue(self.box.run(stale[0], json.dumps(stale[1])).startswith("ERROR: not written. "))

    def test_a_sleep_that_waited_for_a_conversation(self):
        """It goes on with the prompt it had: what the conversation wrote meanwhile is not in it."""
        path, first, added, stale, merged = self.MIND[0]
        for retire in (False, True):
            with self.subTest(retire=retire):
                self.work(path, first=first + added if retire else first)
                sleep, state = importlib.import_module("shaft.sleep"), importlib.import_module("shaft.state")
                boxes = []

                def run(client, messages, box, **_):
                    boxes.append(box)
                    box.paused_at = agent.time.time_ns()
                    if retire:         # a change of its own
                        self.retired = box.run("retire_fact", json.dumps({"fact": "2026-01-02 10:00", "evidence": "operator"}))
                        self.assertNotIn("the shed is red", self.file.read_text(), self.retired)
                    else:
                        self.file.write_text(first + added)
                    self.result = box.run(stale[0], json.dumps(stale[1]))
                    raise RuntimeError("far enough")
                config = importlib.import_module("shaft.config")
                with mock.patch.object(background, "overlapped", return_value=False), mock.patch.object(sleep.agent, "run", run), \
                        self.assertRaisesRegex(RuntimeError, "far enough"):
                    sleep.run(config.load(self.box.root, {"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "none"}), state.State(self.box.root), mock.Mock())
                self.assertEqual(self.result.startswith("ERROR: not written. "), not retire, self.result)


if __name__ == "__main__":
    unittest.main()

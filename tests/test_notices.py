"""What the runtime adds to a tool result is never saved as a file's words: each route by which a script did it, and
the writes that must still work."""
import importlib
import json
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global agent, cards, loopguard, notices, surprises, Reply, Toolbox, completed
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent, cards, loopguard, notices, surprises = (
        importlib.import_module(f"shaft.{n}") for n in ("agent", "cards", "loopguard", "notices", "surprises"))
    Reply = importlib.import_module("shaft.llm").Reply
    tools = importlib.import_module("shaft.tools")
    Toolbox, completed = tools.Toolbox, tools.completed


NOTE = "- [ ] paint the door\n"


class SavedNoticesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("notes", "memory", "self"):
            (self.root / folder).mkdir()
        self.note = self.root / "notes" / "shed.md"
        self.note.write_text(NOTE)
        self.box = Toolbox(self.root)

    def write(self, content, path="notes/copy.md", tool="write_file", **args):
        return self.box.run(tool, json.dumps({"path": path, "content": content, **args}))

    def refused(self, result):
        self.assertTrue(result.startswith("ERROR: not written: "), result)
        self.assertEqual(surprises.flag(result)[0], "error")
        self.assertEqual(completed(self.box.log[-1:], {}), [])   # no completed write

    def script(self, *reads, results=None, **args):
        """A plan's script: make these calls one after the other, then save the last result over the note. Returns
        what the save answered."""
        turns = list(reads)

        def call(messages, tools=None):
            given = [m["content"] for m in messages if m["role"] == "tool"]
            if len(given) < len(turns):
                name, a = turns[len(given)]
            elif len(given) == len(turns):
                name, a = "write_file", {"path": "notes/copy.md", "content": given[-1]}
            else:
                return Reply("done")
            return Reply("", tool_calls=[{"id": str(len(given)), "name": name, "arguments": json.dumps(a)}])
        if results is not None:
            real = self.box._dispatch
            left = list(results)
            self.enterContext(mock.patch.object(
                self.box, "_dispatch", side_effect=lambda n, a: real(n, a) if n == "write_file" else left.pop(0)))
        agent.run(None, [{"role": "user", "content": "go"}], self.box, max_tokens=100, purpose="live", call=call,
                  **{"max_steps": 0, **args})
        return self.box.log[-1]["result"]

    # -- the routes ------------------------------------------------------------------------------------------------
    def test_the_refusal_of_a_command_that_reads_run_twice(self):
        cat = ("run", {"command": "cat notes/shed.md"})
        self.refused(self.script(cat, cat, results=[NOTE]))
        self.assertFalse((self.root / "notes" / "copy.md").exists())

    def test_the_list_of_calls_under_a_first_read(self):
        self.refused(self.script(("read_file", {"path": "notes/shed.md"})))

    def test_the_turns_left_under_a_repeated_read(self):
        read = ("read_file", {"path": "notes/shed.md"})
        # The warning reaches the model's copy of the messages only: that copy is what a plan's channel hands over.
        self.refused(self.script(read, read, read, max_steps=5, wrap_up="Finish.", ledger=False))
        self.refused(self.write(NOTE + notices.TURNS_LEFT.format(remaining=2, minutes=" (about 7 minutes)")))

    def test_an_unexpected_result_under_a_repeated_read(self):
        read = ("mail_read", {"thread": "home/1"})
        self.refused(self.script(read, read, results=["(empty)", "(empty)"], ledger=False,
                                 expected=lambda: ["the note says the door is painted"]))

    def test_the_other_notices(self):
        held = cards.HELD + " Before this runs — my record of letters in the last 14 days: 2 failed, 1 succeeded."
        for text in (notices.REPEATED.format(name="run"), notices.REPEATED_STOP, notices.REPEATED_SKIPPED,
                     notices.OVERTAKEN, notices.LATE, loopguard.NOTE, held,
                     cards.HELD + " A message to the operator was held earlier in this reply with my corrections; read",
                     cards.HELD + " The same kind of action (write_file notes/draft (1).md/) was held earlier in this reply",
                     cards.HELD + " The same kind of action (write_file notes/{date}.md/) was held earlier in this reply",
                     agent.call_ledger([{"tool": "send_message", "args": '{"to": "{team}"}', "result": "sent"}], 1, 0, "talk"),
                     surprises.note(("error", "A" * 305), []).strip(), "[runtime] In focus: " + "mail 1: ",
                     surprises.note(("empty", ""), ['{"ok": 1}']).strip(), surprises.note(("empty", ""), []).strip(),
                     surprises.note(("error", "x"), ["a word " * 90]).strip(),
                     "[runtime] In focus: " + "goal shed-1: paint the door",
                     agent.call_ledger([], 1, 0, "talk"), agent.call_ledger([], 3, 30, "live", left_s=600)):
            with self.subTest(text[:40]):
                self.refused(self.write(f"{NOTE}\n\n{text}\n"))
                self.refused(self.write(json.dumps({"rows": [{"text": f"{NOTE}\n{text}"}]}), "notes/copy.json"))
                self.refused(self.write(f"echo {json.dumps(text)}"))
                self.refused(self.write(json.dumps(text), "notes/copy.json"))
                self.refused(self.write(json.dumps({"a": json.dumps({"b": text})}), "notes/copy.json"))
                self.refused(self.write("1\n" + json.dumps(text), "notes/copy.jsonl"))
                self.refused(self.box.run("run", json.dumps(
                    {"command": f"printf %s {json.dumps(json.dumps(text, ensure_ascii=False), ensure_ascii=False)} > notes/copy.md"})))
                self.refused(self.write(f'{{"a": 1}}\n{json.dumps({"b": text})}\n', "notes/copy.jsonl"))
                self.refused(self.write(f'{{"a": {json.dumps(text)}, "a": 1}}', "notes/copy.json"))
                self.refused(self.box.run("run", json.dumps({"command": f"printf %s {shlex.quote(text)} > notes/copy.md"})))
                self.refused(self.write(text.replace(" ", "\n", 9)))

    def test_a_result_that_was_cut_is_not_the_whole_file(self):
        self.note.write_text("".join(f"- item {n} of the shed\n" for n in range(2000)))
        part = self.box.run("read_file", json.dumps({"path": "notes/shed.md"}))
        self.refused(self.write(part))
        self.refused(self.write(json.dumps({"text": part}), "notes/copy.json"))
        with mock.patch.object(self.box, "_dispatch", return_value="x" * 200_000):
            long = self.box.run("list_files", "{}")
        self.assertLess(len(long), 200_000)      # whatever this instance's marker says, and wherever it stands
        self.assertTrue(notices.added(long))
        for cut in ("[... 500 more chars]", "[... 9000 chars in all]", "[... cut here: 9000 chars in all]",
                    "[... stdout was 18,000 characters: 13,000 cut here; not saved ...]"):
            for text in (f"the start\n{cut}\n", f"the start\r\n{cut}\r\n", json.dumps(f"the start\n{cut}"),
                         ):
                self.assertTrue(notices.added(text), text)
            save = "printf %s " + shlex.quote(f"the start\n{cut}") + " > notes/copy.md"
            self.refused(self.box.run("run", json.dumps({"command": save})))
            self.assertEqual(self.box._not_mine_to_save("run", {"command": f"grep -c '{cut}' notes/a.md"}), "")
            self.assertEqual(notices.added(f"{cut}'s meaning is unclear."), "")
            # A program that names the marker in a string of its own.
            self.assertEqual(notices.added(f"assert cut(page) == 'the start\\n{cut}\\nthe end'\n"), "")

    def test_an_error_saved_as_a_file(self):
        self.refused(self.write(self.box.run("read_file", '{"path": "notes/none.md"}')))
        self.assertIn("wrote", self.write("I tried and got: ERROR: FileNotFoundError: no such note"))

    def test_a_long_text_is_looked_at_quickly(self):
        """The first pattern of an unexpected result took a minute on a megabyte."""
        started = time.monotonic()
        for text in ('[unexpected: empty; you expected: "ok" ', "[unexpected: empty; you expected: ", "[runtime] In focus: " + "goal a",
                     " ", "[shrunk: a ", cards.HELD + " The same kind of action (", "[… 1 more characters; read_file(", "a word ",
                     agent.call_ledger([], 1, 0, "talk")[:-20], "\n[... 1", "{", '["', "'\"'"):
            notices.held_in(text * (300_000 // len(text)))
            notices.held_in(text + " " * 300_000)
        rows = [f"[... {n} more chars]\n" for n in range(20_000)]
        self.assertEqual(notices.added("".join(rows), "".join(reversed(rows))), "")
        notices.held_in("[" * 900 + ",".join(['""'] * 200_000) + "]" * 900)
        notices.held_in('"x"\n' * 250_000)
        self.assertEqual(len(notices.in_command('echo "' + "x" * 999_000 + '"')), 1)
        for text in ("g", "aB3-", "key"):
            loopguard.only_reads("fetch_page", json.dumps({"url": "https://example.com/" + text * 30_000}))
        self.assertLess(time.monotonic() - started, 20)      # seconds; about 2 here

    # -- every tool that writes ------------------------------------------------------------------------------------
    def test_every_tool_that_writes_a_file_looks(self):
        said = notices.REPEATED_STOP
        before = {p: p.read_text() for p in self.root.rglob("*") if p.is_file()}
        for tool, args in (("append_file", {"path": "notes/shed.md", "content": said}),
                           ("remember", {"fact": said, "source": "inferred"}),
                           ("rewrite_facts", {"facts": f"- [2026-01-02 10:00] {said}"}), ("write_digest", {"text": said}),
                           ("update_self_model", {"text": said}), ("update_personality", {"layer": "tone", "text": said}),
                           ("commit_to", {"promise": said, "due": "", "criterion": "", "made_to": ""}),
                           ("run", {"command": f"cat > notes/shed.md <<'END'\n{said}\nEND"})):
            with self.subTest(tool):
                self.refused(self.box.run(tool, json.dumps(args)))
                if tool not in ("append_file", "write_digest"):       # those that offer quote=true
                    self.refused(self.box.run(tool, json.dumps({**args, "quote": True})))
        self.box.plugins["shed_log"] = {"function": {"name": "shed_log", "parameters": {}}}
        self.refused(self.box.run("shed_log", json.dumps({"rows": [{"text": said}]})))
        error = self.box.run("read_file", '{"path": "notes/none.md"}')
        self.refused(self.box.run("shed_log", json.dumps({"path": "notes/copy.md", "text": error})))
        self.assertEqual({p: p.read_text() for p in self.root.rglob("*") if p.is_file()}, before)

    # -- what must still be written ---------------------------------------------------------------------------------
    def test_a_file_that_holds_one_already_can_be_edited(self):
        old = NOTE + "\n" + agent.call_ledger([], 1, 0, "talk") + "\n"
        self.note.write_text(old)
        self.assertIn("wrote", self.write(old.replace("[ ]", "[x]"), "notes/shed.md", replace=True))
        self.assertIn("appended", self.write("- [ ] oil the lock", "notes/shed.md", "append_file"))
        self.refused(self.write(old + "\n" + agent.call_ledger([], 1, 0, "talk"), "notes/shed.md"))   # one more
        self.assertIn("wrote", self.write(NOTE, "notes/shed.md", replace=True))                       # and taken out

    def test_a_command_may_give_a_file_back_whole_with_the_notice_it_held(self):
        said = notices.REPEATED_STOP
        whole = {"command": f"cat > notes/shed.md <<'END'\n{NOTE}\n{said}\nEND"}
        self.refused(self.box.run("run", json.dumps(whole)))
        self.note.write_text(f"{NOTE}\n{said}\n")
        with mock.patch.object(Toolbox, "_dispatch", lambda *_: "ran"):
            self.assertEqual(self.box.run("run", json.dumps(whole)), "ran")
            self.refused(self.box.run("run", json.dumps({"command": whole["command"].replace("\nEND", f"\n{said}\nEND")})))

    def test_a_search_for_a_notice_runs(self):
        said = notices.REPEATED_STOP
        with mock.patch.object(Toolbox, "_dispatch", lambda *_: "ran"):
            for command in (f"grep -rn '{said}' notes", f'grep -F "{said}" notes/shed.md | wc -l', f"rg -F '{said}' | head -5"):
                self.assertEqual(self.box.run("run", json.dumps({"command": command})), "ran", command)
            for command in (f"grep -F '{said}' notes/shed.md > notes/copy.md", f"grep x a | tee '{said}'", f"grep x a\necho '{said}' > b",
                            f"grep x a; echo '{said}' > b", f'grep "$(echo \'{said}\' > b)" a', f"grep x a & echo '{said}' > b",
                            f"grep x a | xargs echo '{said}'", f"rg --pre 'echo {said}' x"):
                self.refused(self.box.run("run", json.dumps({"command": command})))

    def test_a_plugin_that_offers_quote_is_let_through(self):
        said = json.dumps({"text": notices.REPEATED_STOP, "quote": True})
        for quote, through in (({"type": "boolean"}, True), ({"type": "string"}, False), (None, False)):
            self.box.plugins["shed_log"] = {"function": {"name": "shed_log", "parameters": {
                "properties": {"text": {"type": "string"}, **({"quote": quote} if quote else {})}}}}
            with self.subTest(quote=quote), mock.patch.object(Toolbox, "_dispatch", lambda *_: "ran"):
                self.assertEqual(self.box.run("shed_log", said) == "ran", through)

    def test_a_digest_may_quote_one(self):
        self.assertEqual(self.box.run("write_digest", json.dumps({"text": f"I saw: {notices.REPEATED_STOP}", "quote": True})),
                         "digest written")

    def test_the_words_of_a_command(self):
        """As shlex gives them; a quote left open gives none."""
        for command in ("cat > a <<'E'\nx \"y\"\nE", r'printf "a\"b\\ \c" \d e\ f', "a''b \"\" 'c d'e", "it's", 'say "x', "a \\"):
            try:
                words = shlex.split(command)
            except ValueError:
                words = []
            self.assertEqual(notices._words(command), words, command)

    def test_long_runs_of_spaces_and_long_arguments_are_looked_at_quickly(self):
        began = time.perf_counter()
        self.assertEqual(notices.held_in("(held, not run yet) Before this runs — my record of" + " " * 20_000 + "x"), [])
        notices.in_command("echo '[runtime] " + "abc def\n" * 110_000 + "'")
        self.assertLess(time.perf_counter() - began, 2)

    # -- the end of a cycle ------------------------------------------------------------------------------------------
    def control(self, name, args):
        kept = []
        spec = {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}}
        controls = {name: agent.Control(spec, lambda a: kept.append(a) or "kept", stops=True)}
        replies = [Reply("", tool_calls=[{"id": "1", "name": name, "arguments": json.dumps(args)}]), Reply("done")]
        messages = [{"role": "user", "content": "go"}]
        out = agent.run(None, messages, self.box, max_tokens=9, purpose="live", max_steps=0, controls=controls,
                        call=lambda *_: replies.pop(0))
        return out.ended_by, kept, self.box.log[-1]["result"]

    def test_a_cycle_can_always_finish(self):
        ledger = agent.call_ledger([], 1, 0, "live")
        ended, kept, result = self.control("finish_cycle", {
            "what_happened": f"Painted the door. {notices.REPEATED_STOP} Oiled the lock.", "unfinished": [f"the roof\n{ledger}\nthe gate"],
            "next_action": {"action": "sweep"}, "criterion_met": "yes"})
        self.assertEqual(ended, "control")
        self.assertEqual(kept, [{"what_happened": f"Painted the door. {notices.LEFT_OUT} Oiled the lock.",
                                 "unfinished": [f"the roof\n{notices.LEFT_OUT}\nthe gate"], "next_action": {"action": "sweep"},
                                 "criterion_met": "yes"}])
        self.assertIn("left out", result)
        self.assertEqual(self.control("finish_cycle", {"what_happened": "Painted.\\n"})[1:], ([{"what_happened": "Painted.\\n"}], "kept"))

    def test_a_notice_is_left_out_whole_and_nothing_else_changes(self):
        """Bugs guarded: the end of a held call stayed, and a path's \\\\n elsewhere in the text became a line break."""
        corrections = importlib.import_module("shaft.corrections")
        card = (f"{cards.HELD} Before this runs — my record of write_file in the last 14 days: 2 failed, 1 succeeded.\n"
                f"- 2026-01-02 10:00 · goal \"paint\" · ok · not judged\n{cards.AGAIN}")
        held = [card, f"{cards.HELD} The same kind of action (write_file) was held earlier in this reply with my record of it; "
                      "read that first, then call it again in my next reply to run it.",
                f"{cards.HELD} A message to the operator was held earlier in this reply with my corrections; read them first, "
                "then send in my next reply.",
                f"{cards.HELD} {corrections.HOLD_LINE} (searched on its text):"]
        for notice in (*held, notices.REPEATED_STOP):
            for before, after in (("Painted. ", " Then oiled."), (r"See C:\notes\new.txt, \u2014. ", r' Say \"done\".')):
                with self.subTest(notice[:60], before=before):
                    self.assertEqual(notices.without(before + notice + after), before + notices.LEFT_OUT + after)
                    escaped = notice.replace("\n", "\\n").replace('"', '\\"').replace("—", "\\u2014")
                    self.assertEqual(notices.without(before + escaped + after), before + notices.LEFT_OUT + after)
        wrote = [{"tool": "write_file", "args": '{"path": "notes/shed.md"}', "result": "wrote 3 chars to notes/shed.md"}]
        for log, envelope in (([], None), ([], {"calls_max": 9, "calls_used": 2}), (wrote, {"calls_max": 9, "calls_used": 2})):
            ledger = agent.call_ledger(log, 1, 0, "live", envelope=envelope, left_s=300 if envelope else None)
            left = notices.LEFT_OUT + (ledger.partition("File writes:")[2] if log else "")        # nothing says where the list ends
            with self.subTest(ledger):
                self.assertEqual(notices.without(f"Painted. {ledger} Then oiled."), f"Painted. {left} Then oiled.")
                self.assertEqual(notices.without(f'So: {{"a": "{ledger}", "b": 1}}'), f'So: {{"a": "{left}", "b": 1}}')
        self.assertEqual(notices.without(f"{agent.call_ledger(wrote, 1, 0, 'live')}\nThen oiled."), f"{notices.LEFT_OUT} write_file notes/shed.md → wrote 3 chars to notes/shed.md.\nThen oiled.")
        self.assertEqual(notices.without(json.dumps({notices.REPEATED_STOP: 1})), json.dumps({notices.LEFT_OUT: 1}))
        both = notices.without({notices.REPEATED_STOP: 1, notices.REPEATED_SKIPPED: 2, notices.LEFT_OUT: 3})
        self.assertEqual((sorted(both.values()), both[notices.LEFT_OUT], notices.held_in(json.dumps(both))), ([1, 2, 3], 3, []))
        self.assertEqual(notices.without(f'{{"a": 1, "a": 2, "note": ["{notices.REPEATED_STOP}"]}}'),
                         f'{{"a": 1, "a": 2, "note": ["{notices.LEFT_OUT}"]}}')
        ledger = agent.call_ledger([], 1, 0, "live")
        for text in (json.dumps({"a": ledger, "b": ["kept", 3]}), json.dumps({"a": ledger, "b": 1}) + "\n" + json.dumps(["kept"])):
            left = notices.without(text)
            self.assertEqual([json.loads(line) for line in left.splitlines()],
                             [notices.without(json.loads(line)) for line in text.splitlines()])
            self.assertEqual(notices.held_in(left), [])
            self.assertIn("kept", left)

    def test_no_word_of_mine_goes_with_a_notice(self):
        """Bug guarded: where nothing said where a notice ended, my own words after it were taken out with it."""
        card = f"{cards.HELD} Before this runs — my record of write_file in the last 14 days: 2 failed, 1 succeeded."
        wrote = [{"tool": "write_file", "args": '{"path": "notes/shed.md"}', "result": "wrote 3 chars"}]
        limits = {"envelope": {"calls_max": 9, "calls_used": 2}}
        ledgers = [agent.call_ledger(log, 1, 0, "live", **more) for log in ([], wrote) for more in ({}, limits)]
        focus = "[runtime] In focus:" + " file a: blue."
        mine = "Then oiled."
        held = {
            "in focus": f"{focus} {mine}", "in focus, then another": f"{focus} {mine} {ledgers[0]}",
            **{f"calls {i}": f"{ledger} {mine}" for i, ledger in enumerate(ledgers)},
            **{f"calls {i}, then {j}": f"{one} {mine} {two}" for i, one in enumerate(ledgers) for j, two in enumerate(ledgers)},
            "held, cut": f"{card} {mine}", "held, cut, then lines": f"{card}\n{mine}\nAnd the roof.",
            "held, cut, then held": f"{card}\n{mine}\n{card}\n- 2026-01-02 10:00 · goal \"paint\" · ok · not judged\n{cards.AGAIN}",
            "held, then its ending by itself": f"{card}\n{mine}\n{cards.AGAIN}",
            "held, cut in its first words": f"{cards.HELD} Before this runs — my record of\n{mine}\n{card}\n{cards.AGAIN}",
            "an unexpected, cut": f'[unexpected: error (no file\n{mine}\n[unexpected: error (no file); you' + ' expected: "x"]',
            "an unexpected, cut, on its line": f'[unexpected: error (no file {mine} [unexpected: error (no file); you' + ' expected: "x"]',
            "two markers": f"[... truncated, 9 chars total; saved] {mine} [... truncated, 9 chars total; saved]",
            "two more": f"[… 9 more characters; read_file('a', offset=1)] {mine} [… 9 more characters; read_file('b', offset=2)]",
            "a stop": f"{notices.REPEATED_STOP} {mine}",
        }
        for name, text in held.items():
            for form in (text, json.dumps(text), json.dumps(text, ensure_ascii=False)[1:-1], json.dumps({"a": [text]})):
                with self.subTest(name, form=form[:30]):
                    left = notices.without(f"Painted. {form}" if form == text else form)
                    self.assertIn(mine, left)
                    if not name.startswith("two"):
                        self.assertNotIn("[runtime]", left)
                        self.assertEqual(notices.held_in(left), [])
        self.assertEqual(notices.without(f"{focus} {mine}"), f"{notices.LEFT_OUT} file a: blue. {mine}")
        calls = "[runtime] Calls" + " actually made so far this cycle (step 1), from my tool log: "
        for text in (f"{calls}none. {mine} File writes: mine.",
                     f"{calls}write_file. File writes: write_file a → done. {mine} Envelope: about 5 minutes left.",
                     f"{calls}none, {mine} File writes: none.",
                     f"{card}\n- {mine}\n{cards.AGAIN}", f"{card} {mine}\n{cards.AGAIN}",
                     f"{cards.HELD} Before this runs — my record of write_file in the last 14 days: {mine}\n{cards.AGAIN}",
                     f"[... truncated, 9 chars total; saved to a. {mine} {notices.REPEATED_STOP} roof]",
                     f"[... truncated, 9 chars total; saved to a. {mine}]",
                     f'{card}\n- 2026-01-02 10:00 · goal "{mine}\n{cards.AGAIN}',
                     (apart := json.dumps(["[unexpected: error (", mine, "); you expected: nothing" + " stated about this]"])) + '\n"one\u2028two"',
                     f"{apart}\r0", f"{apart}\r\n0",
                     f'[{apart},{"[" * 600}{"]" * 600},"{notices.REPEATED_STOP}"]',
                     f"[... truncated, 9 chars total; could not save output: {mine}]"):
            with self.subTest(text[-90:]):
                self.assertIn(mine, notices.without(text))

    def test_a_long_text_is_read_at_once(self):
        """Bug guarded: 10 s for a list of calls before 1 MB of spaces, 1.8 s for 6,000 keys that were notices."""
        ledger = "[runtime] Calls" + " actually made so far this cycle (step 1), from my tool log: write_file. File writes: x"
        many = {notices.TURNS_LEFT.format(remaining=i, minutes=""): i for i in range(6000)}
        started = time.monotonic()
        notices.without(ledger + " " * 1_000_000)
        self.assertEqual(sorted(notices.without(many).values()), list(range(6000)))
        long = ["0\n" * 500_000 + json.dumps(notices.REPEATED_STOP), json.dumps(["\\"] * 166_666 + [notices.REPEATED_STOP])]
        for text in long:
            self.assertIn(notices.LEFT_OUT, notices.without(text))
        self.assertEqual(len(notices.in_command("printf %s " + "'abc'" * 200_000 + " '[... 500 more chars]'")), 2)
        self.assertLess(time.monotonic() - started, 5)

    def test_json_keeps_each_field_and_number(self):
        text = f'{{"{notices.REPEATED_STOP}": 1.50, "{notices.REPEATED_SKIPPED}": 1e999, "n": 10000000000000000000001}}'
        left = notices.without(text)
        self.assertEqual(len(json.loads(left)), 3)
        for end in ("\n", "\r", "\r\n"):                # one value to a line, however the lines end
            self.assertEqual(notices.added(f'0{end}"[... 500 more' + ' chars]"'), "[... 500 more" + " chars]")
            self.assertEqual(notices.without(f'0{end}"{notices.REPEATED_STOP}"{end}'), f'0{end}"{notices.LEFT_OUT}"{end}')
        for number in ("1.50", "1e999", "10000000000000000000001"):
            self.assertIn(number, left)

    def test_a_cycle_that_repeats_itself_in_its_last_turn_can_still_finish(self):
        """Bug guarded: the third identical call ended the work before the finish_cycle after it in the same answer."""
        spec = {"type": "function", "function": {"name": "finish_cycle", "parameters": {"type": "object", "properties": {}}}}
        for bad in (False, True):
            kept, ran = [], []

            def finish(args):
                kept.append(args)
                return "ERROR: no" if bad else "kept"
            write = {"name": "write_file", "arguments": json.dumps({"path": "notes/shed.md", "content": notices.REPEATED_STOP})}
            other = {"name": "append_file", "arguments": json.dumps({"path": "notes/shed.md", "content": "more"})}
            calls = [*[dict(write, id=str(i)) for i in range(3)], dict(other, id="4"), {"id": "5", "name": "finish_cycle", "arguments": "{}"}]
            messages = [{"role": "user", "content": "go"}]
            out = agent.run(None, messages, self.box, max_tokens=9, purpose="live", max_steps=1,
                            controls={"finish_cycle": agent.Control(spec, finish, stops=True)}, call=lambda *_: Reply("", tool_calls=calls),
                            on_tool=lambda name, *_: ran.append(name))
            self.assertEqual((out.ended_by, kept), ("repeating" if bad else "control", [{}]))
            self.assertNotIn("append_file", ran)
            self.assertEqual(len([m for m in messages if m["role"] == "tool"]), 5)        # every call has its answer

    def test_the_last_turn_ends_once_and_answers_every_call(self):
        """Bugs guarded: a second finish_cycle after the one that closed the cycle ran too; without one, the calls after the
        third identical one had no answer."""
        spec = {"type": "function", "function": {"name": "finish_cycle", "parameters": {"type": "object", "properties": {}}}}
        same = {"name": "append_file", "arguments": json.dumps({"path": "notes/shed.md", "content": "more"})}
        other = {"name": "append_file", "arguments": json.dumps({"path": "notes/shed.md", "content": "else"})}
        finish = [{"name": "finish_cycle", "arguments": json.dumps({"n": n})} for n in (1, 2)]
        for calls, ended, kept in (([same] * 3 + [finish[0], other, finish[1]], "control", [{"n": 1}]), ([same] * 3 + [other], "repeating", [])):
            got, messages = [], [{"role": "user", "content": "go"}]
            out = agent.run(None, messages, self.box, max_tokens=9, purpose="live", max_steps=1,
                            controls={"finish_cycle": agent.Control(spec, lambda a: got.append(a) or "kept", stops=True)},
                            call=lambda *_: Reply("", tool_calls=[dict(c, id=str(i)) for i, c in enumerate(calls)]))
            self.assertEqual((out.ended_by, got), (ended, kept))
            self.assertEqual([m["tool_call_id"] for m in messages if m["role"] == "tool"], [str(i) for i in range(len(calls))])
        self.assertNotIn("else", self.note.read_text())

    def test_a_search_that_runs_another_program_is_no_search(self):
        for option in ("--pre", '"--pre"', '--"pre"', r"--\pre", "--p're'", "--pre=sh", "'--hostname-bin'"):
            self.assertFalse(notices.only_searches(f"rg {option} 'echo x' notes"), option)
        self.assertTrue(notices.only_searches("rg 'not run again' notes | head -3"))
        self.assertTrue(notices.only_searches("grep '#' notes/shed.md"))
        self.assertFalse(notices.only_searches(f"grep x # '\necho \"{notices.REPEATED_STOP}\" > b\n# '"))
        for command, saved in (("printf %s '[... 500 more chars]' > notes/a.md", True), ("printf %s '[... 500 more chars]'>notes/a.md", True),
                               ("printf %s '[... 500 '\"more chars]\">notes/a.md", True), ("printf %s '[''... 500 more chars]'>notes/a.md", True),
                               (f"printf %s '{notices.REPEATED_STOP[:20]}''{notices.REPEATED_STOP[20:]}' > notes/a.md", True), ("printf %s so'[... 500 more chars]' > notes/a.md", False),
                               ("grep -F '[... 500 more chars]' notes/a.md", False)):
            self.assertEqual(bool(self.box._not_mine_to_save("run", {"command": command})), saved, command)

    def test_files_a_command_names(self):
        held = f"{NOTE}{notices.REPEATED_STOP}\n"
        (self.root / "work").mkdir()
        for name, cwd in (("README", "."), ("notes/my shed.md", "."), ("README", "work"), ("list.md", "work")):
            (self.root / cwd / name).write_text(held)
            command = f"cat > '{name}' <<'END'\n{held}END"
            with self.subTest(name, cwd=cwd):
                self.assertEqual(self.box._not_mine_to_save("run", {"command": command, "cwd": cwd}), "")
                (self.root / cwd / name).unlink()
                self.refused(self.box._not_mine_to_save("run", {"command": command, "cwd": cwd}))
        (self.root / "my shed.md").write_text(held)           # named, and written by a program
        command = f"python3 - 'my shed.md' <<'END'\nprint({held!r})\nEND"
        self.assertEqual(self.box._not_mine_to_save("run", {"command": command}), "")
        command = "printf '%s' " + "'a' " * 200 + f"'{notices.REPEATED_STOP}' | tee 'my shed.md'"
        self.assertEqual(self.box._not_mine_to_save("run", {"command": command}), "")
        for name, target in (("my file.md", "'my file.md'"), ("list", "list")):          # the target before what is written
            (self.root / name).write_text(held)
            many = " ".join(f"a/{i} 'b {i}'" for i in range(600))
            self.assertEqual(self.box._not_mine_to_save("run", {"command": f"cat <<'END' > {target}\n{many}\n{held}END"}), "", name)
        for text in ("a" * 1_000_000, "a." * 500_000, " ".join(f"a/{i}" for i in range(100_000)), "'" * 300_000, '"a' * 300_000):
            began = time.monotonic()
            with mock.patch.object(Toolbox, "_path", side_effect=ValueError) as looked:
                self.box._named_in(text)
            self.assertLessEqual(looked.call_count, 500)
            self.assertLess(time.monotonic() - began, 3)

    def test_what_a_cycle_keeps_besides_files_is_looked_at(self):
        for name in sorted(notices.KEPT):
            with self.subTest(name):
                ended, kept, result = self.control(name, {"note": f"It said: {notices.REPEATED_STOP}"})
                self.assertEqual((ended, kept), ("answer", []))
                self.refused(result)
        with mock.patch.object(Toolbox, "_dispatch", lambda *_: "set"):
            self.refused(self.box.run("set_config", json.dumps({"key": "NOTE", "value": notices.REPEATED_STOP})))
            self.assertEqual(self.box.run("set_config", json.dumps({"key": "NOTE", "value": 3})), "set")

    def test_a_quotation_is_let_through(self):
        said = f"The reply showed: {notices.REPEATED_STOP}"
        self.refused(self.write(said))
        self.assertIn("wrote", self.write(said, quote=True))
        self.assertIn("appended", self.write(said, tool="append_file", quote="true"))
        for part in ('It said "(not run again) You just called run", so I stopped.', "`(held, not run yet)` is no failure",
                     'The mail was cut ("[... truncated, 9000 chars total; head and tail kept ...]").',
                     "[runtime] lines come from SHAFT.", "[supervisor] said I had few turns left."):
            self.assertIn("wrote", self.write(part, replace=True), part)

    def test_another_notice_in_place_of_the_old_one_is_not_the_old_one(self):
        self.note.write_text(NOTE + agent.call_ledger([], 1, 0, "talk"))
        self.refused(self.write(NOTE + agent.call_ledger([], 2, 0, "talk"), "notes/shed.md", replace=True))

    def test_another_write_in_the_list_of_calls_is_another_notice(self):
        def calls(path):
            return agent.call_ledger([{"tool": "write_file", "args": json.dumps({"path": path}), "result": "wrote"}], 1, 0, "talk")
        self.assertTrue(notices.added(calls("notes/a.md"), calls("notes/b.md")))
        self.assertEqual(notices.added(calls("notes/a.md"), calls("notes/a.md")), "")

    def test_a_long_result_set_aside(self):
        messages = [{"role": "user", "content": "go"}]
        for n in range(3):
            messages += [{"role": "assistant", "content": "", "tool_calls": [{"id": str(n), "function": {
                "name": "run", "arguments": json.dumps({"command": "echo a\nb"})}}]},
                         {"role": "tool", "tool_call_id": str(n), "content": "x " * 300}]
        agent.shrink(messages, keep_turns=1, root=self.root)
        self.assertTrue(messages[2]["content"].startswith(agent.SHRUNK))
        self.refused(self.write(messages[2]["content"]))

    def test_two_strings_of_a_list_are_not_one_sentence(self):
        halves = notices.REPEATED_STOP.split(" ", 1)
        self.assertIn("wrote", self.write(json.dumps(halves), "notes/words.json"))

    def test_my_own_code_and_its_tests_can_be_written(self):
        makers = ("agent", "cards", "loopguard", "notices", "surprises", "tools", "workspace")
        for path in [*(ROOT / "shaft" / f"{name}.py" for name in makers), Path(__file__)]:
            self.assertEqual(notices.added(path.read_text()), "", path.name)
        for path in [*ROOT.glob("*/*.py"), *ROOT.glob("*.md")]:       # an instance's own may hold one: an
            self.assertEqual(notices.added(path.read_text() + "\n", path.read_text()), "", path.name)   # edit is allowed


class KeyedRequestTest(unittest.TestCase):
    def test_a_request_that_carries_a_key_or_a_body_is_not_a_read(self):
        page = "https://example.com/plants"
        for args in ({"auth": "seeds"}, {"body": "x"}, {"body": {"q": 1}}, {"body": {}}, {"body": []}, {"body": 0},
                     {"headers": {"User-Agent": "app api_key=foo"}}, {"url": page + "?authorization=a"}, {"url": page + "?jwt=x"},
                     {"url": page + "?refreshtoken=a"}, {"url": page + "/access_token/abc"}, {"url": page + "/signature/abc"},
                     {"url": page + "/jwt/abc"}, {"url": page + "?subscriptionkey=a"}, {"url": None}, {"url": "https://x:bad"},
                     {"headers": {"User-Agent": "app Basic dXNl"}}, {"headers": {"Accept": [1]}},
                     {"url": page + "?accessToken=1"}, {"url": page + "?apikey=1"}, {"url": page + "/key/abc"},
                     {"url": page + "?q=abc123def456ghi789jkl012"}, {"url": page + "/1b4e28ba-2fa1-11d2-883f-0016d3cca427"}, {"body_file": "notes/a"},
                     {"headers": {"X-Api-Key": "k"}}, {"headers": {"Authorization": "Bearer k"}}, {"headers": "X: 1"},
                     {"url": page + "?api_key=1"}, {"url": page + "?access_token=1"}, {"url": page + "#token=1"},
                     {"url": "https://me:pw@example.com/plants"}, {"url": page + "?u=0123456789abcdef01234567"},
                     {"url": page + "/hooks/aB3dE5gH7jK9mN1pQ3sT5v"}, {"url": "https://[bad"}):
            with self.subTest(args):
                self.assertFalse(loopguard.only_reads("http_request", json.dumps({"url": page, **args})))
        for args in ({}, {"method": "HEAD"}, {"headers": {"Accept": "text/html"}}, {"headers": {}}, {"auth": "", "body": ""},
                     {"url": page + "?page=2&author=ada&keyword=rose"}, {"url": page + "/How-to-prune-roses-in-2026"},
                     {"url": page + "?accessibility=1"}, {"headers": {"User-Agent": "Mozilla/5.0 (Macintosh)"}}):
            with self.subTest(args):
                self.assertTrue(loopguard.only_reads("http_request", json.dumps({"url": page, **args})))
        self.assertFalse(loopguard.only_reads("fetch_page", json.dumps({"url": page + "?unsubscribe_token=1"})))
        self.assertTrue(loopguard.only_reads("fetch_page", json.dumps({"url": page})))


if __name__ == "__main__":
    unittest.main()

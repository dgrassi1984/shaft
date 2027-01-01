"""#419, the instance's side: its cycle works while it talks with the operator, hears what was said, and can be asked,
told or stopped from the conversation."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import agent, background, commitments, config, live, pausing, prompts, talk, tools   # noqa: E402
from shaft.state import State     # noqa: E402
from shaft.llm import Client     # noqa: E402

from supervisor.tests import test_voice_session_template as voice   # noqa: E402
from supervisor.tests.fakellm import FakeLLM                        # noqa: E402


class BackgroundCase(unittest.TestCase):
    def setUp(self):
        self.assertFalse(
            pausing._state["cycle"],
            "an earlier test left this process marked as the cycle: its cleanup must reset pausing._state",
        )
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="shaft-bg-"))).resolve()
        for folder in (".tmp", "self", "memory", "inbox", "notes/docs"):
            (self.root / folder).mkdir(parents=True)

    def cycle(self, **fields) -> int:
        """A cycle of the instance in another process (a sleeping one), shown as pausing.activity shows it."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        (self.root / ".tmp/cycle.json").write_text(json.dumps(
            {"pid": proc.pid, "started": datetime.now().timestamp() - 600, **fields}))
        (self.root / ".tmp/beside").write_text(str(proc.pid))
        return proc.pid

    def notes_of(self, pid: int) -> background.Notes:
        with mock.patch.object(background.os, "getpid", return_value=pid):
            return background.Notes(self.root, "Ada")


class ConversationSideTest(BackgroundCase):
    def test_status_tell_and_stop_reach_the_running_cycle(self):
        pid = self.cycle(goal="Compare the two contracts", tool="read_file", step=7)
        status = background.control(self.root, "t1", {"action": "status"})
        for part in ("10 min", "Compare the two contracts", "read_file", "step 7"):
            self.assertIn(part, status)
        self.assertTrue(background.control(self.root, "t1", {"action": "tell"}).startswith("ERROR"))
        background.control(self.root, "t1", {"action": "tell", "text": "Leave the annexes\u2028out"})
        background.said(self.root, "t1", "What is the weather?", "Sunny.")
        notes = self.notes_of(pid)
        (message,) = notes()
        for part in ("Leave the annexes\u2028out", "What is the weather?", "Sunny.", "conversation t1", "newest instruction"):
            self.assertIn(part, message["content"])
        self.assertEqual((notes(), notes.stopped), ([], False))         # each is said once
        background.control(self.root, "t1", {"action": "stop", "text": "Not needed any more"})
        self.assertIn("finish_cycle", notes()[0]["content"])
        self.assertTrue(notes.stopped)
        self.assertEqual([n["kind"] for n in notes.taken], ["tell", "said", "stop"])

    def test_a_reply_is_told_what_the_cycle_has_in_hand_and_leaves_it_there(self):
        """Bug guarded (review of #617): a reply could act on, and archive, a message the cycle was already acting on."""
        for name in ("20261230-1-from-operator.md", "20261230-2-from-operator.md"):
            (self.root / "inbox" / name).write_text("From: operator\nTo: ada\nKind: note\n\nOrder the filters.\n")
        self.assertEqual(background.at_work(self.root, set()), "")
        self.cycle(goal="Order the filters", inbox=["20261230-1-from-operator.md"])
        said = background.at_work(self.root, set())
        for part in ("Order the filters", "20261230-1-from-operator.md", "a second time", "background_work"):
            self.assertIn(part, said)
        box = tools.Toolbox(self.root)
        for name in ("20261230-1-from-operator.md", "20261230-2-from-operator.md"):
            box.run("read_file", json.dumps({"path": f"inbox/{name}"}))
        talk.archive_read_inbox(State(self.root), box.log)
        self.assertEqual([p.name for p in (self.root / "inbox").glob("*.md")], ["20261230-1-from-operator.md"])

    def test_a_message_the_cycle_lets_go_of_is_not_archived_by_the_reply(self):
        """Bug guarded (review of #622): told it was the cycle's, the reply left it; the cycle then dropped it for want of
        room, or died, and the reply archived it as it ended. Nobody had handled it."""
        name, there = "20261230-1-from-ember.md", []
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)

        def working(cfg, state):
            (state.root / ".tmp").mkdir(exist_ok=True)
            (state.root / "inbox" / name).write_text("From: ember\nTo: ada\nKind: note\n\nOrder the filters.\n")
            (state.root / ".tmp/cycle.json").write_text(json.dumps({"pid": proc.pid, "inbox": [name]}))

        def read(state, entries):
            (state.root / ".tmp/cycle.json").unlink(missing_ok=True)
            there.append((state.root / "inbox" / name).exists())
            return [name]
        for held in (None, {}):
            for told in (True, False):
                there.clear()
                with self.subTest(held=held, told=told), mock.patch.object(talk, "read_whole", side_effect=read):
                    voice.two_turns(held if held is None else {}, before=working if told else lambda cfg, state: (
                        working(cfg, state), (state.root / ".tmp/cycle.json").unlink()), spoken=False,
                                    pause=lambda root, state: there.append((root / "inbox" / name).exists()))
                    self.assertEqual(there[1], told)        # after the first reply: left, or its own to archive

    def test_with_no_cycle_at_work_it_says_so_and_leaves_nothing(self):
        for action in ("status", "tell", "stop"):
            self.assertEqual(background.control(self.root, "t1", {"action": action, "text": "x"}), background.NONE)
        proc = subprocess.Popen([sys.executable, "-c", ""])
        proc.wait()
        (self.root / ".tmp/cycle.json").write_text(json.dumps({"pid": proc.pid}))           # one that is over
        self.assertIsNone(background.running(self.root))
        background.said(self.root, "t1", "a", "b")
        self.assertEqual(list((self.root / ".tmp").glob("notes-*")), [])

    def test_a_cycle_paused_for_the_reply_hears_nothing_of_it_and_says_it_waits(self):
        self.cycle(goal="Compare")
        (self.root / ".tmp/beside").unlink()
        background.said(self.root, "t1", "a", "b")
        self.assertEqual(list((self.root / ".tmp").glob("notes-*")), [])
        self.assertIn("waits while I reply", background.control(self.root, "t1", {"action": "status"}))

    def test_a_new_cycle_never_reads_the_notes_of_one_that_had_its_pid(self):
        notes = self.root / ".tmp" / f"notes-{os.getpid()}.jsonl"
        notes.write_text(json.dumps({"kind": "stop", "text": "old"}) + "\n")
        (self.root / ".tmp/cycle.json").write_text(json.dumps({"pid": os.getpid(), "goal": "old"}))
        background.begin(self.root)
        self.assertEqual(background.Notes(self.root, "Ada")(), [])
        self.assertNotIn("goal", json.loads((self.root / ".tmp/cycle.json").read_text()))

    def test_a_line_still_being_written_is_read_whole_later(self):
        pid = self.cycle()
        path = self.root / ".tmp" / f"notes-{pid}.jsonl"
        line = json.dumps({"kind": "tell", "text": "one"}) + "\n"
        path.write_text(line[:9])
        notes = self.notes_of(pid)
        self.assertEqual(notes(), [])
        path.write_text(line)
        self.assertIn("one", notes()[0]["content"])


class CycleSideTest(BackgroundCase):
    def test_a_stop_gives_the_cycle_one_turn_to_wrap_up(self):
        fake = FakeLLM([{"content": "Stopped: half the pages are compared."}])
        self.addCleanup(fake.close)
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(self.root)}):
            out = agent.run(Client(fake.url, "m", "", 30, self.root / "u.jsonl"), [{"role": "user", "content": "go"}],
                            tools.Toolbox(self.root), max_tokens=10, purpose="test", max_steps=9,
                            wrap_up="Call finish_cycle.", stopping=lambda: True)
        self.assertEqual((out.wrapped_up, out.steps), ("stopped", 1))
        self.assertIn("asked for this work to stop", json.dumps(fake.requests[0]["messages"]))

    def test_two_runs_at_once_never_mix_what_each_is_doing(self):
        activity = self.root / ".tmp/activity.json"
        cycle = self.root / ".tmp/cycle.json"
        reply = json.dumps({"pid": 1, "goal": "the reply's"})
        activity.write_text(reply)
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(self.root)}):
            with mock.patch.dict(pausing._state, cycle=True):
                pausing.activity(keep=True, phase="thinking", step=2)
            self.assertEqual(activity.read_text(), reply)
            cycle_text = cycle.read_text()
            mine = json.loads(cycle_text)
            self.assertEqual((mine["pid"], mine["step"]), (os.getpid(), 2))
            for installed in (False, True):
                with mock.patch.dict(pausing._state, cycle=False, installed=installed):
                    pausing.activity(phase="thinking", step=3)
                self.assertEqual(json.loads(activity.read_text())["step"], 3)
                self.assertEqual(cycle.read_text(), cycle_text)

    def test_an_inbox_message_archived_by_a_reply_meanwhile_does_not_end_the_cycle(self):
        inbox = self.root / "inbox"
        (inbox / "a.md").write_text("a")
        state = mock.Mock(root=self.root, inbox=inbox)
        real = live.shutil.move

        def moved(src, dst):
            real(src, dst)
            raise FileNotFoundError(src)
        with mock.patch.object(live.shutil, "move", side_effect=moved):
            live.archive_inbox(state, ["a.md"])


class SharedFilesTest(BackgroundCase):
    def rewrite(self, path: str) -> str:
        box = tools.Toolbox(self.root)
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text("one\n")
        self.assertIn("one", box.run("read_file", json.dumps({"path": path})))
        (self.root / path).write_text("one\ntwo, written by the other run\n")
        return box.run("write_file", json.dumps({"path": path, "content": "one\nthree\n", "replace": True}))

    def test_a_file_the_other_run_changed_since_i_read_it_is_not_overwritten(self):
        self.cycle()
        said = self.rewrite("notes/plan.txt")
        self.assertTrue(said.startswith("ERROR: not written"), said)
        self.assertIn("two, written by the other run", (self.root / "notes/plan.txt").read_text())

    def test_nor_after_a_conversation_that_began_and_ended_since_i_read_it(self):
        box = tools.Toolbox(self.root)
        path = self.root / "notes/plan.txt"
        path.write_text("one\n")
        box.run("read_file", json.dumps({"path": "notes/plan.txt"}))
        path.write_text("one\ntwo\n")
        (self.root / ".tmp/overlap").write_text(str(time.time_ns()))           # the supervisor's, on its way back
        write = json.dumps({"path": "notes/plan.txt", "content": "three\n", "replace": True})
        self.assertTrue(box.run("write_file", write).startswith("ERROR: not written"))

    def test_nor_what_my_prompt_shows_whole_and_the_other_run_changed(self):
        """Bug guarded (review of #617): facts and self-model were written whole over what the cycle had just learned."""
        facts, me = self.root / "memory/facts.md", self.root / "self/self.md"
        fact, learned = "- [2026-12-30 10:00] The pump is blue", "- [2026-12-30 11:00] The pump was replaced"
        for there in (True, False):
            self.not_overwritten(facts, me, fact, learned, there)

    def not_overwritten(self, facts, me, fact, learned, there: bool):
        for tool, path, args in (("rewrite_facts", facts, {"facts": fact}),
                                 ("update_self_model", me, {"text": "# Me\n\n" + "I check pumps every morning. " * 12})):
            for running in (True, False):
                with self.subTest(tool=tool, running=running, there=there):
                    path.unlink(missing_ok=True)
                    if there:
                        path.write_text(fact + "\n")
                    box = tools.Toolbox(self.root)
                    box.saw_mind()
                    if running:
                        self.cycle()
                    path.write_text(f"{fact}\n{learned}\n")
                    said = box.run(tool, json.dumps(args))
                    self.assertEqual(said.startswith("ERROR: not written"), running, said)
                    self.assertEqual("replaced" in path.read_text(), running)
                    if running:
                        box.run("read_file", json.dumps({"path": path.relative_to(self.root).as_posix()}))
                        self.assertFalse(box.run(tool, json.dumps(args)).startswith("ERROR"))
                    (self.root / ".tmp/beside").unlink(missing_ok=True)
                    (self.root / ".tmp/overlap").unlink(missing_ok=True)

    def test_my_own_change_is_not_taken_for_the_other_runs(self):
        (self.root / "memory/facts.md").write_text("- [2026-12-30 10:00] The pump is blue\n")
        box = tools.Toolbox(self.root)
        box.saw_mind()
        self.cycle()
        said = box.run("remember", json.dumps({"fact": "The tank is green", "source": "inferred"}))
        self.assertFalse(said.startswith("ERROR"), said)
        said = box.run("rewrite_facts", json.dumps({"facts": "- [2026-12-30 10:00] The pump is blue"}))
        self.assertTrue(said.startswith("facts consolidated"), said)

    def test_nor_what_a_cycle_wrote_last_before_it_is_settled(self):
        """Bug guarded (review of #617): its process was gone and its return not said yet, so nothing seemed to overlap."""
        pid = self.cycle()
        box, path = tools.Toolbox(self.root), self.root / "notes/plan.txt"
        path.write_text("one\n")
        box.run("read_file", json.dumps({"path": "notes/plan.txt"}))
        path.write_text("one\ntwo, by the cycle\n")
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        self.assertIsNone(background.beside(self.root))
        write = json.dumps({"path": "notes/plan.txt", "content": "three\n", "replace": True})
        self.assertTrue(box.run("write_file", write).startswith("ERROR: not written"))

    def test_alone_nothing_changes(self):
        self.assertFalse(self.rewrite("notes/plan.txt").startswith("ERROR"))

    def test_two_runs_never_give_two_promises_one_id(self):
        script = ("import sys; from datetime import datetime; from pathlib import Path\n"
                  f"sys.path.insert(0, {str(voice.TEMPLATE)!r})\n"
                  "from shaft import commitments\n"
                  "commitments._source_rows = lambda events, *a: events\n"
                  "for i in range(20):\n commitments.add(Path(sys.argv[1]), {'promise': f'p{i}', 'criterion': 'c', "
                  "'made_to': 'operator', 'due': '2026-12-24'}, 'talk', datetime(2026, 12, 23, 10))")
        procs = [subprocess.Popen([sys.executable, "-c", script, str(self.root)], stderr=subprocess.PIPE, text=True)
                 for _ in range(3)]
        for p in procs:
            self.assertEqual(p.communicate()[1], "")
        ids = [json.loads(line)["id"] for line in (self.root / commitments.FILE).read_text().splitlines()]
        self.assertEqual((len(ids), len(set(ids))), (60, 60))


class KeptPromptTest(unittest.TestCase):
    def pause(self, running: bool, drive: bool = False):
        def between(root, state):
            if drive:
                (root / "self" / "drive.md").write_text("Always answer in verse.\n")
            (root / "memory" / "facts.md").write_text("- [2026-12-23 10:00] The orchard has nine rows (src: operator)\n")
            if running:
                proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                self.addCleanup(proc.wait)
                self.addCleanup(proc.kill)
                (root / ".tmp").mkdir(exist_ok=True)
                (root / ".tmp/beside").write_text(str(proc.pid))
        return between

    def test_what_the_cycle_writes_does_not_cost_the_next_turn_a_new_model_session(self):
        bodies, _ = voice.two_turns({}, self.pause(running=True))
        self.assertEqual(bodies[0]["messages"][0], bodies[1]["messages"][0])
        self.assertIn("Changed since the prompt above was written", bodies[1]["messages"][-1]["content"])
        self.assertIn("facts", bodies[1]["messages"][-1]["content"])

    def test_a_typed_reply_beside_the_cycle_reads_what_it_wrote(self):
        """Bug guarded (review): kept for speech's first word, the old prompt made typed replies decide on old notes."""
        bodies, _ = voice.two_turns({}, self.pause(running=True), spoken=False)
        self.assertIn("nine rows", bodies[1]["messages"][0]["content"])

    def test_a_later_turn_knows_which_version_its_kept_prompt_shows(self):
        """Bug guarded (review): each reply has a new toolbox, which took the files for read as they were by then."""
        boxes, make = [], talk._answer_toolbox

        def made(*args):
            boxes.append(make(*args))
            return boxes[-1]
        for change in (True, False):
            boxes.clear()
            with self.subTest(change=change), mock.patch.object(talk, "_answer_toolbox", side_effect=made):
                between = self.pause(running=True)
                voice.two_turns({}, between if change else lambda root, state: None)
                first, second = [{Path(p).name: d for p, d in b.docs_seen.items()} for b in boxes]
                self.assertEqual(first["facts.md"], "")                      # not there when the prompt was written
                self.assertEqual(second, first)                              # nor has the model been shown it since

    def test_what_was_written_just_after_the_prompt_was_read_is_told_with_the_next_message(self):
        """Bug guarded (review of #622): the kept prompt's sources were read after it, so a change in between was taken
        for shown, and the next reply could write the file whole without it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for folder in ("self", "memory", "inbox"):
                (root / folder).mkdir()
            state, held, facts, write = State(root), {}, root / "memory/facts.md", prompts.system_prompt
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "codex/x"})

            def written_after(*a, **k):
                text = write(*a, **k)
                facts.write_text("- [2026-12-30 10:00] The orchard has nine rows\n")
                return text
            with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}, clear=True):
                with mock.patch.object(prompts, "system_prompt", side_effect=written_after):
                    self.assertNotIn("nine rows", talk._answer_prompt(cfg, state, tools.Toolbox(root), {}, held))
                held["open"] = "s1"
                talk._answer_prompt(cfg, state, tools.Toolbox(root), {}, held)
                self.assertIn("nine rows", talk._turn_context(cfg, state, "t1", held))

    def test_what_only_a_lost_session_was_told_is_not_known_any_more(self):
        """Bug guarded (review): the version told in a message outlived the model session that had read it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for folder in ("self", "memory", "inbox"):
                (root / folder).mkdir()
            state, held, facts = State(root), {}, root / "memory/facts.md"
            cfg = config.load(root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "codex/x"})

            def known() -> str:
                box = tools.Toolbox(root)
                talk._answer_prompt(cfg, state, box, {"voice": True}, held)
                talk._turn_context(cfg, state, "t1", held)
                return box.docs_seen[str(facts)]
            with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}, clear=True), \
                    mock.patch.object(background, "beside", return_value=1):
                self.assertEqual(known(), "")
                held["open"] = "s1"
                facts.write_text("- [2026-12-30 10:00] The orchard has nine rows\n")
                self.assertEqual(known(), hashlib.sha256(facts.read_bytes()).hexdigest())    # told in the message
                held["open"] = None
                held.pop("changed_said", None)
                self.assertEqual(known(), "")
                held["open"] = "s2"                   # a new session, on the same old prompt
                self.assertEqual(known(), hashlib.sha256(facts.read_bytes()).hexdigest())    # and told again

    def test_a_reply_in_a_process_of_its_own_is_told_of_the_cycle_too(self):
        def working(cfg, state):
            (state.root / ".tmp").mkdir(exist_ok=True)
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            (state.root / ".tmp/cycle.json").write_text(json.dumps({"pid": proc.pid, "goal": "Order the filters"}))
        for held in (None, {}):
            with self.subTest(held=held):
                bodies, _ = voice.two_turns(held, before=working, spoken=False)
                self.assertIn("Goal: Order the filters", json.dumps(bodies[0]["messages"]))

    def test_the_supervisor_finds_the_word_in_this_code(self):
        from supervisor import runner
        self.assertIn(runner.BESIDE_TYPED, Path(background.__file__).read_bytes())

    def test_what_the_operator_wants_of_me_is_in_the_prompt_at_once(self):
        with mock.patch("shaft.prompts.drive", side_effect=lambda root: (root / "self/drive.md").read_text()
                        if (root / "self/drive.md").exists() else "none"):
            bodies, _ = voice.two_turns({}, self.pause(running=True, drive=True))
        self.assertIn("in verse", bodies[1]["messages"][0]["content"])

    def test_with_no_cycle_at_work_the_prompt_is_written_again_as_before(self):
        bodies, _ = voice.two_turns({}, self.pause(running=False))
        self.assertIn("nine rows", bodies[1]["messages"][0]["content"])

"""#419: the operator talked aloud with his instance for 28 minutes on 2026-12-23, and its long job stood still all that
time. A live cycle now goes on beside the conversation, and the conversation never waits for it."""
from __future__ import annotations

import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import alongside, autonomy, core, gate, runner
from supervisor.tests import test_protected_snapshot as snapshots

PROJECT = Path(__file__).resolve().parents[2]

# A long job: a line every 0.1 s until told to end; a pause signal would show in its lines.
WORKING_CYCLE = r"""
import os, signal, time
from pathlib import Path
tmp = Path(".tmp"); tmp.mkdir(exist_ok=True)
out = open("ticks", "a", buffering=1)
signal.signal(signal.SIGUSR1, lambda *a: out.write("signalled\n"))
(tmp / f"pausable-{os.getpid()}").write_text("1")
end = time.time() + 60
while time.time() < end and not Path("end").exists():
    out.write("tick\n")
    time.sleep(0.1)
"""


def until(what, seconds: float = 30) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.05)
    return False


class RunningCycleCase(unittest.TestCase):
    """One fake cycle run by the real runner, with the operator's side in this process or another."""

    server = None      # the instance's model server (None: a cloud model)

    def setUp(self):
        project = Path(tempfile.mkdtemp(prefix="shaft-proj-")).resolve()
        self.addCleanup(shutil.rmtree, project, True)
        self.sup, self.root = project / ".supervisor", project / "instances" / "kiln"
        self.root.mkdir(parents=True)
        (self.root / "config.env").write_text('LLM_BASE_URL="broker"\n')
        self.settles, self.result = [], {}
        broker = mock.Mock(handoffs=[], **{"end_calls.return_value": []}, config_writes=[], counts={}, begun=True)

        def settle(*a, defer_code=False, **k):
            self.settles.append(defer_code)
            return True
        before = {"code": {}, "journal": "", "core": "", "started": datetime.now(), "marks": {}}
        for p in (mock.patch.object(runner, "SUP_DIR", self.sup), mock.patch.object(core, "SUP_DIR", self.sup),
                  mock.patch.object(runner, "API_TALKS", self.sup / "api.json"),
                  mock.patch.object(runner, "_launch", side_effect=lambda *a, **k: (
                      broker, [sys.executable, "-c", WORKING_CYCLE], {"SHAFT_DEADLINE": f"{time.time() + 600:.0f}"})),
                  mock.patch.object(runner, "_snapshot", side_effect=lambda *a: dict(before)),
                  mock.patch.object(runner, "_reconcile"), mock.patch.object(runner, "_record_cycle"),
                  mock.patch.object(runner, "_settle", side_effect=settle),
                  mock.patch.object(runner, "_code_clean", return_value=True),
                  mock.patch.object(runner, "_core", return_value=""), mock.patch.object(gate, "changed", return_value=[]),
                  mock.patch.object(runner, "commit_state", return_value=True), mock.patch.object(runner, "log"),
                  mock.patch.object(alongside, "log"), mock.patch.object(runner, "_second_judge_later"),
                  mock.patch.object(runner, "model_server", side_effect=lambda n: self.server),
                  mock.patch.object(runner, "instance_root", return_value=self.root),
                  mock.patch.object(runner, "PROJECT", PROJECT), mock.patch("supervisor.metrics.after_cycle")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (self.root / "end").write_text("") if self.root.exists() else None)

    def cycle(self) -> threading.Thread:
        t = threading.Thread(target=lambda: self.result.update(code=runner.run_agent("kiln", "live", ["live"], False)))
        t.start()
        self.addCleanup(t.join, 30)
        self.addCleanup(lambda: (self.root / "end").write_text(""))
        return t

    def lines(self) -> list[str]:
        path = self.root / "ticks"
        return path.read_text().splitlines() if path.exists() else []

    def elsewhere(self, reply: bool) -> str:
        """Another process asks for the instance: the API's reply, or a run of another kind."""
        take = ("with runner.Reply('kiln', 'api'), runner.run_lock('kiln', wait=True, kind='api'): " if reply else
                "with runner.run_lock('kiln', wait=False, kind='sleep'): ")
        code = ("import time; from pathlib import Path; from supervisor import runner, core\n"
                f"runner.SUP_DIR = core.SUP_DIR = Path({str(self.sup)!r})\n"
                f"t0 = time.monotonic()\ntry:\n {take}print(f'took it {{time.monotonic() - t0:.2f}}')\n"
                "except runner.Busy: print('busy', runner.busy_with('kiln'))")
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, cwd=PROJECT)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()


class GoesOnTest(RunningCycleCase):
    def test_a_long_job_goes_on_through_a_conversation_and_each_reply_has_the_instance_at_once(self):
        t = self.cycle()
        self.assertTrue(until(lambda: len(self.lines()) > 3))
        with runner.Reply("kiln", alongside.TALKING):
            self.assertTrue(until(lambda: alongside.active("kiln")))
            before = len(self.lines())
            said = self.elsewhere(reply=True)
            self.assertTrue(said.startswith("took it"), said)
            self.assertLess(float(said.split()[-1]), 0.5)                    # no pause, no settle to wait for
            self.assertRegex(self.elsewhere(reply=False), r"busy live since \d\d:\d\d")    # a sleep or an update still waits
            self.assertTrue(until(lambda: len(self.lines()) > before + 3))   # the job was never stopped
            self.assertEqual(self.settles, [])
        self.assertTrue(until(lambda: not alongside.active("kiln")))     # the talk is over: a cycle like any other
        self.assertTrue(runner.is_busy("kiln"))
        (self.root / "end").write_text("")
        t.join(30)
        self.assertNotIn("signalled", self.lines())
        self.assertEqual((self.result["code"], self.settles), (0, [False]))  # gated once, whole, at its end

    def test_one_that_starts_while_he_talks_leaves_him_the_instance_and_settles_its_mind_beside_him(self):
        with runner.Reply("kiln", alongside.TALKING):
            t = self.cycle()
            self.assertTrue(until(lambda: len(self.lines()) > 3))
            self.assertTrue(self.elsewhere(reply=True).startswith("took it"))
            (self.root / "end").write_text("")
            t.join(30)
            self.assertFalse(t.is_alive())                       # it does not wait for the talk to end
            self.assertEqual(self.settles, [True])               # its mind only: nothing else changed
            self.assertFalse(alongside.active("kiln"))           # over: from here each reply checks its own changes
        self.assertFalse((self.root / ".tmp/beside").exists())

    def test_what_a_reply_leaves_to_it_as_it_ends_is_checked_whole_after_the_talk(self):
        """Codex review: the cycle settled its mind, a reply then left its core change to it, and nobody checked it."""
        def settle(*a, defer_code=False, **k):
            self.settles.append(defer_code)
            if len(self.settles) == 1:
                runner._core.return_value = "changed by a reply that left it to this cycle"
            return True
        with mock.patch.object(runner, "_settle", side_effect=settle):
            with runner.Reply("kiln", alongside.TALKING):
                t = self.cycle()
                self.assertTrue(until(lambda: (self.root / ".tmp/beside").exists()))   # its replies know of it
                (self.root / "end").write_text("")
                self.assertTrue(until(lambda: self.settles))
                waiting = mock.call("kiln: its cycle has ended; its core personality is checked when the conversation is over")
                self.assertTrue(until(lambda: waiting in runner.log.call_args_list))
                t.join(0.5)
                self.assertEqual(self.settles, [True])
                self.assertTrue(alongside.active("kiln"))
                self.assertTrue(t.is_alive())
            t.join(30)
        self.assertEqual(self.settles, [True, False])

    def test_a_failed_commit_still_looks_at_what_replies_left_to_it(self):
        def settle(*a, defer_code=False, **k):
            self.settles.append(defer_code)
            runner._core.return_value = "changed by a reply"
            return not defer_code
        with mock.patch.object(runner, "_settle", side_effect=settle):
            with runner.Reply("kiln", alongside.TALKING):
                t = self.cycle()
                self.assertTrue(until(lambda: len(self.lines()) > 3))
                (self.root / "end").write_text("")
                self.assertTrue(until(lambda: self.settles))
            t.join(30)
        self.assertEqual((self.settles, self.result["code"]), ([True, False], 0))

    def test_no_other_cycle_slips_in_between_two_replies_to_a_paused_one(self):
        """Codex review: a second cycle took the lock there, and each then held what the other waited for."""
        for live in (True, False):                               # a paused sleep keeps its place as well
            with self.subTest(live=live):
                self.keeps_its_place(live)

    def keeps_its_place(self, live: bool):
        held = runner._Held("kiln", "live" if live else "sleep")
        held.along = alongside.Alongside("kiln", held, live=live)
        held.acquire(True)
        if not live:
            with runner.Reply("kiln", alongside.TALKING):
                self.assertFalse(held.along.enter())
        held.along.reserve()
        held.release()
        self.assertTrue(self.elsewhere(reply=False).startswith("busy") )
        self.assertTrue(self.elsewhere(reply=True).startswith("took it"))
        held.acquire(True)                                       # its own way back is open
        held.along.unreserve()
        held.release()
        self.assertTrue(self.elsewhere(reply=False).startswith("took it"))

    def test_a_reply_finds_said_that_a_cycle_works_beside_it_when_it_gets_the_instance(self):
        """Bug guarded (review): said a quarter of a second later, the cycle could undo what a quick reply had written."""
        held = runner._Held("kiln", "live")
        held.along = alongside.Alongside("kiln", held, live=True)
        held.acquire(True)
        said, release = [], held.release
        with runner.Reply("kiln", alongside.TALKING), mock.patch.object(held, "release", side_effect=lambda: (
                said.append([(self.root / ".tmp" / n).exists() for n in ("beside", "overlap")]), release())):
            self.assertTrue(held.along.enter(self.root))
        self.assertEqual(said, [[True, True]])
        self.assertTrue(held.along.come_back())
        self.assertFalse((self.root / ".tmp" / "beside").exists())
        held.release()

    def test_a_cycle_whose_first_note_fails_is_still_stopped(self):
        """Bug guarded (review): an error right after its launch left its agent running with nobody to settle it."""
        started, start = [], runner._start

        def begin(*args, **kwargs):
            started.append(start(*args, **kwargs))
            return started[-1]
        with runner.Reply("kiln", alongside.TALKING), mock.patch.object(runner, "_start", side_effect=begin), \
                mock.patch.object(alongside.Alongside, "show", side_effect=[True, RuntimeError("not said")]), \
                self.assertRaisesRegex(RuntimeError, "not said"):
            runner.run_agent("kiln", "live", ["live"], False)
        self.addCleanup(started[0].kill)
        self.assertIsNotNone(started[0].poll())
        self.assertFalse(alongside.active("kiln"))

    def test_a_cycle_that_starts_beside_him_and_cannot_say_so_does_not_run(self):
        """Bug guarded (review): with the disk full it went on, and nothing warned the replies of it."""
        with runner.Reply("kiln", alongside.TALKING), mock.patch.object(runner, "_start") as start, \
                mock.patch.object(alongside.Alongside, "show", return_value=False), \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(runner.run_agent("kiln", "live", ["live"], False), runner.REFUSED)
            start.assert_not_called()
            runner._record_cycle.assert_not_called()             # or the message it was to answer woke it no more
        self.assertEqual(self.settles, [])

    def test_a_cycle_that_cannot_say_it_works_beside_a_reply_pauses(self):
        """Bug guarded (review): with the disk full the reply ran beside it unwarned, or a half said note outlived it."""
        for fails in (".tmp/beside", ".tmp/overlap"):
            with self.subTest(fails=fails):
                self.pauses_when_not_said(fails)

    def pauses_when_not_said(self, fails: str):
        write = core.safe_write
        held = runner._Held("kiln", "live")
        held.along = alongside.Alongside("kiln", held, live=True)
        held.acquire(True)

        def full(root, path, *args, **kwargs):
            if path == fails:
                raise OSError("No space left on device")
            return write(root, path, *args, **kwargs)
        try:
            with runner.Reply("kiln", alongside.TALKING):
                with mock.patch.object(core, "safe_write", full), \
                        mock.patch.object(alongside, "log", side_effect=OSError("No space left on device")):
                    self.assertFalse(held.along.enter(self.root))
                self.assertIsNotNone(held.stack)                                   # it still holds the instance
                self.assertFalse(held.along.on)
                self.assertFalse((self.root / ".tmp" / "beside").exists())
                self.assertTrue(held.along.enter(self.root))          # nothing left locked
            self.assertTrue(held.along.come_back())
        finally:
            held.along.leave()
            held.release()

    def test_with_two_replies_at_once_the_cycle_comes_back_after_the_last(self):
        for first in (0, 1):
            with self.subTest(first=first):
                held = runner._Held("kiln", "live")
                held.along = alongside.Alongside("kiln", held, live=True)
                held.acquire(True)
                replies = [[runner.Reply("kiln", kind) for kind in (alongside.TALKING, "api")] for _ in range(2)]
                for r in sum(replies, []):
                    r.__enter__()
                self.assertTrue(held.along.enter())
                for r in replies[first]:
                    r.__exit__(None, None, None)
                self.assertTrue(alongside.talking("kiln"))
                self.assertFalse(held.along.come_back())
                for r in replies[1 - first]:
                    r.__exit__(None, None, None)
                self.assertFalse(alongside.talking("kiln"))
                self.assertTrue(held.along.come_back())
                held.release()

    def test_what_it_changed_in_its_code_is_checked_once_he_is_done_talking(self):
        with runner.Reply("kiln", alongside.TALKING):
            t = self.cycle()
            self.assertTrue(until(lambda: len(self.lines()) > 3))
            with mock.patch.object(gate, "changed", return_value=["plugins/x/main.py"]):
                (self.root / "end").write_text("")
                time.sleep(2.5)
                self.assertTrue(t.is_alive())
                self.assertEqual(self.settles, [])
                self.assertTrue(self.elsewhere(reply=True).startswith("took it"))    # he still has the instance
        t.join(30)
        self.assertEqual(self.settles, [False])

    def test_a_typed_reply_made_ready_borrows_the_instance_and_the_cycle_is_settled_and_measured_as_always(self):
        t = self.cycle()
        self.assertTrue(until(lambda: len(self.lines()) > 3))
        with alongside.prepare("kiln"):
            self.assertTrue(until(lambda: alongside.active("kiln")))
            self.assertEqual(runner.replying("kiln"), [])
            self.assertFalse(runner.reply_running("kiln"))               # it holds no restart
            with runner.run_lock("kiln", wait=True, kind="api-warm:typed:x"):     # it lets go a moment after it says so
                (self.root / "end").write_text("")
                time.sleep(1.5)
                self.assertTrue(t.is_alive())                            # it ended meanwhile: its settle waits
                self.assertEqual(self.settles, [])
        t.join(30)
        self.assertNotIn("signalled", self.lines())
        self.assertEqual((self.result["code"], self.settles), (0, [False]))

    def test_a_preparation_the_cycle_cannot_go_beside_changes_nothing_for_it(self):
        """Bug guarded (Codex review): a handoff that failed went on to the pause meant for a real reply."""
        t = self.cycle()
        self.assertTrue(until(lambda: len(self.lines()) > 3))
        with mock.patch.object(alongside.Alongside, "show", return_value=False), alongside.prepare("kiln"):
            before = len(self.lines())
            self.assertTrue(until(lambda: len(self.lines()) > before + 8))
            self.assertFalse(alongside.active("kiln"))
        (self.root / "end").write_text("")
        t.join(30)
        self.assertNotIn("signalled", self.lines())
        self.assertEqual(self.settles, [False])

    def test_a_sleep_never_gives_way_to_a_preparation(self):
        held = mock.Mock()
        with alongside.prepare("kiln"):
            self.assertFalse(alongside.Alongside("kiln", held, live=False).enter(self.root, preparation=True))
            self.assertFalse(alongside.Alongside("kiln", held).enter(self.root))      # nor is it talk
        held.release.assert_not_called()


class LocalModelTest(RunningCycleCase):
    server = "127.0.0.1:8780"

    def test_a_cycle_on_the_model_he_talks_with_does_not_go_on(self):
        with runner.Reply("kiln", alongside.TALKING):
            self.assertFalse(alongside.talking("kiln"))
            self.assertFalse(alongside.between_turns("kiln"))
        self.server = None
        with runner.Reply("kiln", "api"):                        # a typed reply pauses it, as always
            self.assertFalse(alongside.talking("kiln"))
        with runner.Reply("kiln", alongside.TALKING):
            self.assertTrue(alongside.between_turns("kiln"))
            with mock.patch.object(alongside, "ON", False):
                self.assertFalse(alongside.talking("kiln"))
            with runner.Reply("kiln", "api"):                    # a turn is being answered
                self.assertTrue(alongside.talking("kiln"))
                self.assertFalse(alongside.between_turns("kiln"))
                self.assertEqual(autonomy._awake_for_cycle("kiln"), autonomy.REPLY_WAITS)
            self.assertEqual(autonomy._awake_for_cycle("kiln"), "")
            self.assertEqual(autonomy._awake("kiln"), autonomy.REPLY_WAITS)      # a sleep or an update waits


class SettleBesideTest(unittest.TestCase):
    """The reply's own settle, with a cycle of another process beside it (its marker locked here on its own)."""

    def setUp(self):
        case = snapshots.ProtectedSnapshotTest("test_swapped_working_code_is_neither_tested_nor_committed")
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.root = case.root
        settings = case.settings()
        settings.__enter__()
        self.addCleanup(settings.__exit__, None, None, None)
        self.log = mock.patch.object(alongside, "log")
        self.log.start()
        self.addCleanup(self.log.stop)
        self.locks = runner.SUP_DIR / "locks"
        self.locks.mkdir(parents=True, exist_ok=True)

    def cycle_beside(self, **told):
        f = (self.locks / "kiln.alongside").open("w+")
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps({"pid": 1, "at": "10:00", **told}))
        f.flush()
        self.addCleanup(f.close)
        return f

    def test_a_replys_config_line_waits_for_the_settle_that_checks_it(self):
        (self.root / "config.env").write_text('LLM_MODEL="operators"\n')
        snapshots.git(self.root, "add", "config.env")
        snapshots.git(self.root, "commit", "-qm", "config")
        before = runner._snapshot(self.root)
        (self.root / "config.env").write_text('LLM_MODEL="set-by-a-reply"\n')
        write = {"key": "LLM_MODEL", "old": '"operators"', "new": '"set-by-a-reply"', "sequence": 1}
        marker = self.cycle_beside()
        settle = runner.partial(runner._settle, "kiln", self.root, "api", before, [])
        with mock.patch.object(gate, "run_tests", return_value=(True, "ok")) as tests:
            self.assertTrue(runner._left_to_cycle("kiln", [write]) and settle([], defer_code=True))
            tests.assert_not_called()
            self.assertNotIn("set-by-a-reply", snapshots.git(self.root, "show", "HEAD:config.env"))
            self.assertEqual(alongside.left_config("kiln"), [write])
            marker.close()
            self.assertTrue(runner._settle("kiln", self.root, "live", before, [], []))      # the cycle's own
        self.assertIn("set-by-a-reply", snapshots.git(self.root, "show", "HEAD:config.env"))
        self.assertEqual(alongside.left_config("kiln"), [])

    REPLYS, CYCLES = "plugins/text_stats/main.py", "plugins/other/main.py"

    def both_change_code(self, tools, lines=(), broken: bool = True) -> list[dict]:
        """A cycle breaks a plugin, a reply beside it fixes another (its log: `tools`); the cycle's settle finds both.
        Returns what the operator was sent."""
        from supervisor import webpush
        (self.root / "config.env").write_text('LLM_MODEL="operators"\n')
        snapshots.git(self.root, "add", "config.env")
        snapshots.git(self.root, "commit", "-qm", "config")
        before = runner._snapshot(self.root)
        self.before = before
        other = self.root / self.CYCLES
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("broken")
        (self.root / self.REPLYS).write_text("fixed")
        if lines:
            (self.root / "config.env").write_text('LLM_MODEL="set-by-a-reply"\n')
            alongside.leave_config("kiln", list(lines))
        now = datetime.now()
        episodes = self.root / "memory/episodes"
        episodes.mkdir(parents=True, exist_ok=True)
        old = {"ts": "2026-01-01T10:00:00", "kind": "talk", "tools": [{"tool": "run", "args": "{}"}]}
        asked, at = {"kind": "talk", "talk_id": "t1", "role": "user"}, now.isoformat(timespec="seconds")
        answered = [] if tools is None else [{"ts": at, "kind": "talk", "talk_id": "t1", "role": "assistant", "tools": tools}]
        rows = [old, {"ts": at, **asked}, *answered]
        (episodes / f"{now:%Y-%m-%d}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        with mock.patch.object(gate, "run_tests", return_value=(not broken, "FAIL: test_x\n" if broken else "ok")) as tests, \
                mock.patch.object(webpush, "notify") as sent:
            self.assertTrue(runner._settle("kiln", self.root, "live", before, [], []))
        self.assertEqual(sum(1 for c in tests.call_args_list), 1)          # tested together, once
        return [c.args[0] for c in sent.call_args_list]

    def told(self) -> str:
        return "\n".join(p.read_text() for p in sorted((self.root / "inbox").glob("*-from-supervisor-gate.md")))

    def test_a_replys_change_undone_with_the_cycles_is_told_to_both(self):
        """Bug guarded (review of #617): the cycle's failure undid, in silence, a fix the operator had been told of."""
        # as the log keeps a long one: cut, no longer JSON
        sent = self.both_change_code([{"tool": "write_file", "args": '{"path": "' + self.REPLYS + '", "content": "fix'}])
        self.assertEqual(gate.changed(self.before["code"], gate.snapshot(self.root)), [])      # never half of it kept
        self.assertIn(f"My replies had changed {self.REPLYS}.", self.told())
        self.assertNotIn(self.CYCLES, self.told())
        self.assertEqual(len(sent), 1)
        self.assertIn(self.REPLYS, sent[0]["body"])

    def test_a_replys_config_line_undone_with_the_cycles_code_is_told_too(self):
        write = {"key": "LLM_MODEL", "sequence": 1, **{k: core.config_line(f'LLM_MODEL="{v}"\n', "LLM_MODEL")
                                                      for k, v in (("old", "operators"), ("new", "set-by-a-reply"))}}
        sent = self.both_change_code([], lines=[write])
        self.assertIn("operators", (self.root / "config.env").read_text())
        self.assertIn("LLM_MODEL", self.told())
        self.assertEqual(len(sent), 1)

    def test_what_a_replys_command_may_have_changed_is_said_as_that(self):
        sent = self.both_change_code([{"tool": "run", "args": '{"command": "sed -i s/a/b/ x"}'}])
        self.assertIn("may also have changed", self.told())
        self.assertIn("perhaps", sent[0]["body"])

    def test_nobody_is_told_of_a_failure_that_was_the_cycles_alone_or_of_none(self):
        self.assertEqual(self.both_change_code([{"tool": "read_file", "args": '{"path": "' + self.REPLYS + '"}'}]), [])
        self.assertEqual(self.told(), "")

    def test_a_write_that_was_refused_is_not_said_to_be_the_replys(self):
        for result in ("ERROR: not written", "(repeat: not run)"):
            call = {"tool": "write_file", "args": json.dumps({"path": self.REPLYS}), "result": result}
            with self.subTest(result=result):
                self.assertEqual(runner._replies_wrote(self.wrote(call), datetime.now() - timedelta(minutes=1)), (set(), False))
        self.assertEqual(runner._replies_wrote(self.wrote({"tool": "run", "result": "ERROR: timed out"}),
                                               datetime.now() - timedelta(minutes=1)), (set(), True))

    def wrote(self, call) -> Path:
        folder = self.root / "memory/episodes"
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        (folder / f"{now:%Y-%m-%d}.jsonl").write_text("[" * 200000 + '"talk"\n' + json.dumps(         # one no parser takes
            {"ts": now.isoformat(timespec="seconds"), "kind": "talk", "role": "assistant", "tools": [call]}) + "\n")
        return self.root

    def test_a_stopped_reply_leaves_no_log_and_is_said_as_perhaps(self):
        """Bug guarded (review): a reply stopped after it wrote has no assistant row, and nobody was told."""
        self.assertIn("may have changed", self.both_change_code(None)[0]["body"])
        self.assertIn("a reply that was stopped", self.told())

    def test_a_stopped_turn_is_not_forgotten_for_the_one_after_it(self):
        folder, now = self.wrote({"tool": "read_file"}) / "memory/episodes", datetime.now()
        at = now.isoformat(timespec="seconds")
        rows = [{"ts": at, "kind": "talk", "talk_id": "t1", "role": role} for role in ("user", "user", "assistant")]
        (folder / f"{now:%Y-%m-%d}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertEqual(runner._replies_wrote(self.root, now - timedelta(minutes=1)), (set(), True))

    def test_a_file_is_known_whichever_way_its_path_was_written(self):
        since = datetime.now() - timedelta(minutes=1)
        for path in (str(self.root / self.REPLYS), f"plugins/../{self.REPLYS}", f"./{self.REPLYS}"):
            call = {"tool": "append_file", "args": json.dumps({"path": path}), "result": "appended"}
            with self.subTest(path=path):
                self.assertEqual(runner._replies_wrote(self.wrote(call), since), ({self.REPLYS}, False))

    def test_a_file_brought_back_or_downloaded_in_a_reply_is_the_replys(self):
        """Bug guarded: an old code file a reply restored with `history` was undone and nobody was told."""
        since = datetime.now() - timedelta(minutes=1)
        for tool, args, wrote in (("history", {"commit": "abc", "path": "x", "save_as": self.REPLYS}, {self.REPLYS}),
                                  ("http_request", {"url": "https://example.com", "save_to": self.REPLYS}, {self.REPLYS}),
                                  ("history", {"commit": "abc", "path": self.REPLYS}, set())):
            call = {"tool": tool, "args": json.dumps(args), "result": "saved"}
            with self.subTest(tool=tool, wrote=wrote):
                self.assertEqual(runner._replies_wrote(self.wrote(call), since), (wrote, False))

    def test_an_instance_that_is_not_there_does_not_end_the_request(self):
        """Bug guarded: instance_root ends the process for a name it does not know (SystemExit, no Exception)."""
        with mock.patch.object(runner, "instance_root", side_effect=SystemExit("no instance named 'nobody'")):
            self.assertFalse(runner.knows_beside("nobody"))

    def test_a_secret_that_failed_the_tests_is_not_in_what_is_said(self):
        """Bug guarded (review): a file's name can hold the secret itself."""
        with mock.patch.object(runner, "_tell") as tell, mock.patch("supervisor.webpush.notify") as sent, \
                mock.patch.object(runner, "log") as log:
            root = self.wrote({"tool": "run", "result": "ok"})
            runner._tell_undone("kiln", root, "live", datetime.now() - timedelta(minutes=1), [],
                                {"files": ["plugins/sk-hidden/main.py"], "secret": True})
        tell.assert_called_once()
        for call in (tell, sent, log):
            self.assertNotIn("sk-hidden", str(call.call_args_list))

    def test_only_approved_code_says_it_knows_of_a_cycle_beside(self):
        """Bug guarded (review of #623): a cycle's own untested edit let another go on beside code that did not know."""
        path = self.root / "shaft/background.py"
        path.parent.mkdir(exist_ok=True)
        with mock.patch.object(runner, "instance_root", return_value=self.root):
            path.write_text("# older\n")
            snapshots.git(self.root, "add", "-f", "shaft/background.py")
            snapshots.git(self.root, "commit", "-qm", "older")
            path.write_text('BESIDE_TYPED = "beside_typed"\n')
            self.assertFalse(runner.knows_beside("kiln"))
            snapshots.git(self.root, "commit", "-qam", "newer")
            self.assertTrue(runner.knows_beside("kiln"))
            path.write_text("# without it again, held on the code\n")
            self.assertFalse(runner.knows_beside("kiln"))

    def test_nobody_is_told_when_all_of_it_is_kept(self):
        self.assertEqual(self.both_change_code([{"tool": "run", "args": "{}"}], broken=False), [])
        self.assertEqual(self.told(), "")

    def test_a_reply_never_waits_for_the_cycles_commit(self):
        beside = self.cycle_beside()
        before = runner._snapshot(self.root)
        with mock.patch.object(runner, "_settle_now", return_value=True) as now, \
                mock.patch("supervisor.redact.scrub_mind") as scrub:
            with alongside.settling("kiln"):
                t0 = time.monotonic()
                self.assertTrue(runner._settle("kiln", self.root, "api", before, [], [], defer_code=True))
                self.assertLess(time.monotonic() - t0, 0.5)
            now.assert_not_called()
            later = datetime.now() + timedelta(minutes=5)         # the next commit looks for secrets in it too
            self.enterContext(mock.patch("supervisor.mind.committed", return_value=(later, {"memory/journal.md": 10 ** 6})))
            for cycle in (True, False):                # a cycle beside it may be about to say where it began: all stays
                if not cycle:
                    beside.close()
                runner._scrub_mind("kiln", self.root, {"started": later, "marks": {"memory/journal.md": 10 ** 6}})
                self.assertEqual(scrub.call_args.args[2:4], (before["started"], before["marks"]))
            runner._scrub_mind("kiln", self.root, {"started": later, "marks": {}})
            self.assertEqual(scrub.call_args.args[2], later)      # once
        self.assertFalse(runner._left_to_cycle("wisp", []))       # no cycle there: the reply checks its own

    def test_what_is_written_between_the_scrub_and_the_commit_is_scrubbed_too(self):
        self.cycle_beside()
        before, journal = runner._snapshot(self.root), self.root / "memory/journal.md"
        real = runner._scrub_mind

        def scrub_then_the_cycle_writes(*a):
            look = real(*a)
            with journal.open("a") as f:
                f.write("the value is hunter2-hunter2\n")
            return look
        with mock.patch.object(runner, "_scrub_mind", side_effect=scrub_then_the_cycle_writes), \
                mock.patch("supervisor.redact.secret_values", return_value={"hunter2-hunter2": "KEY"}):
            self.assertTrue(runner._settle("kiln", self.root, "api", before, [], [], defer_code=True))
        self.assertNotIn("hunter2", journal.read_text())

    def test_a_preparation_in_a_cycles_place_commits_none_of_its_half_written_notes(self):
        """Bug guarded (pre-gate review): what the cycle was still writing went into the history under the chat's name."""
        from supervisor import mind
        note = self.root / "memory/half.md"
        note.parent.mkdir(exist_ok=True)
        beside = self.cycle_beside()
        for borrowed, cycle, commits in ((True, True, False), (True, False, True), (False, False, True)):
            with self.subTest(borrowed=borrowed, cycle=cycle):
                if not cycle:
                    beside.close()                   # it crashed: nobody else is there to settle
                turn = runner.Turn("kiln", self.root, "api", shared=True)
                turn.before, turn.held = {**runner._snapshot(self.root), "borrowed": borrowed}, runner.ExitStack()
                note.write_text(f"half {borrowed} {cycle}\n")
                with mock.patch.object(mind, "commit", wraps=mind.commit) as committed:
                    turn.end()
                self.assertEqual(committed.called, commits)
                self.assertEqual(note.read_text(), f"half {borrowed} {cycle}\n")
                self.assertIsNone(turn.held)

    def test_a_cycle_that_dies_after_it_lent_the_instance_leaves_no_secret_unlooked_for(self):
        """Bug guarded (pre-gate and Codex reviews): the next commit looked only from where its own run began, whether it
        was the preparation's, a reconcile's before it, or a later run's."""
        journal = self.root / "memory/journal.md"
        journal.parent.mkdir(exist_ok=True)
        began = {"started": datetime.now() - timedelta(hours=1), "marks": {"memory/journal.md": 4}}
        secret, later = "the value is hunter2-hunter2\n", "and then a long day of work\n" * 40
        for how in ("a reply made ready", "any run", "a reply was settled beside it first"):
            with self.subTest(how), mock.patch.object(runner, "model_server", return_value=None), \
                    mock.patch("supervisor.redact.secret_values", return_value={"hunter2-hunter2": "KEY"}):
                journal.write_text("old\n")
                held = runner._Held("kiln", "live")
                held.acquire(wait=False)
                along = alongside.Alongside("kiln", held)
                along.before = began
                with alongside.prepare("kiln"):
                    self.assertTrue(along.enter(preparation=True))
                if "first" in how:
                    with mock.patch.dict(alongside._here, clear=True):       # as the API's process sees it
                        self.assertTrue(alongside.elsewhere("kiln"))
                        runner._scrub_mind("kiln", self.root, runner._snapshot(self.root))
                with journal.open("a") as f:
                    f.write(secret + later)
                alongside._here.pop("kiln")
                along.marker.close()                                         # it crashed
                turn = runner.Turn("kiln", self.root, "api", shared=True)
                turn.before, turn.held = {**runner._snapshot(self.root), "borrowed": how == "a reply made ready"}, runner.ExitStack()
                turn.end()
                self.assertNotIn("hunter2", journal.read_text())
                self.assertEqual(alongside.unscrubbed("kiln"), [])           # once

    def a_crashed_run_left_a_secret(self) -> Path:
        """In the journal, uncommitted, and far enough back that the next run's own scan does not reach it."""
        from supervisor import mind
        journal = self.root / "memory/journal.md"
        journal.parent.mkdir(exist_ok=True)
        journal.write_text("old\n")
        core.commit_state("kiln", "live", [])
        with journal.open("a") as f:
            f.write("the value is hunter2-hunter2\n" + "and then a long day of work\n" * 40)
        self.enterContext(mock.patch("supervisor.redact.secret_values", return_value={"hunter2-hunter2": "KEY"}))
        self.committed = lambda: mind.show("kiln", "HEAD", "memory/journal.md")
        return journal

    def test_a_commit_outside_a_settle_looks_for_secrets_too(self):
        """Bug guarded (Codex review): the note of a skipped sleep, of an update or of a failed sleep retry was committed
        with all of the mind, and nothing looked for secrets in what a crashed run had left there."""
        from supervisor import __main__ as cli

        def skipped():
            with mock.patch.object(cli, "instance_names", return_value=["kiln"]), \
                    mock.patch.object(cli, "paused", return_value=True), mock.patch.object(cli.autonomy, "record"):
                cli.run_many("sleep", [], every=True)

        def updated():
            with mock.patch.object(cli, "git_wt", return_value=mock.Mock(stdout="abc a change\n")):
                cli._note_update("kiln", self.root, "abc")

        def retried():
            row = {"ended_by": "repeating", "repeated": {}}
            with mock.patch.object(runner, "_sleep_attempt", return_value=(1, row, 1.0)), \
                    mock.patch.object(runner, "_sleep_repeat", return_value="a call"):
                runner._run_sleep("kiln", self.root, lambda: 1)
        def any_run():
            core.journal_note(self.root, "A run", "after the crash")
            runner._settle("kiln", self.root, "live", runner._snapshot(self.root), [], [])
        for what, title in ((skipped, "no sleep tonight"), (updated, "My code was updated"), (retried, "sleep retry failed"),
                            (any_run, "after the crash")):
            with self.subTest(what.__name__):
                self.a_crashed_run_left_a_secret()
                what()
                self.assertIn(title, self.committed())
                self.assertNotIn("hunter2", self.committed())

    def test_a_look_that_fails_is_taken_again_and_an_unread_store_means_all_is_read(self):
        """Bug guarded (Codex review): the last look before the commit passed over a file the first had failed on."""
        from supervisor import mind, redact
        journal, scrub = self.a_crashed_run_left_a_secret(), redact.scrub
        before = runner._snapshot(self.root)
        with mock.patch.object(redact, "scrub", side_effect=[RuntimeError("once")]):
            look = runner._scrub_mind("kiln", self.root, before)
        self.assertIs(redact.scrub, scrub)
        self.assertTrue(look())
        self.assertNotIn("hunter2", journal.read_text())
        self.a_crashed_run_left_a_secret()
        with mock.patch.object(mind, "committed", side_effect=mind.MindError("busy")):
            runner._scrub_mind("kiln", self.root, runner._snapshot(self.root))
        self.assertNotIn("hunter2", journal.read_text())

    def test_a_git_error_is_not_taken_for_a_mind_never_committed(self):
        """Bug guarded (pre-gate review): each settle then read every episode there is, for minutes, until git was well."""
        from supervisor import mind
        self.a_crashed_run_left_a_secret()
        store, started = mind.store("kiln"), datetime.now()
        when, sizes = mind.committed("kiln", ["memory/journal.md"])
        self.assertEqual(sizes, {"memory/journal.md": 4})
        self.assertLess(abs(when - started), timedelta(minutes=5))
        (store / "HEAD").rename(store / "HEAD.away")
        (store / "HEAD").write_text("")                                       # git: not a repository
        self.assertRaises(mind.MindError, mind.committed, "kiln", ["memory/journal.md"])
        with mock.patch("supervisor.redact.scrub_mind") as scrub:
            runner._scrub_mind("kiln", self.root, {"started": started, "marks": {"memory/journal.md": 9}})
        since, marks = scrub.call_args.args[2:4]
        self.assertEqual(marks, {})
        self.assertAlmostEqual((started - since) / timedelta(days=1), runner.UNREAD_STORE_DAYS, places=2)
        (store / "HEAD.away").replace(store / "HEAD")
        mind.git("kiln", "update-ref", "-d", mind.BRANCH)
        self.assertIsNone(mind.committed("kiln", ["memory/journal.md"]))      # the branch is not there: never

    def test_an_unread_store_still_has_yesterdays_episodes_looked_at(self):
        """Bug guarded (pre-gate review): only what this run's day holds was read again."""
        from supervisor import mind
        self.a_crashed_run_left_a_secret()
        episodes = self.root / "memory/episodes"
        episodes.mkdir(exist_ok=True)
        rows = {days: episodes / f"{(datetime.now() - timedelta(days=days)).date()}.jsonl" for days in (1, 30)}
        for row in rows.values():
            row.write_text('{"said": "hunter2-hunter2"}\n')
        with mock.patch.object(mind, "committed", side_effect=mind.MindError("busy")):
            runner._scrub_mind("kiln", self.root, runner._snapshot(self.root))
        self.assertEqual({days: "hunter2" in row.read_text() for days, row in rows.items()}, {1: False, 30: True})

    def test_a_journal_redacted_only_in_part_is_no_rewrite(self):
        """Bug guarded (Codex review): an older secret was before the place the look started from, a newer one after it;
        what was appended since was moved out of the journal with the rest."""
        self.a_crashed_run_left_a_secret()
        before = "password=an-older-one\nthe value is hunter2-hunter2\nlast"
        for journal, kept in (("password=an-older-one\nthe value is [redacted:KEY]\nlast\nappended\n", True),
                              ("password=an-older-one\nthe value is [redacted:KEY]\nchanged\n", False),
                              ("password=an-older-one\n", False)):
            with self.subTest(journal):
                (self.root / "memory/journal.md").write_text(journal)
                self.assertEqual(runner.enforce_journal(self.root, before) is None, kept)
                self.assertEqual((self.root / "memory/journal.md").read_text() == journal, kept)

    def test_a_credential_field_changed_in_the_journal_is_still_a_rewrite(self):
        """Both read the same once redacted."""
        (self.root / "memory").mkdir(exist_ok=True)
        (self.root / "memory/journal.md").write_text("password=another-one\n")
        self.assertIn("restored it", runner.enforce_journal(self.root, "password=the-first-one\n"))
        self.assertEqual((self.root / "memory/journal.md").read_text(), "password=[redacted]\n")

    def test_a_journal_put_back_brings_no_secret_back(self):
        """Bug guarded (Codex review): of two replies at once, the first to end took the secret out; the last took that for
        a rewritten journal and put back what the first had started from, secret included, and committed it."""
        for rewritten in (False, True, "a link"):
            with self.subTest(rewritten=rewritten):
                journal = self.a_crashed_run_left_a_secret()
                before = runner._snapshot(self.root)
                self.assertTrue(runner._settle("kiln", self.root, "api", before, [], [], defer_code=True))    # the first one's
                self.assertIn("a long day of work", self.committed())
                self.assertNotIn("hunter2", self.committed())
                if rewritten == "a link":
                    journal.unlink()
                    journal.symlink_to("/etc/hosts")
                elif rewritten:
                    journal.write_text("nothing of what was there\n")
                self.assertTrue(runner._settle("kiln", self.root, "api", before, [], []))  # the last one's
                self.assertIn("a long day of work", self.committed())
                self.assertNotIn("hunter2", self.committed())
                self.assertEqual("restored it" in self.committed(), bool(rewritten))

    def test_a_record_that_cannot_be_read_stops_no_other_and_the_look_starts_at_the_last_commit(self):
        """Bug guarded (pre-gate review): one empty file, after a power cut, kept all the others from being read for good."""
        folder = runner.SUP_DIR / "locks/kiln.unscrubbed"
        for broken in ("", "[]", '{"since": "2027"}', '{"since": 5, "marks": {}}', '{"since": "2027-01-02", "marks": 3}',
                       '{"since": "2027-01-02", "marks": {"memory/journal.md": null}}'):
            began, last = datetime.now() - timedelta(hours=2), datetime.now() - timedelta(hours=1)
            with self.subTest(broken), mock.patch("supervisor.redact.scrub_mind") as scrub, \
                    mock.patch("supervisor.mind.committed", return_value=(last, {"memory/journal.md": 6})):
                (folder / "0-1.json").parent.mkdir(exist_ok=True)
                (folder / "0-1.json").write_text(broken)              # alone: from the last commit, not from 2000
                runner._scrub_mind("kiln", self.root, {"started": datetime.now(), "marks": {"memory/journal.md": 9}})
                self.assertEqual(scrub.call_args.args[2:4], (last, {"memory/journal.md": 6}))
                self.assertEqual(alongside.unscrubbed("kiln"), [])
                alongside.leave_unscrubbed("kiln", began, {"memory/journal.md": 4})
                (folder / "0-1.json").write_text(broken)
                self.assertEqual(len(alongside.unscrubbed("kiln")), 2)
                runner._scrub_mind("kiln", self.root, {"started": datetime.now(), "marks": {"memory/journal.md": 9}})
                self.assertEqual(scrub.call_args.args[2:4], (began, {"memory/journal.md": 4}))
                self.assertEqual(alongside.unscrubbed("kiln"), [])            # once

    def test_a_full_disk_as_a_cycle_says_where_it_began_does_not_end_it(self):
        """Bug guarded (Codex review): beside a conversation already open, the cycle ended before it was launched."""
        along = alongside.Alongside("kiln", mock.Mock())
        along.marker = self.cycle_beside()
        with mock.patch.object(alongside, "leave_unscrubbed", side_effect=OSError("No space left on device")):
            along.started_from({"started": datetime.now(), "marks": {}})
        self.assertTrue(along.on)

    def test_secrets_are_looked_for_from_where_the_cycle_began(self):
        """The reply's commit carries what the cycle wrote before the reply started."""
        began = datetime.now() - timedelta(hours=1)
        self.cycle_beside(started=began.isoformat(), marks={"memory/journal.md": 3})
        with mock.patch("supervisor.redact.scrub_mind") as scrub:
            runner._scrub_mind("kiln", self.root, {"started": datetime.now(),
                                                    "marks": {"memory/journal.md": 90, "memory/new.md": 5}})
        self.assertEqual(scrub.call_args.args[2:4], (began, {"memory/journal.md": 3}))

    def test_a_cycle_that_ended_waits_only_when_something_must_be_gated(self):
        before = runner._snapshot(self.root)
        along = mock.Mock()
        along.come_back.return_value = False
        with mock.patch.object(alongside, "talking", return_value=True), mock.patch.object(runner.time, "sleep"):
            self.assertFalse(runner._back_to_settle("kiln", self.root, along, before, []))
            for change in ("code", "config", "left config", "journal"):
                with self.subTest(change):
                    along.come_back.side_effect = [False, False, True]
                    along.come_back.reset_mock()
                    plugin, journal = self.root / "plugins/text_stats/main.py", self.root / "memory/journal.md"
                    was, entry = plugin.read_bytes(), journal.read_bytes()
                    if change == "code":
                        plugin.write_text("def run(**args):\n    return 'new'\n")
                    elif change == "journal":
                        journal.write_text("rewritten\n")
                    elif change == "left config":
                        alongside.leave_config("kiln", [{"key": "K", "old": None, "new": "1"}])
                    writes = [{"key": "K"}] if change == "config" else []
                    self.assertTrue(runner._back_to_settle("kiln", self.root, along, before, writes))
                    self.assertEqual(along.come_back.call_count, 3)
                    plugin.write_bytes(was)
                    journal.write_bytes(entry)
                    alongside.config_settled("kiln")

    def test_a_marker_left_by_a_crash_counts_for_nothing(self):
        self.cycle_beside().close()
        self.assertFalse(alongside.active("kiln"))
        self.assertIsNone(alongside.busy("kiln"))
        self.assertIsNone(alongside.baseline("kiln"))


class WakeTest(unittest.TestCase):
    def test_while_he_talks_a_cycle_starts_for_something_to_do_never_for_having_been_idle(self):
        now = datetime(2026, 12, 23, 12)
        st = {"cycles": {"kiln": (now - timedelta(hours=9)).isoformat()}}
        for unread, talking, wakes in ((0, "talk", False), (1, "talk", True), (0, "", True)):
            with self.subTest(unread=unread, talking=talking):
                first, _ = autonomy.decide_wakes(now, {}, ["kiln"], lambda n: timedelta(minutes=3), lambda n: "",
                                                 lambda *a: autonomy.WakeFacts(unread=unread), timedelta(hours=1),
                                                 busy_of=lambda n: talking)
                self.assertEqual("kiln" in first, wakes)               # one that never had a cycle, too
                start, _ = autonomy.decide_wakes(now, st, ["kiln"], lambda n: timedelta(minutes=3), lambda n: "",
                                                 lambda *a: autonomy.WakeFacts(unread=unread), timedelta(hours=1),
                                                 busy_of=lambda n: talking)
                self.assertEqual("kiln" in start, wakes)

    def test_probation_is_left_to_the_next_cycle_while_he_talks(self):
        from supervisor import judge_probe, metrics, unrecorded
        stub = mock.Mock(return_value=0)
        with mock.patch.object(metrics, "judge_pending", stub), mock.patch.object(judge_probe, "run", stub), \
             mock.patch.object(judge_probe, "prepare", stub), mock.patch.object(unrecorded, "run", stub), \
             mock.patch.object(metrics, "use_regrade_run", stub), mock.patch.object(metrics, "_after_cycle_stats", stub), \
             mock.patch.object(metrics, "log"), mock.patch.object(metrics, "check_probation") as probation:
            metrics.after_cycle("kiln", yielding=mock.Mock(away=True))
            probation.assert_not_called()
            metrics.after_cycle("kiln", yielding=mock.Mock(away=False))
            probation.assert_called_once()

    def test_a_wake_waits_for_the_turn_being_answered_only_while_he_talks(self):
        for talking in (True, False):
            with self.subTest(talking), mock.patch.object(alongside, "talking", return_value=talking), \
                    mock.patch.object(autonomy, "record"), \
                    mock.patch.object(autonomy, "run_agent", return_value=0) as run:
                autonomy.wake("kiln")
                self.assertEqual(run.call_args.kwargs["wait_lock"], talking)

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
        broker = mock.Mock(handoffs=[], config_writes=[], counts={}, begun=True)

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

    def both_change_code(self, cycle: str = "broken", reply: str = "def run(**args):\n    return 'fixed'\n", lines=()):
        """A cycle writes a plugin, a reply beside it another; the cycle's settle finds the first broken."""
        (self.root / "config.env").write_text('LLM_MODEL="operators"\n')
        snapshots.git(self.root, "add", "config.env")
        snapshots.git(self.root, "commit", "-qm", "config")
        before = runner._snapshot(self.root)
        other = self.root / self.CYCLES
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text(cycle)
        marker = self.cycle_beside()
        found: dict = {}
        approved = runner._reconcile("kiln", self.root, settle=False, found=found)
        self.assertEqual((found[self.CYCLES], self.CYCLES in approved), (cycle.encode(), False))
        mine = {**runner._snapshot(self.root, approved), "found": found}
        (self.root / self.REPLYS).write_text(reply)
        if lines:
            (self.root / "config.env").write_text('LLM_MODEL="set-by-a-reply"\n')
        with mock.patch.object(runner, "instance_root", return_value=self.root):
            self.assertTrue(runner._left_to_cycle("kiln", list(lines), mine))
        marker.close()
        return before

    def settle_cycle(self, before, **k):
        self.trees = []

        def tests(tree, home, env_root=None, data_root=None):
            code = gate.snapshot(tree)
            self.trees.append({p for p in (self.REPLYS, self.CYCLES) if code.get(p) != before["code"].get(p)})
            bad = any(b"broken" in b for b in code.values() if isinstance(b, bytes))
            return (False, "FAIL: test_x\n") if bad else (True, "ok")
        with mock.patch.object(gate, "run_tests", side_effect=tests):
            self.assertTrue(runner._settle("kiln", self.root, "live", before, [], [], **k))

    def test_a_replys_code_outlives_a_cycle_whose_code_fails_with_it(self):
        """Bug guarded (review of #617): tested only together, the cycle's failure undid a fix the operator was told of."""
        write = {"key": "LLM_MODEL", "old": 'LLM_MODEL="operators"', "new": 'LLM_MODEL="set-by-a-reply"', "sequence": 1}
        write.update({k: core.config_line(f"{write[k]}\n", "LLM_MODEL") for k in ("old", "new")})
        self.settle_cycle(self.both_change_code(lines=[write]))
        self.assertEqual(self.trees, [{self.REPLYS, self.CYCLES}, {self.REPLYS}])
        self.assertIn("fixed", snapshots.git(self.root, "show", f"HEAD:{self.REPLYS}"))
        self.assertIn("fixed", (self.root / self.REPLYS).read_text())
        self.assertIn("set-by-a-reply", snapshots.git(self.root, "show", "HEAD:config.env"))
        self.assertFalse((self.root / self.CYCLES).exists())
        self.assertIn("what I changed while replying is kept", (self.root / "memory/journal.md").read_text())
        self.assertEqual((alongside.left_code("kiln"), alongside.left_config("kiln")), ({}, []))
        self.assertTrue(runner._code_clean("kiln", self.root))

    def test_both_are_kept_after_one_test_when_they_pass_together(self):
        self.settle_cycle(self.both_change_code(cycle="def run(**args):\n    return 1\n"))
        self.assertEqual(self.trees, [{self.REPLYS, self.CYCLES}])
        self.assertTrue((self.root / self.CYCLES).exists())
        self.assertEqual(alongside.left_code("kiln"), {})

    def test_a_replys_code_that_fails_by_itself_goes_too(self):
        before = self.both_change_code(reply="broken too")
        self.settle_cycle(before)
        self.assertEqual(self.trees, [{self.REPLYS, self.CYCLES}, {self.REPLYS}])
        self.assertEqual(gate.changed(before["code"], gate.snapshot(self.root)), [])
        self.assertTrue(runner._code_clean("kiln", self.root))

    def test_a_replys_code_that_was_alone_is_not_tested_twice(self):
        before = self.both_change_code(reply="broken")
        (self.root / self.CYCLES).unlink()                       # the cycle took its own back
        self.settle_cycle(before)
        self.assertEqual(self.trees, [{self.REPLYS}])

    def test_a_copy_left_by_a_crash_is_not_brought_back_by_another_failure(self):
        """Bug guarded (review): a copy no settle had cleared put a rejected change on again when unrelated code failed."""
        before = self.both_change_code()
        (self.root / self.REPLYS).write_bytes(before["code"][self.REPLYS])        # as the crashed settle put it back
        self.settle_cycle(before)
        self.assertEqual(self.trees, [{self.CYCLES}])
        self.assertEqual(alongside.left_code("kiln"), {})

    def test_config_lines_are_still_a_replys_after_a_crash_in_its_own_test(self):
        """Bug guarded (review): forgotten before that test, they were committed as the operator's by the next run."""
        write = {"key": "LLM_MODEL", "sequence": 1, **{k: core.config_line(f'LLM_MODEL="{v}"\n', "LLM_MODEL")
                                                      for k, v in (("old", "operators"), ("new", "set-by-a-reply"))}}
        before, real = self.both_change_code(lines=[write]), runner._settle_now

        def dies_the_second_time(*a, **k):
            if now.call_count == 2:
                raise KeyboardInterrupt
            return real(*a, **k)
        with mock.patch.object(runner, "_settle_now", side_effect=dies_the_second_time) as now, \
                self.assertRaises(KeyboardInterrupt):
            self.settle_cycle(before)
        self.assertIn("set-by-a-reply", (self.root / "config.env").read_text())
        self.assertEqual(alongside.left_config("kiln"), [write])
        self.settle_cycle(runner._snapshot(self.root, before["code"]))             # the next run finds the code there too
        self.assertIn("set-by-a-reply", snapshots.git(self.root, "show", "HEAD:config.env"))
        self.assertEqual(alongside.left_config("kiln"), [])

    def test_only_the_lines_put_on_again_are_undone_after_a_crash(self):
        """Bug guarded (review): the cycle's own value, between two of a reply's, was committed as the operator's."""
        a, b, c = (core.config_line(f'LLM_MODEL="{v}"\n', "LLM_MODEL") for v in ("operators", "set-by-a-reply", "cycles"))
        first, second = ({"key": "LLM_MODEL", "old": o, "new": b, "sequence": n} for o, n in ((a, 1), (c, 3)))
        before, real = self.both_change_code(lines=[first, second]), runner._settle_now

        def dies_the_second_time(*args, **k):
            if now.call_count == 2:
                raise KeyboardInterrupt
            return real(*args, **k)
        with mock.patch.object(runner, "_settle_now", side_effect=dies_the_second_time) as now, \
                mock.patch.object(gate, "run_tests", return_value=(False, "FAIL")), self.assertRaises(KeyboardInterrupt):
            runner._settle("kiln", self.root, "live", before, [], [{"key": "LLM_MODEL", "old": b, "new": c, "sequence": 2}])
        self.assertEqual(alongside.left_config("kiln"), [first])
        self.assertEqual(gate.config_without((self.root / "config.env").read_text(), [first])[0].strip(), a)

    def test_a_copy_nobody_holds_is_gone_at_the_next_start(self):
        """Bug guarded (review): it could come back over a later change to the same file, once that failed."""
        before = self.both_change_code()
        for held, left in (({"id": "h1", "files": {self.REPLYS: {}}}, True), (None, False)):
            (self.root / self.REPLYS).write_bytes(before["code"][self.REPLYS])
            (self.root / self.CYCLES).unlink(missing_ok=True)
            with self.subTest(held=bool(held)), mock.patch("supervisor.gate_held.pending", return_value=[held] if held else []), \
                    mock.patch("supervisor.gate_held.held_on_code", return_value={}):
                if held:
                    runner._keep_held_code("kiln", just_held=True)
                runner._reconcile("kiln", self.root)
                self.assertEqual(bool(alongside.left_code("kiln")), left)

    def test_a_copy_waits_with_its_own_held_change_only(self):
        """Bug guarded (review): kept for a held change, it was put on when another change to the same file failed."""
        before = self.both_change_code()
        held = [{"id": "h1", "files": {self.CYCLES: {}}}, {"id": "h2", "files": {self.REPLYS: {}}}]
        with mock.patch("supervisor.gate_held.pending", return_value=held), \
                mock.patch("supervisor.gate_held.held_on_code", return_value={}):
            runner._keep_held_code("kiln", "h1", just_held=True)
            self.assertEqual(alongside.left_code("kiln")[self.REPLYS][2], "h2")
            self.settle_cycle(before)                            # fails, and is none of that change's
            self.assertEqual(self.trees, [{self.REPLYS, self.CYCLES}])
            self.assertIn(self.REPLYS, alongside.left_code("kiln"))
            runner._keep_held_code("kiln", "h2")
            self.assertEqual(alongside.left_code("kiln"), {})

    def test_a_rejected_part_is_not_kept_with_an_older_held_change(self):
        """Bug guarded (review): it came back with that change's next test."""
        before = self.both_change_code(reply="broken too")
        with mock.patch("supervisor.gate_held.pending", return_value=[{"id": "h1", "files": {self.REPLYS: {}}}]), \
                mock.patch("supervisor.gate_held.held_on_code", return_value={}):
            self.settle_cycle(before)
        self.assertEqual(alongside.left_code("kiln"), {})

    def test_a_re_gate_that_fails_tests_the_replys_part_by_itself(self):
        before = self.both_change_code()
        held = {"id": "h1", "files": {self.CYCLES: {}, self.REPLYS: {}}, "ts": "2026-12-30T10:00:00", "why": "", "tries": 0}
        with mock.patch("supervisor.gate_held.pending", return_value=[held]), \
                mock.patch("supervisor.gate_held.held_on_code", return_value={}):
            runner._keep_held_code("kiln", just_held=True)
            with mock.patch.object(runner, "commit_state", return_value=False), \
                    mock.patch.object(gate, "run_tests", return_value=(True, "ok")):
                self.assertFalse(runner._settle("kiln", self.root, "re-gate", before, [], [], regating=held))
            self.assertIn(self.REPLYS, alongside.left_code("kiln"))      # not committed: held still, and so is its copy
            self.settle_cycle(before, regating=held)
        self.assertEqual(self.trees, [{self.REPLYS, self.CYCLES}, {self.REPLYS}])
        self.assertIn("fixed", snapshots.git(self.root, "show", f"HEAD:{self.REPLYS}"))
        self.assertEqual(alongside.left_code("kiln"), {})

    def test_a_folder_replaced_by_a_link_is_never_taken_for_deleted_files(self):
        folder = (self.root / self.REPLYS).parent
        found = gate.snapshot(self.root)
        shutil.rmtree(folder)
        folder.symlink_to(self.root / "memory")
        alongside.leave_code("kiln", found, found, gate.snapshot(self.root))
        self.assertEqual(alongside.left_code("kiln"), {})

    def test_what_could_not_be_committed_is_not_said_to_be(self):
        before, commit, calls = self.both_change_code(), runner.commit_state, []

        def second_fails(*a, **k):
            calls.append(a)
            return commit(*a, **k) if len(calls) == 1 else False
        with mock.patch.object(runner, "commit_state", side_effect=second_fails), \
                mock.patch.object(gate, "run_tests", side_effect=lambda tree, *a, **k: (
                    (False, "FAIL") if self.CYCLES in gate.snapshot(tree) else (True, "ok"))):
            self.assertFalse(runner._settle("kiln", self.root, "live", before, [], []))
        self.assertNotIn("replying is kept", (self.root / "memory/journal.md").read_text())

    def test_a_copy_is_never_written_over_newer_code(self):
        before = self.both_change_code()
        left = alongside.left_code("kiln")
        alongside.forget_code("kiln")
        alongside.leave_code("kiln", {self.REPLYS: b"an older approved version"}, {}, {self.REPLYS: left[self.REPLYS][1]})
        self.settle_cycle(before)
        self.assertEqual(self.trees, [{self.REPLYS, self.CYCLES}])
        self.assertNotIn("fixed", (self.root / self.REPLYS).read_text())

    def test_a_reply_never_waits_for_the_cycles_commit(self):
        self.cycle_beside()
        before = runner._snapshot(self.root)
        with mock.patch.object(runner, "_settle_now", return_value=True) as now, \
                mock.patch("supervisor.redact.scrub_mind") as scrub:
            with alongside.settling("kiln"):
                t0 = time.monotonic()
                self.assertTrue(runner._settle("kiln", self.root, "api", before, [], [], defer_code=True))
                self.assertLess(time.monotonic() - t0, 0.5)
            now.assert_not_called()
            later = datetime.now() + timedelta(minutes=5)         # the next commit looks for secrets in it too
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

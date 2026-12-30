"""What a reply or run left running at the broker ends with it: a `run` command it no longer waited for wrote the instance's
code while the next run's gate tested it, and that newer version was put back (found in the review of #617, 2026-12-30)."""
from __future__ import annotations

import contextlib
import json
import signal
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from supervisor import broker, coder, gate, runner, sandbox
from supervisor.tests import test_protected_snapshot as snapshots


def wait_for(ready, seconds: float = 15) -> bool:
    end = time.monotonic() + seconds
    while not (done := ready()) and time.monotonic() < end:
        time.sleep(0.02)
    return bool(done)


class LateWritersTest(unittest.TestCase):
    def setUp(self):
        case = snapshots.ProtectedSnapshotTest("test_a_new_plugin_is_runnable_via_broker_run_and_gated_at_settlement")
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.root = case.root
        settings = case.settings()
        settings.__enter__()
        self.addCleanup(settings.__exit__, None, None, None)
        self.b = broker.Broker("kiln", case.project, {}, runner.SUP_DIR / "broker.log")
        self.b.egress = mock.Mock(port=0)
        for name, value in (("sandbox_env", {}), *((f"{n}_env", "") for n in ("mail", "calendar", "gdrive", "gchat", "messenger"))):
            p = mock.patch.object(self.b, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        quiet = mock.patch.object(runner, "log")
        quiet.start()
        self.addCleanup(quiet.stop)
        self.answers: list = []

    def asked(self, call) -> threading.Thread:
        """`call` as the broker's server makes it: in its own thread, for the reply or run of now."""
        era = self.b.era

        def go():
            token = broker._asked_in.set(era)
            try:
                self.answers.append(call())
            except Exception as e:
                self.answers.append(e)
            finally:
                broker._asked_in.reset(token)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t

    def stopping(self) -> None:
        self.addCleanup(setattr, broker, "closing", False)
        broker.closing = True

    def settles(self) -> list:
        """A reply that ends now: what is appended when it goes on to its settle."""
        done: list = []
        threading.Thread(target=lambda: done.append(runner._end_calls("kiln", self.root, self.b)), daemon=True).start()
        return done

    @unittest.skipUnless(sys.platform == "darwin" and Path(sandbox.SANDBOX_EXEC).exists(), "macOS sandbox-exec")
    def test_a_command_still_running_ends_with_the_reply_and_the_instance_is_told(self):
        """Bug guarded: the command wrote for up to 300 s after the reply that asked for it."""
        ticks = self.root / "notes/ticks"
        ticks.parent.mkdir(exist_ok=True)
        t = self.asked(lambda: self.b._run("while true; do echo x >> notes/ticks; sleep 0.05; done", timeout_s=60))
        self.assertTrue(wait_for(ticks.exists), self.answers)
        started = time.monotonic()
        runner._end_calls("kiln", self.root, self.b)
        self.assertLess(time.monotonic() - started, 15)             # stopped: the next message does not wait for it
        size = ticks.stat().st_size
        time.sleep(0.4)
        self.assertEqual(ticks.stat().st_size, size)
        t.join(10)
        self.assertTrue(self.answers[0].startswith("stopped, as the reply or run"), self.answers)
        journal = (self.root / "memory/journal.md").read_text()
        self.assertIn("while true; do echo x", journal)
        self.assertIn("stopped with my reply or run", journal)
        # Bug guarded: told only to run it again, it would send or post a second time what the command already had.
        self.assertIn("Before I run it again I check what it had already done", journal)
        runner._end_calls("kiln", self.root, self.b)                 # said once
        self.assertEqual((self.root / "memory/journal.md").read_text(), journal)

    def test_a_call_that_comes_late_starts_nothing_and_writes_nothing(self):
        before = (self.root / "config.env").read_text() if (self.root / "config.env").exists() else None
        ready = threading.Event()

        def late(call):
            def go():
                ready.wait(10)
                return call()
            return go
        with mock.patch.object(sandbox, "wrap") as started:
            threads = [self.asked(late(lambda: self.b._run("echo x"))),
                       self.asked(late(lambda: self.b._set_config("LLM_MODEL", "late")))]
            self.b.end_calls()
            ready.set()
            for t in threads:
                t.join(10)
            started.assert_not_called()
        self.assertEqual([type(a) for a in self.answers], [broker.Late] * 2, self.answers)
        self.assertEqual((self.root / "config.env").read_text() if before is not None else before, before)

    def test_the_next_reply_of_a_kept_process_can_run_and_write(self):
        self.b.end_calls()
        self.asked(lambda: self.b._still_asked().__enter__() or "ok").join(5)
        self.assertEqual(self.answers, ["ok"])

    def test_a_coding_handoff_that_finishes_late_applies_nothing(self):
        """Bug guarded: its tested files were written over what the next run was writing."""
        testing, go_on = threading.Event(), threading.Event()

        def tests(root, files):
            testing.set()
            return go_on.wait(10), ""
        files = [{"path": "plugins/late/main.py", "content": "late"}]
        with mock.patch.object(coder, "write", return_value=(files, "done", {"usd": 0})), \
                mock.patch.object(coder, "check_targets", return_value=[]), \
                mock.patch.object(coder, "test_in_scratch", side_effect=tests):
            t = self.asked(lambda: self.b._delegate_coding("Fix the plugin that counts the words"))
            self.assertTrue(testing.wait(10), self.answers)
            runner._end_calls("kiln", self.root, self.b)
            go_on.set()
            t.join(10)
        self.assertIsInstance(self.answers[0], broker.Late)
        self.assertFalse((self.root / "plugins/late").exists())
        self.assertEqual(self.b.handoffs, [])                       # nor counted among the next reply's
        self.assertIn("a coding handoff", (self.root / "memory/journal.md").read_text())

    def test_a_request_that_waited_before_its_tool_is_still_the_old_replys(self):
        """Bug guarded (review): it took the era of the next reply, having waited for the ledger while its own ended."""
        waiting, go_on = threading.Event(), threading.Event()
        self.b.start()
        self.addCleanup(self.b.stop)

        def observe():
            waiting.set()
            go_on.wait(10)
        request = urllib.request.Request(f"http://127.0.0.1:{self.b.port}/tools/run", method="POST",
                                         data=json.dumps({"command": "touch notes/late"}).encode(),
                                         headers={"X-Shaft-Token": self.b.token, "Content-Type": "application/json"})

        def ask():
            try:
                with urllib.request.urlopen(request, timeout=20) as r:
                    self.answers.append(r.read().decode())
            except urllib.error.HTTPError as e:
                self.answers.append(e.read().decode())
        with mock.patch.object(self.b, "_observe_ledger", side_effect=observe):
            t = threading.Thread(target=ask, daemon=True)
            t.start()
            self.assertTrue(waiting.wait(10))
            self.b.end_calls()
            go_on.set()
            t.join(20)
        self.assertIn("has ended; nothing was done", self.answers[0])
        self.assertFalse((self.root / "notes/late").exists())

    def test_a_download_that_comes_late_is_not_saved(self):
        """Bug guarded (review): `save_to` may name a code file, and was written whenever the answer came."""
        t = self.asked(lambda: threading.Event().wait(0.3) or self.b._save_answer("plugins/late.py", 200, {}, b"x", None))
        self.b.end_calls()
        t.join(10)
        self.assertIsInstance(self.answers[0], broker.Late)
        self.assertFalse((self.root / "plugins/late.py").exists())

    def test_interrupted_while_it_ends_them_a_command_is_still_known(self):
        """Bug guarded (review): forgotten before it was stopped, the retry found nothing and it went on writing."""
        going = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.addCleanup(going.wait)
        self.addCleanup(going.kill)
        with self.b._goes_on(going, "the command `sleep 60`"):
            with mock.patch.object(gate, "stop_groups", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.b.end_calls()
            self.assertEqual(self.b.end_calls(), ["the command `sleep 60`"])
        self.assertLess(going.wait(10), 0)            # ended by a signal, however long a busy Mac takes to say so

    def test_a_settle_follows_though_the_stop_could_not_be_said(self):
        with self.b._goes_on(object(), "x"), mock.patch.object(runner, "journal_note", side_effect=IsADirectoryError):
            runner._end_calls("kiln", self.root, self.b)

    def test_the_commands_text_is_not_in_the_log(self):
        with self.b._goes_on(object(), "the command `curl -H example-token`"), mock.patch.object(runner, "log") as log:
            runner._end_calls("kiln", self.root, self.b)
        log.assert_called_once()
        self.assertNotIn("example-token", str(log.call_args_list))

    def test_a_handoff_that_fails_late_is_not_one_of_the_next_replys(self):
        for late in ({"side_effect": coder.CoderError("no budget")},
                     {"return_value": {"model": "m", "usd": 0, "files": [], "summary": "", "applied": False, "error": "x"}}):
            with self.subTest(**late), mock.patch.object(coder, "delegate", **late):
                t = self.asked(lambda: threading.Event().wait(0.3) or self.b._delegate_coding("Fix the plugin that counts"))
                self.b.end_calls()
                t.join(10)
                self.assertEqual(self.b.handoffs, [])

    def test_what_the_broker_ended_as_it_stopped_is_still_said_at_the_settle(self):
        with self.b._goes_on(object(), "the command `sleep`"):
            self.b.stop()
        self.assertEqual(self.b.end_calls(), ["the command `sleep`"])
        self.assertEqual(self.b.end_calls(), [])

    def test_a_reply_ends_its_commands_before_it_settles(self):
        turn = runner.Turn("kiln", self.root, "talk")
        turn.broker, turn.held, turn.before = self.b, contextlib.ExitStack(), {}
        turn.handoffs_seen = turn.config_seen = 0
        going = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.addCleanup(going.wait)
        self.addCleanup(going.kill)
        at_settle: list = []
        with self.b._goes_on(going, "the command `sleep 60`"), \
                mock.patch.object(runner, "_settle", side_effect=lambda *a, **k: at_settle.append(going.poll())):
            turn.end()
        self.assertEqual(at_settle, [-signal.SIGTERM])

    def test_a_cycle_interrupted_while_a_reply_has_the_instance_settles_nothing(self):
        """Bug guarded: its settle, without the lock, tested and could put back what the reply was writing."""
        agent = [sys.executable, "-c", "import time; time.sleep(60)"]
        b = mock.Mock(handoffs=[], config_writes=[], counts={}, begun=True, plan_wait_failure=None, peers_written=set())
        b.end_calls.return_value = []

        def lent(name, root, kind, proc, held, *a, **k):
            held.release()
            raise KeyboardInterrupt
        for pause, settled in ((lent, 0), (mock.Mock(side_effect=KeyboardInterrupt), 1)):      # and with it, as ever
            with self.subTest(settled=settled), \
                    mock.patch.object(runner, "instance_root", return_value=self.root), \
                    mock.patch.object(runner, "_launch", return_value=(b, agent, {"PATH": "/usr/bin:/bin"})), \
                    mock.patch.object(runner, "replying", return_value={"talk-1"}), \
                    mock.patch.object(runner, "_record_cycle"), mock.patch.object(runner, "_pause", side_effect=pause), \
                    mock.patch.object(runner, "commit_state", return_value=True), \
                    mock.patch("supervisor.metrics.after_cycle"), \
                    mock.patch.object(runner, "_settle", return_value=True) as settle:
                runner.run_agent("kiln", "live", ["live"], False)
                self.assertEqual(settle.call_count, settled)

    def test_a_service_that_is_stopped_ends_its_replies_commands_too(self):
        """Bug guarded: the API's stop ended the agents only; a `run` is the API's own child and went on for up to 300 s."""
        (self.root / "notes").mkdir(exist_ok=True)
        t = self.asked(lambda: self.b._run("echo > notes/started; trap '' TERM; while true; do sleep 0.1; done"))
        self.assertTrue(wait_for(lambda: (self.root / "notes/started").exists()))
        proc = next(iter(self.b._going))
        at = time.monotonic()
        self.stopping()
        settled = self.settles()
        runner.end_all_runs()                        # what the API does on SIGTERM (_trap_runs)
        self.assertLess(time.monotonic() - at, 4.5)  # launchd waits 5 s, and it ignored SIGTERM
        self.assertIsNotNone(proc.wait(10))
        t.join(20)
        journal = (self.root / "memory/journal.md").read_text()
        self.assertIn("the service I was answering through was restarted", journal)
        self.assertIn("trap '' TERM", journal)
        self.asked(lambda: self.b._run("echo > notes/late")).join(20)      # its agent has a moment left to ask for more
        self.assertIsInstance(self.answers[-1], broker.Late)
        self.assertFalse((self.root / "notes/late").exists())
        self.assertEqual(settled, [])                # its reply's thread waits for the end of the process
        broker.closing = False
        self.assertTrue(wait_for(lambda: settled))
        self.assertEqual((self.root / "memory/journal.md").read_text(), journal)     # said once

    def test_an_agent_that_starts_as_the_service_stops_does_not_go_on(self):
        """Bug guarded (review): launched after the stop had looked at what there was, it outlived the service."""
        self.stopping()
        with mock.patch.object(runner.subprocess, "Popen") as popen:
            t = threading.Thread(target=runner._popen, args=(["/bin/sleep", "60"], self.root, {}), daemon=True)
            t.start()
            t.join(0.3)
            popen.assert_not_called()
            popen.return_value.pid = 10**6
            self.addCleanup(runner._LIVE.pop, 10**6, None)       # no process: a later test's stop would signal that number
            broker.closing = False
            t.join(10)
            popen.assert_called_once()

    def test_a_command_that_was_starting_as_the_service_stopped_is_ended(self):
        """Bug guarded (review): slow to start, it was not there yet when the stop looked, and outlived the service."""
        going = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.addCleanup(going.wait)
        self.addCleanup(going.kill)
        self.stopping()
        with self.b._goes_on(going, "the command `sleep 60`"):
            self.assertEqual(going.wait(10), -signal.SIGKILL)

    def test_a_command_on_a_host_ends_with_the_service_only(self):
        """Bug guarded: ssh went on after a restart, and the instance was told nothing."""
        going = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.addCleanup(going.wait)
        self.addCleanup(going.kill)
        with self.b._goes_on(going, "`make` on box (it may still be running there)", outlives=True):
            self.assertEqual(self.b.end_calls(), [])                # the operator may have approved it for this once
            self.assertIsNone(going.poll())
            self.stopping()
            runner.end_all_runs()
        self.assertEqual(going.wait(10), -signal.SIGTERM)
        self.assertIn("`make` on box (it may still be running there)", (self.root / "memory/journal.md").read_text())

    def test_a_gate_ended_with_the_service_is_no_verdict(self):
        """Bug guarded: a gate's stage outlived the service; ended with it, it must not count as a failed test."""
        done: list = []
        t = threading.Thread(target=lambda: done.append(gate._stage("x", ["/bin/sleep", "60"], 60)), daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: gate._STAGES))
        stage = next(iter(gate._STAGES))
        self.stopping()
        runner.end_all_runs()
        self.assertEqual(stage.wait(10), -signal.SIGTERM)
        t.join(0.5)
        self.assertEqual(done, [])                   # its thread waits for the end of the process
        broker.closing = False
        t.join(10)

    def test_a_stage_that_starts_as_the_service_stops_is_ended(self):
        """Bug guarded: it joined the stages after the stop had looked, and outlived the service; and one that failed with
        an exception of its own counted as a failed test."""
        started, real, raised = [], subprocess.Popen, []

        def popen(*a, **kw):
            started.append(real(*a, **kw))
            self.stopping()
            return started[0]

        def stage():
            try:
                gate._stage("x", ["/bin/sleep", "60"], 60)
            except UnicodeDecodeError as e:
                raised.append(e)
        with mock.patch.object(gate.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(gate, "_communicate", side_effect=UnicodeDecodeError("utf-8", b"x", 0, 1, "cut")):
            t = threading.Thread(target=stage, daemon=True)
            t.start()
            self.assertTrue(wait_for(lambda: started))
            self.assertEqual(started[0].wait(10), -signal.SIGKILL)
            t.join(0.5)
            self.assertEqual(raised, [])             # held back while the service stops
            broker.closing = False
            t.join(10)

    def test_a_note_being_written_as_the_service_stops_is_waited_for(self):
        """Bug guarded: a reply had taken what it stopped, and the service ended before its journal said so."""
        at, said = threading.Event(), []

        def slow(*a):
            at.set()
            time.sleep(0.4)
            said.append(a[1])
        with mock.patch.object(runner, "_tell_stopped", side_effect=slow), self.b._goes_on(object(), "x"):
            self.settles()
            self.assertTrue(at.wait(10))
            self.stopping()
            runner.end_all_runs()
            self.assertEqual(said, [["x"]])

    def test_commands_that_cannot_be_killed_share_one_limit(self):
        """Bug guarded: each one stuck in the kernel added 10 s to the end of the reply."""
        stuck = [mock.Mock(spec=subprocess.Popen, pid=10**6 + i, **{"poll.return_value": None}) for i in range(3)]
        with contextlib.ExitStack() as s, mock.patch.object(gate.os, "killpg") as kill:
            for i, p in enumerate(stuck):
                s.enter_context(self.b._goes_on(p, f"the command `{i}`"))
            at = time.monotonic()
            with mock.patch.object(gate.stop_groups, "__defaults__", (0.3, 0.3)):
                self.assertEqual(self.b.end_calls(), [f"the command `{i}`" for i in range(3)])
            self.assertLess(time.monotonic() - at, 2)
        self.assertEqual({c.args[0] for c in kill.call_args_list if c.args[1] == signal.SIGKILL}, {p.pid for p in stuck})
        self.assertLessEqual(gate.STOP_GRACE_S + gate.KILL_WAIT_S, 5)

    def test_a_secret_in_a_command_is_not_in_the_note(self):
        (self.root / "notes").mkdir(exist_ok=True)
        with mock.patch.object(self.b, "_log_values", return_value={"example-secret-1234": "KEY"}):
            t = self.asked(lambda: self.b._run("echo > notes/started; sleep 60 # " + "x" * 70 + " example-secret-1234"))
            self.assertTrue(wait_for(lambda: (self.root / "notes/started").exists()))
            runner._end_calls("kiln", self.root, self.b)
            t.join(20)
        journal = (self.root / "memory/journal.md").read_text()
        self.assertIn("sleep 60", journal)
        self.assertNotIn("example-", journal)        # cut at 120 characters, half of it was still there


if __name__ == "__main__":
    unittest.main()

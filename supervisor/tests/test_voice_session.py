"""Lane L6: the warm voice session (§7). A spoken turn of an API conversation is answered by one
agent process kept for the whole conversation (runner.Warm, api.VoiceSessions), which holds the instance only while
it replies, never answers on stale code, and ends when it is no longer wanted — idle, ended, paused, killed, updated,
deleted, or with the API. The agent here is a real process speaking `answer --loop`'s protocol; no model, no network."""
from __future__ import annotations

import http.client
import contextlib
import io
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from supervisor import alongside, api, core, kill, runner
from supervisor.kill import Proc
from supervisor.tests import test_api as base
from supervisor.tests import test_voice_api as voice_api
from supervisor.tests.process_helpers import WATCH_PARENT

# A stand-in for `python -m shaft answer --loop` (template talk.answer_loop): one request per line, its events, then
# request_done. Its content names its pid and how many requests it has taken, so a test sees which process answered.
AGENT = WATCH_PARENT + r'''
import json, os, signal, sys, time
from pathlib import Path
pid, n = os.getpid(), 0
def emit(**e):
    sys.stdout.write(json.dumps(e) + "\n"); sys.stdout.flush()
while True:
    try:
        line = sys.stdin.readline()
    except KeyboardInterrupt:
        continue
    if not line:
        break
    req = json.loads(line)
    if req.get("type") == "end":
        break
    n += 1
    with Path(".tmp/requests.jsonl").open("a") as f:
        f.write(json.dumps(req) + "\n")
    try:
        if Path(".tmp/before").exists():
            sys.exit(7)
        if "request" in req and not Path(".tmp/no-word").exists():
            emit(type="request_taken", request=req["request"])
        if Path(".tmp/after").exists():
            sys.exit(8)
        if req.get("type") == "warm":
            if Path(".tmp/hold-warm").exists():
                end = time.monotonic() + 5
                while Path(".tmp/hold-warm").exists() and time.monotonic() < end:
                    time.sleep(0.01)
            if Path(".tmp/legacy-agent").exists():
                emit(type="error", message="no user message")
            emit(type="request_done")
            continue
        text = req["messages"][-1]["content"]
        emit(type="ready", name="wisp", pid=pid)
        script = Path(".tmp/script.json")
        if script.exists():
            for e in json.loads(script.read_text()):
                emit(**e)
            emit(type="request_done")
            continue
        if text in ("slow", "deaf", "chatty"):
            if text != "slow":
                signal.signal(signal.SIGINT, signal.SIG_IGN)
            emit(type="content", text="thinking ")
            Path(".tmp/working").write_text(str(pid))
            for _ in range(400):                         # ends by itself: a lost Stop fails a test, never hangs it
                time.sleep(0.05)
                if text == "chatty":
                    emit(type="content", text=".")
        if text == "listen":
            path = Path(".tmp") / ("interject-" + req["talk_id"] + ".jsonl")
            Path(".tmp/working").write_text(str(pid))
            for _ in range(200):
                if path.exists() and path.read_text().strip():
                    break
                time.sleep(0.05)
            for l in path.read_text().splitlines():
                emit(type="heard", text=json.loads(l)["text"])
        emit(type="content", text="pid %d turn %d: %s" % (pid, n, text))
        emit(type="turn_end", steps=1, ended_by="answer")
    except KeyboardInterrupt:
        emit(type="interrupted")
    emit(type="request_done")
'''


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:   # a zombie still answers kill(0): ask ps
        import subprocess
        state = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
        return bool(state.strip()) and not state.strip().startswith("Z")
    except OSError:
        return True


def wait_for(cond, timeout=10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class WarmFixture:
    """runner's run machinery around a real fake agent: lock, Reply presence and Turn are real; the launch, the
    reconcile/snapshot (the approved code is self.code) and the settle are stand-ins."""

    name = "wisp"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shaft-warm-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sup = self.tmp / "sup"
        self.root = self.tmp / "instances" / self.name
        (self.root / ".tmp").mkdir(parents=True)
        (self.root / "config.env").write_text("LLM_MODEL=fake\n")
        self.code = {"shaft/talk.py": b"v1 request_taken"}
        self.launched: list = []
        self.secrets: dict[str, str] = {}
        self.settled = mock.Mock(return_value=True)
        self.logged: list[str] = []

        def launch(name, root, kind, agent_args, budget, approved=None, shared=False):
            broker = mock.Mock(handoffs=[], **{"end_calls.return_value": []}, config_writes=[], counts={}, calls=0, live_voice=False,
                               access=runner._access(name))
            self.launched.append({"broker": broker, "args": list(agent_args), "code": approved})
            return broker, [sys.executable, "-c", AGENT], {"PATH": "/usr/bin:/bin"}

        for target, attr, value in ((runner, "SUP_DIR", self.sup), (runner, "API_TALKS", self.sup / "api_talks.json"),
                                    (runner, "instance_root", lambda n: self.tmp / "instances" / n),
                                    (runner, "_launch", launch),
                                    (runner, "_reconcile", lambda name, root, settle=True: dict(self.code)),
                                    (runner, "_snapshot", lambda root, code=None: {"code": code}),
                                    (runner, "_settle", self.settled),
                                    (runner, "log", self.logged.append),
                                    (runner.core, "SUP_DIR", self.sup),
                                    (runner, "secrets_env", lambda: dict(self.secrets)),
                                    (kill, "end_left_in", lambda *a, **k: [])):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.sessions: list[runner.Warm] = []

        def close_all():
            for s in self.sessions:
                s.close("test over")
        self.addCleanup(close_all)

    def warm(self) -> runner.Warm:
        s = runner.Warm(self.name, "api", ["answer", "--loop"], "api-t1")
        self.sessions.append(s)
        return s

    def ask(self, s: runner.Warm, text: str, on_event=None, on_start=None) -> tuple[object, list[dict]]:
        got: list[dict] = []

        def keep(ev):
            got.append(ev)
            if on_event:
                on_event(ev)
        code = s.reply({"talk_id": s.talk_id, "voice": True, "messages": [{"role": "user", "content": text}]}, keep,
                       on_start)
        return code, got

    @staticmethod
    def said(events: list[dict]) -> str:
        return "".join(e["text"] for e in events if e["type"] == "content")


class WarmRunTest(WarmFixture, unittest.TestCase):
    def test_typed_limit_evicts_the_oldest_quiet_session_only(self):
        sessions = api.VoiceSessions()
        sessions.sweeper = threading.current_thread()
        a, b, c = [sessions.typed(name, name) for name in ("ember", "wisp", "ada")]
        with a.lock, b.lock, c.lock:
            self.assertIsNone(sessions.typed("example", "next"))
        with a.lock:
            d = sessions.typed("example", "next")
        self.assertEqual(len(sessions.sessions), 3)
        self.assertTrue(b.closed)
        self.assertFalse(a.closed or c.closed or d.closed)
        sessions.typed("ada", "other")
        self.assertTrue(c.closed)
        self.assertFalse(a.closed)

    def test_typed_acceptance_is_the_boundary_for_a_cold_retry(self):
        for when, expected in (("before", runner.Warm.CLOSED), ("after", 8)):
            s = self.warm()
            s.typed = True
            marker = self.root / ".tmp" / when
            marker.touch()
            code = s.reply({"messages": [{"role": "user", "content": "hi"}]}, lambda ev: None)
            marker.unlink()
            self.assertEqual(code, expected)

    def test_typed_budget_starts_again_and_stops_a_kept_process(self):
        s = self.warm()
        s.typed = True

        def ask(text):
            return s.reply({"talk_id": s.talk_id, "messages": [{"role": "user", "content": text}]}, lambda ev: None)

        self.assertIsNone(ask("first"))
        pid = s.proc.pid
        with mock.patch.object(runner, "CYCLE_TIMEOUT_S", 0.1), mock.patch.object(runner, "journal_note") as note:
            self.assertEqual(ask("deaf"), 124)
        note.assert_called_once()
        self.assertFalse(alive(pid))
        self.assertFalse(runner.is_busy(self.name))
        requests = [json.loads(line) for line in (self.root / ".tmp/requests.jsonl").read_text().splitlines()]
        self.assertGreater(float(requests[0]["deadline"]), float(requests[1]["deadline"]))

    def test_model_change_closes_both_modes(self):
        sessions = api.VoiceSessions()
        sessions.sweeper = threading.current_thread()
        voice = sessions.get(self.name, "talk")
        typed = sessions.typed(self.name, "talk")
        sessions.typed(self.name, "talk", {"model": "other", "effort": None})
        self.assertTrue(voice.closed and typed.closed)

    def test_warm_session_marks_its_broker_as_live_voice(self):
        s = self.warm()
        code, _ = self.ask(s, "hello")
        self.assertIsNone(code)
        self.assertIs(s.broker.live_voice, True)

    def test_two_replies_use_one_process_and_one_broker(self):
        """Bug guarded (M0): every API reply started a fresh sandboxed agent (~1.8 s), re-read Tundra's memory (~4 s)
        and, its broker being per run, re-opened the Codex session (5.8-9.8 s): a voice turn must reuse all three."""
        s = self.warm()
        code1, first = self.ask(s, "hello")
        pid = s.proc.pid
        code2, second = self.ask(s, "and again")
        self.assertEqual((code1, code2), (None, None))
        self.assertEqual(self.said(first), f"pid {pid} turn 1: hello")
        self.assertEqual(self.said(second), f"pid {pid} turn 2: and again")    # the same process, its second request
        self.assertEqual([e["type"] for e in second], ["ready", "content", "turn_end"])   # no marker leaks out
        self.assertEqual(len(self.launched), 1)                                  # one broker, one launch
        self.assertEqual(self.launched[0]["args"], ["answer", "--loop"])
        self.assertIs(s.broker, self.launched[0]["broker"])
        self.assertEqual(self.settled.call_count, 2)                             # each reply checked and committed
        self.assertTrue(alive(pid))

    def test_the_instance_is_held_only_while_a_reply_runs(self):
        """Bug guarded: a warm process holding the run lock (or a Reply presence) for the whole conversation, so no
        cycle ran while the operator was quiet, or a reply written without the lock."""
        s = self.warm()
        during = []

        def look(ev):
            if ev["type"] == "content":
                during.append((runner.busy_with(self.name), runner.replying(self.name)))
        self.ask(s, "hello", look)
        self.assertTrue(during[0][0].startswith("api"), during)
        self.assertEqual(len(during[0][1]), 1)
        self.assertTrue(s.alive())
        self.assertFalse(runner.is_busy(self.name))          # quiet: a cycle could take it now
        self.assertEqual(runner.replying(self.name), [])
        with runner.run_lock(self.name, wait=False, kind="live"):   # and does: the process is not in its way
            self.assertTrue(s.alive())
        during.clear()
        self.ask(s, "after the cycle", look)
        self.assertTrue(during[0][0].startswith("api"))
        self.assertFalse(runner.is_busy(self.name))

    def test_a_turn_runs_beside_a_reply_to_another_thread(self):
        """2026-12-18: a Co-work turn waited 155 of its 189 s for replies to two other threads, as it held the
        instance alone. It shares it now, and the code is left for the last of them to settle."""
        other = runner._Held(self.name, "api", shared=True)
        with mock.patch.object(runner, "_code_clean", return_value=True):
            other.acquire(wait=False)
            with runner.settling(self.name):
                runner._unsettled[self.name], other.unsettled = 1, True
            warm = runner.Warm(self.name, "api", ["answer", "--loop"], "api-talk1")
            self.addCleanup(warm.close, "test over")
            done = []
            t = threading.Thread(target=lambda: done.append(warm.reply(
                {"messages": [{"role": "user", "content": "hi"}]}, lambda ev: None)), daemon=True)
            t.start()
            t.join(10)
            self.assertEqual(done, [None])                           # answered while the other still runs
            self.assertTrue(self.settled.call_args.kwargs["defer_code"])
            self.assertTrue(runner.is_busy(self.name))               # the other still holds the instance
            with runner.settling(self.name):
                runner._settled_reply(self.name, other)
            other.release()
            self.assertFalse(runner.is_busy(self.name))
            self.assertIsNone(warm.reply({"messages": [{"role": "user", "content": "again"}]}, lambda ev: None))
            self.assertFalse(self.settled.call_args.kwargs["defer_code"])   # alone: it checks the code itself
        self.assertNotIn(self.name, runner._unsettled)

    def test_a_failed_clean_up_still_lets_the_instance_go(self):
        """Review of 2026-12-18: a broker that failed to stop kept the instance held for good."""
        warm = runner.Warm(self.name, "api", ["answer", "--loop"], "api-talk1")
        self.addCleanup(warm.close, "test over")

        def die(ev):
            if warm.proc.poll() is None:
                os.killpg(warm.proc.pid, signal.SIGKILL)
                warm.proc.wait(timeout=10)
        with mock.patch.object(runner.Warm, "_ended", lambda w: w.proc.wait(timeout=10)), \
                mock.patch.object(runner.Warm, "_end_process", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            warm.reply({"messages": [{"role": "user", "content": "hi"}]}, die)
        self.assertFalse(runner.is_busy(self.name))
        self.assertNotIn(self.name, runner._unsettled)

    def test_a_code_change_in_the_pause_starts_a_new_process_for_the_next_reply(self):
        """Bug guarded: a reply answered by a process started before a cycle kept a code change (or `shaft update`
        merged the template, or the operator changed config.env): stale code answering the operator."""
        s = self.warm()
        self.ask(s, "hello")
        old = s.proc.pid
        self.code = {"shaft/talk.py": b"v2"}                   # a cycle in the pause: approved new code
        _, got = self.ask(s, "after the change")
        self.assertNotEqual(s.proc.pid, old)
        self.assertEqual(self.said(got), f"pid {s.proc.pid} turn 1: after the change")
        self.assertEqual(self.launched[1]["code"], {"shaft/talk.py": b"v2"})
        self.assertTrue(wait_for(lambda: not alive(old)))
        again = s.proc.pid
        (self.root / "config.env").write_text("LLM_MODEL=fake\nVOICE_REASONING_EFFORT=low\n")
        self.ask(s, "after a setting")
        self.assertNotEqual(s.proc.pid, again)
        self.assertEqual(len(self.launched), 3)
        kept = s.proc.pid
        self.ask(s, "nothing changed")
        self.assertEqual(s.proc.pid, kept)

    def assert_next_reply_starts_a_new_process(self, s, change) -> None:
        old = s.proc.pid
        change()
        self.assertTrue(s.access_changed())
        self.ask(s, "after the change")
        self.assertNotEqual(s.proc.pid, old)
        self.assertTrue(wait_for(lambda: not alive(old)))
        self.assertFalse(s.access_changed())
        kept, broker = s.proc.pid, s.broker
        broker.new_reply.reset_mock()
        self.ask(s, "nothing changed")
        self.assertEqual(s.proc.pid, kept)
        # that reply has limits of its own, and asks a plan that failed before again
        broker.new_reply.assert_called_once_with(retry_plan=True, after_hang=s.typed)

    def test_a_folder_no_longer_shared_is_closed_to_the_next_reply(self):
        """Bug guarded: the sandbox and the broker of a kept process are made once, so a folder the operator stopped
        sharing in a pause of the conversation stayed readable for as long as the process lived."""
        folder = self.tmp / "work"
        folder.mkdir()
        runner.core._update_tool_settings(self.name, shared=[{"label": "work", "path": str(folder)}])
        s = self.warm()
        self.ask(s, "hello")
        self.assert_next_reply_starts_a_new_process(
            s, lambda: runner.core._update_tool_settings(self.name, shared=None))

    def test_a_tool_switched_off_is_refused_to_the_next_reply(self):
        """Bug guarded: the broker read the tools switched off once, so a kept process went on using one."""
        s = self.warm()
        self.ask(s, "hello")
        self.assert_next_reply_starts_a_new_process(
            s, lambda: runner.core._update_tool_settings(self.name, off=["delegate_coding"]))

    def test_a_credential_taken_away_is_not_kept_by_the_process(self):
        """Bug guarded: a kept broker went on with the credentials it had started with."""
        self.secrets = {"EXAMPLE_KEY": "one"}
        s = self.warm()
        self.ask(s, "hello")
        self.assert_next_reply_starts_a_new_process(s, self.secrets.clear)

    def test_a_quiet_process_ends_when_the_access_changes(self):
        """Bug guarded: until the next reply, which may never come, a quiet process kept what was taken away."""
        keeper = api.VoiceSessions()
        s = keeper.sessions["api-t1", False] = self.warm()
        self.ask(s, "hello")
        old = s.proc.pid
        with mock.patch.object(api, "instance_names", return_value=[self.name]), \
                mock.patch.object(api, "paused", return_value=False):
            keeper.sweep()
            self.assertTrue(alive(old))
            runner.core._update_tool_settings(self.name, off=["delegate_coding"])
            keeper.sweep()
        self.assertTrue(wait_for(lambda: not alive(old)))
        self.assertEqual(keeper.sessions, {})

    def test_a_change_during_the_launch_undone_later_is_seen(self):
        """Bug guarded (review): a launch can wait minutes for the local model. A folder shared in that wait and taken
        back later was in the process, while what was compared had been read before the wait."""
        folder = [{"label": "work", "path": str(self.tmp)}]
        launch = runner._launch

        def slow(*args, **kw):
            runner.core._update_tool_settings(self.name, shared=folder)
            return launch(*args, **kw)
        s = self.warm()
        with mock.patch.object(runner, "_launch", slow):
            self.ask(s, "hello")
        self.assertFalse(s.access_changed())
        self.assert_next_reply_starts_a_new_process(
            s, lambda: runner.core._update_tool_settings(self.name, shared=None))

    def test_settings_that_cannot_be_read_are_not_taken_for_none(self):
        """Bug guarded: an unreadable settings file read as empty, which is every tool switched on, for the process
        started in place of the kept one."""
        s = self.warm()
        self.ask(s, "hello")
        path = self.sup / "tools" / f"{self.name}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text("{")
        self.assertTrue(s.access_changed())
        self.assertIsNone(runner._access(self.name))

    def test_a_typed_session_never_answers_with_access_taken_away(self):
        """Bug guarded: held back a release: a typed conversation kept a folder no longer shared for its idle time."""
        s = self.warm()
        s.typed = True
        self.ask(s, "hello")
        self.assert_next_reply_starts_a_new_process(
            s, lambda: runner.core._update_tool_settings(self.name, off=["delegate_coding"]))

    def test_a_typed_session_never_answers_with_a_folder_no_longer_shared(self):
        """Bug guarded: the folder stayed open to the process kept between two typed replies."""
        runner.core._update_tool_settings(self.name, shared=[{"label": "work", "path": str(self.tmp)}])
        s = self.warm()
        s.typed = True
        self.ask(s, "hello")
        self.assertIn("work", s.broker.access[2])
        self.assert_next_reply_starts_a_new_process(
            s, lambda: runner.core._update_tool_settings(self.name, shared=None))
        self.assertEqual(s.broker.access[2], {})

    def test_a_status_left_by_the_reply_is_not_shown_in_the_pause(self):
        """Bug guarded: a status counts while its process lives, so the panel said "thinking" all through a pause."""
        s, status = self.warm(), self.root / ".tmp" / "activity.json"
        self.ask(s, "hello")
        self.ask(s, "again", on_event=lambda ev: status.write_text(
            json.dumps({"pid": s.proc.pid, "phase": "thinking", "ts": time.time()})))
        self.assertTrue(s.alive())
        self.assertFalse(status.exists())
        other = json.dumps({"pid": os.getpid(), "phase": "thinking", "ts": time.time()})
        self.ask(s, "once more", on_event=lambda ev: status.write_text(other))
        self.assertEqual(status.read_text(), other)             # another run's

    def test_close_ends_the_process_and_its_registration(self):
        """Bug guarded: an ended session leaving its agent, broker or registration behind."""
        s = self.warm()
        self.ask(s, "hello")
        pid, broker = s.proc.pid, s.broker
        self.assertEqual(runner.warm_pids(self.name), {"api-t1": pid})
        self.assertTrue(s.close("its conversation ended"))
        self.assertFalse(alive(pid))
        broker.stop.assert_called_once()
        self.assertEqual(runner.warm_pids(self.name), {})
        self.assertEqual(self.ask(s, "too late")[0], runner.Warm.CLOSED)

    def test_end_warm_from_another_process_ends_a_quiet_one(self):
        """Bug guarded: `shaft update` / `shaft delete` (other processes) unable to reach the API's quiet voice session,
        so the update left it running the old code and the delete was refused as busy, or deleted its folder under
        it."""
        s = self.warm()
        self.ask(s, "hello")
        pid = s.proc.pid
        self.assertEqual(runner.end_warm(self.name), [pid])
        self.assertFalse(alive(pid))
        self.assertTrue(wait_for(lambda: runner.warm_pids(self.name) == {} and s.proc is None))   # the keeper noticed
        _, got = self.ask(s, "next")                          # the next reply starts a new one
        self.assertNotEqual(s.proc.pid, pid)
        self.assertIn("turn 1: next", self.said(got))

    def test_a_stop_interrupts_the_reply_and_keeps_the_process(self):
        """Bug guarded: the client's Stop killing the warm process (the next turn then cold), or never reaching the
        reply; and a Stop sent after its reply ended interrupting the next one."""
        s = self.warm()
        stops = []
        threading.Thread(target=lambda: (wait_for(lambda: (self.root / ".tmp" / "working").exists()), stops[0]()),
                         daemon=True).start()
        code, got = self.ask(s, "slow", on_start=stops.append)
        self.assertIsNone(code)
        self.assertEqual([e["type"] for e in got], ["ready", "content", "interrupted"])
        pid = s.proc.pid
        stops[0]()                                             # late: nothing happens to the next reply
        _, got = self.ask(s, "go on")
        self.assertEqual(self.said(got), f"pid {pid} turn 2: go on")

    def older(self):
        """The instance's code is from before `request_taken`."""
        self.code = {"shaft/talk.py": b"v0"}
        (self.root / ".tmp/no-word").touch()

    def test_a_stop_waits_for_this_requests_word_only(self):
        """Bug guarded (Codex review): with the word in its code, an agent slow to start was signalled after 3 s all the
        same, which ends a starting interpreter, or at another request's word."""
        s, sent = self.warm(), []
        s.says_taken, s.requests, s.sent_at, s.stopped_at = True, 8, time.monotonic() - 60, time.monotonic()
        s.proc, s.events = mock.Mock(pid=4242, **{"poll.return_value": None}), runner.queue.Queue()
        with mock.patch.object(runner.os, "killpg", side_effect=lambda pid, sig: sent.append(pid)):
            s._stop_taken()
            for ev in ({"type": "ready"}, {"type": "request_taken", "request": 7}, {"type": "status"},
                       {"type": "request_done"}):
                s.events.put(ev)
            s._pump(lambda ev: None)
            self.assertEqual(sent, [])
            for ev in ({"type": "request_taken", "request": 8}, {"type": "interrupted"}, {"type": "request_done"}):
                s.events.put(ev)
            s._pump(lambda ev: None)
        s.proc = None
        self.assertEqual(sent, [4242])

    def test_whether_the_agent_has_the_word_is_read_in_its_code(self):
        for code, says in ((b"v1 request_taken", True), (b"v0", False)):
            self.code = {"shaft/talk.py": code}
            s = self.warm()
            self.ask(s, "hello")
            self.assertIs(s.says_taken, says)

    def test_a_stopped_reply_that_goes_on_writing_is_ended_too(self):
        """Bug guarded (Grok review): the time a stopped reply has was looked at only when the agent was silent, so one
        that never took its Stop and went on writing held the instance until it had finished."""
        s, stops = self.warm(), []
        threading.Thread(target=lambda: (wait_for(lambda: (self.root / ".tmp" / "working").exists()), stops[0]()),
                         daemon=True).start()
        with mock.patch.object(runner, "WARM_STOP_GRACE_S", 0.5):
            code, _ = self.ask(s, "chatty", on_start=stops.append)
        self.assertIsNotNone(code)
        self.assertFalse(runner.is_busy(self.name))
        self.assertIn("turn 1: next", self.said(self.ask(s, "next")[1]))

    def stopped_unread(self, s) -> list[str]:
        """The events of a reply whose Stop comes when its line is written and the agent has not read it yet."""
        self.ask(s, "hello")
        pid, stops, send = s.proc.pid, [], s._send

        def unread(line):
            os.kill(pid, signal.SIGSTOP)
            try:
                sent = send(line)
                stops[0]()
            finally:
                os.kill(pid, signal.SIGCONT)
            return sent

        with mock.patch.object(s, "_send", unread):
            code, got = self.ask(s, "slow", on_start=stops.append)
        self.assertIsNone(code, self.logged)
        self.assertEqual(s.proc.pid, pid)
        self.assertEqual(self.said(self.ask(s, "go on")[1]), f"pid {pid} turn 3: go on")
        return [e["type"] for e in got]

    def test_a_stop_that_comes_before_the_request_is_read_is_not_lost(self):
        """Bug guarded: the agent dropped a Stop that came while it still waited for the line, taking it for one of the
        reply before. The stopped reply ran on, its process was killed 15 s later, and the operator's next words waited
        36 s for an answer (2026-12-28)."""
        with mock.patch.object(runner, "WARM_STOP_GRACE_S", 5):
            self.assertEqual(self.stopped_unread(self.warm())[-1:], ["interrupted"])

    def test_an_older_agent_is_stopped_at_its_first_event(self):
        """An instance not updated yet never says it took the request."""
        self.older()
        with mock.patch.object(runner, "WARM_STOP_GRACE_S", 5), mock.patch.object(runner, "WARM_TAKEN_S", 60):
            self.assertEqual(self.stopped_unread(self.warm())[-1:], ["interrupted"])

    def test_an_older_agents_preparation_is_stopped_though_it_says_nothing(self):
        """Bug guarded: a Stop held for ever for a word that never comes."""
        self.older()
        (self.root / ".tmp/hold-warm").touch()
        s, stops, sent = self.warm(), [], []
        with mock.patch.object(runner, "WARM_TAKEN_S", 0.2), \
                mock.patch.object(runner.os, "killpg", side_effect=lambda pid, sig: sent.append(sig)):
            running = threading.Thread(target=lambda: s.reply({"type": "warm"}, lambda ev: None, stops.append), daemon=True)
            running.start()
            self.assertTrue(wait_for(lambda: (self.root / ".tmp/requests.jsonl").exists()))
            stops[0]()
            self.assertTrue(wait_for(lambda: sent))
            (self.root / ".tmp/hold-warm").unlink()
            running.join(5)
        self.assertEqual(sent, [signal.SIGINT])                # once

    def test_a_reply_stopped_before_it_is_sent_is_not_sent(self):
        """Bug guarded: the client gone between the last look at it and its Stop being known: nothing stopped the reply."""
        for why in ("stopped", "gone"):
            with self.subTest(why):
                s = self.warm()
                pid_before = self.said(self.ask(s, "hello")[1])
                gone, got = threading.Event(), []
                code = s.reply({"messages": [{"role": "user", "content": "never mind"}]}, got.append,
                               (lambda stop: stop()) if why == "stopped" else (lambda stop: gone.set()),
                               cancelled=gone.is_set)
                self.assertIsNone(code)
                self.assertEqual(got, [])
                self.assertIn("turn 1: hello", pid_before)
                self.assertIn("turn 2: go on", self.said(self.ask(s, "go on")[1]))
                self.assertFalse(runner.is_busy(self.name))

    def test_a_reply_that_ignores_its_stop_ends_its_process(self):
        """Bug guarded: a stopped reply that never says it is done holding the instance (the run lock) for ever."""
        s = self.warm()
        stops = []
        threading.Thread(target=lambda: (wait_for(lambda: (self.root / ".tmp" / "working").exists()), stops[0]()),
                         daemon=True).start()
        with mock.patch.object(runner, "WARM_STOP_GRACE_S", 0.5):
            code, _ = self.ask(s, "deaf", on_start=stops.append)
        self.assertIsNotNone(code)
        self.assertIsNone(s.proc)
        self.assertFalse(runner.is_busy(self.name))
        self.assertIn("turn 1: next", self.said(self.ask(s, "next")[1]))

    LONG = "x" * 400_000                                       # more than a pipe holds

    def long_unread(self, s, then, grace) -> tuple:
        """A "slow" reply whose line does not fit in the pipe, to an agent that is not reading: `then(stop, pid)` runs
        half a second into it. (finished in time, its exit code, its events)"""
        def ask():
            got = []
            out.extend((s.reply({"messages": [{"role": "user", "content": self.LONG}, {"role": "user", "content": "slow"}]},
                                got.append, stops.append), got))
        self.ask(s, "hello")
        pid, before, stops, out = s.proc.pid, s.requests, [], []
        os.kill(pid, signal.SIGSTOP)
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        with mock.patch.object(runner, "WARM_STOP_GRACE_S", grace), mock.patch.object(runner, "WARM_END_S", 0.5):
            t = threading.Thread(target=ask, daemon=True)
            t.start()
            self.assertTrue(wait_for(lambda: s.requests == before + 1))   # past the last look before the write
            time.sleep(0.5)
            then(stops[0], pid)
            t.join(10)
            over = not t.is_alive()
            if not over:                                       # the old code: let the write go, so the test ends
                os.kill(pid, signal.SIGKILL)
                t.join(10)
        return (over, *out)

    def test_a_stop_ends_a_request_the_agent_never_reads(self):
        """Bug guarded (Gemini review): the write of a long request waited for the agent for ever; its Stop was held for a
        request never sent, its time never looked at, and the instance stayed held."""
        s = self.warm()
        over, code, got = self.long_unread(s, lambda stop, pid: stop(), grace=0.5)
        self.assertTrue(over)
        self.assertIsNotNone(code)
        self.assertEqual(got, [])
        self.assertFalse(runner.is_busy(self.name))
        self.assertIn("turn 1: next", self.said(self.ask(s, "next")[1]))

    def test_a_stop_while_a_long_request_is_written_reaches_it_once_read(self):
        """The agent only slow to read: the whole line arrives, then the Stop, and the process is kept."""
        s = self.warm()
        self.ask(s, "hello")
        pid = s.proc.pid

        def go_on(stop, pid):
            stop()
            os.kill(pid, signal.SIGCONT)
        over, code, got = self.long_unread(s, go_on, grace=8)
        self.assertTrue(over)
        self.assertIsNone(code, self.logged)
        self.assertEqual(s.proc.pid, pid)
        self.assertEqual(got[-1]["type"], "interrupted")
        sent = json.loads((self.root / ".tmp/requests.jsonl").read_text().splitlines()[-1])
        self.assertEqual(sent["messages"][0]["content"], self.LONG)
        self.assertEqual(self.said(self.ask(s, "go on")[1]), f"pid {pid} turn 4: go on")

    def test_a_reply_that_fails_midway_leaves_nothing_for_the_next(self):
        """Bug guarded (Gemini review): an event the API could not take (a content without its text) ended the reply and
        let the instance go with the agent still writing: the next reply was given the rest of this one."""
        s = self.warm()

        def fail(ev):
            if ev["type"] == "content":
                raise KeyError("text")
        with mock.patch.object(runner, "WARM_END_S", 0.5), self.assertRaises(KeyError):
            self.ask(s, "slow", fail)
        self.assertFalse(runner.is_busy(self.name))
        _, got = self.ask(s, "next")
        self.assertIn("turn 1: next", self.said(got))
        self.assertNotIn("thinking", self.said(got))

    def test_a_failed_replys_error_is_not_hidden_by_its_clean_up(self):
        """Bug guarded (Codex review): the clean-up's own error was raised in place of why the reply failed."""
        s = self.warm()
        end, failed, pids = s._end_process, [], []

        def once(why):
            end(why)
            if not failed:
                failed.append(why)
                raise OSError("disk full")
        with mock.patch.object(runner, "WARM_END_S", 0.5), mock.patch.object(s, "_end_process", once), \
                self.assertRaises(KeyError):
            self.ask(s, "hello", lambda ev: pids.append(s.proc.pid) or {}["text"])
        self.assertFalse(alive(pids[0]))
        self.assertTrue(any("disk full" in line for line in self.logged))
        self.assertFalse(runner.is_busy(self.name))

    def test_a_waiting_reply_leaves_the_next_preparations_stop_in_place(self):
        """Bug guarded (Codex review): a reply that stopped one preparation cleared the Stop of whichever ran by then, so
        nothing could stop that one if it hung."""
        s, stopped, cancelled = self.warm(), [], threading.Event()
        later = lambda: stopped.append("later")
        s.stop_preparing = lambda: (stopped.append("first"), setattr(s, "stop_preparing", later))
        s.lock.acquire()
        with mock.patch.object(runner, "WARM_PREPARE_GRACE_S", 0):
            t = threading.Thread(target=lambda: s.reply({"messages": []}, lambda ev: None, cancelled=cancelled.is_set))
            t.start()
            try:
                self.assertTrue(wait_for(lambda: "later" in stopped))
                time.sleep(1.2)
                self.assertIs(s.stop_preparing, later)
            finally:
                cancelled.set()
                t.join(5)
                s.lock.release()
        self.assertEqual(stopped, ["first", "later"])          # each asked once

    def test_closing_a_session_stops_a_preparation_that_hangs(self):
        """Bug guarded (Codex review): with another model picked, the next turn closed this session first, and waited for
        as long as its preparation hung: that one's Stop had no other caller."""
        s = self.warm()
        self.ask(s, "hello")
        pid = s.proc.pid
        os.kill(pid, signal.SIGSTOP)
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        with mock.patch.object(runner, "WARM_STOP_GRACE_S", 0.5), mock.patch.object(runner, "WARM_END_S", 0.5):
            t = threading.Thread(target=lambda: s.reply({"type": "warm", "again": True, "messages": []}, lambda ev: None),
                                 daemon=True)
            t.start()
            self.assertTrue(wait_for(lambda: s.stop_preparing))
            closing = threading.Thread(target=lambda: s.close("the chat's model changed"), daemon=True)
            closing.start()
            closing.join(8)
            over = not closing.is_alive()
            if not over:
                os.kill(pid, signal.SIGKILL)
            t.join(10)
            closing.join(10)
        self.assertTrue(over)
        self.assertTrue(s.closed)

    def test_the_api_going_away_ends_a_quiet_warm_agent(self):
        """Bug guarded: a stopped API service leaving the agents of its voice sessions running (they are between
        turns, held by no run)."""
        s = self.warm()
        self.ask(s, "hello")
        pid = s.proc.pid
        runner.end_all_runs()                                  # what _trap_runs does on SIGTERM
        self.assertFalse(alive(pid))


class FakeAgentLifetimeTest(unittest.TestCase):
    def test_agent_exits_when_its_parent_leaves_with_stdin_still_open(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / ".tmp").mkdir()
        parent_code = f"""
import os, subprocess, sys
agent = subprocess.Popen([sys.executable, "-c", {AGENT!r}], stdout=subprocess.PIPE)
print(agent.pid, flush=True)
for _ in range(2):
    if not agent.stdout.readline():
        sys.exit(1)
os._exit(0)
"""
        with subprocess.Popen([sys.executable, "-c", parent_code], cwd=folder, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as parent:
            parent.stdin.write(b'{"messages":[{"content":"deaf"}]}\n')
            parent.stdin.flush()
            try:
                self.assertEqual(parent.wait(timeout=5), 0)
                pid = int(parent.stdout.readline())
                self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
                self.assertTrue(wait_for(lambda: not alive(pid), timeout=3))
            finally:
                if parent.poll() is None:
                    parent.kill()


class WarmTargetsTest(unittest.TestCase):
    def test_kill_targets_both_quiet_agents(self):
        """Bug guarded: `shaft kill` missing the API's warm agent (its parent is the API, its command no `-m shaft`:
        the protected-code launch), so it stayed up through a kill."""
        root = Path("/p/instances/kdx")
        py = sys.executable
        procs = {30: Proc(30, 1, f"{py} -E -s -m supervisor api serve", "/p"),
                 31: Proc(31, 30, f"{py} -I -c import runpy, sys; runpy.run_module('shaft') /p/.supervisor/protected/"
                                  "30-x/kdx answer --loop", str(root))}
        procs[32] = Proc(32, 30, procs[31].command, str(root))
        self.assertEqual(kill.targets("kdx", procs, root), ([31, 32], []))


class TypedPreparationTest(WarmFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for target, attr, value in ((api, "TALKS", self.sup / "api_talks.json"), (core, "SUP_DIR", self.sup),
                                    (api, "SUP_DIR", self.sup), (api, "paused", lambda n: False),
                                    (api, "instance_names", lambda: [self.name]), (api, "log", self.logged.append),
                                    (runner, "instance_config", lambda n: {}),
                                    (api, "instance_root", lambda n: self.root)):
            self.enterContext(mock.patch.object(target, attr, value))
        self.handler = h = object.__new__(api.Handler)
        h.live, h.conversations, h.holds = api.Live(), api.Conversations(), api.TalkHolds()
        h.headers = {}
        h.send_response = h.send_header = h.end_headers = mock.Mock()
        h._client_gone = lambda: False
        sessions = api.VoiceSessions(h.conversations.is_open)
        sessions.sweeper = threading.current_thread()
        self.enterContext(mock.patch.object(api.Handler, "voice", sessions))
        self.addCleanup(lambda: [s.close("test over") for s in sessions.sessions.values()])

    def typed_prepare(self):
        h = self.handler
        body = json.dumps({"model": self.name, "messages": [], "typed": True}).encode()
        h.path, h.rfile = "/v1/chat/warm", io.BytesIO(body)
        h.headers = {"Content-Length": str(len(body)), "X-Shaft-Conversation": "chat-1",
                     "X-Shaft-Channel": "web", "User-Agent": "SHAFT web UI"}
        h._authorised = lambda: True
        h._json = mock.Mock()
        h.do_POST()
        return h._json.call_args.args[1]

    def reply(self, word):
        self.handler.wfile = io.BytesIO()
        self.handler._chat(self.name, [{"role": "user", "content": word}], True, "SHAFT web UI", "chat-1", "web")
        self.assertTrue(wait_for(lambda: not runner.replying(self.name)))
        return self.handler.wfile.getvalue().decode()

    def test_typed_prepare_never_launches_an_older_agent_or_bypasses_the_switches(self):
        for knob, off in (("PREPARE_TYPED", False), ("TYPED_SESSION_IDLE_S", 0)):
            with mock.patch.object(api, knob, off):
                self.assertFalse(self.typed_prepare()["warming"])
        self.assertFalse(api.Handler.voice.sessions)
        self.assertIn("does not support", self.typed_prepare()["why"])
        self.assertFalse(self.launched)

    def test_typed_prepare_neither_waits_for_a_run_or_settle_nor_evicts_busy_sessions(self):
        with runner.run_lock(self.name, wait=False, kind="live"):
            self.assertIn("busy", self.typed_prepare()["why"])
        with runner.settling(self.name):
            self.assertIn("busy", self.typed_prepare()["why"])
        with contextlib.ExitStack() as locks:
            for name in ("ada", "ember", "wisp"):
                locks.enter_context(api.Handler.voice.typed(name, name).lock)
            self.assertIn("busy", self.typed_prepare()["why"])
        self.assertFalse(self.launched)
        self.assertFalse(self.handler.holds.ids())

    @contextlib.contextmanager
    def cycle(self, goes_beside=True):
        """A cycle holding the instance, which goes beside a conversation and comes back as runner._run's loop has it."""
        held = runner._Held(self.name, "live")
        held.acquire(wait=False)
        along, over, went = alongside.Alongside(self.name, held), threading.Event(), []

        def loop():
            while not over.wait(0.02):
                if along.on:
                    along.come_back()
                elif goes_beside and alongside.preparing(self.name) and along.enter(self.root, preparation=True):
                    went.append(runner.replying(self.name))
        t = threading.Thread(target=loop)
        t.start()
        try:
            with mock.patch.object(runner, "model_server", return_value=None), \
                    mock.patch.object(runner, "knows_beside", return_value=True), \
                    mock.patch.object(api, "PREPARE_BESIDE", True), \
                    mock.patch.object(api, "has_room", return_value=True), mock.patch.object(alongside, "log"):
                yield went
        finally:
            over.set()
            t.join(10)
            along.leave()
            held.release()

    def test_a_typed_reply_is_prepared_beside_a_cycle_which_then_has_the_instance_back(self):
        """Before: a message written while the instance worked on its own always started cold."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        with self.cycle() as went:
            self.assertEqual(self.typed_prepare(), {"warming": True})
            self.assertEqual(went, [[]])                # no reply was registered: nothing else was told to make way
            self.assertFalse(alongside.preparing(self.name))
            self.settled.assert_not_called()           # what there is to commit is the cycle's, half done
            self.assertTrue(wait_for(lambda: not alongside.active(self.name)))
            self.assertRegex(runner.busy_with(self.name), "^live since")
            self.assertIn("already", self.typed_prepare()["why"])       # still up: the cycle is left alone
            self.assertEqual(len(went), 1)
        s = next(iter(api.Handler.voice.sessions.values()))
        self.assertEqual((s.requests, s.alive()), (1, True))

    def test_a_cycle_is_left_alone_when_a_preparation_may_not_go_beside_it(self):
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        with self.cycle() as went:
            for where, name, value in ((api, "PREPARE_BESIDE", False), (api, "CYCLES_BESIDE_TYPED", False),
                                       (api, "has_room", lambda gb: False), (runner, "knows_beside", lambda n: False),
                                       (runner, "model_server", lambda n: "127.0.0.1:8780"),
                                       (api, "busy_with", lambda n: "sleep since 12:00")):
                with self.subTest(name), mock.patch.object(where, name, value):
                    self.assertIn("busy", self.typed_prepare()["why"])
            self.assertEqual(went, [])
        self.assertFalse(self.launched)

    def test_a_preparation_gives_up_on_a_cycle_that_does_not_let_go(self):
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        with self.cycle(goes_beside=False), mock.patch.object(api, "PREPARE_BESIDE_WAIT_S", 0.3):
            self.assertIn("busy", self.typed_prepare()["why"])
            self.assertFalse(alongside.preparing(self.name))
            self.assertRegex(runner.busy_with(self.name), "^live since")
        self.assertFalse(self.launched)

    def test_a_preparation_with_no_cycle_there_is_settled_as_any_run(self):
        """Bug guarded (pre-gate review): a trait changed by others went unjudged."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        self.typed_prepare()
        self.assertTrue(wait_for(lambda: self.settled.called))
        self.assertIs(self.settled.call_args.args[3]["borrowed"], False)
        self.assertFalse(next(iter(api.Handler.voice.sessions.values())).lent)

    def test_memory_is_looked_at_again_until_a_reply_uses_what_was_made_ready(self):
        """Bug guarded (pre-gate review): memory was looked at only before the process started."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        asked = []
        with self.cycle(), mock.patch.object(api, "has_room", side_effect=lambda gb: asked.append(gb) or True) as room:
            self.assertEqual(self.typed_prepare(), {"warming": True})
            sessions, s = api.Handler.voice, next(iter(api.Handler.voice.sessions.values()))
            self.assertTrue(s.lent)
            sessions.sweep()
            self.assertEqual(asked, [api.PREPARE_ROOM_GB, api.PREPARE_ROOM_GB / 2])
            self.assertTrue(s.alive())
            room.side_effect = lambda gb: False
            sessions.sweep()
            self.assertFalse(s.alive())
            self.assertEqual(sessions.sessions, {})
        with mock.patch.object(api, "has_room", return_value=False), mock.patch.object(s, "lent", False), \
                mock.patch.object(s, "closed", False), mock.patch.object(s, "started", 0):
            self.assertIsNone(sessions.why_end(s, {self.name}))            # a reply used it: it has its own time

    def test_a_reply_makes_the_process_its_own(self):
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        with self.cycle():
            self.typed_prepare()
        s = next(iter(api.Handler.voice.sessions.values()))
        self.assertTrue(s.lent)
        began = self.enterContext(mock.patch.object(s.turn, "begin", wraps=s.turn.begin))
        gone = threading.Event()
        began.side_effect = lambda *a, **k: gone.set() or mock.DEFAULT
        self.assertIsNone(s.reply({"type": "user", "text": "never sent"}, lambda ev: None, cancelled=gone.is_set))
        self.assertEqual((s.lent, s.requests), (True, 1))      # Codex review: given up before the agent was asked
        began.side_effect = None
        self.reply("hello")
        self.assertEqual((s.lent, s.started), (False, 1))

    def test_a_process_a_reply_used_or_wants_while_memory_was_looked_at_stays(self):
        """Bug guarded (Codex and pre-gate reviews): the look takes up to seconds, and the sweep then closed it: the reply
        started cold."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        with self.cycle():
            self.typed_prepare()
        sessions, s = api.Handler.voice, next(iter(api.Handler.voice.sessions.values()))
        for attr, came, before in (("lent", False, True), ("wanted", 1, 0)):
            with self.subTest(attr), mock.patch.object(api, "has_room", side_effect=lambda gb: setattr(s, attr, came)):
                sessions.sweep()
                self.assertEqual((s.alive(), s.closed), (True, False))
                setattr(s, attr, before)
        with mock.patch.object(api, "has_room", return_value=False):
            sessions.sweep()
        self.assertFalse(s.alive())

    def test_a_preparation_still_going_is_stopped_when_memory_runs_out(self):
        sessions, stop = api.Handler.voice, mock.Mock()
        for lent, wanted, room, stopped in ((True, 0, True, False), (False, 0, False, False), (True, 1, False, False),
                                            (True, 0, False, True)):
            going = mock.Mock(lent=lent, wanted=wanted, stop_preparing=stop, busy=lambda: True)
            with self.subTest(lent=lent, wanted=wanted, room=room), mock.patch.object(api, "has_room", return_value=room), \
                    mock.patch.dict(sessions.sessions, {("going", True): going}):
                sessions.sweep()
                self.assertEqual(stop.called, stopped)
        stop.reset_mock()
        going = mock.Mock(lent=True, wanted=0, stop_preparing=stop, busy=lambda: True)     # a reply comes during the look
        with mock.patch.object(api, "has_room", side_effect=lambda gb: setattr(going, "wanted", 1)), \
                mock.patch.dict(sessions.sessions, {("going", True): going}):
            sessions.sweep()
        stop.assert_not_called()

    def test_a_real_reply_that_comes_while_the_cycle_lets_go_has_the_instance(self):
        """Bug guarded (Codex review): the preparation took the lock the reply was waiting for, and started its process."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        enter = alongside.Alongside.enter
        with self.cycle(), contextlib.ExitStack() as came:
            def let_go(along, *a, **k):
                if went := enter(along, *a, **k):
                    came.enter_context(runner.Reply(self.name, "api"))
                return went
            with mock.patch.object(alongside.Alongside, "enter", let_go):
                self.assertIn("busy", self.typed_prepare()["why"])
        self.assertFalse(self.launched)

    def test_repeated_typed_prepare_refreshes_idle_without_another_request_or_a_talk(self):
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        self.assertTrue(self.typed_prepare()["warming"])
        s = next(iter(api.Handler.voice.sessions.values()))
        s.last -= 60
        before = time.monotonic()
        self.assertFalse(self.typed_prepare()["warming"])
        self.assertGreaterEqual(s.last, before)
        self.assertEqual(s.requests, 1)
        self.assertFalse(api.TALKS.exists())
        s.last -= api.TYPED_SESSION_IDLE_S + 1
        api.Handler.voice.sweep()
        self.assertFalse(s.alive())

    def test_a_process_with_access_taken_away_is_not_ready(self):
        """Bug guarded: a preparation called a process ready that the reply then had to replace, and started cold."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        s = self.warm()
        s.typed = True
        request = {"type": "warm", "talk_id": s.talk_id}
        s.reply(request, lambda ev: None)
        old = s.proc.pid
        self.assertEqual(s.reply(request, lambda ev: None), runner.Warm.ALREADY)
        core._update_tool_settings(self.name, off=["trial"])
        self.assertNotEqual(s.reply(request, lambda ev: None), runner.Warm.ALREADY)
        self.assertNotEqual(s.proc.pid, old)
        self.assertFalse(s.access_changed())

    def test_only_the_first_reply_after_preparation_is_marked_and_only_in_the_log(self):
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        self.assertTrue(self.typed_prepare()["warming"])
        for word in ("hello", "again"):
            chunks = self.reply(word)
            self.assertNotIn('"prepared"', chunks)
        rows = [json.loads(line) for line in (self.sup / api.REPLY_TIMINGS).read_text().splitlines()]
        self.assertEqual([r.get("prepared") for r in rows], [True, None])
        warm, reply, _ = map(json.loads, (self.root / ".tmp/requests.jsonl").read_text().splitlines())
        self.assertEqual(warm["messages"], reply["messages"][:-1])
        for key in ("client", "voice", "tones", "cowork", "talk_id"):
            self.assertEqual(warm.get(key), reply.get(key))

    def test_typed_reply_does_not_join_a_voice_preparation_of_the_same_conversation(self):
        tid = self.handler.conversations.talk_id(self.name, [], "chat-1", "web")
        with mock.patch.object(api, "busy_with", side_effect=[f"api-warm:{tid} since 12:00", None]):
            self.assertIn("warming a voice session", self.reply("hello"))

    def test_a_wake_already_recorded_is_not_spent_on_a_racing_typed_preparation(self):
        from supervisor import autonomy
        with runner.run_lock(self.name, wait=False, kind="api-warm:typed:api-test"), \
                mock.patch.object(autonomy, "record") as record, \
                mock.patch.object(autonomy, "run_agent", side_effect=[runner.Busy(self.name), 0]) as run:
            self.assertEqual(autonomy.wake(self.name), 0)
            record.assert_called_once_with("wake", self.name)
            self.assertEqual([call.kwargs["wait_lock"] for call in run.call_args_list], [False, True])
        with mock.patch.object(autonomy, "record"), \
                mock.patch.object(autonomy, "run_agent", side_effect=[runner.Busy(self.name), 0]) as run:
            autonomy.wake(self.name)                             # it ended meanwhile: the wake was lost (review)
            self.assertEqual([call.kwargs["wait_lock"] for call in run.call_args_list], [False, False])

    def test_a_preparation_never_waits_for_the_local_model(self):
        """Bug guarded (review): it loaded the local model, up to 300 s with the instance held and no way to stop it."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        service = f"http://127.0.0.1:{api.localmodel.PORT}/v1"
        with mock.patch.object(runner, "instance_config", return_value={"LLM_BASE_URL": service}):
            self.assertIn("local model", self.typed_prepare()["why"])
        with mock.patch("supervisor.chatmodel.env", return_value={"LLM_BASE_URL": service}):
            self.assertTrue(api.Handler._on_local_model(self.name, {"model": "example"}))
        with mock.patch.object(runner, "instance_config", return_value={"LLM_BASE_URL": service}), \
                mock.patch("supervisor.chatmodel.env", return_value={"LLM_BASE_URL": "broker"}):
            self.assertFalse(api.Handler._on_local_model(self.name, {"model": "example"}))      # this chat's own model
        self.assertFalse(self.launched)

    def test_a_preparation_is_no_reply_and_does_not_refuse_a_wake(self):
        """Bug guarded (review): a message's wake was refused, and a restart put off, for a reply nobody had asked for."""
        from supervisor import autonomy
        with runner.run_lock(self.name, wait=False, kind=f"{runner.PREPARING_TYPED}api-test"):
            self.assertFalse(runner.reply_running(self.name))
            with mock.patch.object(autonomy.subprocess, "Popen") as start, mock.patch.object(autonomy, "log"), \
                    mock.patch.object(autonomy, "SUP_DIR", self.sup), mock.patch.object(autonomy, "paused", return_value=False):
                self.assertIn("started", autonomy.start_wake(self.name))
            start.assert_called_once()
        with runner.run_lock(self.name, wait=False, kind="api"):
            self.assertTrue(runner.reply_running(self.name))
            with mock.patch.object(autonomy, "paused", return_value=False), self.assertRaises(RuntimeError):
                autonomy.start_wake(self.name)

    def hung_preparation(self) -> threading.Thread:
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        hold = self.root / ".tmp/hold-warm"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        worker = threading.Thread(target=self.typed_prepare, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 10)
        self.assertTrue(wait_for(lambda: (self.root / ".tmp/requests.jsonl").exists(), 3))
        return worker

    def test_a_reply_elsewhere_stops_a_preparation(self):
        """Bug guarded (review): a message in another thread waited for as long as the preparation of this one held on."""
        self.hung_preparation()
        self.handler.wfile = io.BytesIO()
        began = time.monotonic()
        self.handler._chat(self.name, [{"role": "user", "content": "hello"}], True, "SHAFT web UI", "chat-2", "web")
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn("[DONE]", self.handler.wfile.getvalue().decode())

    def test_a_preparation_that_hangs_lets_the_instance_go(self):
        """Bug guarded (review): it held the run lock for a whole cycle's budget, 40 minutes, with nobody waiting."""
        with mock.patch.object(runner, "WARM_PREPARE_MAX_S", 1), mock.patch.object(runner, "journal_note") as note:
            self.hung_preparation().join(15)
            note.assert_not_called()                             # no run of the instance's own was stopped
            self.assertIsNone(runner.busy_with(self.name))
        self.assertTrue(all(s.prepared_at is None for s in api.Handler.voice.sessions.values()))

    def test_a_preparation_that_failed_is_not_marked_as_done(self):
        """Bug guarded (review): the reply after it was measured as prepared."""
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        s = self.warm()
        s.typed = True
        pump = s._pump

        def failing(on_event):
            on_event({"type": "error", "message": "no memory"})
            return pump(on_event)
        with mock.patch.object(s, "_pump", failing):
            s.reply({"type": "warm", "talk_id": s.talk_id}, lambda ev: None)
        self.assertTrue(s.alive())
        self.assertIsNone(s.prepared_at)

    def test_typed_reply_joins_its_hung_preparation_without_spending_a_cycle_or_holding_talk(self):
        from datetime import datetime, timedelta
        from supervisor import autonomy
        self.code["shaft/talk.py"] += runner.TYPED_PREPARE
        hold = self.root / ".tmp/hold-warm"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        worker = threading.Thread(target=self.typed_prepare, daemon=True)
        worker.start()
        self.assertTrue(wait_for(lambda: (self.root / ".tmp/requests.jsonl").exists(), 3))
        self.assertFalse(runner.replying(self.name))
        self.assertFalse(self.handler.holds.ids())
        self.assertTrue(runner.busy_with(self.name).startswith("api-warm:typed:"))
        self.assertEqual(autonomy.decide_wakes(datetime.now(), {}, [self.name], lambda _: timedelta(hours=1),
                                               autonomy._awake_for_cycle), ({}, {}))
        with mock.patch.object(runner, "WARM_PREPARE_GRACE_S", 0):
            self.reply("hello")
        worker.join(3)
        self.assertTrue(any("its preparation is stopped" in line for line in self.logged))
        self.assertEqual(len(self.launched), 1)
        self.assertNotIn("prepared", json.loads((self.sup / api.REPLY_TIMINGS).read_text()))


class VoiceApiSessionTest(WarmFixture, unittest.TestCase):
    """Through the HTTP API: spoken, streamed turns with X-Shaft-Conversation go to the conversation's session."""

    def setUp(self):
        WarmFixture.setUp(self)
        for target, attr, value in ((api, "TALKS", self.sup / "api_talks.json"), (api.core, "SUP_DIR", self.sup)):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        base.ApiTest.setUp(self)
        self.roots = self.tmp / "instances"      # the API's instance_root and runner's agree
        (self.roots / "shaft").mkdir(exist_ok=True)
        self.paused = False
        for target, attr, value in ((api, "instance_root", lambda n: self.roots / n),
                                    (api, "paused", lambda n: self.paused),
                                    (api, "busy_with", runner.busy_with), (api, "log", self.logged.append)):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.enterContext(mock.patch.object(api, "SUP_DIR", self.sup))
        api.Handler.voice = api.VoiceSessions(api.Handler.conversations.is_open)
        self.addCleanup(setattr, api.Handler, "voice", None)
        self.enterContext(mock.patch.object(api.Handler, "holds", api.TalkHolds(lambda: api.Handler.live.running())))

        def close_all():
            for talk_id in list(api.Handler.holds.held):
                api.Handler.holds.end(talk_id)
            for s in list(api.Handler.voice.sessions.values()):
                s.close("test over")
        self.addCleanup(close_all)
        base.fake_run_agent.args = None

    def post(self, path: str, body: dict, cid: str = "chat-1", channel: str = "web"):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {base.KEY}",
                   "Tailscale-User-Login": base.ME, "X-Shaft-Conversation": cid, "X-Shaft-Channel": channel}
        return urllib.request.urlopen(urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                                             headers=headers), timeout=30)

    def turn(self, messages: list[dict], voice=True, cid="chat-1", channel="web", **more) -> list:
        body = {"model": self.name, "stream": True, "messages": messages, **more,
                **({"voice": True} if voice else {})}
        with self.post("/chat/completions", body, cid, channel) as r:
            raw = r.read().decode()
        out = []
        for block in raw.split("\n\n"):
            if block.startswith("data: {"):
                chunk = json.loads(block[6:])
                choice = chunk.pop("choices")[0]
                for k in ("id", "object", "created", "model"):
                    chunk.pop(k)
                out.append([choice["delta"], choice["finish_reason"], chunk])
            elif block.startswith("data: "):
                out.append(block[6:])
        return out

    @staticmethod
    def content(chunks) -> str:
        return "".join(c[0].get("content", "") for c in chunks if isinstance(c, list))

    def session(self) -> runner.Warm:
        (s,) = api.Handler.voice.sessions.values()
        return s

    def prepare(self, messages=()) -> dict:
        with self.post("/chat/warm", {"model": self.name, "messages": list(messages)}) as r:
            return json.load(r)

    def test_preparing_reuses_one_process_and_the_same_system_prompt_for_the_first_turn(self):
        """Bug guarded: starting cold on the first spoken turn, or warming the wrong prompt. Gate flake
        (2026-12-23): the next-turn preparation could already have written its request when this test read the file."""
        system = [{"role": "system", "content": "Open threads"}, {"role": "system", "content": "Main"}]
        self.assertEqual(self.prepare(system), {"warming": True})
        pid = self.session().proc.pid
        self.assertFalse(api.TALKS.exists())
        with mock.patch.object(api, "spawn_recover") as recover:
            api.Handler.conversations.write_up_idle()
            recover.assert_not_called()
        self.assertFalse(runner.is_busy(self.name))
        spoken = self.content(self.turn([*system, {"role": "user", "content": "hello"}]))
        self.assertEqual(spoken, f"pid {pid} turn 2: hello")
        requests = self.root / ".tmp/requests.jsonl"
        self.assertTrue(wait_for(lambda: len(requests.read_text().splitlines()) >= 3, 15))
        warm, turn, again = [json.loads(line) for line in requests.read_text().splitlines()]
        note = api.VOICE_STEP_NOTE + "\n\n" + api.END_TALK_NOTE
        self.assertIn("[end talk]", note)
        self.assertEqual(warm, {"type": "warm", "messages": [*system, {"role": "system", "content": note}],
                                "talk_id": turn["talk_id"], "voice": True, "client": turn["client"], "request": 1})
        self.assertEqual(warm["messages"], [m for m in turn["messages"] if m["role"] == "system"])
        self.assertNotIn("type", turn)
        self.assertEqual(again["type"], "warm")
        self.assertIs(again["again"], True)
        self.assertEqual(again["talk_id"], turn["talk_id"])
        self.assertEqual(len(self.launched), 1)

    def test_an_open_spoken_conversation_pauses_the_cycle_and_prepares_once_it_has(self):
        """Bug guarded (2026-12-19): a preparation that met a cycle was skipped, and an instance that wakes every few
        minutes is nearly always in one: two real turns waited 9 and 14 s for the pause, then for everything that
        should have been ready."""
        got = []
        prewarm = threading.Thread(target=lambda: got.append(self.prepare()), daemon=True)
        with runner.run_lock(self.name, wait=False, kind="live"):
            prewarm.start()
            self.assertTrue(wait_for(lambda: runner.replying(self.name), 3))   # what a cycle pauses for
            self.assertEqual(self.launched, [])
        prewarm.join(5)
        self.assertEqual(got, [{"warming": True}])
        self.assertTrue(runner.replying(self.name))                            # and none starts until Talk is closed
        self.assertFalse(runner.is_busy(self.name))
        with self.post("/chat/warm", {"model": self.name, "messages": [], "over": True}) as r:
            self.assertEqual(json.load(r)["warming"], False)
        self.assertEqual(runner.replying(self.name), [])

    def test_the_cycles_go_on_after_a_silence_or_with_no_hold(self):
        """Bug guarded: Talk left open, or an app that never says it was closed, stops an instance's cycles for good."""
        holds = api.Handler.holds
        with mock.patch.object(api, "TALK_HOLD_S", 1):
            # While prepare() runs (slow under load) the hold counts as in use, as under a reply; once it returns, the
            # hold has to lapse on its own after the silence (gate flake, 2026-12-21/22).
            with mock.patch.object(holds, "running", lambda: set(holds.held)):
                self.prepare()
                self.assertTrue(runner.replying(self.name))
            self.assertTrue(wait_for(lambda: not runner.replying(self.name), 10))
        self.session().close("test")
        with mock.patch.object(api, "TALK_HOLD_S", 0), runner.run_lock(self.name, wait=False, kind="live"):
            self.assertEqual(self.prepare(), {"warming": False, "why": "the instance or voice session is busy"})
            self.assertEqual(runner.replying(self.name), [])

    def test_a_hold_lasts_through_a_long_reply_and_ends_with_a_pause_or_the_conversation(self):
        """Bugs guarded (Codex review): a reply longer than the hold let the cycles back in under the conversation;
        `shaft kill` waited for a conversation nobody was having; a held conversation was written up as idle."""
        holds = api.Handler.holds
        with mock.patch.object(holds, "running", lambda: {"t1"}):
            holds.keep(self.name, "t1", 0.2)
            time.sleep(1.2)
            self.assertTrue(holds.holds("t1"))
            self.paused = True
            self.assertTrue(wait_for(lambda: not holds.holds("t1"), 2))
            holds.keep(self.name, "t1", 60)                     # nor does one begin while it is paused
            self.assertFalse(holds.holds("t1"))
        self.paused = False
        self.prepare()
        self.turn([{"role": "user", "content": "hello"}])
        self.assertTrue(holds.ids())
        with self.post("/chat/end", {"model": self.name}), mock.patch.object(api, "spawn_recover"):
            pass
        self.assertEqual(holds.ids(), set())

    def test_closing_talk_while_it_answers_prepares_nothing_more(self):
        """Bug guarded (Codex review): the end of the answer took the hold again for two minutes after Talk was closed."""
        self.prepare()
        with mock.patch.object(api, "SERVED_WAIT_S", 0):
            talk_id = self.session().talk_id
            api.Handler.holds.end(talk_id)
            self.turn([{"role": "user", "content": "hello"}])
            time.sleep(0.5)
        self.assertEqual(len((self.root / ".tmp/requests.jsonl").read_text().splitlines()), 2)
        self.assertEqual(api.Handler.holds.ids(), set())

    def test_co_work_holds_the_cycles_only_for_a_request_being_said(self):
        """Bug guarded: Co-work listens all day, and its instance would never run a cycle again."""
        def warm(**more):
            with self.post("/chat/warm", {"model": self.name, "messages": [], "cowork": True, **more}) as r:
                return json.load(r)
        warm()
        self.assertEqual(runner.replying(self.name), [])
        warm(text="che impegni ho")
        self.assertTrue(runner.replying(self.name))

    def test_a_spoken_turn_is_a_conversation_aloud_until_it_is_answered(self):
        """Bug guarded (2026-12-23): Co-work let go of the conversation as its request was sent, so the cycle paused and
        settled before the reply instead of going on beside it: 133 s of waiting. The same with no Talk open."""
        for cowork in (True, False):
            with self.subTest(cowork=cowork):
                seen, enter = [], runner.Presence.__enter__

                def entered(reply):
                    out = enter(reply)
                    if reply.reply_of:
                        seen.append(sorted(r.split("-")[0] for r in runner.replying(self.name)))
                    return out
                with mock.patch.object(runner.Presence, "__enter__", entered):
                    self.content(self.turn([{"role": "user", "content": "hello"}], cowork=cowork))
                self.assertIn("api", seen[-1])
                self.assertTrue(all("talking" in now for now in seen), seen)   # never a reply alone
                self.assertTrue(wait_for(lambda: not runner.replying(self.name), 10))
                self.assertEqual(api.Handler.holds.ids(), set())

    def test_a_cycle_goes_on_beside_a_typed_reply_in_the_apps_only(self):
        """Bug guarded: a typed reply waited for the running cycle to pause and settle, up to 273 s (2026-12-30)."""
        for channel, on, knows, beside in (("web", True, True, True), ("web", False, True, False),
                                           ("telegram", True, True, False), ("web", True, False, False)):
            # its code from before it knew (review of #623): none of what keeps two runs apart, until it is updated
            code = b'BESIDE_TYPED = "beside_typed"\n' if knows else b"# older\n"
            (self.root / "shaft").mkdir(exist_ok=True)
            (self.root / "shaft/background.py").write_bytes(code)
            with self.subTest(channel=channel, on=on, knows=knows):
                seen, enter = [], runner.Presence.__enter__

                def entered(reply):
                    out = enter(reply)
                    if reply.reply_of:
                        seen.append({r.split("-")[0] for r in runner.replying(self.name)})
                    return out
                with mock.patch.object(runner.Presence, "__enter__", entered), \
                        mock.patch("supervisor.baseline.approved_file", return_value=code), \
                        mock.patch.object(api, "CYCLES_BESIDE_TYPED", on):
                    self.content(self.turn([{"role": "user", "content": "hello"}], voice=False, channel=channel))
                self.assertIn("api", seen[-1])
                self.assertTrue(all(("talking" in now) is beside for now in seen), seen)   # never a reply alone first
                self.assertTrue(wait_for(lambda: not runner.replying(self.name), 10))   # the cycle takes over again
                self.assertEqual(api.Handler.holds.ids(), set())

    def test_a_reply_that_never_starts_leaves_nothing_registered(self):
        """Bug guarded (review): when tidying up failed too, its registrations stayed and the next cycle ran beside nobody."""
        with mock.patch.object(api.Handler.reply_queue, "join", side_effect=RuntimeError("no queue")) as join, \
                mock.patch.object(api.Live, "_drop", side_effect=[None, PermissionError("not removed")]) as drop, \
                mock.patch.object(api, "CYCLES_BESIDE_TYPED", True), \
                mock.patch("sys.stderr", new_callable=io.StringIO), self.assertRaises((OSError, http.client.HTTPException)):
            self.turn([{"role": "user", "content": "hello"}], voice=False)
        join.assert_called_once()
        self.assertEqual(drop.call_count, 2)                     # as the talk begins, and tidying up
        self.assertTrue(wait_for(lambda: not runner.replying(self.name), 5))
        self.assertFalse(runner._replies_here.get(self.name))

    def test_the_next_turn_is_prepared_while_the_answer_is_heard(self):
        """Bug guarded: what an answer changed in the prompt was read only after the operator had spoken again."""
        self.prepare()
        self.content(self.turn([{"role": "user", "content": "hello"}]))
        requests = self.root / ".tmp/requests.jsonl"
        rows = lambda: [json.loads(line) for line in requests.read_text().splitlines()]
        self.assertTrue(wait_for(lambda: len(rows()) == 3, 5), rows())
        again = rows()[-1]
        self.assertEqual((again["type"], again["again"]), ("warm", True))
        self.assertEqual([m["role"] for m in again["messages"] if m["role"] != "system"], ["user", "assistant"])
        self.assertIn("hello", again["messages"][-1]["content"])
        self.assertNotIn("answer", again)

    def test_the_next_turn_is_prepared_with_the_answer_kept_not_the_attempt_thrown_away(self):
        """Bug guarded: after a call cut off and asked again, the prepared history held both attempts, so the next
        turn did not match it (Codex review, 2026-12-22)."""
        (self.root / ".tmp").mkdir(exist_ok=True)
        (self.root / ".tmp/script.json").write_text(json.dumps([
            {"type": "content", "text": "Almost"}, {"type": "retry", "old": 1, "new": 2},
            {"type": "content", "text": "Finished."},
            {"type": "turn_end", "steps": 1, "ended_by": "answer"}]))
        self.prepare()
        self.turn([{"role": "user", "content": "hello"}])
        requests = self.root / ".tmp/requests.jsonl"
        rows = lambda: [json.loads(line) for line in requests.read_text().splitlines()]
        self.assertTrue(wait_for(lambda: len(rows()) == 3, 5), rows())
        self.assertEqual(rows()[-1]["messages"][-1], {"role": "assistant", "content": "Finished."})

    def test_preparing_skips_paused_instances_and_disabled_sessions(self):
        """Bug guarded: opening voice mode starts a process even when warm sessions are unavailable."""
        self.paused = True
        self.assertEqual(self.prepare(), {"warming": False, "why": "the instance is paused"})
        self.paused = False
        with mock.patch.object(api, "VOICE_SESSION_IDLE_S", 0):
            self.assertEqual(self.prepare(), {"warming": False, "why": "warm sessions are off"})
        self.assertEqual(api.Handler.voice.sessions, {})
        self.assertEqual(self.launched, [])

    def test_preparing_twice_does_not_send_another_request_and_the_idle_sweep_still_ends_it(self):
        """Bug guarded: opening voice again rebuilds the prompt, or an unused warm process never expires."""
        self.assertEqual(self.prepare(), {"warming": True})
        self.assertEqual(self.prepare(), {"warming": False, "why": "the voice session is already running"})
        self.assertEqual(len((self.root / ".tmp/requests.jsonl").read_text().splitlines()), 1)
        with mock.patch.object(api, "VOICE_SESSION_IDLE_S", 0):
            api.Handler.voice.sweep()
        self.assertEqual(api.Handler.voice.sessions, {})
        self.assertFalse(api.TALKS.exists())

    def test_a_reply_stops_a_preparation_that_hangs(self):
        """Bug guarded (Codex review): a preparation stuck on the embedding service (120 s a call) held the very reply it
        was made for."""
        hold = self.root / ".tmp/hold-warm"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        requests = self.root / ".tmp/requests.jsonl"
        prewarm = threading.Thread(target=self.prepare, daemon=True)
        with mock.patch.object(runner, "WARM_PREPARE_GRACE_S", 0.2):
            prewarm.start()
            self.assertTrue(wait_for(lambda: requests.exists() and requests.stat().st_size, 3))
            began = time.monotonic()
            self.content(self.turn([{"role": "user", "content": "hello"}]))
        self.assertLess(time.monotonic() - began, 10)
        self.assertTrue(any("its preparation is stopped" in line for line in self.logged))
        self.assertEqual(len(self.launched), 1)                # interrupted, not ended
        prewarm.join(3)

    def test_words_being_said_prepare_a_running_session_again(self):
        """Bug guarded: a session already up ignored the words being said, so the reply searched memory for them only
        after the operator had finished."""
        self.assertEqual(self.prepare(), {"warming": True})
        with self.post("/chat/warm", {"model": self.name, "messages": [], "text": "che impegni ho"}) as r:
            self.assertEqual(json.load(r), {"warming": True})
        rows = [json.loads(line) for line in (self.root / ".tmp/requests.jsonl").read_text().splitlines()]
        self.assertEqual([row.get("text") for row in rows], [None, "che impegni ho"])
        self.assertEqual(len(self.launched), 1)

    def test_a_spoken_turn_arriving_during_preparation_uses_the_same_process(self):
        """Bug guarded: the queued reply and warm-up deadlock, or the reply starts another process."""
        hold = self.root / ".tmp/hold-warm"
        hold.touch()
        requests = self.root / ".tmp/requests.jsonl"
        prepared, turns = [], []
        prewarm = threading.Thread(target=lambda: prepared.append(self.prepare()), daemon=True)
        spoken = threading.Thread(target=lambda: turns.append(self.turn([{"role": "user", "content": "hello"}])),
                                  daemon=True)
        prewarm.start()
        try:
            self.assertTrue(wait_for(lambda: requests.exists() and requests.stat().st_size, 3))
            pid = self.session().proc.pid
            with core.restart_barrier(wait_s=1):     # bug (review, 2026-12-10): a deploy gave up on a warm-up after 10 s
                pass
            spoken.start()
            self.assertTrue(wait_for(lambda: self.session().talk_id in api.Handler.live.running(), 1))
            self.assertEqual(self.prepare(), {"warming": False, "why": "the conversation has a reply running or queued"})
        finally:
            hold.unlink()
        prewarm.join(3)
        spoken.join(3)
        self.assertEqual(prepared, [{"warming": True}])
        self.assertEqual(self.content(turns[0]), f"pid {pid} turn 2: hello")
        self.assertNotIn("another conversation", str(turns))
        self.assertEqual(len(self.launched), 1)

    def test_an_old_agents_warm_error_is_logged_and_the_spoken_turn_still_works(self):
        """Bug guarded: an old agent's no-user error reaches the chat or poisons the next request."""
        (self.root / ".tmp/legacy-agent").touch()
        self.assertEqual(self.prepare(), {"warming": False, "why": "the agent rejected the warm-up"})
        self.assertIn(f"{self.name}: voice session not warmed (the agent rejected the warm-up)", self.logged)
        pid = self.session().proc.pid
        spoken = self.turn([{"role": "user", "content": "hello"}])
        self.assertEqual(self.content(spoken), f"pid {pid} turn 2: hello")
        self.assertNotIn("no user message", str(spoken))

    def test_two_spoken_turns_of_a_conversation_are_answered_by_one_process(self):
        """Bug guarded (M0): each spoken turn a fresh process, memory read and Codex session — 6 s a turn."""
        first = self.content(self.turn([{"role": "user", "content": "hello"}]))
        pid = self.session().proc.pid
        self.assertEqual(first, f"pid {pid} turn 1: hello")
        second = self.content(self.turn([{"role": "user", "content": "hello"}, {"role": "assistant", "content": first},
                                         {"role": "user", "content": "and the weather?"}]))
        self.assertEqual(second, f"pid {pid} turn 2: and the weather?")
        self.assertEqual(len(self.launched), 1)
        self.assertIsNone(base.fake_run_agent.args)              # nothing ran cold
        # The answer can reach the client a moment before the server leaves the reply (gate, under load, 2026-12-22).
        self.assertTrue(wait_for(lambda: not runner.is_busy(self.name) and runner.replying(self.name) == [], 15))

    def test_a_warm_voice_stream_is_the_one_a_cold_voice_turn_writes(self):
        """Bug guarded: the warm path dropping or reordering what L2's voice stream promises (drafts, step ends,
        content, the typed chunks around them)."""
        (self.root / ".tmp" / "script.json").write_text(json.dumps(voice_api.WEATHER))
        got = self.turn([{"role": "user", "content": "weather in Rome?"}])
        self.assertEqual(voice_api.untimed(got), voice_api.VOICE)
        self.assertEqual(len(self.launched), 1)

    def test_typed_and_spoken_replies_keep_separate_processes_and_the_same_stream(self):
        self.turn([{"role": "user", "content": "hello"}])
        voice = self.session()
        script = self.root / ".tmp/script.json"
        script.write_text(json.dumps(voice_api.WEATHER))
        typed = self.turn([{"role": "user", "content": "weather in Rome?"}], voice=False)
        script.unlink()
        self.assertEqual(voice_api.untimed(typed), voice_api.TYPED_LIVE)
        writing = api.Handler.voice.typed(self.name, voice.talk_id)
        self.assertIs(writing.broker.live_voice, False)
        self.assertEqual(set(runner.warm_pids(self.name).values()), {voice.proc.pid, writing.proc.pid})
        self.assertIsNone(base.fake_run_agent.args)
        self.assertTrue(wait_for(lambda: not runner.replying(self.name)))
        with runner.run_lock(self.name, wait=False, kind="live"):
            self.assertTrue(writing.alive())
        writing.broker.new_reply.reset_mock()
        self.assertEqual(self.content(self.turn([{"role": "user", "content": "again"}], voice=False)),
                         f"pid {writing.proc.pid} turn 2: again")
        writing.broker.new_reply.assert_called_once_with(retry_plan=True, after_hang=True)
        self.assertEqual(self.content(self.turn([{"role": "user", "content": "back to voice"}])),
                         f"pid {voice.proc.pid} turn 2: back to voice")
        rows = [json.loads(line) for line in (self.sup / api.REPLY_TIMINGS).read_text().splitlines()]
        self.assertEqual([r.get("process") for r in rows], [None, "started", "warm", None])
        self.assertIn("written_s", rows[2])
        pids = {voice.proc.pid, writing.proc.pid}
        self.assertEqual(set(runner.end_warm(self.name)), pids)

    def test_typed_off_busy_and_idle(self):
        messages = [{"role": "user", "content": "hi"}]
        with mock.patch.object(api, "TYPED_SESSION_IDLE_S", 0):
            self.turn(messages, voice=False)
        self.assertEqual(base.fake_run_agent.args, ["answer"])
        self.assertFalse(api.Handler.voice.sessions)
        self.turn(messages, voice=False)
        s = self.session()
        with s.lock, mock.patch.object(api, "run_agent", wraps=base.fake_run_agent) as cold:
            self.turn(messages, voice=False, cid="other")
            cold.assert_called_once()
        s.last -= api.TYPED_SESSION_IDLE_S + 1
        api.Handler.voice.sweep()
        self.assertFalse(s.alive())

    def test_a_typed_process_waits_five_minutes_and_asks_nothing_meanwhile(self):
        """Bug guarded: at 90 s most next messages of a conversation found the process gone and started cold."""
        messages = [{"role": "user", "content": "hi"}]
        self.turn(messages, voice=False)
        s = self.session()
        asked = (self.root / ".tmp/requests.jsonl").read_text()
        self.enterContext(mock.patch.object(api, "memory_short", return_value=False))
        s.last -= 290
        api.Handler.voice.sweep()
        self.assertTrue(s.alive())
        self.assertEqual((self.root / ".tmp/requests.jsonl").read_text(), asked)
        self.assertEqual(self.content(self.turn([{"role": "user", "content": "again"}], voice=False)),
                         f"pid {s.proc.pid} turn 2: again")
        s.last -= 301
        api.Handler.voice.sweep()
        self.assertFalse(s.alive())

    def test_a_typed_process_goes_at_90_seconds_when_memory_is_short_or_another_was_used_since(self):
        """Five minutes of a gigabyte each are for a Mac with memory to spare, and for one process."""
        self.turn([{"role": "user", "content": "hi"}], voice=False)
        sessions, s = api.Handler.voice, self.session()
        names = {self.name}
        with mock.patch.object(api, "memory_short", return_value=True) as short:
            s.last -= 85
            self.assertIsNone(sessions.why_end(s, names))
            short.assert_not_called()
            s.last -= 10
            self.assertIn("90s", sessions.why_end(s, names))
        other = mock.Mock(typed=True, closed=False, last=s.last + 1)
        with mock.patch.object(api, "memory_short", return_value=False):
            self.assertIsNone(sessions.why_end(s, names))
            with mock.patch.dict(sessions.sessions, {("other", True): other}):
                self.assertIn("90s", sessions.why_end(s, names))
                other.last = s.last - 1                        # used before this one: that one goes
                self.assertIsNone(sessions.why_end(s, names))
                other.last, other.typed = s.last + 1, False     # a spoken conversation's has its own time
                self.assertIsNone(sessions.why_end(s, names))

    def test_the_system_says_whether_memory_is_short(self):
        for level, short in ((1, False), (2, True), (4, True)):
            def sysctl(name, out, *_, level=level):
                out._obj.value = level
                return 0
            with self.subTest(level=level), mock.patch.object(api.ctypes, "CDLL") as lib:
                lib.return_value.sysctlbyname = sysctl
                self.assertIs(api.memory_short(), short)
        with mock.patch.object(api.ctypes, "CDLL") as lib:
            lib.return_value.sysctlbyname = lambda *_: -1        # not said
            self.assertFalse(api.memory_short())

    def test_the_room_this_mac_has_is_what_it_can_hand_out_without_swapping(self):
        said = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free:            100000.\n"
                "Pages active:         9000000.\nPages inactive:       8000000.\nPages speculative:     20000.\n"
                "Pages purgeable:        30000.\nFile-backed pages:    150000.\nAnonymous pages:     7000000.\n")
        with mock.patch.object(api.subprocess, "run") as run, mock.patch.object(api, "memory_short", return_value=False) as short:
            run.return_value.stdout = said
            self.assertAlmostEqual(api.room_gb(), 280000 * 16384 / 1e9)
            self.assertTrue(api.has_room(4))
            self.assertFalse(api.has_room(5))
            short.return_value = True
            self.assertFalse(api.has_room(4))
            short.return_value = False
            run.return_value.stdout = "something else"
            self.assertIsNone(api.room_gb())
            self.assertFalse(api.has_room(0))                    # not said: nothing nobody asked for is started

    def test_stop_while_a_typed_reply_is_launched_never_asks_it(self):
        """Bug guarded: Stop pressed before the agent's process existed had nothing to signal, and the agent then
        read the message and did the work."""
        launching, gone, over, asked = threading.Event(), threading.Event(), threading.Event(), []

        def left(handler):
            if launching.is_set():
                gone.set()
            return gone.is_set()

        def launch(name, kind, args, interactive, driver, **kw):
            launching.set()
            gone.wait(5)
            time.sleep(0.3)                      # the handler has set `cancelled` by now
            proc = base.FakeProc()
            proc.pid = 4242
            driver(proc)
            asked.append(proc.stdin.kept)
            over.set()
            return 130

        with mock.patch.object(api, "TYPED_SESSION_IDLE_S", 0), mock.patch.object(api, "run_agent", launch), \
                mock.patch.object(api.Handler, "_client_gone", left), mock.patch.object(api.os, "killpg") as kill:
            with contextlib.suppress(OSError, http.client.HTTPException, ValueError, IndexError):
                self.turn([{"role": "user", "content": "hi"}], voice=False)
            self.assertTrue(over.wait(10))
        self.assertEqual(asked, [""])
        kill.assert_called_once_with(4242, signal.SIGINT)

    def test_typed_reply_restarts_after_changes_and_pause(self):
        messages = [{"role": "user", "content": "hi"}]
        self.turn(messages, voice=False)
        s = self.session()
        self.code["shaft/talk.py"] += b" changed"
        self.turn(messages, voice=False)
        (self.root / "config.env").write_text("LLM_MODEL=other")
        self.turn(messages, voice=False)
        self.assertEqual(s.started, 3)
        self.paused = True
        api.Handler.voice.sweep()
        self.assertFalse(s.alive())
        self.turn(messages, voice=False)
        self.assertEqual(base.fake_run_agent.args, ["answer"])

    def test_only_death_before_acceptance_runs_once_cold(self):
        for when in ("after", "before"):
            marker = self.root / ".tmp" / when
            marker.touch()
            with mock.patch.object(api, "run_agent", wraps=base.fake_run_agent) as cold:
                chunks = self.turn([{"role": "user", "content": "hi"}], voice=False, cid=when)
            marker.unlink()
            self.assertEqual(cold.call_count, int(when == "before"))
            if when == "after":
                self.assertIn("exit 8", self.content(chunks))

    def test_ending_the_conversation_ends_its_session(self):
        """Bug guarded: /v1/chat/end writing the conversation up while its warm process stayed up."""
        self.turn([{"role": "user", "content": "hello"}])
        pid = self.session().proc.pid
        self.turn([{"role": "user", "content": "typed"}], voice=False)
        typed = next(s.proc.pid for s in api.Handler.voice.sessions.values() if s.typed)
        with mock.patch.object(api, "spawn_recover"):
            with self.post("/chat/end", {"model": self.name, "messages": []}) as r:
                self.assertEqual(r.status, 202)
        self.assertFalse(alive(pid))
        self.assertFalse(alive(typed))
        self.assertEqual(api.Handler.voice.sessions, {})

    def test_a_quiet_session_ends_after_its_idle_time(self):
        """Bug guarded: a voice session kept up for ever after the operator stopped talking (a process, a broker and
        a Codex session per forgotten conversation)."""
        self.turn([{"role": "user", "content": "hello"}])
        s = self.session()
        pid = s.proc.pid
        api.Handler.voice.sweep()
        self.assertTrue(alive(pid))                              # 300 s: not yet
        with mock.patch.object(api, "VOICE_SESSION_IDLE_S", 0.2):
            time.sleep(0.3)
            api.Handler.voice.sweep()
        self.assertFalse(alive(pid))
        self.assertTrue(s.closed)
        self.assertEqual(api.Handler.voice.sessions, {})

    def test_a_paused_instance_keeps_no_warm_process_and_answers_cold(self):
        """Bug guarded: a pause (and a kill, which pauses first) leaving the voice session's process up between turns,
        or a paused instance still given a warm process."""
        self.turn([{"role": "user", "content": "hello"}])
        pid = self.session().proc.pid
        self.paused = True
        api.Handler.voice.sweep()
        self.assertFalse(alive(pid))
        self.assertEqual(api.Handler.voice.sessions, {})
        with mock.patch.object(base, "EVENTS", voice_api.WEATHER):
            got = self.turn([{"role": "user", "content": "still there?"}])
        self.assertEqual(voice_api.untimed(got), voice_api.VOICE)                   # a spoken turn, answered in its own process
        self.assertEqual(base.fake_run_agent.args, ["answer"])
        self.assertEqual(api.Handler.voice.sessions, {})

    def test_a_killed_agent_ends_its_session_and_the_next_turn_starts_again(self):
        """Bug guarded: a voice session whose agent `shaft kill` stopped (it signals the instance's processes) left
        registered with a dead process, or the next turn failing on it.
        Wait for cleanup because a busy session is left for the next sweep (flaked under load 2026-12-15)."""
        self.turn([{"role": "user", "content": "hello"}])
        pid = self.session().proc.pid
        os.killpg(pid, signal.SIGTERM)
        self.assertTrue(wait_for(lambda: runner.warm_pids(self.name) == {}))

        def swept():
            api.Handler.voice.sweep()
            return api.Handler.voice.sessions == {}

        self.assertTrue(wait_for(swept))
        self.assertIn("turn 1: again", self.content(self.turn([{"role": "user", "content": "again"}])))

    def test_the_sweeper_neither_sleeps_on_time_sleep_nor_outlives_its_sessions(self):
        """Bug guarded (found by the full suite): the sweeper looped on time.sleep for ever once started, so a later
        test's patched time.sleep (the scheduler's loop, test_wake_gate) ran out under it — in the API it would be a
        thread for life after the last voice session."""
        self.turn([{"role": "user", "content": "hello"}])
        voice = api.Handler.voice
        with mock.patch("time.sleep") as slept:
            self.assertTrue(wait_for(lambda: voice.sweeper is not None and voice.sweeper.is_alive(), 2))
            threading.Event().wait(voice.SWEEP_S * 1.5)
            self.assertEqual(slept.call_count, 0)
        voice.end(self.session().talk_id, "test")
        self.assertTrue(wait_for(lambda: voice.sweeper is None, 5))

    def test_a_message_sent_during_a_warm_turn_reaches_it(self):
        """Bug guarded: interjections lost on the warm path (the request's Live entry never started, or its held
        messages written after the running agent had already looked)."""
        out = []
        t = threading.Thread(target=lambda: out.append(self.turn([{"role": "user", "content": "listen"}])))
        t.start()
        self.assertTrue(wait_for(lambda: (self.root / ".tmp" / "working").exists()))
        body = {"model": self.name, "voice": True, "messages": [{"role": "user", "content": "listen"},
                                                                {"role": "user", "content": "and Milan"}]}
        with self.post("/chat/interject", body) as r:
            self.assertEqual(r.status, 202)
        t.join(30)
        notes = "".join(c[0].get("reasoning_content", "") for c in out[0] if isinstance(c, list))
        self.assertIn("read your new message: and Milan", notes)
        self.assertEqual(out[0][-2][2]["interjections_heard"], 1)

    def test_a_client_that_leaves_mid_turn_stops_the_reply_not_the_process(self):
        """Bug guarded: Stop during a warm turn ending the whole session (the next turn cold), or not stopping the
        reply (the instance held until it finished for nobody)."""
        self.turn([{"role": "user", "content": "hello"}])
        pid = self.session().proc.pid
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        conn.request("POST", "/v1/chat/completions", json.dumps(
            {"model": self.name, "stream": True, "voice": True, "messages": [{"role": "user", "content": "slow"}]}),
            {"Authorization": f"Bearer {base.KEY}", "Tailscale-User-Login": base.ME,
             "Content-Type": "application/json", "X-Shaft-Conversation": "chat-1"})
        resp = conn.getresponse()
        self.assertTrue(wait_for(lambda: (self.root / ".tmp" / "working").exists()))
        resp.close()
        conn.close()                                             # Stop
        self.assertTrue(wait_for(lambda: not runner.is_busy(self.name) and not api.Handler.live.replies, 15))
        self.assertTrue(alive(pid))
        (self.root / ".tmp" / "working").unlink()
        self.assertEqual(self.content(self.turn([{"role": "user", "content": "next"}])), f"pid {pid} turn 3: next")


class StoppedWarmTurnTest(unittest.TestCase):
    def test_a_stopped_reply_is_kept_in_the_session_as_the_operator_heard_it(self):
        """Bug guarded: the kept session was told that "I will look again" was the answer."""
        for ended_by, words in (("answer", "It is sunny."), ("repeating", None), ("steps", None)):
            def reply(request, on_event, on_start, cancelled):
                for ev in ({"type": "content", "text": "It is sunny."}, {"type": "turn_end", "steps": 2, "ended_by": ended_by}):
                    on_event(ev)
            session, request = mock.Mock(reply=reply, model=None), {"voice": True, "messages": []}
            with self.subTest(ended_by), mock.patch.object(api.Handler, "voice", mock.Mock(get=lambda *_a, **_k: session)):
                api.Handler._warm_turn(mock.Mock(), "wisp", "t-1", request, {}, queue.Queue(), threading.Event(), threading.Event(),
                                       [], threading.Event())
                self.assertEqual(request["answer"], words or api.no_answer({"ended_by": ended_by}))

    def test_words_before_a_skipped_call_are_not_kept_with_the_answer(self):
        """Bug guarded: a repeated call starts no tool, so the session kept "Looking again.Done."."""
        def reply(request, on_event, on_start, cancelled):
            for ev in ({"type": "content", "text": "Looking again."}, {"type": "usage"}, {"type": "status", "phase": "model"},
                       {"type": "content", "text": "Do"}, {"type": "content", "text": "ne."}, {"type": "usage"},
                       {"type": "turn_end", "steps": 2, "ended_by": "answer"}):
                on_event(ev)
        session, request = mock.Mock(reply=reply, model=None), {"voice": True, "messages": []}
        with mock.patch.object(api.Handler, "voice", mock.Mock(get=lambda *_a, **_k: session)):
            api.Handler._warm_turn(mock.Mock(), "wisp", "t-1", request, {}, queue.Queue(), threading.Event(), threading.Event(),
                                   [], threading.Event())
        self.assertEqual(request["answer"], "Done.")


class DeleteAndUpdateTest(WarmFixture, unittest.TestCase):
    def test_delete_ends_a_quiet_voice_session_instead_of_refusing(self):
        """Bug guarded: `shaft delete` refused as busy ("1 process(es) in its folder") by a voice session merely
        waiting for the operator's next sentence."""
        from supervisor import delete
        s = self.warm()
        self.ask(s, "hello")
        pid = s.proc.pid

        class Past(Exception):
            pass
        found = mock.Mock()
        found.anything.return_value = True
        with mock.patch.multiple(delete, find=mock.Mock(return_value=found), _find=mock.Mock(return_value=found)), \
                mock.patch.object(kill, "running", lambda n: ["1 process(es) in its folder"] if alive(pid) else []), \
                mock.patch.object(delete, "set_paused", side_effect=Past):
            with self.assertRaises(Past):                       # past the busy check: not refused
                delete.delete(self.name, say=lambda *_: None)
        self.assertFalse(alive(pid))


class UpdateEndsWarmTest(unittest.TestCase):
    def test_update_ends_both_quiet_sessions(self):
        """Bug guarded: `shaft update` merging new code while a voice session's process kept running the old code
        between turns (it holds no lock, so the update did not wait for it)."""
        from supervisor.tests.test_commit import UpdateCase
        case = UpdateCase("template_change")
        case.setUp()
        self.addCleanup(case.doCleanups)
        sup = case.project / ".supervisor"
        p = mock.patch.object(runner, "SUP_DIR", sup)
        p.start()
        self.addCleanup(p.stop)
        agents = []
        for stem in ("api-t1", "api-t1-typed"):
            agent = subprocess.Popen([sys.executable, "-c", WATCH_PARENT + "time.sleep(60)"], start_new_session=True)
            self.addCleanup(agent.kill)
            agents.append(agent)
            threading.Thread(target=agent.wait, daemon=True).start()   # its keeper reaps it, as Warm._read does
            self.enterContext(runner.Presence("x", stem, str(agent.pid), folder="warm"))
        case.update()                                       # already up to date: nothing to end
        self.assertTrue(all(agent.poll() is None for agent in agents))
        case.template_change("template: voice tweak")
        code, out = case.update()
        self.assertEqual(code, 0, out)
        for agent in agents:
            agent.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()

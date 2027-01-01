"""A conversation pauses the instance's autonomous run at once (the operator, 2026-10-13: "when I start a chat, its
background cycle should be immediately paused"), and the run resumes when the conversation ends."""
from __future__ import annotations

import json
import os
import signal
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

TEMPLATE = Path(__file__).resolve().parents[2] / "template"
sys.path.insert(0, str(TEMPLATE))


class SlowModel:
    """Answers its first request only after `delay` seconds (or not at all if the client hangs up)."""

    def __init__(self, delay: float):
        self.requests, self.cut_off = [], []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                fake.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if len(fake.requests) == 1:
                    time.sleep(delay)
                body = json.dumps({"choices": [{"message": {"content": "done"}, "finish_reason": "stop"}],
                                   "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    fake.cut_off.append(True)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class AgentSideTest(unittest.TestCase):
    def test_a_model_call_is_cut_off_and_the_step_redone_after_the_pause(self):
        from shaft import agent, pausing
        from shaft.llm import Client
        from shaft.tools import Toolbox
        model = SlowModel(delay=8)
        self.addCleanup(model.close)
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".tmp").mkdir()
        old = signal.getsignal(signal.SIGUSR1)
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        self.addCleanup(
            pausing._state.update, {"installed": False, "requested": False, "in_call": False, "cycle": False}
        )
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}):
            pausing.install()

            def supervisor():
                time.sleep(1)                                   # the cycle is waiting on the model
                pid = os.getpid()
                (root / ".tmp" / f"pause-{pid}").write_text("now")
                os.kill(pid, signal.SIGUSR1)
                for _ in range(50):
                    if (root / ".tmp" / f"paused-{pid}").exists():   # it acknowledged: the conversation happens
                        break
                    time.sleep(0.1)
                seen["acked"] = (root / ".tmp" / f"paused-{pid}").exists()
                time.sleep(1)
                (root / ".tmp" / f"pause-{pid}").unlink()           # the conversation ended
            seen = {}
            t = threading.Thread(target=supervisor)
            t.start()
            started = time.monotonic()
            out = agent.run(Client(model.url, "m", "", 30, root / "u.jsonl"), [{"role": "user", "content": "go"}],
                            Toolbox(root), max_tokens=10, purpose="test", max_steps=3)
            t.join()
        self.assertTrue(seen["acked"])
        self.assertEqual(out.ended_by, "answer")
        self.assertEqual(out.steps, 1)                              # the cut-off step does not count
        self.assertEqual(len(model.requests), 2)                    # cut off, then redone
        self.assertLess(time.monotonic() - started, 7)              # not after the slow reply's 8 s

    def test_the_deadline_moves_by_the_paused_time(self):
        from shaft import agent
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".tmp").mkdir()
        (root / ".tmp" / f"deadline-{os.getpid()}").write_text(f"{time.time() + 3600:.0f}")
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root), "SHAFT_DEADLINE": f"{time.time() + 60:.0f}"}):
            self.assertGreater(agent.time_left(), 3000)


FAKE_CYCLE = r"""
import os, signal, sys, time
from pathlib import Path
tmp = Path(".tmp"); tmp.mkdir(exist_ok=True)
me = os.getpid()
paused = {"now": False}
signal.signal(signal.SIGUSR1, lambda *a: paused.update(now=True))
(tmp / f"pausable-{me}").write_text(str(me))
end = time.time() + 6
while time.time() < end:
    if paused["now"]:
        (tmp / f"paused-{me}").write_text("1")
        while (tmp / f"pause-{me}").exists():
            time.sleep(0.2)
        (tmp / f"paused-{me}").unlink()
        paused["now"] = False
        end += 1
    time.sleep(0.1)
"""


class SupervisorSideTest(unittest.TestCase):
    def test_a_reply_takes_the_instance_from_a_running_cycle_and_gives_it_back(self):
        from supervisor import gate, runner
        project = Path(tempfile.mkdtemp(prefix="shaft-proj-")).resolve()
        self.addCleanup(shutil.rmtree, project, True)
        sup, root = project / ".supervisor", project / "instances" / "shaft"
        root.mkdir(parents=True)
        settles, deferred = [], []
        (root / "config.env").write_text('LLM_BASE_URL="broker"\n')
        broker = mock.Mock(handoffs=[], **{"end_calls.return_value": []}, config_writes=[], counts={}, begun=True)   # at work: paused, never started over
        cmd = [sys.executable, "-c", FAKE_CYCLE]
        env = {"SHAFT_DEADLINE": f"{time.time() + 600:.0f}"}
        result, during = {}, {}
        with mock.patch.object(runner, "SUP_DIR", sup), mock.patch.object(runner, "API_TALKS", sup / "api.json"), \
             mock.patch.object(runner, "_launch", return_value=(broker, cmd, env)), \
             mock.patch.object(runner, "_snapshot", side_effect=lambda r, *a: {"t": time.monotonic()}), \
             mock.patch.object(runner, "_reconcile"), mock.patch.object(runner, "_record_cycle"), \
             mock.patch.object(runner, "_settle", side_effect=lambda *a, **k: deferred.append(gate._DEFER_SHARED.get())
                               or settles.append(a[3]) or True), \
             mock.patch.object(runner, "commit_state", return_value=True), \
             mock.patch.object(runner, "log"), mock.patch.object(runner, "instance_root", return_value=root), \
             mock.patch.object(runner, "PROJECT", Path(__file__).resolve().parents[2]), \
             mock.patch("supervisor.metrics.after_cycle"):                   # the judge is not part of this
            t = threading.Thread(target=lambda: result.update(code=runner.run_agent("shaft", "live", ["live"], False)))
            t.start()
            time.sleep(1)
            self.assertTrue(runner.is_busy("shaft"))
            with runner.Presence("shaft", "chat1"):              # the operator opens `shaft talk` and types nothing yet
                time.sleep(2.5)
                during["open_only"] = runner.is_busy("shaft")    # an idle open conversation does not pause it
                with runner.Reply("shaft", "talk"):              # he sends a message: a reply wants the instance
                    for _ in range(40):
                        if not runner.is_busy("shaft"):
                            break
                        time.sleep(0.25)
                    during["free"] = not runner.is_busy("shaft")     # the reply can have the instance
                    during["settled"] = len(settles)
                    runner._clean_tmp(root)                           # the conversation's write-up starts meanwhile
                    time.sleep(1)
                    during["still_paused"] = bool(list((root / ".tmp").glob("pause-*")))
                t.join(timeout=30)                               # reply done: it resumes with the talk still open
                during["finished_while_open"] = not t.is_alive()
            t.join(timeout=30)
        self.assertTrue(during["open_only"])                      # the operator, 2026-10-13: "pause only while replying"
        self.assertTrue(during["free"])
        self.assertTrue(during["finished_while_open"])
        # Regression (2026-10-13): another run's start-up cleanup deleted the paused cycle's pause file and resumed
        # it while the conversation still had the instance.
        self.assertTrue(during["still_paused"])
        self.assertEqual(during["settled"], 1)                    # the cycle's work so far was checked first
        self.assertEqual(result.get("code"), 0)                   # then it resumed and finished
        self.assertEqual(len(settles), 2)                         # and its own work after the pause was checked
        self.assertIsNot(settles[0], settles[1])                  # from a fresh baseline: the chat's work is not its
        # Regression (2026-12-15): the settle before the reply ran 641 s of shared supervisor tests while the operator
        # waited. Only that settle defers them (the change is held on the code, gate.SharedDeferred); the cycle's own
        # settle at its end gates as always.
        self.assertEqual(deferred, [True, False])
        self.assertEqual(list((root / ".tmp").glob("pause-*")), [])


PREPARING_CYCLE = r"""
import json, os, signal, sys, time
from pathlib import Path
tmp = Path(".tmp"); tmp.mkdir(exist_ok=True)
signal.signal(signal.SIGUSR1, lambda *a: None)         # as pausing.py outside a model call: noted, never acknowledged
(tmp / f"pausable-{os.getpid()}").write_text("1")
with open("starts.jsonl", "a") as f:
    f.write("started\n")
if len(open("starts.jsonl").readlines()) == 1:
    time.sleep(60)                                     # reading its memory on a busy Mac
"""


class StillPreparingTest(unittest.TestCase):
    """Bug, 2026-12-10: a question to an instance waited 902 s. Its cycle had started 3 minutes before and was still
    preparing its first prompt (15 minutes on an overloaded Mac): an agent acknowledges a pause only between steps, so
    the pause was given up after 300 s and the reply waited for the whole cycle."""

    def run_with_a_reply(self, pause: bool = False) -> dict:
        from supervisor import runner
        project = Path(tempfile.mkdtemp(prefix="shaft-proj-")).resolve()
        self.addCleanup(shutil.rmtree, project, True)
        sup, root = project / ".supervisor", project / "instances" / "shaft"
        root.mkdir(parents=True)
        (root / "config.env").write_text('LLM_BASE_URL="broker"\n')
        out: dict = {"launches": 0}

        def launch(*a, **k):   # each start has a launch of its own: a reply's launch replaces the sandbox profile
            out["launches"] += 1
            return (mock.Mock(handoffs=[], **{"end_calls.return_value": []}, config_writes=[], counts={}, begun=False),
                    [sys.executable, "-c", PREPARING_CYCLE], {})
        with mock.patch.object(runner, "SUP_DIR", sup), mock.patch.object(runner, "API_TALKS", sup / "api.json"), \
             mock.patch.object(runner.core, "SUP_DIR", sup), \
             mock.patch.object(runner, "_launch", side_effect=launch), \
             mock.patch.object(runner, "_snapshot", side_effect=lambda r, *a: {"t": time.monotonic()}), \
             mock.patch.object(runner, "_reconcile"), mock.patch.object(runner, "_settle", return_value=True), \
             mock.patch.object(runner, "_record_cycle"), \
             mock.patch.object(runner, "PAUSE_ACK_S", 1), mock.patch.object(runner, "request_yield") as yielded, \
             mock.patch.object(runner, "commit_state", return_value=True), mock.patch.object(runner, "log"), \
             mock.patch.object(runner, "instance_root", return_value=root), \
             mock.patch.object(runner, "PROJECT", Path(__file__).resolve().parents[2]), \
             mock.patch("supervisor.metrics.after_cycle"):
            t = threading.Thread(target=lambda: out.update(code=runner.run_agent("shaft", "live", ["live"], False)))
            t.start()
            starts = root / "starts.jsonl"
            for _ in range(80):
                if starts.exists() and starts.read_text().endswith("\n"):
                    break
                time.sleep(0.25)
            with runner.Reply("shaft", "talk"):
                for _ in range(40):
                    if not runner.is_busy("shaft"):
                        break
                    time.sleep(0.25)
                out["free"] = not runner.is_busy("shaft")
                out["starts_during"] = len(starts.read_text().splitlines())
                if pause:                               # `shaft kill`, or the pause button, during the reply
                    (sup / "paused-shaft").write_text("now")
            if not out["free"]:                         # the usual pause: end the fake cycle, it would sleep on
                runner.end_all_runs()
            t.join(timeout=30)
            out["alive"] = t.is_alive()
            out["yielded"] = yielded.called
            out["starts"] = len(starts.read_text().splitlines())
        return out

    def test_a_reply_takes_the_instance_at_once_and_the_cycle_starts_again_after_it(self):
        out = self.run_with_a_reply()
        self.assertTrue(out["free"])                     # within seconds, though nothing acknowledged a pause
        self.assertEqual(out["starts_during"], 1)        # not while the reply has the instance
        self.assertFalse(out["alive"])
        self.assertEqual(out["code"], 0)                 # the cycle ran after it, to its end
        self.assertEqual(out["starts"], 2)
        self.assertEqual(out["launches"], 2)             # or the reply's sandbox profile would be its own (Codex review)
        self.assertFalse(out["yielded"])                 # and is not asked to wrap up at its first step

    def test_a_cycle_paused_by_the_operator_during_the_reply_does_not_come_back(self):
        out = self.run_with_a_reply(pause=True)
        self.assertFalse(out["alive"])
        self.assertEqual((out["code"], out["starts"]), (130, 1))

    def test_only_a_run_known_to_have_done_nothing_is_started_over(self):
        """A cycle at work keeps its work: one that has begun is paused, and so is one on a local model server, whose
        model calls do not pass the broker, or one whose configuration cannot be read."""
        from supervisor import runner
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        up, ended = mock.Mock(**{"poll.return_value": None}), mock.Mock(**{"poll.return_value": 0})
        fresh, begun = mock.Mock(begun=False), mock.Mock(begun=True)
        self.assertFalse(runner._asks_broker(root))      # no config.env
        (root / "config.env").write_text('LLM_BASE_URL="http://127.0.0.1:8780/v1"\n')
        self.assertFalse(runner._asks_broker(root))
        (root / "config.env").write_text('LLM_BASE_URL="broker"   # a cloud model\n')
        self.assertTrue(runner._asks_broker(root))
        (root / "config.env").write_text("LLM_BASE_URL='broker'\n")
        self.assertTrue(runner._asks_broker(root))       # as the agent reads it
        self.assertTrue(runner._unbegun(up, True, fresh))
        self.assertFalse(runner._unbegun(up, True, begun))
        self.assertFalse(runner._unbegun(up, False, fresh))
        self.assertFalse(runner._unbegun(ended, True, fresh))

    def test_the_broker_notes_the_first_model_call_or_tool_not_what_the_preparation_reads(self):
        import urllib.error
        import urllib.request
        from supervisor.broker import Broker
        project = Path(tempfile.mkdtemp(prefix="shaft-proj-")).resolve()
        self.addCleanup(shutil.rmtree, project, True)
        (project / "instances" / "shaft").mkdir(parents=True)

        def ask(broker, path, data=None):
            req = urllib.request.Request(f"http://127.0.0.1:{broker.port}{path}", data=data,
                                         headers={"X-Shaft-Token": broker.token})
            try:
                urllib.request.urlopen(req, timeout=10).read()
            except urllib.error.HTTPError:
                self.assertIsNotNone(data, path)         # a POST may be refused its answer; a read is served
        for path in ("/llm/v1/chat/completions", "/tools/secret_list"):
            broker = Broker("shaft", project, {}, project / "broker.log")
            broker.envelope = lambda: {}                 # what it counts is not part of this
            broker.model_allowed = False                 # nor is a model
            broker.start()
            self.addCleanup(broker.stop)
            ask(broker, "/tools")
            ask(broker, "/envelope")
            ask(broker, "/tools/record", b'{"kind": "judgments"}')   # a sleep's preparation reads its judgments
            self.assertFalse(broker.begun)
            ask(broker, path, b"{}")
            self.assertTrue(broker.begun, path)


REFRESHING_CYCLE = r"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from shaft import agent, pausing
from shaft.llm import Client
from shaft.tools import Toolbox
pausing.install(refreshes=True)                        # a live cycle of current code
with open("starts.jsonl", "a") as f:
    f.write("started\n")
while not Path("prepared").exists():                   # reading its memory on a busy Mac, for as long as the test says
    time.sleep(0.1)


def said():                                            # what the conversations not written up yet hold now
    return Path("conversation.txt").read_text() if Path("conversation.txt").exists() else "nothing yet"


messages = [{"role": "system", "content": said()}, {"role": "user", "content": "go"}]


def refresh():
    messages[0] = {"role": "system", "content": said()}


agent.run(Client(sys.argv[2], "m", "", 30, Path("usage.jsonl")), messages, Toolbox(Path(".").resolve()),
          max_tokens=10, purpose="live", max_steps=1, on_resume=refresh)
"""


class LivelyChatTest(unittest.TestCase):
    """Bug #200, 2026-12-11: replies that came while a cycle was still preparing ended it and started it again from
    nothing, 24 times in a day; one preparation of about 18 minutes was thrown away, and the cycle an instance had
    just promised did not start. A live cycle of current code now goes on preparing while each reply has the
    instance, and waits for the reply at its first step only."""

    def test_several_replies_during_preparation_neither_wait_nor_start_the_cycle_over(self):
        out, asked, root = self.lively_chat()
        self.assertFalse(out["alive"])
        self.assertEqual(out["code"], 0)
        self.assertTrue(all(s < 5 for s in out["free_after"]), out["free_after"])   # each reply had it at once
        self.assertEqual((out["starts"], out["launches"]), (1, 1))   # bug #200: 3 starts, the preparation thrown away
        self.assertTrue(out["acked"])
        self.assertEqual(out["asked_during_reply"], 0)               # no model call while the reply had the instance
        self.assertEqual(len(asked), 1)                              # then its first model call
        self.assertEqual(asked[0]["messages"][0]["content"],          # with the latest conversation in its prompt
                         "the operator's message 3 and my reply")
        self.assertFalse(out["yielded"])                              # and it was not asked to wrap up
        self.assertEqual(list((root / ".tmp").glob("pause-*")), [])

    def test_a_cycle_the_operator_paused_during_a_reply_does_not_start(self):
        """Codex review of #200: the lend took the instance back and let the cycle go on though the operator had
        paused it meanwhile; started over, it never came back (StillPreparingTest)."""
        out, asked, _ = self.lively_chat(pause_on=2)
        self.assertFalse(out["alive"])
        self.assertEqual(out["code"], 130)
        self.assertEqual(asked, [])

    def lively_chat(self, pause_on: int = 0):
        from supervisor import runner
        project = Path(tempfile.mkdtemp(prefix="shaft-proj-")).resolve()
        self.addCleanup(shutil.rmtree, project, True)
        sup, root = project / ".supervisor", project / "instances" / "shaft"
        root.mkdir(parents=True)
        (root / "config.env").write_text('LLM_BASE_URL="broker"\n')
        broker = mock.Mock(handoffs=[], **{"end_calls.return_value": []}, config_writes=[], counts={}, begun=False)
        model = SlowModel(delay=0)
        self.addCleanup(model.close)
        asked = []
        model.requests = _Noting(asked, lambda: setattr(broker, "begun", True))   # the broker notes the first call
        out: dict = {"launches": 0, "free_after": []}

        def launch(*a, **k):
            out["launches"] += 1
            return broker, [sys.executable, "-c", REFRESHING_CYCLE, str(TEMPLATE), model.url], {}
        with mock.patch.object(runner, "SUP_DIR", sup), mock.patch.object(runner, "API_TALKS", sup / "api.json"), \
             mock.patch.object(runner.core, "SUP_DIR", sup), \
             mock.patch.object(runner, "_launch", side_effect=launch), \
             mock.patch.object(runner, "_snapshot", side_effect=lambda r, *a: {"t": time.monotonic()}), \
             mock.patch.object(runner, "_reconcile"), mock.patch.object(runner, "_settle", return_value=True), \
             mock.patch.object(runner, "_record_cycle"), \
             mock.patch.object(runner, "PAUSE_ACK_S", 1), mock.patch.object(runner, "request_yield") as yielded, \
             mock.patch.object(runner, "commit_state", return_value=True), mock.patch.object(runner, "log"), \
             mock.patch.object(runner, "instance_root", return_value=root), \
             mock.patch.object(runner, "PROJECT", Path(__file__).resolve().parents[2]), \
             mock.patch("supervisor.metrics.after_cycle"):
            t = threading.Thread(target=lambda: out.update(code=runner.run_agent("shaft", "live", ["live"], False)))
            t.start()
            starts = root / "starts.jsonl"
            for _ in range(120):
                if starts.exists() and list((root / ".tmp").glob("pausable-*")):
                    break
                time.sleep(0.25)
            for i in (1, 2, 3):                        # a lively chat: three replies while the cycle prepares
                with runner.Reply("shaft", "talk"):
                    t0 = time.monotonic()
                    while runner.is_busy("shaft") and time.monotonic() - t0 < 10:
                        time.sleep(0.1)
                    out["free_after"].append(time.monotonic() - t0)
                    if i == 3:                         # the preparation ends during the last reply: it waits for it
                        (root / "prepared").write_text("")
                        for _ in range(100):
                            if list((root / ".tmp").glob("paused-*")):
                                break
                            time.sleep(0.1)
                        out["acked"] = bool(list((root / ".tmp").glob("paused-*")))
                        time.sleep(0.5)
                        out["asked_during_reply"] = len(asked)
                    # said after the cycle read its prompt the last time: only a refresh puts message 3 in it
                    (root / "conversation.txt").write_text(f"the operator's message {i} and my reply")
                    if i == pause_on:                  # `shaft pause` during this reply
                        (sup / "paused-shaft").write_text("now")
                if i == pause_on:
                    break
                time.sleep(0.5)
            t.join(timeout=30)
            out["alive"] = t.is_alive()
            out["yielded"] = yielded.called
            out["starts"] = len(starts.read_text().splitlines())
        return out, asked, root

    def test_a_pause_that_comes_before_the_model_call_is_armed_cuts_it_before_it_is_sent(self):
        """Codex review of #200: SIGUSR1 between the step's pause check and the call only noted the pause, and the
        first model call went out, and its tools ran, while the reply had the instance."""
        from shaft import pausing
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        old = signal.getsignal(signal.SIGUSR1)
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        self.addCleanup(
            pausing._state.update, {"installed": False, "requested": False, "in_call": False, "cycle": False}
        )
        sent = []
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}):
            pausing.install(refreshes=True)
            pausing._state["requested"] = True
            with self.assertRaises(pausing.Paused):
                with pausing.interruptible():
                    sent.append("request")
            pausing._state["requested"] = False
            with pausing.interruptible():
                sent.append("request")
        self.assertEqual(sent, ["request"])

    def test_the_wait_counts_from_the_acknowledgement_as_written(self):
        from supervisor import runner
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        ack = root / "paused-1"
        self.assertIsNone(runner._acked_at(ack))
        ack.write_text("1")
        os.utime(ack, (time.time() - 30, time.time() - 30))   # acknowledged half a minute before it was seen
        self.assertAlmostEqual(time.monotonic() - runner._acked_at(ack), 30, delta=2)

    def test_a_run_of_older_code_still_preparing_is_started_over(self):
        """Code that only says it is pausable does not refresh its prompt: it would start on a prompt without the
        conversation, so it is started over as before."""
        from supervisor import runner
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".tmp").mkdir()
        (root / ".tmp" / "pausable-41").write_text("41")
        (root / ".tmp" / "pausable-42").write_text("42 refresh")
        self.assertFalse(runner._refreshes(root, 41))
        self.assertTrue(runner._refreshes(root, 42))
        self.assertFalse(runner._refreshes(root, 43))   # no marker yet: the agent has not started

    def test_the_agent_marks_refreshing_only_for_live_cycles(self):
        from shaft import pausing
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        old = signal.getsignal(signal.SIGUSR1)
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        self.addCleanup(
            pausing._state.update, {"installed": False, "requested": False, "in_call": False, "cycle": False}
        )
        marker = root / ".tmp" / f"pausable-{os.getpid()}"
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(root)}):
            pausing.install()
            self.assertEqual(marker.read_text(), str(os.getpid()))
            pausing.install(refreshes=True)
            self.assertEqual(marker.read_text().split(), [str(os.getpid()), "refresh"])
        main = (TEMPLATE / "shaft" / "__main__.py").read_text()
        self.assertIn('pausing.install(refreshes=args.cmd == "live")', main)
        live = (TEMPLATE / "shaft" / "live.py").read_text()
        self.assertIn("on_resume=refresh", live)


class _Noting(list):
    """A request list that runs `first` when the first request comes in."""

    def __init__(self, into: list, first):
        super().__init__()
        self.into, self.first = into, first

    def append(self, item):
        if not self.into:
            self.first()
        self.into.append(item)
        super().append(item)


class CleanupTest(unittest.TestCase):
    def test_only_files_of_runs_that_are_gone_are_removed(self):
        from supervisor import runner
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        tmp = root / ".tmp"
        tmp.mkdir()
        gone, alive = 2 ** 22 + 4321, os.getpid()
        for name in ("pause", "paused", "pausable", "deadline"):
            (tmp / f"{name}-{gone}").write_text("x")
            (tmp / f"{name}-{alive}").write_text("x")
        (tmp / "activity.json").write_text(json.dumps({"pid": gone}))
        (tmp / "cycle.json").write_text(json.dumps({"pid": alive}))
        (tmp / "memory-index.json").write_text("{}")
        runner._clean_tmp(root)
        left = sorted(p.name for p in tmp.iterdir())
        self.assertEqual(left, sorted([f"{n}-{alive}" for n in ("pause", "paused", "pausable", "deadline")]
                                      + ["cycle.json", "memory-index.json"]))
        (tmp / "cycle.json").write_text(json.dumps({"pid": gone}))
        runner._clean_tmp(root)
        self.assertFalse((tmp / "cycle.json").exists())


class OldCodeTest(unittest.TestCase):
    def test_a_run_that_cannot_be_paused_is_asked_to_wrap_up_not_signalled(self):
        from supervisor import runner
        root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".tmp").mkdir()
        proc = mock.Mock(pid=999999)
        run = {}
        with mock.patch.object(runner, "request_yield") as yielded, mock.patch("os.kill") as kill:
            self.assertEqual(runner._pause("shaft", root, "live", proc, mock.Mock(), run, mock.Mock()), 0.0)
            runner._pause("shaft", root, "live", proc, mock.Mock(), run, mock.Mock())
        kill.assert_not_called()                     # SIGUSR1 would have killed it
        yielded.assert_called_once_with(["shaft"])   # asked once, not every 2 seconds



class YieldOnlyForTheSameModelTest(unittest.TestCase):
    """Bug, 2026-10-13: `shaft talk` asked every other running instance to wrap up "so you get the model" — wisp on
    MiMo and kiln on Opus were cut short for every conversation with shaft, on local Bonsai, though a cloud model
    is shared with nobody. Only an instance on the same local model server is asked."""
    CONFIGS = {"shaft": {"LLM_BASE_URL": "http://127.0.0.1:8780/v1"},
               "twin": {"LLM_BASE_URL": "http://localhost:8780/v1"},       # same server, other spelling
               "other": {"LLM_BASE_URL": "http://127.0.0.1:9999/v1"},      # another local server
               "wisp": {"LLM_BASE_URL": "broker"}, "kiln": {"LLM_BASE_URL": "broker"}}

    def setUp(self):
        from supervisor import runner
        p = mock.patch.object(runner, "instance_config", lambda n: self.CONFIGS.get(n, {}))
        p.start()
        self.addCleanup(p.stop)
        self.runner = runner

    def test_model_server(self):
        self.assertEqual(self.runner.model_server("shaft"), "127.0.0.1:8780")
        self.assertEqual(self.runner.model_server("twin"), "127.0.0.1:8780")
        self.assertIsNone(self.runner.model_server("wisp"))

    def test_only_the_same_local_server_is_shared(self):
        self.assertEqual(self.runner.sharing_model("shaft", ["wisp", "kiln", "twin", "other"]), ["twin"])
        self.assertEqual(self.runner.sharing_model("wisp", ["shaft", "kiln", "twin"]), [])   # cloud waits for nobody

    def test_talking_to_shaft_leaves_cloud_cycles_alone(self):
        from supervisor import __main__ as cli
        busy = {"wisp": "live since 20:59", "kiln": "live since 21:00", "twin": "live since 21:01"}
        with mock.patch.object(cli, "busy_with", lambda n: busy.get(n)), \
                mock.patch.object(cli, "instance_names", lambda: ["shaft", "wisp", "kiln", "twin"]), \
                mock.patch.object(cli, "request_yield") as yielded, \
                mock.patch.object(cli, "run_agent", return_value=0), \
                mock.patch.object(cli, "spawn_recover"), \
                mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            self.assertEqual(cli.main(["talk", "shaft", "--plain"]), 0)
        yielded.assert_called_once_with(["twin"])
        self.assertNotIn("wisp", err.getvalue())
        self.assertIn("twin (live since 21:01) is using the model shaft needs (127.0.0.1:8780)", err.getvalue())
        with mock.patch.object(cli, "busy_with", lambda n: busy.get(n)), \
                mock.patch.object(cli, "instance_names", lambda: ["shaft", "wisp", "kiln", "twin"]), \
                mock.patch.object(cli, "request_yield") as yielded, \
                mock.patch.object(cli, "run_agent", return_value=0), \
                mock.patch.object(cli, "spawn_recover"):
            cli.main(["talk", "wisp", "--plain"])
        yielded.assert_not_called()                  # talking to a cloud instance takes nothing from anyone


if __name__ == "__main__":
    unittest.main()

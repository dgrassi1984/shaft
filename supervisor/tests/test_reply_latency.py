"""Reply latency (2026-12-14): an instance's answers took two minutes at the median, and nothing said whether a queue,
the model or a tool held them.
- Every reply carries a breakdown measured from the agent's own events: logged, kept in reply_timings.jsonl, sent to
  the web chat in the stream's last chunk, stored on the answer and shown under it.
- A settle that holds a reply logs its phases (core.timed_phases): one held a reply for nine minutes, unexplained.
- The promise source check reads only the episode days it needs: it read all 415 MB, 17 s on a loaded Mac, inside the
  settle a paused cycle runs before the reply; its verdicts are the same.
- Replies to different threads run at once (37 minutes of a day were one thread waiting for another): the reply queue
  keeps each thread in order, the run lock is held together, starts and settles stay in line, the code is checked
  whole by the last reply to settle, and the agent's mind writes stay in line."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import sys

from supervisor import api, web_chat
from supervisor.tests import test_api as ta

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))   # the agent's code: shaft.*

TIMED_EVENTS = [{"type": "ready", "name": "wisp"}, {"type": "status", "phase": "waiting for the model"},
                {"type": "usage", "seconds": 4.0, "first_token_s": 1.5},
                {"type": "tool_start", "name": "web_search", "args": "{}"},
                {"type": "tool_end", "name": "web_search", "ok": True, "brief": "ok"},
                {"type": "usage", "seconds": 6.0, "first_token_s": 0.5},
                {"type": "content", "text": "Teal."}, {"type": "turn_end", "steps": 2, "ended_by": "answer"}]


class TimingTest(unittest.TestCase):
    def test_each_phase_is_measured_from_the_agents_events_and_they_add_up(self):
        clock = iter([0.0, 0.0, 30.0, 32.0])           # Waits: created, then marks
        with mock.patch("supervisor.api.time.monotonic", lambda: next(clock)):
            w = api.Waits()
            w.mark("another thread «Mail»")
            w.mark("start-up")
            w.mark(None)                                # the driver: the agent starts at 32
        t = api.Timing(w)
        t.event({"type": "status", "phase": "started"}, now=32)
        t.event({"type": "ready"}, now=40)                               # its context: 8 s
        t.event({"type": "status", "phase": "waiting for the model"}, now=43)   # recall: 3 s
        t.event({"type": "usage", "seconds": 4.0, "first_token_s": 2.5}, now=47)
        t.event({"type": "tool_start", "name": "mail_search"}, now=47.5)
        t.event({"type": "tool_end", "name": "mail_search", "ok": True}, now=57.5)   # 10 s
        t.event({"type": "tool_start", "name": "run"}, now=58)
        t.event({"type": "tool_end", "name": "run", "ok": True}, now=59)
        t.event({"type": "tool_start", "name": "run"}, now=59)
        t.event({"type": "tool_end", "name": "run", "ok": True}, now=61)
        t.event({"type": "usage", "seconds": 20.0, "first_token_s": 0.8}, now=82)
        t.event({"type": "turn_end"}, now=82)
        s = t.summary(now=86)                                            # the commit: 4 s
        self.assertEqual(s["total_s"], 86.0)
        self.assertEqual(s["waited_s"], 30.0)
        self.assertEqual(s["waited"], [{"for": "another thread «Mail»", "s": 30.0}])
        self.assertEqual((s["startup_s"], s["prompt_s"], s["memory_s"]), (2.0, 8.0, 3.0))
        self.assertEqual((s["model_s"], s["model_calls"]), (24.0, 2))
        self.assertEqual(s["first_token_s"], 2.5)             # the FIRST call's, not the quickest one's
        self.assertEqual(s["first_token_median_s"], 2.5)
        self.assertEqual(s["tools_s"], 13.0)
        self.assertEqual(s["tools"][0], {"name": "mail_search", "s": 10.0, "n": 1})
        self.assertEqual(s["tools"][1], {"name": "run", "s": 3.0, "n": 2})
        self.assertEqual(s["finish_s"], 4.0)
        self.assertEqual(s["other_s"], 2.0)                   # 86 - (30+2+8+3+24+13+4)
        self.assertIn("took 86s: waited 30s", api.Timing.line("wisp", "Teal", s))
        self.assertIn("mail_search 10s", api.Timing.line("wisp", "Teal", s))

    def test_written_time_counts_only_the_final_attempt_of_the_last_step(self):
        t = api.Timing(api.Waits())
        for at, kind in enumerate(("content", "tool_start", "content", "retry", "content", "content", "turn_end")):
            t.event({"type": kind, "text": "words"}, now=at)
        self.assertEqual(t.summary()["written_s"], 2)

    def test_the_first_words_and_the_parts_of_memory_are_told(self):
        """Bug guarded: "first token" counts reasoning and tool calls, so nothing said when a listener could first
        hear something, nor which part of the memory phase was slow."""
        with mock.patch("supervisor.api.time.monotonic", return_value=100.0):
            t = api.Timing(api.Waits())
        t.event({"type": "status", "phase": "started"}, now=101)
        t.event({"type": "ready"}, now=102)
        t.event({"type": "prepared", "context_s": 0.5, "recall_s": 1.25, "corrections_s": 0.25, "other": "x"}, now=104)
        t.event({"type": "content", "text": "Ecco"}, now=107)
        t.event({"type": "content", "text": "."}, now=109)
        s = t.summary(now=110)
        self.assertEqual((s["first_words_s"], s["context_s"], s["recall_s"], s["corrections_s"]), (7.0, 0.5, 1.25, 0.25))
        self.assertNotIn("other", s)
        self.assertIn("(what happened since 0.5s, recall 1.25s, corrections 0.25s)",
                      " ".join(web_chat.timing_lines({**s, "memory_s": 2.0})))

    def test_the_first_calls_model_session_is_kept(self):
        """2026-12-26: whether the model read everything again could only be guessed from a slow first token."""
        for told, kept in (("history", "history"), ("kept", "kept"), ("<b>", None), (None, None)):
            t = api.Timing(api.Waits())
            t.event({"type": "usage", "seconds": 2, "first_token_s": 1, "session": told})
            t.event({"type": "usage", "seconds": 2, "first_token_s": 1, "session": "kept"})
            self.assertEqual(t.summary().get("session"), kept, told)

    def test_why_a_stopped_session_did_not_go_on_is_kept(self):
        for told, kept in (("pending_tool", "pending_tool"), ("two words", None), (3, None), (None, None)):
            t = api.Timing(api.Waits())
            t.event({"type": "usage", "seconds": 2, "first_token_s": 1, "session": "stopped", "session_why": told})
            self.assertEqual(t.summary().get("session_why"), kept, told)

    def test_prepared_loss_is_sanitised_and_bounded(self):
        timing = api.Timing(api.Waits())
        timing.event({"type": "prepared", "lost": {"reason": "not-a-list"}})
        self.assertNotIn("lost", timing.summary())
        good = {"reason": "opening_differs", "old.role": "user", "new-role": "none", "same": False,
                "low": -10**7, "high": 10**7, "token": "a" * 40}
        bad = {"line\nbreak": "user", "é": "user", "": 0, "space": "two words", "newline": "user\n",
               "long": "a" * 41, "a" * 41: "user", "big": 10**7 + 1, "negative": -10**7 - 1,
               "float": 1.0, "list": ["user"], "dict": {"role": "user"}, "null": None, "empty": ""}
        fields = {f"k{i}": i for i in range(12)}
        timing.event({"type": "prepared", "recall_s": 0.5,
                      "lost": [None, bad, {**good, **bad}, {**fields, "extra": True}] + [good] * 8})
        summary = timing.summary()
        self.assertEqual(summary["lost"], [good, fields] + [good] * 6)
        self.assertEqual(summary["recall_s"], 0.5)
        timing.event({"type": "prepared", "recall_s": 1})
        self.assertNotIn("lost", timing.summary())

    def test_a_reply_that_never_started_is_all_waiting(self):
        clock = iter([0.0, 0.0, 12.0])
        with mock.patch("supervisor.api.time.monotonic", lambda: next(clock)):
            w = api.Waits()
            w.mark("live since 14:02")
            w.mark(None)
        s = api.Timing(w).summary(now=12)
        self.assertEqual((s["total_s"], s["waited_s"], s["model_calls"], s["first_token_s"]), (12.0, 12.0, 0, None))
        self.assertEqual(s["other_s"], 0.0)


class TimingThroughTheApiTest(unittest.TestCase):
    setUp = ta.ApiTest.setUp

    def stream(self, channel: str | None) -> list[dict]:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {ta.KEY}",
                   "Tailscale-User-Login": ta.ME}
        if channel:
            headers["X-Shaft-Channel"] = channel
        body = {"model": "wisp", "stream": True, "messages": [{"role": "user", "content": "teal?"}]}
        r = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(), headers=headers)
        with mock.patch.object(ta, "EVENTS", TIMED_EVENTS), urllib.request.urlopen(r, timeout=10) as resp:
            return [json.loads(l[6:]) for l in resp.read().decode().splitlines() if l.startswith("data: {")]

    def test_the_web_chat_gets_the_breakdown_and_every_reply_is_kept(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-timing-")).resolve()
        self.addCleanup(shutil.rmtree, sup, True)
        with mock.patch.object(api, "SUP_DIR", sup):
            web = self.stream("web")[-1]
            other = self.stream(None)[-1]
        self.assertEqual(web["timing"]["model_s"], 10.0)
        self.assertEqual(web["timing"]["model_calls"], 2)
        self.assertEqual(web["timing"]["first_token_s"], 1.5)
        self.assertEqual([t["name"] for t in web["timing"]["tools"]], ["web_search"])
        self.assertNotIn("timing", other)                      # any other client's stream is as it was
        rows = [json.loads(l) for l in (sup / api.REPLY_TIMINGS).read_text().splitlines()]
        self.assertEqual([(r["instance"], r["channel"], r["answered"]) for r in rows],
                         [("wisp", "web", True), ("wisp", "api", True)])


class WebTimingTest(unittest.TestCase):
    T = {"total_s": 121.0, "waited_s": 44.0, "waited": [{"for": "live since 14:02", "s": 44.0}], "startup_s": 1.0,
         "prompt_s": 8.0, "memory_s": 2.0, "model_s": 46.0, "model_calls": 9, "first_token_s": 3.2,
         "first_token_median_s": 1.1, "tools_s": 13.0, "tools": [{"name": "commit_to", "s": 5.0, "n": 1},
                                                                  {"name": "run", "s": 2.0, "n": 4}],
         "finish_s": 3.0, "other_s": 4.0}

    def test_the_lines_put_the_longest_phase_first_and_say_what_held_it(self):
        lines = web_chat.timing_lines({**self.T, "web_s": 123.0})
        self.assertEqual(lines[0], "46s model, 9 calls, first token 3.2s")
        self.assertEqual(lines[1], "44s waited (live since 14:02 44s)")
        self.assertIn("13s tools (commit_to 5s, run 2s ×4)", lines)
        self.assertIn("2s before it reached the instance", lines)
        item = web_chat._timing_item({**self.T, "web_s": 123.0})
        self.assertEqual(item["whole"], "2m 03s")
        self.assertEqual(item["lines"], lines)

    def test_the_web_chat_shows_it_collapsed_under_the_whole_time(self):
        from supervisor import web_views
        html = str(web_views._timing(web_chat._timing_item({**self.T, "web_s": 123.0}), "w3"))
        self.assertIn("<summary>⏱ 2m 03s</summary>", html)
        self.assertIn("<p>46s model, 9 calls, first token 3.2s</p>", html)
        self.assertEqual(str(web_views._timing(None, "w3")), "")    # an older answer shows nothing

    def test_the_answer_keeps_the_breakdown_with_the_whole_wait_since_the_send(self):
        started = (datetime.now() - timedelta(seconds=125)).isoformat(timespec="seconds")
        spent = web_chat._spent(self.T, started)
        self.assertGreaterEqual(spent["web_s"], 125.0)
        self.assertEqual(spent["model_s"], 46.0)
        self.assertIsNone(web_chat._spent(None, started))      # an older API sends none: the answer has none


class TimedPhasesTest(unittest.TestCase):
    def test_a_slow_step_names_its_phases_longest_first_and_a_quick_one_says_nothing(self):
        from supervisor import core
        said = []
        clock = iter([0.0, 0.0, 1.0, 1.0, 9.0, 9.0, 9.2, 10.0])
        with mock.patch.object(core, "log", said.append), mock.patch("time.monotonic", lambda: next(clock)):
            with core.timed_phases("wisp: settling the paused live before the reply"):
                with core.timed_phase("mind commit"):
                    pass                                         # 1 s
                with core.timed_phase("ledger copy"):
                    pass                                         # 8 s
                with core.timed_phase("journal and core"):
                    pass                                         # 0.2 s: left out
        self.assertEqual(said, ["wisp: settling the paused live before the reply took 10s: ledger copy 8s, "
                                "mind commit 1s"])
        said.clear()
        with mock.patch.object(core, "log", said.append):
            with core.timed_phases("quick"):
                with core.timed_phase("mind commit"):
                    pass
            with core.timed_phase("outside any step"):         # times nothing, never fails
                pass
        self.assertEqual(said, [])


def _ep(**kw):
    return json.dumps(kw) + "\n"


class SourceEpisodesTest(unittest.TestCase):
    """The narrowed read judges every promise as the whole history does."""

    def setUp(self):
        from supervisor import commitments, metrics
        self.c = commitments
        self.inst = Path(tempfile.mkdtemp(prefix="shaft-src-")).resolve()
        self.addCleanup(shutil.rmtree, self.inst, True)
        eps = self.inst / "wisp" / "memory" / "episodes"
        eps.mkdir(parents=True)
        (eps / "2026-12-01.jsonl").write_text(
            _ep(kind="talk", role="user", talk_id="t-old", ts="2026-12-01T09:00:00", content="x")
            + _ep(kind="talk", role="user", talk_id="t-mixed", ts="2026-12-01T09:05:00", content="x")
            + _ep(kind="live", ts="2026-12-01T10:00:00", inbox=["20261201-095900-000001-from-operator.md"]))
        (eps / "2026-12-10.jsonl").write_text(
            _ep(kind="talk", role="user", talk_id="t-mixed", speaker="Anna", ts="2026-12-10T09:00:00", content="x")
            + _ep(kind="live", ts="2026-12-10T23:30:00", inbox=[]))
        (eps / "2026-12-11.jsonl").write_text(
            _ep(kind="live", ts="2026-12-11T00:40:00", inbox=["20261211-000100-000001-from-operator.md"])
            + _ep(kind="sleep", ts="2026-12-11T03:00:00"))
        for module in (commitments, metrics):
            p = mock.patch.object(module, "INSTANCES", self.inst)
            p.start()
            self.addCleanup(p.stop)

    def test_each_kind_of_source_gets_the_same_verdict_from_fewer_days(self):
        made = lambda **kw: {"event": "made", "id": "c1", "promise": "p", "due": "2026-12-20", "criterion": "c",  # noqa: E731
                             "made_to": "operator", "sourced": True, **kw}
        rows = [made(at="2026-12-10T10:00:00", talk_id="t-old"),                 # a conversation days older
                made(at="2026-12-10T10:00:00", talk_id="t-mixed"),               # its newer turn is someone else's
                made(at="2026-12-10T23:50:00", source="cycle"),                  # the cycle ends past midnight
                made(at="2026-12-10T10:00:00", talk_id="t-none"),                # no such conversation
                made(at="2026-12-11T02:00:00", source="cycle")]                  # no cycle ended after it
        yes = lambda _: True   # noqa: E731
        for row in rows:
            with self.subTest(row=row):
                full = self.c._source_rows([row], self.c._episodes("wisp"), yes, "wisp", yes)
                narrow = self.c._source_rows([row], self.c.source_episodes("wisp", [row]), yes, "wisp", yes)
                self.assertEqual(narrow, full)
        self.assertEqual([r["made_to"] for r in self.c._source_rows(rows, self.c.source_episodes("wisp", rows), yes,
                                                                     "wisp", yes)],
                         ["operator", "operator", "operator", "self", "self"])

    def test_the_agents_commit_to_check_matches_too_and_reads_one_day(self):
        from shaft import commitments as agent, surprises
        root = self.inst / "wisp"
        yes = lambda _: True   # noqa: E731
        for talk, at in (("t-old", "2026-12-10T10:00:00"), ("t-mixed", "2026-12-10T10:00:00"),
                         (None, "2026-12-10T23:50:00"), ("t-none", "2026-12-11T01:00:00")):
            row = {"event": "made", "made_to": "operator", "sourced": True, "at": at,
                   **({"talk_id": talk} if talk else {"source": "cycle"})}
            with self.subTest(row=row):
                self.assertEqual(agent._source_rows([row], agent.source_episodes(root, [row]), yes, "wisp", yes),
                                 agent._source_rows([row], surprises.episodes(root), yes, "wisp", yes))
        read = []
        real = surprises._day
        with mock.patch.object(surprises, "_day", lambda p: read.append(p.name) or real(p)):
            agent.source_episodes(root, [{"event": "made", "at": "2026-12-11T02:00:00", "source": "cycle"}])
        self.assertEqual(read, ["2026-12-11.jsonl"])

    def test_a_recent_promise_reads_only_its_days(self):
        read = []
        from supervisor import metrics
        real = metrics._episode_file_records
        with mock.patch.object(metrics, "_episode_file_records", lambda root, f, **k: read.append(f) or real(root, f)):
            self.c.source_episodes("wisp", [{"event": "made", "at": "2026-12-11T02:00:00", "source": "cycle"}])
        self.assertEqual(read, ["2026-12-11.jsonl"])


class ParallelQueueTest(unittest.TestCase):
    def go(self, q, ticket):
        return q._ahead("wisp", ticket) is None

    def test_threads_run_at_once_a_thread_keeps_its_order_and_the_limit_holds(self):
        q = api.ReplyQueue(parallel=2)
        never = mock.Mock(is_set=lambda: False)
        a1, b1, a2, c1 = (q.join("wisp", t, k) for t, k in (("A", "ta"), ("B", "tb"), ("A", "ta"), ("C", "tc")))
        self.assertTrue(q.wait("wisp", a1, never, lambda e: None))
        self.assertTrue(self.go(q, b1))                       # another thread: at once
        self.assertTrue(q.wait("wisp", b1, never, lambda e: None))
        self.assertFalse(self.go(q, a2))                      # its own thread's earlier reply runs: it waits
        self.assertIs(q._ahead("wisp", a2), a1)
        self.assertIs(q._ahead("wisp", c1), a1)               # two run: the third thread waits for a place
        q.leave("wisp", a1)
        self.assertTrue(self.go(q, a2))
        self.assertTrue(q.wait("wisp", a2, never, lambda e: None))
        self.assertFalse(self.go(q, c1))
        q.leave("wisp", b1)
        self.assertTrue(self.go(q, c1))

    def test_one_at_a_time_as_before_with_a_limit_of_one_and_for_a_reply_naming_no_thread(self):
        q = api.ReplyQueue(parallel=1)
        never = mock.Mock(is_set=lambda: False)
        a, b = q.join("wisp", "A", "ta"), q.join("wisp", "B", "tb")
        self.assertTrue(q.wait("wisp", a, never, lambda e: None))
        self.assertFalse(self.go(q, b))
        q = api.ReplyQueue(parallel=2)
        a, warm, b = q.join("wisp", "A", "ta"), q.join("wisp", "voice", None), q.join("wisp", "B", "tb")
        self.assertTrue(q.wait("wisp", a, never, lambda e: None))
        self.assertIs(q._ahead("wisp", warm), a)              # a voice turn holds the instance alone
        self.assertIs(q._ahead("wisp", b), warm)              # and nobody passes it


class SharedRunLockTest(unittest.TestCase):
    def setUp(self):
        from supervisor import runner
        self.runner = runner
        sup = Path(tempfile.mkdtemp(prefix="shaft-lock-")).resolve()
        self.addCleanup(shutil.rmtree, sup, True)
        p = mock.patch.object(runner, "SUP_DIR", sup)
        p.start()
        self.addCleanup(p.stop)

    def test_replies_hold_it_together_and_a_cycle_waits_for_the_last(self):
        runner = self.runner
        first = runner.run_lock("wisp", wait=True, kind="api", shared=True)
        first.__enter__()
        second = runner.run_lock("wisp", wait=True, kind="api", shared=True, join_if=lambda: True)
        second.__enter__()
        self.assertEqual(runner.sharing("wisp"), 2)
        self.assertTrue(runner.busy_with("wisp").startswith("api since"))
        with self.assertRaises(runner.Busy):
            with runner.run_lock("wisp", wait=False, kind="live"):
                pass
        first.__exit__(None, None, None)                      # the first ends: the second still holds it
        self.assertEqual(runner.sharing("wisp"), 1)
        with self.assertRaises(runner.Busy):
            with runner.run_lock("wisp", wait=False, kind="live"):
                pass
        second.__exit__(None, None, None)
        self.assertEqual(runner.sharing("wisp"), 0)
        with runner.run_lock("wisp", wait=False, kind="live"):
            self.assertTrue(runner.busy_with("wisp").startswith("live"))

    def test_with_code_left_unsettled_a_reply_waits_for_the_running_ones(self):
        runner = self.runner
        first = runner.run_lock("wisp", wait=True, kind="api", shared=True)
        first.__enter__()
        with self.assertRaises(runner.Busy):
            with runner.run_lock("wisp", wait=False, kind="api", shared=True, join_if=lambda: False):
                pass
        first.__exit__(None, None, None)
        with runner.run_lock("wisp", wait=False, kind="api", shared=True, join_if=lambda: False):
            self.assertEqual(runner.sharing("wisp"), 1)        # nobody running: it takes the lock itself


class DeferredCodeTest(unittest.TestCase):
    """A reply settling while another still runs leaves the code to the last one: never gated, put back nor recorded
    under a running reply; the last one gates it whole."""

    def test_the_code_waits_for_the_last_settle(self):
        from supervisor import gate, runner
        from supervisor.tests.test_protected_snapshot import ProtectedSnapshotTest, git
        case = ProtectedSnapshotTest("test_swapped_working_code_is_neither_tested_nor_committed")
        case.setUp()
        self.addCleanup(case.doCleanups)
        root = case.root
        before = runner._snapshot(root)
        plugin = root / "plugins/text_stats/main.py"
        plugin.write_text("def run(**args):\n    return 'written by a reply'\n")
        with case.settings(), mock.patch.object(gate, "run_tests", return_value=(True, "ok")) as tests:
            self.assertTrue(runner._settle("kiln", root, "api", before, [], defer_code=True))
            tests.assert_not_called()
            self.assertEqual(plugin.read_text(), "def run(**args):\n    return 'written by a reply'\n")
            self.assertNotIn("written by a reply", git(root, "show", "HEAD:plugins/text_stats/main.py"))
            self.assertTrue(runner._settle("kiln", root, "api", before, []))
            tests.assert_called_once()
        self.assertIn("written by a reply", git(root, "show", "HEAD:plugins/text_stats/main.py"))


class ReviewFixesTest(unittest.TestCase):
    """The parallel replies' review (Grok, 2026-12-14)."""

    def case(self):
        from supervisor.tests.test_protected_snapshot import ProtectedSnapshotTest
        case = ProtectedSnapshotTest("test_swapped_working_code_is_neither_tested_nor_committed")
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_a_reply_starting_beside_another_never_settles_its_edit_and_starts_from_the_approved_code(self):
        from supervisor import runner
        case = self.case()
        plugin = case.root / "plugins/text_stats/main.py"
        approved = plugin.read_bytes()
        plugin.write_text("def run(**args):\n    return 'half written by the running reply'\n")
        with case.settings(), mock.patch.object(runner, "_settle") as settle:
            base = runner._reconcile("kiln", case.root, settle=False)
        settle.assert_not_called()                                   # neither gated nor put back under it
        self.assertEqual(base["plugins/text_stats/main.py"], approved)
        self.assertIn("half written", plugin.read_text())

    def test_a_deferring_settle_commits_no_config_as_the_operators_and_leaves_the_journal(self):
        from supervisor import gate, runner
        from supervisor.tests.test_protected_snapshot import git
        case = self.case()
        root = case.root
        (root / "config.env").write_text('LLM_MODEL="operators"\n')
        git(root, "add", "config.env")
        git(root, "commit", "-qm", "config")
        before = runner._snapshot(root)
        (root / "config.env").write_text('LLM_MODEL="set-by-a-reply"\n')
        (root / "memory/journal.md").write_text("rewritten by the other reply\n")
        with case.settings(), mock.patch.object(gate, "run_tests", return_value=(True, "ok")):
            self.assertTrue(runner._settle("kiln", root, "api", before, [],
                                           [{"key": "LLM_MODEL", "old": '"operators"', "new": '"set-by-a-reply"'}],
                                           defer_code=True))
        self.assertNotIn("set-by-a-reply", git(root, "show", "HEAD:config.env"))
        self.assertEqual((root / "memory/journal.md").read_text(), "rewritten by the other reply\n")

    def test_the_last_to_settle_checks_the_journal_the_first_started_from(self):
        """Review of 2026-12-18: a reply that joined after another had rewritten the journal took the rewritten one
        as its start, and settling last found nothing wrong."""
        from supervisor import gate, runner
        case, held = self.case(), [SimpleNamespace(unsettled=False), SimpleNamespace(unsettled=False)]
        root, journal = case.root, case.root / "memory/journal.md"
        original = journal.read_text()
        with case.settings(), mock.patch.object(gate, "run_tests", return_value=(True, "ok")):
            first = runner._snapshot(root)
            runner._unsettled_reply("kiln", held[0], first)
            journal.write_text("rewritten by the first\n")
            second = runner._snapshot(root)
            runner._unsettled_reply("kiln", held[1], second)
            for h, before in zip(held, (first, second)):
                with runner.settling("kiln"):
                    runner._settle_shared("kiln", h, runner.partial(runner._settle, "kiln", root, "api", before, []), [])
        self.assertTrue(journal.read_text().startswith(original))
        self.assertNotIn("kiln", runner._unsettled)
        self.assertNotIn("kiln", runner._reply_group)

    def test_a_last_reply_refused_at_launch_still_settles_what_was_left_to_it(self):
        """Review of 2026-12-18: the first left its checks to the last, and the last never ran."""
        from supervisor import runner
        held = [SimpleNamespace(unsettled=False), SimpleNamespace(unsettled=False)]
        with mock.patch.object(runner, "_settle", return_value=True) as settle:
            for h in held:
                runner._unsettled_reply("kiln", h, {"code": {}, "journal": "j", "core": "c"})
            write = {"key": "K", "old": None, "new": "K=1"}
            with runner.settling("kiln"):
                runner._settle_shared("kiln", held[0], runner.partial(settle, "kiln", None, "api", {}, []), [write])
            runner._leave_unsettled("kiln", None, held[1])
            self.assertEqual([c.kwargs["defer_code"] for c in settle.call_args_list], [True, False])
            self.assertEqual(settle.call_args.args[-1], [write])     # its config lines are checked too
            # alone, and its driver failed after the agent ran: what it wrote and set is checked as well
            start = {"code": {}, "journal": "j2", "core": "c"}
            runner._unsettled_reply("kiln", held[0], start)
            held[0].writes = lambda: [write]
            runner._leave_unsettled("kiln", None, held[0])
            self.assertEqual(settle.call_count, 3)
            self.assertIs(settle.call_args.args[3], start)
            self.assertEqual(settle.call_args.args[-1], [write])
        self.assertNotIn("kiln", runner._unsettled)
        self.assertNotIn("kiln", runner._deferred_config)

    def test_two_launches_never_share_a_second(self):
        from supervisor import runner
        runner._last_launch.pop("wisp", None)
        seconds = []
        for _ in range(2):
            runner._distinct_second("wisp")
            seconds.append(runner._last_launch["wisp"])
        self.assertNotEqual(seconds[0], seconds[1])

    def test_the_mind_lock_is_reentrant_in_one_process(self):
        from shaft.state import mind_lock
        root = Path(tempfile.mkdtemp(prefix="shaft-lock-")).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        with mind_lock(root):
            with mind_lock(root):                                    # a write inside a write: no wait on itself
                pass

    def test_the_supervisors_commit_waits_for_the_agents_write_and_never_forever(self):
        import fcntl
        import os
        from supervisor import core
        root = Path(tempfile.mkdtemp(prefix="shaft-lock-")).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".tmp").mkdir()
        fd = os.open(root / ".tmp/mind-writes.lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)                               # the agent is writing
        said = []
        with mock.patch.object(core, "MIND_LOCK_WAIT_S", 0.2), mock.patch.object(core, "log", said.append):
            with core.mind_writes(root):
                pass
        os.close(fd)
        self.assertIn("committed without it", said[0])


class MindWritesTest(unittest.TestCase):
    def test_two_processes_appending_long_episodes_never_interleave(self):
        """A guard: each episode goes out as one write under the mind lock, whatever the buffering does."""
        import subprocess
        root = Path(tempfile.mkdtemp(prefix="shaft-mind-")).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        template = Path(__file__).resolve().parents[2] / "template"
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from shaft.state import State\n"
                "s = State(sys.argv[2])\n"
                "for i in range(40): s.append_episode({'kind': 'talk', 'who': sys.argv[3], 'content': 'x' * 200000})\n")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(template), str(root), w]) for w in "ab"]
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        lines = [json.loads(l) for f in (root / "memory/episodes").glob("*.jsonl") for l in f.read_text().splitlines()]
        self.assertEqual(sorted(r["who"] for r in lines), ["a"] * 40 + ["b"] * 40)

    def test_the_writing_tools_take_the_mind_lock(self):
        from shaft import tools
        self.assertIn("rewrite_facts", tools.MIND_WRITES)
        self.assertIn("commit_to", tools.MIND_WRITES)
        self.assertNotIn("read_file", tools.MIND_WRITES)


if __name__ == "__main__":
    unittest.main()

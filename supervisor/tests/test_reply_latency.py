"""Reply latency (2026-12-14): an instance's answers took two minutes at the median, and nothing said whether a queue,
the model or a tool held them.
- Every reply carries a breakdown measured from the agent's own events: logged, kept in reply_timings.jsonl, sent to
  the web chat in the stream's last chunk, stored on the answer and shown under it.
- A settle that holds a reply logs its phases (core.timed_phases): one held a reply for nine minutes, unexplained.
- The promise source check reads only the episode days it needs: it read all 415 MB, 17 s on a loaded Mac, inside the
  settle a paused cycle runs before the reply; its verdicts are the same."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import api, web_chat
from supervisor.tests import test_api as ta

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


if __name__ == "__main__":
    unittest.main()

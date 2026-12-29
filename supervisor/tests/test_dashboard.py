"""`shaft top`'s snapshot: state and what each instance is doing right now (the operator, 2026-10-13)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from supervisor import dashboard


class InstanceStateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="shaft-inst-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / ".tmp").mkdir()
        (self.root / "config.env").write_text('LLM_BASE_URL="broker"\nLLM_MODEL="openrouter/xiaomi/mimo-v2.6-pro"\n'
                                              "WAKE_INTERVAL_MINUTES=30\n")
        self.patches = [mock.patch.object(dashboard, "instance_root", return_value=self.root),
                        mock.patch("supervisor.core.instance_root", return_value=self.root),
                        mock.patch("supervisor.runner.busy_with", return_value="live since 13:47"),
                        mock.patch("supervisor.runner.open_conversations", return_value={}),
                        mock.patch.object(dashboard, "paused", return_value=False),
                        mock.patch.object(dashboard, "_usd_today", return_value=0.01),
                        mock.patch.object(dashboard, "_judged", return_value=(3, 1.0, 2.0))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def write_activity(self, pid: int, **fields):
        (self.root / ".tmp" / "activity.json").write_text(json.dumps({"pid": pid, "ts": time.time() - 4, **fields}))

    def test_what_it_is_doing_now_and_its_goal(self):
        self.write_activity(os.getpid(), phase="tool", tool="fetch_page", args='{"url": "https://example.org"}',
                            goal="Run the rogue-AI watch")
        s = dashboard.instance_state("wisp")
        self.assertEqual(s["state"], "in a cycle")
        self.assertTrue(s["doing"].startswith('fetch_page {"url": "https://example.org"} · '))
        self.assertEqual(s["goal"], "Run the rogue-AI watch")
        self.assertEqual((s["model"], s["every"]), ("cloud mimo-v2.6-pro", "30 min"))

    def test_live_activity_reads_goal_and_start_without_spend(self):
        cycle = {"pid": os.getpid(), "ts": 100, "phase": "thinking", "step": 1, "goal": "Check figures"}
        (self.root / ".tmp/cycle.json").write_text(json.dumps(cycle))
        self.assertEqual(dashboard.activity(self.root), cycle)
        with mock.patch.object(dashboard, "_usd_today") as spend:
            state = dashboard.live_activity("example", now=104)
            self.assertEqual((state["state"], state["since"], state["doing"], state["goal"]),
                             ("in a cycle", "13:47", "thinking (step 1) · 4s", "Check figures"))
            spend.assert_not_called()

    def test_resumed_cycle_ignores_leftover_paused_phase(self):
        pid = os.getpid()
        tmp = self.root / ".tmp"
        cycle = {"pid": pid, "ts": 100, "phase": "paused", "goal": "Check figures"}
        (tmp / "cycle.json").write_text(json.dumps(cycle))
        state = dashboard.live_activity("example", now=400)
        self.assertEqual((state["state"], state["doing"], state["goal"]),
                         ("in a cycle", "", "Check figures"))
        (tmp / f"paused-{pid}").touch()
        self.assertEqual(dashboard.live_activity("example", now=400)["state"], "live paused for a conversation")

    def test_newer_reply_wins_until_its_process_exits(self):
        pid, reply = os.getpid(), os.getpid() + 1
        tmp = self.root / ".tmp"
        cycle = {"pid": pid, "ts": 100, "phase": "paused", "goal": "Check figures"}
        (tmp / "cycle.json").write_text(json.dumps(cycle))
        (tmp / f"paused-{pid}").touch()
        alive = {pid, reply}
        with mock.patch.object(dashboard, "_alive", side_effect=alive.__contains__):
            self.write_activity(reply, ts=99, phase="thinking")
            self.assertEqual(dashboard.activity(self.root), cycle)
            self.write_activity(reply, ts=101, phase="thinking")
            self.assertEqual(dashboard.activity(self.root), {"pid": reply, "ts": 101, "phase": "thinking"})
            alive.remove(reply)
            self.assertEqual(dashboard.activity(self.root), cycle)

    def test_cycle_goal_survives_activity_rewritten_during_pause_and_resume(self):
        pid = os.getpid()
        tmp = self.root / ".tmp"
        (tmp / "cycle.json").write_text(json.dumps({"pid": pid, "started": time.time(), "goal": "Check figures"}))
        self.write_activity(pid, phase="thinking", goal="Check figures")
        self.assertEqual(dashboard.live_activity("example")["goal"], "Check figures")
        marker = tmp / f"paused-{pid}"
        marker.touch()
        self.write_activity(pid + 1, phase="thinking")
        self.assertEqual(dashboard.live_activity("example")["state"], "live paused for a conversation")
        self.assertEqual(dashboard.running_cycle(self.root)["goal"], "Check figures")
        marker.unlink()
        self.write_activity(pid, phase="thinking")
        self.assertEqual(dashboard.live_activity("example")["goal"], "Check figures")

    def test_running_cycle_tolerates_malformed_status_fields(self):
        path = self.root / ".tmp/cycle.json"
        for value in (None, [], {}, {"pid": True}, {"pid": -1}, {"pid": "1"}, {"pid": 1 << 100}):
            with self.subTest(value=value):
                path.write_text(json.dumps(value))
                self.assertIsNone(dashboard.running_cycle(self.root))
        for started in (None, {}, True, "invalid", 1e100):
            with self.subTest(started=started):
                path.write_text(json.dumps({"pid": os.getpid(), "started": started, "goal": []}))
                self.assertEqual(dashboard.running_cycle(self.root), {"goal": "", "started": None, "paused": False})

    def test_codex_and_self_hosted_instances_are_not_labeled_cloud(self):
        cases = [("broker", "codex/gpt-6.1-sol", "Codex gpt-6.1-sol"),
                 ("broker", "racer/bonsai2", "self-hosted bonsai2"),
                 ("broker", "openrouter/xiaomi/mimo-v2.6-pro", "cloud mimo-v2.6-pro"),
                 ("http://127.0.0.1:8780/v1", "racer/bonsai2", "bonsai2")]
        with mock.patch("supervisor.selfhosted.SERVERS", {"racer": {"url": "http://racer:8080/v1"}}):
            for base_url, model, expected in cases:
                with self.subTest(base_url=base_url, model=model):
                    cfg = {"LLM_BASE_URL": base_url, "LLM_MODEL": model}
                    with mock.patch.object(dashboard, "instance_config", return_value=cfg):
                        self.assertEqual(dashboard.instance_state("wisp")["model"], expected)

    def test_its_judgments_are_read_once_for_both_scores(self):
        """Regression (2026-10-26): _judged and _value each parsed the judgment ledgers — twice per instance on every
        overview the web service builds. One read feeds both, with the same scores."""
        rows = [{"criterion_met": "yes", "difficulty": 5, "value": 4}, {"criterion_met": "partial", "difficulty": 2,
                                                                         "value": 2}]
        with mock.patch.object(dashboard, "_judged", self.patches[-1].temp_original), \
                mock.patch("supervisor.metrics.judgments", return_value=rows) as read:
            s = dashboard.instance_state("wisp")
        self.assertEqual(read.call_count, 1)
        self.assertEqual((s["judged"], s["success"], s["achieved"], s["value"]), (2, 0.75, 3.0, 3.0))
        with mock.patch.object(dashboard, "_judged", self.patches[-1].temp_original), \
                mock.patch("supervisor.metrics.judgments", side_effect=OSError("unreadable")):
            s = dashboard.instance_state("wisp")
        self.assertEqual((s["judged"], s["success"], s["achieved"], s["value"]), (0, None, None, None))

    def test_a_dead_process_activity_is_not_shown(self):
        self.write_activity(2 ** 22 + 4321, phase="thinking", step=3, goal="old")
        self.assertEqual(dashboard.activity(self.root), {})
        s = dashboard.instance_state("wisp")
        self.assertEqual((s["doing"], s["goal"]), ("", ""))

    def test_malformed_status_is_not_shown(self):
        pid = os.getpid()
        for filename in ("activity.json", "cycle.json"):
            path = self.root / ".tmp" / filename
            for value in (None, [], {}, {"pid": pid}, {"pid": pid, "ts": {}}, {"pid": pid, "ts": True},
                          {"pid": pid, "ts": "100"}, {"pid": pid, "ts": float("inf")}, {"pid": pid, "ts": 10**400},
                          {"pid": 0, "ts": 100}, {"pid": True, "ts": 100}, {"pid": str(pid), "ts": 100},
                          {"pid": 1 << 100, "ts": 100}):
                with self.subTest(filename=filename, value=value):
                    path.write_text(json.dumps(value))
                    self.assertEqual(dashboard.activity(self.root), {})
            path.write_text("{")
            self.assertEqual(dashboard.activity(self.root), {})
            path.unlink()
            target = self.root / "status.json"
            target.write_text(json.dumps({"pid": pid, "ts": 100}))
            path.symlink_to(target)
            self.assertEqual(dashboard.activity(self.root), {})
            path.unlink()

    def test_a_cycle_paused_for_a_conversation(self):
        self.write_activity(os.getpid(), phase="paused")
        (self.root / ".tmp" / f"paused-{os.getpid()}").write_text("1")
        self.assertEqual(dashboard.instance_state("wisp")["state"], "live paused for a conversation")


class EventsTest(unittest.TestCase):
    def test_noise_is_left_out_and_times_are_short(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-sup-"))
        self.addCleanup(shutil.rmtree, sup, True)
        (sup / "supervisor.log").write_text(
            "[2026-10-13 13:00:00] first line is cut\n[2026-10-13 13:00:01] api \"GET /v1/models HTTP/1.1\" 200 -\n"
            "[2026-10-13 13:00:02] shaft: live paused — the operator opened a conversation\n")
        with mock.patch.object(dashboard, "SUP_DIR", sup):
            self.assertEqual(dashboard.events(), ["13:00:02 shaft: live paused — the operator opened a conversation"])


if __name__ == "__main__":
    unittest.main()

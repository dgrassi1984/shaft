"""The web UI's per-instance Commitments page: scheduled jobs, open promises, notices, escaping, and error isolation."""
from __future__ import annotations

import json
import unittest
from unittest import mock

from supervisor import commitments, jobs, web_commitments
from supervisor.tests.test_web_pages import PagesTest


class CommitmentsPageTest(PagesTest):
    def setUp(self):
        super().setUp()
        self.root = self.inst / "wisp"
        (self.root / "memory").mkdir(parents=True)
        for p in (mock.patch.object(jobs, "SUP_DIR", self.sup),
                  mock.patch.object(jobs, "instance_root", side_effect=lambda n: self.inst / n),
                  mock.patch.object(jobs, "uncommitted", return_value=set())):
            p.start()
            self.addCleanup(p.stop)

    def _add_plugin(self, name: str, description: str, every_minutes: int, **sched) -> None:
        folder = self.root / "plugins" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "plugin.json").write_text(json.dumps({
            "name": name, "description": description,
            "schedule": {"every_minutes": every_minutes, **sched},
        }))
        (folder / "main.py").write_text("def run(args):\n    return ''\n")

    def _seed_commitments(self, rows: list[dict], settled_id: str = "") -> None:
        lines = [json.dumps({"event": "made", "at": "2026-11-03T13:00:00", "source": "cycle",
                             "criterion": "Verified", **row}) for row in rows]
        if settled_id:
            lines.append(json.dumps({"event": "settled", "id": settled_id, "at": "2026-11-03T13:30:00",
                                     "status": "kept", "evidence": "Done"}))
        (self.root / "memory" / "commitments.jsonl").write_text("\n".join(lines) + "\n")

    def test_route_renders_recurring_promises_notices_and_nav_links(self):
        self._add_plugin("watch", "Check updates", 10, can_wake=True)
        self._add_plugin("daily-brief", "Morning summary", 1440, publishes={"notes/brief.md": "brief.md"})
        self._add_plugin("weekly-audit", "Audit logs", 7 * 1440)
        declared, _ = jobs.declared("wisp", self.root)
        hashes = {j["plugin"]: j["hash"] for j in declared}
        (self.sup / "jobs").mkdir(parents=True, exist_ok=True)
        (self.sup / "jobs" / "state.json").write_text(json.dumps({"jobs": {"wisp": {
            "watch": {"last_start": "2026-11-03T14:00:00", "last_ok": "2026-11-03T14:00:00",
                      "fails": 0, "hash": hashes["watch"]},
            "daily-brief": {"last_start": "2026-11-03T08:00:00", "last_ok": "2026-11-02T08:00:00",
                            "fails": 4, "hash": hashes["daily-brief"], "last_error": "exit 1: boom"},
            "weekly-audit": {"last_start": None, "fails": 0, "hash": hashes["weekly-audit"]},
        }}}))
        (self.sup / "jobs" / "wisp.jsonl").write_text("\n".join([
            json.dumps({"ts": "2026-11-03T14:00:00", "plugin": "watch", "seconds": 1.2,
                        "exit": 0, "timed_out": False, "delivered": True, "wake": True}),
            json.dumps({"ts": "2026-11-03T08:00:00", "plugin": "daily-brief", "seconds": 3.5,
                        "exit": 1, "timed_out": False, "error": "exit 1: boom"}),
        ]) + "\n")
        self._seed_commitments([
            {"id": "c1103-1300-1", "promise": "Send weekly report", "due": "2026-11-04T09:00:00",
             "made_to": "operator", "criterion": "Report in inbox"},
            {"id": "c1103-1300-2", "promise": "Tidy scratch notes", "due": "2099-11-05",
             "made_to": "self", "criterion": "Scratch folder empty"},
            {"id": "c1103-1300-3", "promise": "Already done", "due": "2099-11-06",
             "made_to": "operator", "criterion": "Sent"},
        ], settled_id="c1103-1300-3")

        for path in ("/i/wisp/commitments",):
            body = self.get(path)
            # Sections and shared frame
            self.assertIn("<h2>Recurring</h2>", body)
            self.assertIn("<h2>Promises</h2>", body)
            self.assertIn('href="/i/wisp/commitments" class="on"', body)
            # Recurring jobs: failing first, frequencies in words, back-off, error + runs in <details>
            self.assertLess(body.index("daily-brief"), body.index("watch"))
            for text in ("daily-brief", "Morning summary", "daily", "every 10 min", "weekly",
                         "2026-11-03 14:00", "2026-11-03 14:10", "not run yet",
                         '<tr class="failing">', "4 failures in a row", "Last error", "exit 1: boom",
                         "Recent runs (1", "sent a message", "asked to wake it"):
                self.assertIn(text, body, f"{path}: {text!r} missing")
            # Promises: overdue and open, to you / to itself, criterion, settled omitted
            for text in ("Send weekly report", '<tr class="overdue">', "overdue", "to you", "Report in inbox",
                         "Tidy scratch notes", "2099-11-05", "to itself", "Scratch folder empty"):
                self.assertIn(text, body, f"{path}: {text!r} missing")
            self.assertNotIn("Already done", body)
            # No double-escaped markup of our own making
            for tag in ("&lt;ul", "&lt;li", "&lt;span", "&lt;div", "&lt;table", "&lt;details", "&lt;time"):
                self.assertNotIn(tag, body, f"{path} shows {tag}")

        # Unknown instance -> 404; unpaired browser -> 403
        self.get("/i/nobody/commitments", 404)
        self.assertEqual(self.req("/i/wisp/commitments").status, 403)

        # Navigation links from instance tabs and chat ⋯ menu
        self.assertIn('href="/i/wisp/commitments"', self.get("/i/wisp"))
        with mock.patch("supervisor.docs.listing", return_value=[]), \
                mock.patch("supervisor.artifacts.listing", return_value=[]):
            self.assertIn('href="/i/wisp/commitments"', self.get("/i/wisp/chat"))

    def test_backoff_shown_when_interval_increases(self):
        fake = {"jobs_off": False, "not_run": ["plugins/bad: invalid schedule"], "changing": ["draft-job"],
                "jobs": [{"plugin": "poller", "description": "Poll feed", "every_minutes": 10,
                          "now_every_minutes": 40, "can_wake": False, "long": False, "publishes": [],
                          "last_run": "2026-11-03T14:00:00", "last_ok": "2026-11-03T13:00:00",
                          "next_run": "2026-11-03T14:40:00", "running_since": None, "fails": 4,
                          "last_error": "timeout", "state": "failing", "recent": {"runs": 4, "failed": 4},
                          "runs": [{"at": "2026-11-03T14:00:00", "outcome": "failed", "seconds": 120.0,
                                    "delivered": False, "woke": False, "published": [], "error": "timeout"}]}]}
        with mock.patch.object(jobs, "listing", return_value=fake):
            body = self.get("/i/wisp/commitments")
        for text in ("every 10 min", "now every 40 min", "back-off every 40 min", "4 failures in a row",
                     "<h2>Notices</h2>", "plugins/bad: invalid schedule", "draft-job is being changed"):
            self.assertIn(text, body)

        fake_off = {**fake, "jobs_off": True}
        with mock.patch.object(jobs, "listing", return_value=fake_off):
            off_body = self.get("/i/wisp/commitments")
        self.assertIn("Scheduled jobs are switched off: none of them runs.", off_body)

    def test_escaping_of_instance_written_text(self):
        evil = '<script>alert("xss")</script>'
        self._add_plugin("watch", f"Desc {evil}", 10)
        declared, _ = jobs.declared("wisp", self.root)
        (self.sup / "jobs").mkdir(parents=True, exist_ok=True)
        (self.sup / "jobs" / "state.json").write_text(json.dumps({"jobs": {"wisp": {
            "watch": {"last_start": "2026-11-03T14:00:00", "fails": 1,
                      "hash": declared[0]["hash"], "last_error": f"err {evil}"},
        }}}))
        (self.sup / "jobs" / "wisp.jsonl").write_text(json.dumps({
            "ts": "2026-11-03T14:00:00", "plugin": "watch", "seconds": 0.5,
            "exit": 1, "timed_out": False, "error": f"run {evil}",
        }) + "\n")
        self._seed_commitments([{
            "id": "c1103-1300-9", "promise": f"Promise {evil}", "due": "2099-11-05",
            "made_to": "operator", "criterion": f"Crit {evil}",
        }])
        body = self.get("/i/wisp/commitments")
        self.assertNotIn(evil, body)
        self.assertNotIn("<script>alert", body)
        escaped = "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;"
        for prefix in ("Desc ", "err ", "run ", "Promise ", "Crit "):
            self.assertIn(prefix + escaped, body)

    def test_error_on_either_side_does_not_take_page_down(self):
        self._add_plugin("watch", "Healthy job", 60)
        self._seed_commitments([{
            "id": "c1103-1300-1", "promise": "Surviving promise", "due": "2099-11-05",
            "made_to": "operator", "criterion": "Still visible",
        }])
        for err in (OSError("jobs unreadable"), SystemExit("missing worktree")):
            with mock.patch.object(jobs, "listing", side_effect=err):
                body = self.get("/i/wisp/commitments")
            self.assertIn(f"Could not read scheduled jobs: {type(err).__name__}: {err}", body)
            self.assertIn("Surviving promise", body)

        with mock.patch.object(commitments, "ledger", side_effect=ValueError("corrupt ledger")):
            body = self.get("/i/wisp/commitments")
        self.assertIn("Could not read promises: ValueError: corrupt ledger", body)
        self.assertIn("watch", body)
        self.assertIn("Healthy job", body)
        self.assertIn("every hour", body)

    def test_frequency_words(self):
        cases = [(0, "continuously"), (10, "every 10 min"), (60, "every hour"), (360, "every 6 h"),
                 (1440, "daily"), (4320, "every 3 days"), (10080, "weekly"), (20160, "every 2 weeks")]
        for minutes, want in cases:
            self.assertEqual(web_commitments.frequency(minutes), want)


if __name__ == "__main__":
    unittest.main()

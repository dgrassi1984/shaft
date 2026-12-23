"""Scheduled jobs: an instance's own plugins, run on the timer their manifest declares, in the job
sandbox, their output delivered to its inbox, a wake started only when the job may and the run asks. The real
sandbox runs the plugins; only the scheduler's children are fakes."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import core, jobs
from supervisor.tests.test_idle_exit import IsolatedCase, NOW

TEMPLATE = Path(__file__).resolve().parents[2] / "template"


class JobCase(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="shaft-jobs-")).resolve()
        self.addCleanup(shutil.rmtree, self.project, True)
        self.sup = self.project / ".supervisor"
        self.root = self.project / "instances" / "wisp"
        git = lambda *a, cwd=self.project: subprocess.run(["git", "-C", str(cwd), *a], check=True,  # noqa: E731
                                                           capture_output=True)
        git("init", "-q")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "main")
        git("worktree", "add", "-q", "--orphan", "-b", "instance/wisp", str(self.root))
        self.git = lambda *a: git("-c", "user.name=t", "-c", "user.email=t@t", *a, cwd=self.root)  # noqa: E731
        shutil.copytree(TEMPLATE / "shaft", self.root / "shaft", ignore=shutil.ignore_patterns("__pycache__"))
        for d in ("notes", "memory", "inbox", "plugins"):
            (self.root / d).mkdir()
        (self.root / "config.env").write_text('OPERATOR_NAME="the operator"\n')
        for p in (mock.patch.object(core, "SUP_DIR", self.sup), mock.patch.object(jobs, "SUP_DIR", self.sup),
                  mock.patch.object(core, "INSTANCES", self.project / "instances"),
                  mock.patch.object(core, "secrets_env", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def plugin(self, name: str, body: str, schedule: dict | None = None, commit: bool = True, **extra) -> None:
        d = self.root / "plugins" / name
        d.mkdir(parents=True, exist_ok=True)
        spec = {"name": name, "description": "test", "parameters": {"type": "object", "properties": {}}, **extra}
        if schedule is not None:
            spec["schedule"] = schedule
        (d / "plugin.json").write_text(json.dumps(spec))
        (d / "main.py").write_text(textwrap.dedent(body))
        if commit:   # a job runs only committed code, as a cycle's commit leaves it
            self.git("add", "-A", "--", f"plugins/{name}")
            self.git("commit", "-q", "-m", f"plugin {name}")

    def inbox(self) -> list[str]:
        return [p.read_text() for p in sorted((self.root / "inbox").glob("*.md"))]

    def rows(self) -> list[dict]:
        path = self.sup / "jobs" / "wisp.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.is_file() else []


class FixedJobTest(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.name = self.root.name
        plugin = self.root / "plugins" / "watch"
        plugin.mkdir(parents=True)
        (plugin / "main.py").write_text("def run(): return ''")
        (plugin / "plugin.json").write_text(json.dumps({"schedule": {"every_minutes": 15}}))
        self.enterContext(mock.patch.object(jobs, "uncommitted", return_value=set()))
        self.job = jobs.declared(self.name)[0][0]
        self.last_ok = (NOW - timedelta(hours=2)).isoformat()
        self.last_start = (NOW - timedelta(hours=1)).isoformat()
        self.hash = self.job["hash"]
        jobs._log_row(self.name, {"ts": self.last_ok, "plugin": "watch", "hash": self.hash, "exit": 0})
        for minutes in (30, 15, 0):
            jobs._log_row(self.name, {"ts": (datetime.fromisoformat(self.last_start) - timedelta(minutes=minutes)).isoformat(),
                                     "plugin": "watch", "hash": self.hash, "exit": 1, "error": "broken"})
        jobs._update(self.name, "watch", hash=self.hash, fails=3, last_ok=self.last_ok,
                     last_start=self.last_start, last_error="broken", status="failed")

    def test_fixed_clears_backoff_and_historical_state_but_preserves_runs(self):
        before = jobs.listing(self.name)["jobs"][0]
        self.assertEqual((before["state"], before["fails"], before["now_every_minutes"]), ("failing", 3, 30))
        with mock.patch.object(jobs, "datetime", wraps=datetime) as clock, \
                mock.patch.object(jobs, "uncommitted", return_value={"watch"}):
            clock.now.return_value = NOW
            jobs.mark_fixed(self.name, "watch", "  repaired\n checked " + "x" * 400)
        after = jobs.listing(self.name)["jobs"][0]
        self.assertEqual((after["state"], after["fails"], after["now_every_minutes"], after["last_error"]),
                         ("ok", 0, 15, None))
        for key in ("last_run", "last_ok", "recent", "runs"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(jobs.entry(self.name, "watch"), {"hash": self.hash, "fails": 0, "last_ok": self.last_ok,
                         "last_start": self.last_start, "last_error": None, "status": "fixed"})
        row = jobs._rows(self.name, None)[-1]
        self.assertEqual(row, {"ts": NOW.isoformat(), "plugin": "watch", "hash": self.hash,
                               "fixed": "repaired checked " + "x" * 282 + "…"})
        self.assertIsNone(jobs._listing_run(row))
        self.assertEqual(jobs.results_since(self.name, NOW - timedelta(seconds=1), set()), 0)
        self.assertEqual(jobs._entry_then(jobs._rows(self.name, None, NOW), "watch", self.hash)["fails"], 3)
        then = jobs._entry_then(jobs._rows(self.name, None, NOW + timedelta(seconds=1)), "watch", self.hash)
        self.assertEqual((then["fails"], then["last_ok"], then["last_error"], then["status"]),
                         (0, self.last_ok, None, "fixed"))
        self.assertIn("watch: marked fixed — repaired checked", jobs.describe(self.name, limit=1))
        self.assertNotIn("FAILED", jobs.describe(self.name, limit=1))
        with mock.patch.object(jobs, "_deliver") as deliver:
            jobs._report_intermittent(self.name, {"plugin": "watch", "hash": self.hash, "error": "broken"}, 120)
        self.assertIn("failed 3 out of its last 4 runs", deliver.call_args.args[2])

    def test_invalid_repairs_leave_state_and_log_unchanged(self):
        for changes, plugin, how, error in (
                ({}, "missing", "checked", "declared jobs: watch"),
                ({}, "watch", " \n ", "how must say"),
                ({"fails": 0}, "watch", "checked", "not failing"),
                ({"fails": 1, "hash": "old"}, "watch", "checked", "not failing"),
                ({"hash": self.hash, "running": self.last_start, "pid": os.getpid()},
                 "watch", "checked", "wait for its outcome")):
            jobs._update(self.name, "watch", **changes)
            state, rows = jobs.entry(self.name, "watch"), jobs._rows(self.name, None)
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                jobs.mark_fixed(self.name, plugin, how)
            self.assertEqual(jobs.entry(self.name, "watch"), state)
            self.assertEqual(jobs._rows(self.name, None), rows)

    def test_broker_replay_records_the_repair_without_writing_live_state_or_log(self):
        args = {"plugin": "watch", "how": "repair checked"}
        live = self.box()
        self.assertIn("job_fixed", {spec["function"]["name"] for spec in live.tool_specs()})
        live.run_kind = "talk"
        self.assertIn("job_fixed", {spec["function"]["name"] for spec in live.tool_specs()})
        live.unavailable = dict(jobs.OFF_IN_JOBS)
        self.assertIn("in a scheduled job", live.call("job_fixed", args)["error"])
        live.unavailable = {}
        replay = self.box(replay=True)
        state, rows = jobs.entry(self.name, "watch"), jobs._rows(self.name, None)
        result = replay.call("job_fixed", args)
        self.assertTrue(result["ok"], result)
        self.assertIn("simulated: not saved", replay.trace[-1]["tags"])
        self.assertIn("marked fixed — repair checked", replay.call("record", {"kind": "jobs"})["result"])
        self.assertIn("not failing", replay.call("job_fixed", args)["error"])
        self.assertEqual(jobs.entry(self.name, "watch"), state)
        self.assertEqual(jobs._rows(self.name, None), rows)
        self.assertEqual(live.call("job_fixed", args), result)

    def test_replay_refuses_a_job_running_at_the_replayed_time(self):
        jobs._log_row(self.name, {"ts": (NOW - timedelta(seconds=2)).isoformat(),
                                 "done": (NOW + timedelta(seconds=2)).isoformat(),
                                 "plugin": "watch", "hash": self.hash, "exit": 1})
        replay = self.box(replay=True)
        self.assertIn("wait for its outcome", replay.call("job_fixed", {"plugin": "watch", "how": "checked"})["error"])
        self.assertFalse(replay.sim_job_fixes)


class DeclaredTest(JobCase):
    def test_job_runs_on_its_interval_and_not_faster_than_the_floor(self):
        self.plugin("ok", "def run(): return ''", {"every_minutes": 15})
        self.plugin("fast", "def run(): return ''", {"every_minutes": jobs.MIN_MINUTES - 1})
        declared, problems = jobs.declared("wisp")
        self.assertEqual([j["plugin"] for j in declared], ["ok"])
        self.assertIn(f"outside {jobs.MIN_MINUTES}", problems[0])
        job, now = declared[0], datetime(2026, 10, 16, 12, 0)
        self.assertTrue(jobs.due("wisp", job, now))                         # never run: due
        jobs._update("wisp", "ok", last_start=now.isoformat())
        self.assertFalse(jobs.due("wisp", job, now + timedelta(minutes=14)))
        self.assertTrue(jobs.due("wisp", job, now + timedelta(minutes=15)))

    def test_listing_state_and_per_plugin_history(self):
        self.plugin("watch", "def run(): return ''",
                    {"every_minutes": 10, "can_wake": True, "long": True,
                     "publishes": {"notes/z.md": "z.md", "notes/a.md": "a.md"}},
                    description="  Watch\n\t" + "x" * 400)
        self.plugin("fresh", "def run(): return ''", {"every_minutes": 15}, description=7)
        self.plugin("changing", "def run(): return ''", {"every_minutes": 10}, commit=False)
        self.plugin("ordinary", "def run(): return ''", commit=False)
        self.plugin("bad", "def run(): return ''", {"every_minutes": "often"})
        job = next(j for j in jobs.declared("wisp")[0] if j["plugin"] == "watch")
        start = "2026-10-16T12:00:00"
        jobs._update("wisp", "watch", hash=job["hash"], fails=4, last_start=start,
                     last_ok="2026-10-16T11:00:00", last_error="e" * 600, running=start, pid=os.getpid())
        for i in range(52):
            jobs._log_row("wisp", {"plugin": "watch", "ts": (datetime.fromisoformat(start) + timedelta(minutes=i)
                                                            ).isoformat(), "exit": 1 if i < 4 else 0})
        for at, fields in (
            ("13:00:00", {"timed_out": True, "exit": None, "error": "e" * 300}),
            ("13:01:00", {"skipped": "busy"}),
            ("13:02:00", {"refused": "sandbox"}),
            ("13:03:00", {"timed_out": True, "resuming": True}),
            ("13:04:00", {"exit": 0, "seconds": 1.5, "delivered": True, "wake": True, "published": ["notes/a.md"]}),
        ):
            jobs._log_row("wisp", {"plugin": "watch", "ts": "2026-10-16T" + at, **fields})
        jobs._log_row("wisp", {"plugin": "fresh", "ts": start, "exit": 0})
        with mock.patch.object(jobs, "_rows", wraps=jobs._rows) as read:
            out = jobs.listing("wisp", runs=5)
        read.assert_called_once_with("wisp", None)
        self.assertEqual(out["changing"], ["changing"])
        self.assertIn("every_minutes must be a whole number", out["not_run"][0])
        self.assertFalse(out["jobs_off"])
        fresh, watch = out["jobs"]
        self.assertEqual((fresh["plugin"], fresh["state"], fresh["description"], fresh["next_run"]),
                         ("fresh", "not run yet", "", None))
        self.assertEqual(watch["description"], "Watch " + "x" * 293 + "…")
        self.assertEqual((watch["state"], watch["running_since"], watch["fails"]), ("running", start, 4))
        self.assertEqual((watch["every_minutes"], watch["now_every_minutes"], watch["next_run"]),
                         (10, 40, "2026-10-16T12:40:00"))
        self.assertEqual(watch["publishes"], ["notes/a.md", "notes/z.md"])
        self.assertEqual(watch["last_error"], "e" * 500)
        self.assertEqual(watch["recent"], {"runs": 50, "failed": 1})
        self.assertEqual([r["outcome"] for r in watch["runs"]], ["ok", "stopped", "refused", "skipped", "failed"])
        self.assertEqual(watch["runs"][0], {"at": "2026-10-16T13:04:00", "outcome": "ok", "seconds": 1.5,
                                           "delivered": True, "woke": True, "published": ["notes/a.md"], "error": None})
        self.assertEqual(watch["runs"][-1]["error"], "e" * 200)
        # Review 2026-12-21: last_start moves on a skipped tick; the last run is the newest run the log holds.
        self.assertEqual(watch["last_run"], "2026-10-16T13:04:00")
        # A long job that saved its place goes at the next tick: no interval-based next run.
        jobs._update("wisp", "watch", resume=True, running=None)
        watch = jobs.listing("wisp")["jobs"][1]
        self.assertEqual((watch["state"], watch["next_run"]), ("resuming", None))
        jobs._update("wisp", "watch", resume=None, running=start)
        jobs.set_jobs_off("wisp", True)
        self.assertEqual([j["state"] for j in jobs.listing("wisp")["jobs"]], ["off", "off"])
        jobs.set_jobs_off("wisp", False)
        jobs._update("wisp", "watch", running=None)
        self.assertEqual(jobs.listing("wisp")["jobs"][1]["state"], "failing")
        jobs._update("wisp", "watch", hash="old")
        watch = jobs.listing("wisp")["jobs"][1]
        self.assertEqual((watch["state"], watch["fails"], watch["now_every_minutes"]), ("ok", 0, 10))

    def test_listing_says_when_git_cannot_tell_what_is_committed(self):
        # Review 2026-12-21: declared() then runs no job and returns ([], []); the page must not read "nothing scheduled".
        self.plugin("watch", "def run(): return ''", {"every_minutes": 10})
        with mock.patch.object(jobs, "uncommitted", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "cannot tell which plugins are committed"):
                jobs.listing("wisp")

    def test_listing_tolerates_corrupt_state_and_log_rows(self):
        self.plugin("watch", "def run(): return ''", {"every_minutes": 10})
        jobs._update("wisp", "watch", hash=jobs.declared("wisp")[0][0]["hash"], fails="bad", last_start="bad",
                     running="bad", pid=10**100, last_error={}, last_ok=[])
        jobs._log_row("wisp", {"plugin": "watch", "ts": "bad", "exit": 1, "seconds": {}, "published": [1, "x"],
                              "error": []})
        with (self.sup / "jobs/wisp.jsonl").open("ab") as log:
            log.write(b"{torn\nnull\n\xff\n")
        watch = jobs.listing("wisp")["jobs"][0]
        self.assertEqual((watch["fails"], watch["next_run"], watch["running_since"], watch["last_error"]),
                         (0, None, None, None))
        self.assertEqual(watch["runs"], [{"at": "bad", "outcome": "failed", "seconds": None, "delivered": False,
                                          "woke": False, "published": ["x"], "error": None}])
        jobs._save_state({"jobs": None})
        self.assertEqual(jobs.listing("wisp")["jobs"][0]["state"], "not run yet")

    def test_an_uncommitted_plugin_waits_for_its_commit(self):
        # Regression (2026-10-16): wisp's watcher ran mid-conversation, half-written ("NameError: name 'broker' is not
        # defined"), and a plugin.json written before its main.py was reported to it as "no main.py".
        self.plugin("watch", "def run(): return 'v1'", {"every_minutes": 10})
        (self.root / "plugins" / "watch" / "main.py").write_text("def run(: broken mid-edit")
        (self.root / "plugins" / "half").mkdir()
        (self.root / "plugins" / "half" / "plugin.json").write_text(json.dumps(
            {"name": "half", "description": "x", "parameters": {"type": "object"}, "schedule": {"every_minutes": 10}}))
        self.assertEqual(jobs.declared("wisp"), ([], []))                 # neither runs, nothing is reported
        self.assertIn("watch: being changed (not committed yet)", jobs.describe("wisp"))
        self.assertEqual(jobs.run("wisp", "watch"), 2)
        self.git("checkout", "--", "plugins/watch")
        self.assertEqual([j["plugin"] for j in jobs.declared("wisp")[0]], ["watch"])

    def test_bad_manifest_skipped_and_reported_once(self):
        self.plugin("bad", "def run(): return ''", {"every_minutes": "often"})
        (self.root / "plugins" / "broken").mkdir()
        (self.root / "plugins" / "broken" / "plugin.json").write_text('{"name": "broken", "schedule": {')
        self.git("add", "-A", "--", "plugins/broken")
        self.git("commit", "-q", "-m", "broken")
        for _ in range(2):
            jobs.tick({}, datetime.now(), lambda args: self.fail("nothing should start"), ["wisp"], lambda n: "")
        self.assertEqual(len(self.inbox()), 1)                              # once, not every tick
        self.assertIn("every_minutes must be a whole number", self.inbox()[0])
        self.assertIn("plugins/broken/plugin.json does not parse", self.inbox()[0])

    def test_max_jobs_follows_the_knob(self):
        env = {k: v for k, v in os.environ.items() if k != "SHAFT_JOBS_MAX"}
        env["SHAFT_SUPERVISOR_DIR"] = str(self.project / "settings")
        for value, expected in ((None, "12"), ("17", "17")):
            with self.subTest(value=value):
                if value is not None:
                    env["SHAFT_JOBS_MAX"] = value
                out = subprocess.run([core.PYTHON, "-c", "from supervisor import jobs; print(jobs.MAX_JOBS)"],
                                     capture_output=True, text=True, check=True, env=env)
                self.assertEqual(out.stdout.strip(), expected)

    def test_at_most_twelve_jobs(self):
        for i in reversed(range(13)):
            self.plugin(f"p{i:02}", "def run(): return ''", {"every_minutes": 10})
        declared, problems = jobs.declared("wisp")
        self.assertEqual([j["plugin"] for j in declared], [f"p{i:02}" for i in range(12)])
        self.assertEqual(problems, ["13 scheduled plugins; at most 12 run — not run: p12"])
        started = []
        jobs.tick({}, datetime.now(), started.append, ["wisp"], lambda n: "")
        self.assertEqual(started, [["job", "run", "wisp", f"p{i:02}"] for i in range(12)])


class SchedulerTest(JobCase):
    def setUp(self):
        super().setUp()
        self.plugin("watch", "def run(): return ''", {"every_minutes": 10, "can_wake": True})
        self.started: list[list[str]] = []
        p = mock.patch("supervisor.autonomy.record")
        self.record = p.start()
        self.addCleanup(p.stop)

    def start(self, args):
        self.started.append(args)
        return object()

    def test_overrunning_job_is_skipped_not_stacked_and_logged(self):
        now = datetime(2026, 10, 16, 12, 0)
        children = {}
        jobs.tick(children, now, self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [["job", "run", "wisp", "watch"]])
        jobs._update("wisp", "watch", last_start=now.isoformat())
        with mock.patch.object(jobs, "log") as log:
            jobs.tick(children, now + timedelta(minutes=10), self.start, ["wisp"], lambda n: "")
        self.assertEqual(len(self.started), 1)                              # skipped, not stacked
        self.assertEqual(self.rows()[-1]["skipped"], "its previous run is still going")
        self.assertIn("skipped — its previous run is still going", log.call_args[0][0])
        del children["job wisp watch"]                                     # it ended: next one a full interval later
        jobs.tick(children, now + timedelta(minutes=15), self.start, ["wisp"], lambda n: "")
        self.assertEqual(len(self.started), 1)
        jobs.tick(children, now + timedelta(minutes=20), self.start, ["wisp"], lambda n: "")
        self.assertEqual(len(self.started), 2)

    def test_wake_only_when_declared_and_requested_coalesced_while_awake(self):
        job = jobs.declared("wisp")[0][0]
        self.assertEqual(jobs._outcome('{"message": "new mail", "wake": false}', job)[:2], ("new mail", False))
        self.assertEqual(jobs._outcome("plain text", job)[:2], ("plain text", False))
        self.assertEqual(jobs._outcome('{"message": "new mail", "wake": true}', job)[:2], ("new mail", True))
        no_wake = {**job, "can_wake": False}
        msg, wake, note, _ = jobs._outcome('{"message": "x", "wake": true}', no_wake)
        self.assertFalse(wake)
        self.assertIn("does not say can_wake: true", note)
        jobs.request_wake("wisp", "watch")
        jobs.request_wake("wisp", "watch")
        jobs.request_wake("wisp", "other")
        children = {"job wisp watch": (object(), 0)}                        # no job is due: only the wake is at stake
        jobs.tick(children, datetime.now(), self.start, ["wisp"], lambda n: "a cycle since 12:00")
        self.assertEqual(self.started, [])                                  # awake: kept
        jobs.tick(children, datetime.now(), self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [["wake", "wisp"]])                  # one wake for three requests
        self.record.assert_called_once_with("wake", "wisp")
        jobs.tick(children, datetime.now(), self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [["wake", "wisp"]])

    def test_paused_instance_runs_no_jobs_and_its_wake_is_dropped(self):
        jobs.request_wake("wisp", "watch")
        with mock.patch.object(core, "paused", lambda n: True):
            jobs.tick({}, datetime.now(), self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [])
        self.assertEqual(jobs.pending_wakes(), {})

    def test_operator_switch_off_holds(self):
        jobs.set_jobs_off("wisp", True)
        jobs.tick({}, datetime.now(), self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [])
        self.assertTrue(json.loads((self.sup / "tools" / "wisp.json").read_text())["jobs_off"])
        jobs.set_jobs_off("wisp", False)
        jobs.tick({}, datetime.now(), self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [["job", "run", "wisp", "watch"]])

    def test_no_jobs_during_a_battery_exam(self):
        # An exam runs in the instance's real folder and undoes every file created meanwhile: a message would be lost.
        jobs.tick({"battery wisp": (object(), 0)}, datetime.now(), self.start, ["wisp"], lambda n: "")
        self.assertEqual(self.started, [])


class RunTest(JobCase):
    """jobs.run under the real sandbox-exec, with a real broker."""

    def test_repaired_weekly_job_stayed_failed_last_time_until_its_next_run(self):
        name = self.root.name
        schedule = {"every_minutes": 7 * 24 * 60}
        self.plugin("weekly", "def run(): raise RuntimeError('broken')", schedule)
        self.assertEqual(jobs.run(name, "weekly"), 1)
        self.assertEqual(jobs.listing(name)["jobs"][0]["state"], "failing")
        self.plugin("weekly", "def run(): return ''", schedule, commit=False)
        jobs.mark_fixed(name, "weekly", "checked repair")
        self.git("add", "plugins/weekly/main.py")
        self.git("commit", "-q", "-m", "repair")
        fixed = jobs.listing(name)["jobs"][0]
        self.assertEqual((fixed["state"], fixed["fails"], fixed["last_ok"]), ("ok", 0, None))
        self.assertFalse(jobs.due(name, jobs.declared(name)[0][0], datetime.now()))
        self.plugin("weekly", "def run(): raise RuntimeError('new failure')", schedule)
        self.assertEqual(jobs.run(name, "weekly"), 1)
        failed = jobs.listing(name)["jobs"][0]
        self.assertEqual((failed["state"], failed["fails"]), ("failing", 1))

    def test_job_output_lands_in_inbox_and_empty_output_delivers_nothing(self):
        self.plugin("hello", "def run(who): return f'hello {who}'", {"every_minutes": 10, "args": {"who": "wisp"}})
        self.plugin("quiet", "def run(): return ''", {"every_minutes": 10})
        self.assertEqual(jobs.run("wisp", "hello"), 0)
        self.assertEqual(jobs.run("wisp", "quiet"), 0)
        self.assertEqual(len(self.inbox()), 1)
        self.assertIn("From: job hello (my own scheduled job", self.inbox()[0])
        self.assertIn("hello wisp", self.inbox()[0])
        self.assertEqual([(r["plugin"], r["delivered"]) for r in self.rows()], [("hello", True), ("quiet", False)])

    def test_job_writes_only_its_state_dir(self):
        self.plugin("writer", """
            import os, pathlib
            def run():
                out = []
                for rel in ("notes/x.md", "plugins/writer/evil.py", "memory/x.md", "config.env", "inbox/x.md",
                            os.environ["SHAFT_JOB_STATE"] + "/state.json", ".tmp/scratch"):
                    try:
                        pathlib.Path(rel).write_text("x")
                        out.append(f"{rel}: WROTE")
                    except OSError:
                        out.append(f"{rel}: refused")
                return "\\n".join(out)
            """, {"every_minutes": 10})
        self.assertEqual(jobs.run("wisp", "writer"), 0)
        report = self.inbox()[0]
        for rel in ("notes/x.md", "plugins/writer/evil.py", "memory/x.md", "config.env", "inbox/x.md"):
            self.assertIn(f"{rel}: refused", report)
        self.assertIn(".jobs/writer/state.json: WROTE", report)
        self.assertIn(".tmp/scratch: WROTE", report)
        self.assertEqual((self.root / "config.env").read_text(), 'OPERATOR_NAME="the operator"\n')

    def test_job_has_no_model_and_no_send_message(self):
        self.plugin("asker", """
            import json, os, urllib.request, urllib.error
            from shaft import broker
            def run():
                req = urllib.request.Request(os.environ["SHAFT_BROKER_URL"] + "/llm/v1/chat/completions",
                    data=b'{"model": "x", "messages": []}', headers={"X-Shaft-Token": os.environ["SHAFT_BROKER_TOKEN"],
                    "Content-Type": "application/json"})
                try:
                    urllib.request.urlopen(req, timeout=10)
                    model = "MODEL ANSWERED"
                except urllib.error.HTTPError as e:
                    model = f"model {e.code}: {json.load(e)['error']['message']}"
                try:
                    broker.call("send_message", to="operator", text="hi")
                    sent = "SENT"
                except broker.BrokerError as e:
                    sent = str(e)
                try:
                    broker.call("job_fixed", plugin="asker", how="checked")
                    fixed = "MARKED FIXED"
                except broker.BrokerError as e:
                    fixed = str(e)
                return model + "\\n" + sent + "\\n" + fixed
            """, {"every_minutes": 10})
        self.assertEqual(jobs.run("wisp", "asker"), 0)
        report = self.inbox()[0]
        self.assertIn("model 403: a scheduled job has no model", report)
        self.assertIn("send_message is not available in a scheduled job", report)
        self.assertIn("job_fixed is not available in a scheduled job", report)
        self.assertFalse((self.sup / "operator-inbox").exists())

    def test_job_mail_grant_applies(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.plugin("mailer", """
            import os
            from shaft import broker
            def run():
                try:
                    broker.call("mail_search", query="")
                    return "searched"
                except broker.BrokerError as e:
                    return os.environ.get("SHAFT_MAIL", "") + " | " + str(e)
            """, {"every_minutes": 10})
        self.assertEqual(jobs.run("wisp", "mailer"), 0)
        report = self.inbox()[0]
        self.assertIn("work/AssistantAccess", report)                         # granted: the job sees its grant …
        self.assertNotIn("no mail granted to you", report)                 # … and the tool is offered to it

    def test_three_consecutive_failures_send_only_the_backoff_report(self):
        self.plugin("flaky", "def run(): raise RuntimeError('upstream down')", {"every_minutes": 10})
        for _ in range(jobs.FAIL_REPORT):
            self.assertEqual(jobs.run("wisp", "flaky"), 1)
        report, = self.inbox()
        self.assertIn("failed 3 times in a row", report)
        self.assertIn("upstream down", report)
        self.assertEqual(jobs.run("wisp", "flaky"), 1)
        self.assertEqual(len(self.inbox()), 1, "a 4th failure in a row also sent the intermittent report (review)")
        job = jobs.declared("wisp")[0][0]
        e = jobs.entry("wisp", "flaky")
        self.assertEqual(e["fails"], jobs.FAIL_REPORT + 1)
        self.assertEqual(jobs.interval(job, e), timedelta(minutes=40))     # doubled past the third failure
        self.plugin("flaky", "def run(): return ''", {"every_minutes": 10})   # fixed, and committed
        self.assertEqual(jobs.run("wisp", "flaky"), 0)
        self.assertEqual(jobs.entry("wisp", "flaky")["fails"], 0)

    def log_flaky_history(self, rows, *, long=False):
        self.plugin("flaky", "def run(): raise RuntimeError('upstream down')", {"every_minutes": 10, "long": long})
        job = jobs.declared("wisp")[0][0]
        start = datetime.now() - timedelta(hours=5)
        for i, row in enumerate(rows):
            jobs._log_row("wisp", {"ts": (start + timedelta(minutes=i)).isoformat(timespec="seconds"),
                                   "plugin": "flaky", "hash": job["hash"], **row})

    def test_three_failures_in_ten_runs_send_an_intermittent_report(self):
        self.log_flaky_history([
            {"exit": 1}, {"exit": None, "timed_out": True},
            *[{"exit": 0}] * 4, {"exit": 1}, *[{"exit": 0}] * 3,
            {"exit": 1, "hash": "old"}, {"exit": 1, "plugin": "other"},
            {"skipped": "busy"}, {"refused": "sandbox unavailable"},
        ])
        self.assertEqual(jobs.run("wisp", "flaky"), 1)
        report, = self.inbox()
        self.assertIn("scheduled job flaky failed 3 out of its last 10 runs", report)
        self.assertIn("1 timed out, 2 exited non-zero", report)
        self.assertIn(f"Timeout in use is {jobs.TIMEOUT_S} s", report)
        self.assertIn("upstream down", report)

    def test_another_intermittent_failure_within_a_day_does_not_repeat_the_report(self):
        self.log_flaky_history([{"exit": 1}, {"exit": 0}, {"exit": 1}, {"exit": 0}])
        self.assertEqual(jobs.run("wisp", "flaky"), 1)
        report, = self.inbox()
        last_report = jobs.entry("wisp", "flaky")["last_intermittent_report"]
        self.assertEqual(jobs.run("wisp", "flaky"), 1)
        self.assertEqual(self.inbox(), [report])
        self.assertEqual(jobs.entry("wisp", "flaky")["last_intermittent_report"], last_report)

    def test_a_long_job_resuming_from_checkpoint_does_not_count_as_a_failure(self):
        self.log_flaky_history([{"exit": 1}, {"exit": 0}, {"exit": None, "timed_out": True, "resuming": True}],
                               long=True)
        self.assertEqual(jobs.run("wisp", "flaky"), 1)
        self.assertEqual(self.inbox(), [])

    def test_a_job_that_overruns_is_killed(self):
        self.plugin("slow", "import time\ndef run():\n    time.sleep(5)\n    return 'late'", {"every_minutes": 10})
        with mock.patch.object(jobs, "TIMEOUT_S", 1):
            self.assertEqual(jobs.run("wisp", "slow"), 1)
        self.assertTrue(self.rows()[-1]["timed_out"])
        self.assertEqual(self.inbox(), [])

    def test_wake_requested_by_a_run(self):
        self.plugin("waker", 'def run(): return {"message": "new tagged mail", "wake": True}',
                    {"every_minutes": 10, "can_wake": True})
        self.assertEqual(jobs.run("wisp", "waker"), 0)
        self.assertEqual(jobs.pending_wakes()["wisp"]["by"], ["waker"])
        self.assertIn("new tagged mail", self.inbox()[0])


if __name__ == "__main__":
    unittest.main()


class ConcurrentStateTest(unittest.TestCase):
    """Regression (2026-10-19): tundra's and wisp's `watcher` jobs ran in the same second. Both wrote
    .supervisor/jobs/state.json through one temp name, state.tmp; the second rename failed (FileNotFoundError) and
    tundra's job counted as failed. Unlocked, one process's update could also overwrite the other's."""

    def test_two_processes_updating_at_once_lose_nothing_and_never_fail(self):
        sup = Path(tempfile.mkdtemp(prefix="shaft-jobs-state-")).resolve()
        self.addCleanup(shutil.rmtree, sup, True)
        script = ("import sys\nfrom supervisor import jobs\n"
                  "for i in range(60): jobs._update(sys.argv[1], 'watcher', n=i)\n"
                  "jobs.request_wake(sys.argv[1], 'watcher')\n")
        env = {**__import__("os").environ, "SHAFT_SUPERVISOR_DIR": str(sup)}
        procs = [subprocess.Popen([core.PYTHON, "-c", script, name], cwd=core.PROJECT, env=env,
                                  stderr=subprocess.PIPE, text=True) for name in ("tundra", "wisp", "kiln")]
        errs = [p.communicate(timeout=60)[1] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0, 0], errs)
        st = json.loads((sup / "jobs" / "state.json").read_text())
        self.assertEqual({n: st["jobs"][n]["watcher"]["n"] for n in ("tundra", "wisp", "kiln")},
                         {"tundra": 59, "wisp": 59, "kiln": 59})                  # no update lost
        self.assertEqual(sorted(st["wake"]), ["kiln", "tundra", "wisp"])
        self.assertEqual(sorted(p.name for p in (sup / "jobs").glob("*.tmp")), [])


class ReplayRecordTest(JobCase):
    """Bug (review of #89): in a trial replay, record(kind="jobs") answered "(a replay does not see the job record)" —
    the instance learned it was being replayed (the class of group A's "This is a replay"). It now answers as a live
    record would have at the replayed cycle's start."""

    def test_a_replay_sees_the_job_record_as_it_stood_then_and_nothing_says_replay(self):
        import threading
        from supervisor import broker
        self.plugin("watch", "def run(): return ''", {"every_minutes": 15})
        (self.sup / "jobs").mkdir(parents=True)
        (self.sup / "jobs" / "wisp.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (
            {"ts": "2026-10-20T09:00:00", "plugin": "watch", "seconds": 1.0, "exit": 0, "timed_out": False},
            {"ts": "2026-10-20T10:00:00", "plugin": "watch", "seconds": 2.0, "exit": 1, "timed_out": False,
             "error": "exit 1: boom"},
            {"ts": "2026-10-20T12:00:00", "plugin": "watch", "seconds": 1.5, "exit": 0, "timed_out": False})))
        copy = self.project / "copy"                          # the replay's folder: a commit's tree, no git of its own
        shutil.copytree(self.root / "plugins", copy / "plugins")
        replay = broker.ReplayBroker("wisp", self.project, {}, self.project / "replay.log", state_root=copy,
                                     start_commit="a" * 40, as_of=datetime(2026, 10, 20, 11),
                                     cache={}, cache_lock=threading.Lock(), billed="trial-wisp",
                                     tools_log=self.project / "tools.log")
        text = replay._record("jobs")
        self.assertNotIn("replay", text.lower())
        self.assertIn("watch: every 15 min · last ok 2026-10-20T09:00:00 · 1 failure(s) in a row", text)
        self.assertIn("last error: exit 1: boom", text)
        self.assertIn("2026-10-20T10:00:00 watch: FAILED 2.0s", text)
        self.assertNotIn("2026-10-20T12:00:00", text)          # logged after the cycle began
        live = jobs.describe("wisp")                            # the same shape live, with what came since
        self.assertEqual(live.splitlines()[0], text.splitlines()[0])
        self.assertIn("  watch: every 15 min · ", live)          # (its state comes from the state file, not written here)
        self.assertIn("2026-10-20T12:00:00 watch: ok 1.5s", live)

    def replay_text(self, rows, at=datetime(2026, 10, 20, 11)):
        import threading
        from supervisor import broker
        (self.sup / "jobs").mkdir(parents=True, exist_ok=True)
        (self.sup / "jobs" / "wisp.jsonl").write_text("".join(r if isinstance(r, str) else json.dumps(r) + "\n"
                                                              for r in rows))
        copy = self.project / "copy"
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(self.root / "plugins", copy / "plugins")
        return broker.ReplayBroker("wisp", self.project, {}, self.project / "replay.log", state_root=copy,
                                   start_commit="a" * 40, as_of=at, cache={}, cache_lock=threading.Lock(),
                                   billed="trial-wisp", tools_log=self.project / "tools.log")._record("jobs")

    def test_a_run_still_going_at_the_cycle_start_is_not_shown(self):
        # Codex's review: rows carry their start; a run that started at 10:59 and ended at 11:01 had no outcome yet.
        self.plugin("watch", "def run(): return ''", {"every_minutes": 15})
        for row in ({"ts": "2026-10-20T10:59:30", "plugin": "watch", "seconds": 90, "exit": 1, "error": "late"},
                    {"ts": "2026-10-20T10:59:30", "plugin": "watch", "seconds": 1, "exit": 1, "error": "late",
                     "done": "2026-10-20T11:00:30"}):
            with self.subTest(row=row):
                text = self.replay_text([row])
                self.assertNotIn("late", text)
                self.assertIn("watch: every 15 min · not run yet", text)

    def test_a_schedule_change_restarts_the_failure_count_as_live(self):
        # Codex's review: three failures under schedule A were reported under the newly declared schedule B.
        self.plugin("watch", "def run(): return ''", {"every_minutes": 15})
        new = jobs.declared("wisp")[0][0]["hash"]
        old = [{"ts": f"2026-10-20T0{h}:00:00", "plugin": "watch", "seconds": 1, "exit": 1, "error": f"e{h}",
                "hash": "a" * 16} for h in (7, 8, 9)]
        self.assertNotIn("failure(s) in a row", self.replay_text(old))          # B has not failed yet
        once = old + [{"ts": "2026-10-20T10:00:00", "plugin": "watch", "seconds": 1, "exit": 1, "error": "b1",
                       "hash": new}]
        self.assertIn("· 1 failure(s) in a row", self.replay_text(once))

    def test_a_torn_or_undated_log_line_is_skipped(self):
        # Codex's review: one malformed line, a null row or a row without ts crashed the record.
        self.plugin("watch", "def run(): return ''", {"every_minutes": 15})
        rows = ["{torn\n", "null\n", json.dumps({"plugin": "watch", "exit": 0}) + "\n",
                json.dumps({"ts": "2026-10-20T08:00:00", "plugin": "watch", "seconds": 1e309, "exit": 1}) + "\n",
                {"ts": "2026-10-20T09:00:00", "plugin": "watch", "seconds": 1, "exit": 0}]
        self.assertIn("last ok 2026-10-20T09:00:00", self.replay_text(rows))
        self.assertIn("2026-10-20T09:00:00 watch: ok 1s", jobs.describe("wisp", limit=2))   # live: tail, then parse

    def test_a_run_logs_when_its_outcome_was_known_and_its_schedule(self):
        self.plugin("watch", "def run(): return ''", {"every_minutes": 15})
        jobs.run("wisp", "watch")
        row = self.rows()[-1]
        self.assertGreaterEqual(row["done"], row["ts"])
        self.assertEqual(row["hash"], jobs.declared("wisp")[0][0]["hash"])

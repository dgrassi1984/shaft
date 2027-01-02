"""`shaft kill` and `shaft delete`."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import api, battery, core, delete, jobs, kill, metrics, mind, order, reminders, telegram, thread_groups, trial, urgent_alerts
from supervisor.kill import Proc
from supervisor.runner import run_lock
from supervisor.tests.process_helpers import WATCH_PARENT

PY = sys.executable


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout


class TargetsTest(unittest.TestCase):
    """Which processes a kill signals: the instance's own, never the supervisor's or the operator's."""

    root = Path("/p/instances/kdx")

    def table(self, *rows) -> dict[int, Proc]:
        return {pid: Proc(pid, ppid, cmd, cwd) for pid, ppid, cmd, cwd in rows}

    def test_the_agent_and_what_it_started_never_its_holder(self):
        procs = self.table((10, 1, f"{PY} -E -s -m supervisor wake kdx", "/p"),
                           (11, 10, f"{PY} -E -s -m shaft live", str(self.root)),
                           (12, 11, "/bin/sh -c sleep 99", "/tmp"),            # below the agent: whatever its folder
                           (20, 1, "-zsh", str(self.root)),                  # the operator's shell in that folder
                           (21, 20, "vim notes/a.md", str(self.root / "notes")),
                           (30, 1, f"{PY} -E -s -m supervisor api serve", "/p"),
                           (31, 30, f"{PY} -E -s -m shaft serve", "/p/instances/kdx-2"))   # another instance
        self.assertEqual(kill.targets("kdx", procs, self.root), ([11, 12], []))

    def test_the_gate_checking_a_finished_run_is_left_to_finish(self):
        # Killing the gate's tests would fail the gate and revert the run's code; while the agent is alive the same
        # command is one of its `run` commands, and goes.
        gate = (31, 30, f"{PY} -E -s -m unittest discover -s tests -t .", str(self.root))
        plug = (32, 30, f"{PY} -E -s -m shaft.plugin_runner --check", str(self.root))
        holder = (30, 1, f"{PY} -E -s -m supervisor wake kdx", "/p")
        self.assertEqual(kill.targets("kdx", self.table(holder, gate, plug), self.root), ([], []))
        agent = (33, 30, f"{PY} -E -s -m shaft live", str(self.root))
        self.assertEqual(kill.targets("kdx", self.table(holder, gate, plug, agent), self.root)[0], [31, 32, 33])

    def test_the_gates_test_runner_is_not_a_supervisor_holding_a_run_20261027(self):
        # Regression: `python -m supervisor.gate_suite` matched SUPERVISOR, so what it started
        # in an instance's folder looked like that instance's agent — the kill test's stand-in operator shell, whose
        # parent is the test runner, was stopped (-15) in the shared part and passed under `-m unittest`.
        runner = (80, 1, f"{PY} -E -s -m supervisor.gate_suite shared", "/p/.supervisor/gate-tests/ab/shaft")
        shell = (81, 80, "sleep 60", str(self.root))
        self.assertEqual(kill.targets("kdx", self.table(runner, shell), self.root), ([], []))
        self.assertIsNone(kill.SUPERVISOR.search(runner[2]))
        self.assertIsNotNone(kill.GATE.search(runner[2]))
        self.assertIsNotNone(kill.GATE.search(f"{PY} -E -s -m supervisor.gate_suite instance --nonce-stdin"))
        for still in ("-m supervisor wake kdx", "-m supervisor.talk_ui kdx", "-m supervisor.gate_suitex"):
            self.assertIsNotNone(kill.SUPERVISOR.search(f"{PY} -E -s {still}"), still)

    def test_a_battery_gets_its_own_sigterm_not_its_exam(self):
        procs = self.table((40, 1, f"{PY} -E -s -m supervisor battery run kdx --until 05:00", "/p"),
                           (41, 40, f"{PY} -E -s -m shaft exam", str(self.root)),
                           (42, 1, f"{PY} -E -s -m supervisor battery run kdx-2", "/p"))
        self.assertEqual(kill.targets("kdx", procs, self.root), ([], [40]))

    def test_an_orphaned_agent_and_a_terminal_conversation(self):
        procs = self.table((50, 1, f"{PY} -E -s -m shaft live", str(self.root)),          # its holder died
                           (51, 1, f"{PY} -E -s -m shaft.plugin_runner news", str(self.root)),
                           (52, 1, f"{PY} -E -s -m http.server", str(self.root)),    # not SHAFT's: left alone
                           (60, 1, f".venv-ui/bin/python -E -s -m supervisor.talk_ui kdx", "/p"),
                           (61, 60, f"{PY} -E -s -m shaft talk", str(self.root)),
                           (62, 1, f"{PY} -E -s -m supervisor.talk_ui kdx-2", "/p"))
        self.assertEqual(kill.targets("kdx", procs, self.root)[0], [50, 51, 61])
        self.assertEqual(kill.talk_clients("kdx", procs), [60])

    def test_a_trial_replay_is_seen_by_its_scratch_copy(self):
        procs = self.table((70, 1, f"{PY} -E -s -m supervisor trial work", "/p"),
                           (71, 70, f"{PY} -E -s -m shaft live", "/private/var/T/shaft-trial-ab12/kdx"),
                           (72, 70, f"{PY} -E -s -m shaft live", "/private/var/T/shaft-trial-cd34/kdx-2"))
        self.assertEqual(kill.replaying("kdx", procs), [71])
        self.assertEqual(kill.targets("kdx", procs, self.root), ([], []))   # the worker stops it itself


class ProcessesTest(unittest.TestCase):
    def test_processes_works_with_the_launchd_services_path(self):
        """Regression: the web panel's kill raised FileNotFoundError 'lsof' — the services' PATH has no /usr/sbin."""
        with mock.patch.dict(os.environ, {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}):
            procs = kill.processes()
        self.assertEqual(procs[os.getpid()].cwd, os.getcwd())   # its own working folder, read through lsof

    def test_no_working_folders_is_an_error_not_an_empty_kill(self):
        with mock.patch.object(kill, "LSOF", "/usr/bin/true"):
            with self.assertRaisesRegex(RuntimeError, "cannot list processes"):
                kill.processes()


class KillTest(unittest.TestCase):
    """A real process tree: a stand-in supervisor holder whose agent runs in the instance folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shaft-kill-")).resolve()
        self.root = self.tmp / "instances" / "kdx"
        (self.root / "shaft").mkdir(parents=True)
        self.patches = [mock.patch.object(kill, "INSTANCES", self.tmp / "instances"),
                        mock.patch.object(core, "INSTANCES", self.tmp / "instances")]
        for p in self.patches:
            p.start()
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        (core.SUP_DIR / "paused-kdx").unlink(missing_ok=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def holder(self, agent_code: str) -> tuple[subprocess.Popen, int]:
        """`python -c … -m supervisor wake kdx` starting `python -c … -m shaft live` in the folder; (holder, agent)."""
        pidfile = self.tmp / "agent.pid"
        # Publish the PID after the agent has installed any signal handler.
        agent_code = (WATCH_PARENT +
                      f"{agent_code}\n"
                      f"with open({str(pidfile)!r}, 'w') as f: f.write(str(os.getpid()))\n"
                      "time.sleep(60)\n")
        code = WATCH_PARENT + ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', %r, '-m', 'shaft', 'live'], "
                "cwd=%r); sys.exit(p.wait() or 0)") % (agent_code, str(self.root))
        h = subprocess.Popen([PY, "-c", code, "-m", "supervisor", "wake", "kdx"], cwd=self.tmp)
        self.procs.append(h)
        for _ in range(400):   # 20 s: two Pythons start before the PID is there, slow on a loaded Mac
            if pidfile.exists() and pidfile.read_text():
                return h, int(pidfile.read_text())
            time.sleep(0.05)
        self.fail("the stand-in agent did not start")

    def test_kill_pauses_and_stops_the_agent_not_its_holder_nor_the_operators_shell(self):
        holder, agent = self.holder("")
        shell = subprocess.Popen(["sleep", "60"], cwd=self.root)   # the operator's, in the same folder
        self.procs.append(shell)
        said = []
        self.assertEqual(kill.kill("kdx", wait_s=20, say=said.append), 0)
        self.assertTrue((core.SUP_DIR / "paused-kdx").exists())
        self.assertIsNotNone(holder.wait(timeout=10))               # it ended because its agent was stopped …
        self.assertFalse(kill._alive(agent))
        self.assertIn("shaft live", said[0])
        self.assertIsNone(shell.poll())                             # … and the operator's process is untouched

    def test_an_agent_that_ignores_sigterm_is_killed_after_the_grace(self):
        holder, agent = self.holder("import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)")
        with mock.patch.object(kill, "TERM_GRACE_S", 1):
            self.assertEqual(kill.kill("kdx", wait_s=20, say=lambda s: None), 0)
        holder.wait(timeout=10)
        self.assertFalse(kill._alive(agent))

    def test_nothing_running_still_pauses(self):
        said = []
        self.assertEqual(kill.kill("kdx", wait_s=5, say=said.append), 0)
        self.assertTrue((core.SUP_DIR / "paused-kdx").exists())
        self.assertIn("nothing was running", said[0])


class TrialsOfAPausedOrDeletedInstance(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="shaft-trialkd-")).resolve()
        (self.project / "instances" / "kdx" / "shaft").mkdir(parents=True)
        for name, tid, status in (("kdx", "t-1", "testing"), ("gone", "t-2", "testing"), ("kdx", "t-3", "queued"),
                                  ("gone", "t-4", "queued")):
            d = core.SUP_DIR / "trials" / name / tid
            d.mkdir(parents=True, exist_ok=True)
            (d / "trial.json").write_text(json.dumps({"id": tid, "instance": name, "by": "operator", "status": status, "created": tid,
                                                      "states": [{"status": "pending"}]}))

    def tearDown(self):
        for name in ("kdx", "gone"):
            shutil.rmtree(core.SUP_DIR / "trials" / name, ignore_errors=True)
        (core.SUP_DIR / "paused-kdx").unlink(missing_ok=True)
        shutil.rmtree(self.project, ignore_errors=True)

    def runnable(self) -> list[str]:
        with mock.patch.object(trial, "_pair_model", lambda t, s, p: "local"):
            return sorted(t["id"] for t, _, _ in trial.runnable(self.project))

    def test_a_deleted_instances_trials_never_run_again(self):
        # Regression: a `testing` trial of a missing instance failed its gate copy on every pass, and kept the
        # scheduler starting the trial worker every 30 s, forever.
        self.assertEqual(self.runnable(), ["t-1", "t-3"])

    def test_a_paused_instances_replays_wait(self):
        (core.SUP_DIR / "paused-kdx").write_text("x")
        self.assertEqual(self.runnable(), ["t-1"])

    def test_no_verdict_is_delivered_into_a_deleted_instances_folder(self):
        # Regression: delivering recreated instances/<name>/inbox/, a half folder that blocks `shaft new <name>`.
        trial.deliver(self.project, {"id": "t-4", "instance": "gone", "by": "instance", "status": "done"})
        self.assertFalse((self.project / "instances" / "gone").exists())


class NothingWritesIntoADeletedInstance(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shaft-gone-")).resolve()
        self.patch = mock.patch.object(metrics, "INSTANCES", self.tmp)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(core.SUP_DIR / "judgments" / "second-cases", ignore_errors=True)

    def test_second_judge_and_stats_do_not_recreate_its_folder(self):
        # Regression: the detached second judge appended a verdict and wrote self/stats.md, recreating the folder.
        metrics.write_stats("gone")
        cases = core.SUP_DIR / "judgments" / "second-cases"
        cases.mkdir(parents=True, exist_ok=True)
        (cases / "gone@2026-10-20T10-00-00.json").write_text(json.dumps({"name": "gone", "episode_ts": "x",
                                                                        "case": "c"}))
        with mock.patch.object(metrics, "second_opinion", side_effect=AssertionError("graded a deleted instance")):
            self.assertEqual(metrics.second_pending(), 0)
        self.assertFalse((self.tmp / "gone").exists())
        self.assertFalse(list(cases.glob("gone@*")))

    def test_a_wake_its_jobs_asked_for_is_dropped(self):
        # Regression: it recreated locks/<name>.lock and spawned a wake that died on "no instance named".
        with jobs._editing_state() as st:
            st.setdefault("wake", {})["gone"] = {"since": "x", "by": ["news"]}
        started = []
        with mock.patch.object(jobs, "INSTANCES", self.tmp):
            jobs.tick({}, __import__("datetime").datetime.now(), started.append, [], lambda n: False)
        self.assertEqual(started, [])
        self.assertNotIn("gone", jobs.pending_wakes())

    def test_the_api_drops_a_deleted_instances_conversation(self):
        # Regression: write_up_idle spawned `recover <name>`, which failed on a missing instance.
        conv = api.Conversations()
        conv.talks = {"k": {"talk_id": "api-1", "model": "gone", "last": 0, "written": False}}
        with mock.patch.object(api, "instance_names", lambda: ["kdx"]), \
                mock.patch.object(api, "spawn_recover", side_effect=AssertionError("wrote up a deleted one")):
            conv.write_up_idle()
        self.assertEqual(conv.talks, {})

    def test_the_running_telegram_service_stops_a_deleted_instances_bot(self):
        with mock.patch.object(telegram, "instance_names", lambda: []), \
                mock.patch.object(telegram, "call", side_effect=AssertionError("polled a deleted bot")):
            telegram.poll("gone", "tok", __import__("threading").Event())   # returns at once


class ChatFilesTest(unittest.TestCase):
    def test_delete_removes_only_the_instances_chats_and_cards(self):
        with tempfile.TemporaryDirectory(dir=".") as temp:
            state = Path(temp).resolve()
            mine, theirs = [], []
            for kind in ("chats", "cards"):
                folder = state / "web" / kind
                folder.mkdir(parents=True)
                for cid, name in (("web-one", "example"), ("web-two", "example-two")):
                    path = folder / f"{cid}.json"
                    path.write_text(json.dumps({"instance": name, "cards": []}))
                    (mine if name == "example" else theirs).append(path)
            for patch in (
                mock.patch.object(core, "SUP_DIR", state),
                mock.patch.object(core, "INSTANCES", state / "work"),
                mock.patch.object(delete, "SUP_DIR", state),
                mock.patch.object(delete, "INSTANCES", state / "work"),
                mock.patch.object(battery, "BACKUP", state / "backup"),
                mock.patch.object(mind, "store", return_value=state / "mind"),
                mock.patch.object(delete, "_env_has", return_value=False),
                mock.patch.object(delete, "git", return_value=mock.Mock(stdout="")),
                mock.patch.object(kill, "running", return_value=[]),
                mock.patch("supervisor.runner.end_warm"),
            ):
                self.enterContext(patch)
            self.assertEqual(delete.delete("example", keep_archive=False, say=lambda _: None), 0)
            self.assertTrue(all(not path.exists() for path in mine))
            self.assertTrue(all(path.exists() for path in theirs))


class DeleteTest(unittest.TestCase):
    """A whole instance in a throwaway project: everything of it goes, nothing of anyone else's."""

    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="shaft-delete-")).resolve()
        self.backup = self.project / "backup"
        git(self.project, "init", "-q", "-b", "main")
        git(self.project, "commit", "-q", "--allow-empty", "-m", "main")
        self.root = self.project / "instances" / "kdx"
        git(self.project, "worktree", "add", "-q", "--orphan", "-b", "instance/kdx", str(self.root))
        for rel, text in {"shaft/__init__.py": "", "config.env": "X=1\n", "plugins/p/main.py": "def run(): 1\n"}.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "kdx: created")
        for rel in ("self/self.md", "memory/journal.md", ".venv/bin/python", ".tmp/x", ".browser/Cookies",
                    "secrets/secrets.json"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(rel)
        self.sup = core.SUP_DIR
        mind.init("kdx")
        self.other = self.project / "instances" / "kdx-2"
        (self.other / "shaft").mkdir(parents=True)
        self.patches = [mock.patch.object(delete, "PROJECT", self.project),
                        mock.patch.object(core, "INSTANCES", self.project / "instances"),
                        mock.patch.object(delete, "INSTANCES", self.project / "instances"),
                        mock.patch.object(delete, "git", lambda *a, check=True: subprocess.run(
                            ["git", "-C", str(self.project), *a], capture_output=True, text=True, check=check)),
                        mock.patch.object(kill, "INSTANCES", self.project / "instances"),
                        mock.patch.object(battery, "BACKUP", self.backup)]
        for p in self.patches:
            p.start()
        self.seed()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(mind.store("kdx"), ignore_errors=True)
        shutil.rmtree(self.sup / delete.ARCHIVES, ignore_errors=True)
        for p in self.mine + self.theirs:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        shutil.rmtree(self.project, ignore_errors=True)

    def seed(self):
        """Its files under .supervisor/ (each kind delete knows), the same for kdx-2 (whose name starts with it), and
        rows of both in the shared files."""
        s = self.sup
        files = ["kdx.sb", "core-changed-kdx", "manual-wake-kdx.log", "talk-history-kdx", "locks/recap-kdx.lock",
                 "work/kdx.json", "work/kdx.lock", "work/kdx.file.lock", "work/kdx.draft.lock",
                 "update-queued-kdx",   # a queued update must not reach a new instance of the same name
                 "episode-index/kdx/2026-10-20.json", "conversations/kdx/old.talk", "judgments/kdx.jsonl", "judgments/kdx-second.jsonl",
                 "judgments/kdx-unsampled.jsonl", "judgments/kdx-surprise-baseline.jsonl",
                 "judgments/kdx-surprise-baseline-cross-judge.jsonl", "judgments/kdx-surprise-control.jsonl",
                 "judgments/kdx-traits.json", "judgments/second-cases/kdx@2026-10-20T10-00-00.json",
                 "code_changes/kdx.jsonl", "probation/kdx.json", "egress/kdx.jsonl", "egress/kdx-offline.jsonl",
                 "trials/egress-kdx.jsonl", "trials/kdx/t-1/trial.json", "jobs/kdx.jsonl", "battery/off-kdx",
                 "battery/results/kdx.jsonl", "battery/kdx.sb", "battery/items/v1/recall-kdx.json",
                 "gate-logs/kdx-20261020-101010-123456.log", "evals/battery-kdx-20261020-101010.json",
                 "evals/distinct-kdx-20261020-101010.json", "datasets/kdx-20261020-101010/a.jsonl",
                 "web/comments/kdx.json", "tools/kdx.json",
                 "orders/kdx.jsonl", "orders/kdx-checks.jsonl", "orders/corrections/kdx.jsonl",
                 "urgent-alerts/kdx.jsonl", "urgent-alerts/kdx-notes.jsonl",
                 # and these: an approval or an over-reach must not reach a new instance of the same name
                 "actions/kdx.jsonl", "drafts/kdx.json", "drafts/kdx.lock", "drafts/kdx.cards.lock",
                 "mail-drafts/kdx.json", "mail-drafts/kdx.lock",
                 # Delete once left these behind (anchoring, reply expectations, kill tests)
                 "judgments/kdx-anchoring.jsonl", "expectations/kdx.jsonl", "expectations/kdx-scored.jsonl",
                 "expectations/kdx-baselines.jsonl", "experiments/kdx.jsonl",
                 "experiments/kdx-workspace.jsonl",
                 "operator-inbox/20261020-101010-123456-from-kdx.md",
                 "operator-inbox/read/20261020-101010-123456-from-kdx.md",
                 "operator-inbox/attachments/20261020-101010-123456-from-kdx/a.png"]
        self.mine = [s / f for f in files] + [s / "web" / "chats" / "web-kdx.json", self.backup / "v1" / "recall-kdx.json",
                                              s / "evals" / "breed-a-kdx-c-20261020-101010.json"]
        self.theirs = [s / f.replace("kdx", "kdx-2") for f in files] + [s / "web" / "chats" / "web-kdx-2.json"]
        for p in self.mine + self.theirs:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}")
        (s / "web" / "chats" / "web-kdx.json").write_text(json.dumps({"instance": "kdx"}))
        (s / "web" / "chats" / "web-kdx-2.json").write_text(json.dumps({"instance": "kdx-2"}))
        (s / "evals" / "breed-a-kdx-c-20261020-101010.json").write_text(json.dumps({"a": "a", "b": "kdx", "child": "c"}))
        self.shared = {
            "cloud_usage.jsonl": [{"instance": "kdx", "usd": 1}, {"instance": "kdx@trial:t-1:0A", "usd": 2},
                                  {"instance": "kdx-2", "usd": 3}],
            "judge_usage.jsonl": [{"purpose": "judge kdx"}, {"purpose": "judge kdx-2"}, {"purpose": "second kdx"}],
            "messages.jsonl": [{"from": "kdx", "to": "operator"}, {"from": "operator", "to": "kdx"},
                               {"from": "kdx-2", "to": "operator"}],
            "trial_usage.jsonl": [{"instance": "kdx"}, {"instance": "kdx-2"}],
        }
        for f, rows in self.shared.items():
            (s / f).write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
        (s / "supervisor.log").write_text("[2026-10-20 10:00:00] kdx: start live\n[2026-10-20 10:00:01] kdx-2: start\n"
                                          "[2026-10-20 10:00:02] web: chat with kdx\n")
        (s / "telegram.json").write_text(json.dumps({"bots": {"kdx": "kbot", "kdx-2": "k2"}, "offsets": {"kdx": 3},
                                                     "questions": {"kdx:4": "f", "kdx-2:5": "g"},
                                                     "replies": {"kdx:4": "f", "kdx-2:5": "g"}, "paired": {}}))
        shutil.copyfile(s / "telegram.json", s / "telegram.json.bak")
        (s / "schedule.json").write_text(json.dumps({"wakes": {"kdx": "t", "kdx-2": "t"}, "sleep": "t"}))
        (s / "recaps.json").write_text(json.dumps({"kdx": {}, "kdx-2": {}}))
        (s / "top_dismissed.json").write_text(json.dumps(["cap:kdx:usd:2026-10-20", "cap:kdx-2:usd:2026-10-20",
                                                          "judge:2026-10-20"]))
        with jobs._editing_state() as st:
            st.update({"jobs": {"kdx": {}, "kdx-2": {}}, "wake": {"kdx": {}}, "reported": ["kdx", "kdx-2"]})
        (self.project / ".env").write_text("OTHER=1\nTELEGRAM_TOKEN_KDX=secret\nTELEGRAM_TOKEN_KDX_2=s2\n")
        for shared in ("cloud_usage.jsonl", "judge_usage.jsonl", "messages.jsonl", "trial_usage.jsonl", "supervisor.log",
                       "telegram.json", "telegram.json.bak", "schedule.json", "recaps.json", "top_dismissed.json"):
            self.theirs.append(s / shared)

    def rows(self, f: str) -> list:
        return [json.loads(l) for l in (self.sup / f).read_text().splitlines() if l.startswith("{")]

    def test_delete_removes_every_trace_and_keeps_an_archive(self):
        """Deleting an instance used to leave its Telegram entries in the backup, ready to be restored."""
        said = []
        self.assertEqual(delete.delete("kdx", say=said.append), 0)
        # gone: folder, branch, mind store, every file of its, its rows and entries, its token
        self.assertFalse(self.root.exists())
        self.assertEqual(git(self.project, "branch", "--list", "instance/kdx").strip(), "")
        self.assertNotIn("instances/kdx\n", git(self.project, "worktree", "list") + "\n")
        self.assertFalse(mind.exists("kdx"))
        self.assertEqual([p for p in self.mine if p.exists()], [])
        self.assertEqual(self.rows("cloud_usage.jsonl"), [{"instance": "kdx-2", "usd": 3}])
        self.assertEqual(self.rows("judge_usage.jsonl"), [{"purpose": "judge kdx-2"}])
        self.assertEqual(self.rows("messages.jsonl"), [{"from": "kdx-2", "to": "operator"}])
        self.assertIn("not json", (self.sup / "cloud_usage.jsonl").read_text())      # what it cannot read: kept
        lines = (self.sup / "supervisor.log").read_text().splitlines()
        self.assertEqual(lines[:2], ["[2026-10-20 10:00:01] kdx-2: start", "[2026-10-20 10:00:02] web: chat with kdx"])
        self.assertTrue(lines[2].endswith("delete kdx: done") or "delete kdx by operator" in lines[2])   # the record
        tg = json.loads((self.sup / "telegram.json").read_text())
        self.assertEqual((tg["bots"], tg["offsets"], tg["questions"]), ({"kdx-2": "k2"}, {}, {"kdx-2:5": "g"}))
        self.assertEqual(json.loads((self.sup / "telegram.json.bak").read_text()), tg)
        self.assertEqual(tg["replies"], {"kdx-2:5": "g"})
        self.assertEqual(json.loads((self.sup / "schedule.json").read_text())["wakes"], {"kdx-2": "t"})
        self.assertEqual(json.loads((self.sup / "recaps.json").read_text()), {"kdx-2": {}})
        self.assertEqual(json.loads((self.sup / "top_dismissed.json").read_text()),
                         ["cap:kdx-2:usd:2026-10-20", "judge:2026-10-20"])
        st = jobs._load_state()
        self.assertEqual((st["jobs"], st["wake"], st["reported"]), ({"kdx-2": {}}, {}, ["kdx-2"]))
        self.assertEqual((self.project / ".env").read_text(), "OTHER=1\nTELEGRAM_TOKEN_KDX_2=s2\n")
        self.assertFalse((self.sup / "paused-kdx").exists())
        self.assertFalse((self.sup / "locks" / "kdx.lock").exists())
        # nothing of kdx-2's (whose name starts with kdx) was touched
        self.assertTrue(self.other.exists())
        self.assertEqual([p for p in self.theirs if not p.exists()], [])
        # the archive: mind, branch bundle, folder without what is rebuilt, its files, the purged rows; no token
        archives = list((self.sup / delete.ARCHIVES).glob("kdx-*.tar.gz"))
        self.assertEqual(len(archives), 1)
        with tarfile.open(archives[0]) as tar:
            names = set(tar.getnames())
            body = {n: tar.extractfile(n).read().decode() for n in names if tar.getmember(n).isfile()
                    and not n.startswith("mind.git/") and not n.endswith(".bundle")}
        for n in ("mind.git/HEAD", "instance-kdx.bundle", "folder/self/self.md", "folder/.browser/Cookies",
                  "folder/secrets/secrets.json", "folder/plugins/p/main.py", "supervisor/tools/kdx.json",
                  "supervisor/trials/kdx/t-1/trial.json", "purged/cloud_usage.jsonl", "purged/telegram.json",
                  "RESTORE.md"):
            self.assertIn(n, names)
        self.assertFalse([n for n in names if n.startswith(("folder/.venv", "folder/.tmp")) or n == "folder/.git"])
        self.assertFalse((self.sup / "episode-index/kdx").exists())
        self.assertFalse([n for n in names if n.startswith("supervisor/episode-index/")])
        self.assertIn('"kdx@trial:t-1:0A"', body["purged/cloud_usage.jsonl"])
        self.assertFalse([n for n, text in body.items() if "secret" == text.strip() or "TELEGRAM_TOKEN_KDX=" in text])
        bundle = self.project / "b.bundle"
        with tarfile.open(archives[0]) as tar:
            bundle.write_bytes(tar.extractfile("instance-kdx.bundle").read())
        self.assertIn("refs/heads/instance/kdx", git(self.project, "bundle", "list-heads", str(bundle)))
        # the name is free again: what `shaft new` checks
        self.assertFalse(self.root.exists() or mind.exists("kdx"))
        self.assertEqual(said[-1], f"archive: {archives[0]} (RESTORE.md inside)")
        with self.assertRaises(delete.Refused):      # and once it is gone, there is nothing to delete
            delete.delete("kdx")

    def test_delete_refuses_if_another_delete_finished_before_it_takes_the_lock(self):
        archives = self.sup / delete.ARCHIVES
        first = archives / "kdx-20261204-120000.tar.gz"
        original = None

        def finish_first(name):
            nonlocal original
            with mock.patch.object(kill, "running", return_value=[]):
                self.assertEqual(delete.delete(name, say=lambda _: None), 0)
            original = first.read_bytes()
            return []

        # The second delete has passed its first find when the first delete runs to completion.
        with mock.patch.object(kill, "running", side_effect=finish_first), mock.patch.object(delete, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 4, 12)
            with self.assertRaisesRegex(delete.Refused, "no instance named 'kdx', it was just deleted"):
                delete.delete("kdx")
        self.assertEqual(list(archives.iterdir()), [first])
        self.assertEqual(first.read_bytes(), original)
        self.assertFalse((self.sup / "paused-kdx").exists())

    def test_archive_collision_keeps_the_first_and_names_the_second_in_restore(self):
        found = delete.find("kdx")
        first = delete.archive(found, "20261204-120000")
        original = first.read_bytes()
        second = delete.archive(found, "20261204-120000")
        self.assertEqual(second, first.with_name("kdx-20261204-120000-2.tar.gz"))
        self.assertEqual(first.read_bytes(), original)
        with tarfile.open(second) as tar:
            restore = tar.extractfile("RESTORE.md").read().decode()
        self.assertIn(f"tar -xzf .supervisor/deleted/{second.name} ", restore)

    def test_what_the_delete_removes_is_not_taken_out_of_the_document_archive(self):
        """The scheduler, syncing between two removals, took the missing comments for the operator's own deletions."""
        from supervisor import archive as documents, doc_comments, docs
        doc_comments._path("kdx").unlink(missing_ok=True)    # seed()'s stand-in
        docs.write("kdx", "plan.md", "one\n", docs.read("kdx", "plan.md")[1])
        doc = documents.add("kdx", "plan.md")
        self.addCleanup(shutil.rmtree, documents._root(), True)
        doc_comments.add_thread("kdx", "p-1234567890abcdef", "plan.md", None, docs.read("kdx", "plan.md")[1], "Right?")
        real, syncs = delete._remove, []

        def remove(p):
            self.assertEqual(documents.generation("kdx"), "")       # it follows nothing before anything goes
            real(p)
            documents.sync("kdx")
            syncs.append(p)
        with mock.patch.object(delete, "_remove", remove):
            self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
        self.assertTrue(syncs)
        shown = documents.read(doc)
        self.assertEqual((shown["file"], shown["text"], [t["posts"][0]["text"] for t in shown["threads"]]),
                         ("deleted", "one\n", ["Right?"]))

    def test_a_refused_delete_leaves_the_instance_as_it_was(self):
        from supervisor import archive as documents, doc_comments, docs
        doc_comments._path("kdx").unlink(missing_ok=True)    # seed()'s stand-in
        docs.write("kdx", "plan.md", "one\n", docs.read("kdx", "plan.md")[1])
        documents.add("kdx", "plan.md")
        self.addCleanup(shutil.rmtree, documents._root(), True)
        flag = self.sup / "paused-kdx"
        for paused in (False, True):
            flag.unlink(missing_ok=True)
            if paused:
                flag.write_text("2026-12-04T12:00:00")
            with mock.patch.object(documents, "retire", side_effect=documents.Unavailable("no")), \
                    self.assertRaisesRegex(delete.Refused, "was not deleted: no"):
                delete.delete("kdx", keep_archive=False, say=lambda s: None)
            self.assertEqual(flag.exists(), paused)
        docs._path("kdx", "other.md").write_bytes(b"\xff\xfe")         # which cannot enter the archive
        with self.assertRaises(delete.Refused):
            delete.delete("kdx", keep_archive=False, say=lambda s: None)
        self.assertEqual(documents.generation("kdx")[:4], "gen_")
        left = documents.unsaved("kdx")
        from supervisor import __main__ as cli
        said = io.StringIO()
        with contextlib.redirect_stderr(said), mock.patch.object(delete, "delete", return_value=0) as run:
            self.assertEqual(cli.cmd_delete("kdx", True, False), 2)
            run.assert_not_called()
            self.assertEqual(cli.cmd_delete("kdx", True, False, documents.token(left)), 0)
            self.assertEqual(run.call_args.kwargs["unsaved"], documents.token(left))
        self.assertIn("other.md: is not valid UTF-8 text", said.getvalue())
        self.assertIn(f"shaft delete kdx --yes --unsaved {documents.token(left)}", said.getvalue())
        self.assertEqual(delete.delete("kdx", keep_archive=False, unsaved=documents.token(left), say=lambda s: None), 0)

    def test_a_delete_stopped_before_the_folder_went_is_still_the_archives_instance(self):
        from supervisor import archive as documents, doc_comments, docs
        doc_comments._path("kdx").unlink(missing_ok=True)    # seed()'s stand-in
        docs.write("kdx", "plan.md", "one\n", docs.read("kdx", "plan.md")[1])
        doc = documents.add("kdx", "plan.md")
        gen = documents.generation("kdx")
        self.addCleanup(shutil.rmtree, documents._root(), True)
        with mock.patch.object(delete, "_remove_git", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            delete.delete("kdx", keep_archive=False, say=lambda s: None)
        (self.sup / "paused-kdx").unlink(missing_ok=True)
        documents.sync("kdx")
        self.assertEqual(documents.generation("kdx"), gen)
        self.assertEqual(documents.read(doc)["file"], "there")

    def test_delete_removes_urgent_alerts(self):
        """A new instance of the same name inherited the deleted instance's active urgent alerts."""
        expires = (urgent_alerts.now_at() + timedelta(days=1)).isoformat()
        mine = urgent_alerts.add("kdx", "Parcel arrives", ["parcel arrives"], expires, "Tell me at once", "api-example")
        theirs = urgent_alerts.add("kdx-2", "Parcel arrives", ["parcel arrives"], expires, "Tell me at once", "api-example")
        urgent_alerts.note("kdx", "Parcel alert note")
        urgent_alerts.note("kdx-2", "Parcel alert note")
        self.assertEqual(urgent_alerts.listing("kdx"), [mine])

        self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
        self.assertEqual(urgent_alerts.listing("kdx"), [])
        self.assertEqual(urgent_alerts.listing("kdx-2"), [theirs])
        self.assertFalse(urgent_alerts.note_path("kdx").exists())
        self.assertTrue(urgent_alerts.note_path("kdx-2").exists())

    def search_index(self):
        from supervisor import doc_search
        index = doc_search._path()
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text("text of its documents")
        return index

    def test_delete_removes_the_document_search_index(self):
        index, said = self.search_index(), []
        self.assertEqual(delete.delete("kdx", keep_archive=False, say=said.append), 0)
        self.assertFalse(index.exists())
        self.assertNotIn("may remain", said[-1])

    def test_delete_says_when_the_document_search_index_stays(self):
        """Only the log knew: the operator read "deleted" with the documents' text still on disk."""
        from supervisor import doc_search
        index, said = self.search_index(), []
        with mock.patch.object(doc_search, "_unlink", side_effect=PermissionError("refused")):
            self.assertEqual(delete.delete("kdx", keep_archive=False, say=said.append), 0)
        self.assertIn(index.name, said[-1])      # the last line is the one the apps show
        self.assertIn("may remain", said[-1])

    def test_delete_removes_ledger_mirror_and_served_records(self):
        """A recreated instance inherited the old ledger copy and fingerprints."""
        mirror = self.sup / "ledger_mirror" / "kdx"
        served = self.sup / "served"
        removed = [mirror, served / "kdx.jsonl", served / "kdx.runs.jsonl"]
        kept = [served / "since", served / "kdx-2.jsonl"]
        self.mine.extend(removed)
        self.theirs.extend(kept)
        mirror.mkdir(parents=True)
        (mirror / "commitments.jsonl").write_text("{}\n")
        served.mkdir(exist_ok=True)
        for p in removed[1:] + kept:
            p.write_text("{}\n")

        self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
        self.assertEqual([p for p in removed if p.exists()], [])
        for p in kept:
            self.assertEqual(p.read_text(), "{}\n")

    def test_delete_unpins_its_artifacts_so_a_new_instance_of_that_name_starts_with_none(self):
        """Review 2026-11-30: a deleted instance's pins stayed in .supervisor/web/artifact-pins.json, and a new
        instance with the same name and an artifact of the same slug came back pinned."""
        pins = self.sup / "web" / "artifact-pins.json"
        pins.parent.mkdir(parents=True, exist_ok=True)
        pins.write_text(json.dumps({"rev": 3, "ids": ["kdx/board", "kdx-2/board", "kdx/costs"]}))
        self.addCleanup(pins.unlink, missing_ok=True)
        marks = self.sup / "web" / "page-seen" / "kdx.json"
        order._write(marks, {"artifacts": {"board": "v1"}, "docs": {}})
        other = marks.with_name("kdx-2.json")
        order._write(other, {"artifacts": {}, "docs": {}})
        self.addCleanup(other.unlink, missing_ok=True)
        self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
        self.assertFalse(marks.exists())
        self.assertTrue(other.exists())
        self.assertEqual(json.loads(pins.read_text()), {"rev": 4, "ids": ["kdx-2/board"]})

    def test_delete_archives_and_removes_its_document_favorites(self):
        favorites = self.sup / "web" / "doc-favorites" / "kdx.json"
        other = favorites.with_name("kdx-2.json")
        self.addCleanup(favorites.unlink, missing_ok=True)
        self.addCleanup(other.unlink, missing_ok=True)
        mine = {"rev": 1, "ids": ["plan.md"]}
        theirs = {"rev": 2, "ids": ["notes.md"]}
        order._write(favorites, mine)
        order._write(other, theirs)

        self.assertEqual(delete.delete("kdx", say=lambda _: None), 0)
        self.assertFalse(favorites.exists())
        self.assertEqual(json.loads(other.read_text()), theirs)
        archives = list((self.sup / delete.ARCHIVES).glob("kdx-*.tar.gz"))
        self.assertEqual(len(archives), 1)
        with tarfile.open(archives[0]) as tar:
            self.assertEqual(json.load(tar.extractfile("supervisor/web/doc-favorites/kdx.json")), mine)
            self.assertNotIn("supervisor/web/doc-favorites/kdx-2.json", tar.getnames())

    def test_delete_archives_and_removes_its_artifact_and_document_names(self):
        names = self.sup / "web" / "artifact-names.json"
        self.addCleanup(names.unlink, missing_ok=True)
        mine = {"kdx/board": "Old board", "kdx/doc:reports/plan.md": "Old plan"}
        theirs = {"kdx-2/board": "Other board", "kdx-2/doc:reports/plan.md": "Other plan"}
        order._write(names, {"names": {**mine, **theirs}})

        self.assertEqual(delete.delete("kdx", say=lambda _: None), 0)
        self.assertEqual(json.loads(names.read_text()), {"names": theirs})
        archives = list((self.sup / delete.ARCHIVES).glob("kdx-*.tar.gz"))
        self.assertEqual(len(archives), 1)
        with tarfile.open(archives[0]) as tar:
            self.assertEqual(json.load(tar.extractfile("purged/web/artifact-names.json")), {"names": mine})

    def test_recreated_instance_has_no_old_thread_groups_pins_or_order(self):
        for name, paths in (("kdx", self.mine), ("kdx-2", self.theirs)):
            thread_groups.create(name, "Example")
            paths.extend([thread_groups._path(name), order._thread_pins_path(name), order._thread_order_path(name)])
            for path in paths[-2:]:
                order._write(path, {"rev": 1, "ids": ["web-old"]})

        self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
        (self.root / "shaft").mkdir(parents=True)
        self.assertEqual(thread_groups.groups("kdx"), [])
        self.assertEqual(thread_groups.rev("kdx"), 0)
        self.assertEqual(order.pinned_threads("kdx"), [])
        self.assertFalse(order.hand_ordered("kdx"))
        self.assertEqual(order.thread_pins_rev("kdx"), 0)
        self.assertEqual(order.thread_order_rev("kdx"), 0)
        self.assertEqual([g["name"] for g in thread_groups.groups("kdx-2")], ["Example"])
        self.assertEqual(order.pinned_threads("kdx-2"), ["web-old"])
        self.assertTrue(order.hand_ordered("kdx-2"))

    def test_delete_takes_its_reminders_so_a_new_instance_of_that_name_never_gets_them(self):
        """Review 2026-11-30: a deleted instance's reminders stayed in .supervisor/reminders/, and one falling due was
        delivered to a later instance of the same name (or recreated the deleted folder)."""
        store = self.sup / "reminders" / "reminders.json"
        store.parent.mkdir(parents=True, exist_ok=True)
        created_at = "2026-11-30T09:00:00+01:00"
        defaults = dict(body="", due_at="2026-12-01T09:00:00+01:00", status="open", snoozed_until=None,
                        notify_operator=True, created_by="instance", source=None, created_at=created_at,
                        updated_at=created_at, completed_at=None, completed_by=None, note="", rev=1, fired_for=None)
        mine, theirs, operator = (f"r-20261130-{n:08x}" for n in (1, 2, 3))
        completed_at = "2026-11-30T10:00:00+01:00"
        rows = {mine: dict(defaults, id=mine, instance="kdx", title="mine"),
                theirs: dict(defaults, id=theirs, instance="kdx-2", title="theirs", status="done",
                             updated_at=completed_at, completed_at=completed_at, completed_by="kdx-2", rev=2),
                operator: dict(defaults, id=operator, instance=None, title="the operator's", created_by="operator")}
        store.write_text(json.dumps({"reminders": rows}))
        self.addCleanup(store.unlink, missing_ok=True)
        with mock.patch.object(core, "SUP_DIR", self.sup):
            self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
            self.assertEqual(reminders.counts()["open"], 1)
        self.assertEqual(set(json.loads(store.read_text())["reminders"]), {theirs, operator})

    def test_refused_while_a_run_holds_it(self):
        with run_lock("kdx", wait=False, kind="live"):
            with self.assertRaises(delete.Refused) as e:
                delete.delete("kdx")
        self.assertIn("shaft kill kdx first", str(e.exception))
        self.assertTrue(self.root.exists() and mind.exists("kdx"))
        (self.sup / "locks" / "kdx.lock").unlink(missing_ok=True)

    def test_leftovers_of_a_half_deleted_instance_are_cleared(self):
        # An interrupted delete (or a folder removed by hand): running it again finishes it.
        git(self.project, "worktree", "remove", "--force", str(self.root))
        self.assertEqual(delete.delete("kdx", keep_archive=False, say=lambda s: None), 0)
        self.assertFalse(mind.exists("kdx"))
        self.assertEqual(git(self.project, "branch", "--list", "instance/kdx").strip(), "")
        self.assertEqual([p for p in self.mine if p.exists()], [])
        self.assertFalse((self.sup / delete.ARCHIVES).exists())


if __name__ == "__main__":
    unittest.main()

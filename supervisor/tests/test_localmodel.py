"""The local Bonsai server runs only while something uses it (the operator, 2026-10-19).

Regression: com.shaft.model ran always (launchd KeepAlive + RunAtLoad), holding ~7.6 GB, while no instance was
configured on it — five days idle, its only user the gpu -> local fallback, last fired 2026-10-14. Now it exits
when idle and unpinned, launchd does not restart that exit, and every path that reaches it starts it first."""
from __future__ import annotations

import contextlib
import gzip
import io
import plistlib
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from supervisor import autonomy, bonsai_lora, bonsai_server, localmodel, logs

LOCAL = "http://127.0.0.1:8780/v1"


class IdleRuleTest(unittest.TestCase):
    def test_exits_only_when_unpinned_quiet_and_nothing_in_progress(self):
        quiet = 15 * 60
        self.assertTrue(localmodel.idle_exit_due(1000 + quiet, 1000, 0, [], 15))
        self.assertFalse(localmodel.idle_exit_due(1000 + quiet - 1, 1000, 0, [], 15))   # not quiet long enough
        self.assertFalse(localmodel.idle_exit_due(1000 + quiet, 1000, 1, [], 15))       # a reply is being written
        self.assertFalse(localmodel.idle_exit_due(1000 + quiet, 1000, 0, ["kiln"], 15)) # an instance is on it
        self.assertFalse(localmodel.idle_exit_due(10 ** 9, 1000, 0, [], 0))            # 0 = never

    def test_pinned_by_the_instances_configured_straight_on_it_paused_or_not(self):
        cfgs = {"a": {"LLM_BASE_URL": LOCAL}, "b": {"LLM_BASE_URL": "http://localhost:8780/v1"},
                "gpu": {"LLM_BASE_URL": "broker", "LLM_MODEL": "gpu/bonsai2"},   # fallback only: not pinned
                "cloud": {"LLM_BASE_URL": "broker", "LLM_MODEL": "claude-opus-5-5"},
                "other": {"LLM_BASE_URL": "http://127.0.0.1:8781/v1"}, "none": {}}
        self.assertEqual(localmodel.pinned_by(8780, list(cfgs), cfgs.__getitem__), ["a", "b"])
        self.assertEqual(localmodel.pinned_by(8781, list(cfgs), cfgs.__getitem__), ["other"])


class ServerIdleExitTest(unittest.TestCase):
    """bonsai_server.exit_when_idle on a stand-in for mlx_lm.server (the real one needs MLX)."""

    def setUp(self):
        self.now, self.exits, self.pinned = 0.0, [], []
        self.release = None

        class APIHandler:
            def do_POST(handler):
                if self.release:
                    self.release(handler)
                return "replied"

        self.S = NS(APIHandler=APIHandler)
        self.activity, self.check = bonsai_server.exit_when_idle(
            self.S, 8780, idle_minutes=15, exit=self.exits.append, pinned=lambda port: self.pinned,
            start=False, clock=lambda: self.now)

    def test_an_idle_unpinned_server_exits_cleanly_after_the_idle_time(self):
        self.now = 14 * 60
        self.assertFalse(self.check())
        self.now = 15 * 60
        self.assertTrue(self.check())
        self.assertEqual(self.exits, [0])   # 0: launchd's KeepAlive SuccessfulExit=false does not restart it

    def test_a_request_resets_the_clock_and_one_in_progress_keeps_it(self):
        self.now = 10 * 60
        self.assertEqual(self.S.APIHandler().do_POST(), "replied")
        self.now = 20 * 60
        self.assertFalse(self.check())   # 10 min since the last request ended
        seen = []

        def mid_reply(handler):          # a long streamed reply: the decision is taken while it is running
            self.now = 60 * 60
            seen.append((self.activity.in_flight, self.check()))
        self.release = mid_reply
        self.S.APIHandler().do_POST()
        self.assertEqual(seen, [(1, False)])
        self.assertEqual(self.activity.in_flight, 0)
        self.assertEqual(self.exits, [])

    def test_a_pinned_server_never_exits(self):
        self.pinned = ["kiln"]
        self.now = 10 ** 6
        self.assertFalse(self.check())
        self.assertEqual(self.exits, [])


class LaunchdTest(unittest.TestCase):
    def setUp(self):
        self.agents = Path(tempfile.mkdtemp(prefix="shaft-agents-"))
        self.addCleanup(shutil.rmtree, self.agents, True)
        for p in (mock.patch.object(autonomy, "AGENTS", self.agents),
                  mock.patch.object(autonomy, "SUP_DIR", self.agents / "sup"),
                  mock.patch.object(autonomy, "_launchctl", return_value=NS(returncode=0, stdout="", stderr="")),
                  mock.patch.object(autonomy, "log")):
            p.start()
            self.addCleanup(p.stop)

    def plist(self, name):
        with mock.patch("builtins.print"):
            autonomy.service(name, "on")
        return plistlib.loads((self.agents / f"{autonomy.SERVICES[name]['label']}.plist").read_bytes())

    def test_the_model_server_is_not_started_at_login_nor_after_its_idle_exit_but_after_a_crash(self):
        p = self.plist("model")
        self.assertIs(p["RunAtLoad"], False)
        self.assertEqual(p["KeepAlive"], {"SuccessfulExit": False})   # exit 70 (dead generation thread) restarts

    def test_a_bootstrap_refused_while_launchd_lets_go_of_the_old_job_is_retried(self):
        # Regression (2026-10-19): `shaft model on` booted the running server out and bootstrapped at once; launchd
        # answered "Bootstrap failed: 5: Input/output error" and the service was left unloaded — the server down.
        refused = NS(returncode=5, stdout="", stderr="Bootstrap failed: 5: Input/output error")
        ok = NS(returncode=0, stdout="", stderr="")
        calls = []

        def launchctl(*args):
            calls.append(args[0])
            return refused if args[0] == "bootstrap" and calls.count("bootstrap") <= 2 else ok
        with mock.patch.object(autonomy, "_launchctl", side_effect=launchctl), \
                mock.patch.object(autonomy.time, "sleep"), mock.patch("builtins.print"):
            self.assertEqual(autonomy.service("model", "on"), 0)
        self.assertEqual(calls, ["bootout", "bootstrap", "bootstrap", "bootstrap", "kickstart"])

    def test_the_other_services_still_always_run(self):
        for name in ("api", "embed", "scheduler", "telegram"):
            p = self.plist(name)
            self.assertIs(p["RunAtLoad"], True, name)
            self.assertIs(p["KeepAlive"], True, name)


class MissingPackTest(unittest.TestCase):
    FILES = ("generation_config.json", "config.json", "model.safetensors", "tokenizer.json")

    def setUp(self):
        self.pack = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pack"
        self.enterContext(mock.patch.object(bonsai_lora, "PACK", self.pack))

    def test_missing_folder_names_the_required_files_and_remedy(self):
        problem = localmodel.pack_problem()
        self.assertIn(str(self.pack), problem)
        self.assertIn(f"is missing {', '.join(self.FILES)}. ", problem)
        self.assertIn("Restore the model there", problem)
        self.assertIn("shaft model off", problem)

    def test_one_missing_file_in_an_existing_folder(self):
        self.pack.mkdir()
        for name in self.FILES[1:]:
            (self.pack / name).touch()
        problem = localmodel.pack_problem()
        self.assertIn(str(self.pack), problem)
        self.assertIn(f"is missing {self.FILES[0]}. ", problem)

    def test_all_required_files_present(self):
        self.pack.mkdir()
        for name in self.FILES:
            (self.pack / name).touch()
        self.assertIsNone(localmodel.pack_problem())

    def test_main_exits_cleanly_before_importing_mlx_lm(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch("builtins.__import__", wraps=__import__) as imports:
            self.assertEqual(bonsai_server.main([]), 0)
        self.assertEqual(out.getvalue().splitlines(), [localmodel.pack_problem()])
        self.assertNotIn("mlx_lm", [call.args[0].partition(".")[0] for call in imports.call_args_list])

    def test_start_fails_before_launchctl_or_waiting(self):
        with mock.patch.object(localmodel, "plist") as plist, \
                mock.patch.object(localmodel, "_launchctl", side_effect=AssertionError("launchctl called")) as launch, \
                mock.patch.object(localmodel, "answers") as answers:
            with self.assertRaises(RuntimeError) as ctx:
                localmodel._start("example", None)
        self.assertEqual(str(ctx.exception), localmodel.pack_problem())
        plist.assert_not_called()
        launch.assert_not_called()
        answers.assert_not_called()


class EnsureTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="shaft-ensure-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.calls = []
        for p in (mock.patch.object(localmodel, "SUP_DIR", self.dir),
                  mock.patch.object(localmodel, "plist", return_value=self.dir / "com.shaft.model.plist"),
                  mock.patch.object(localmodel, "pack_problem", return_value=None),
                  mock.patch.object(localmodel, "_launchctl", side_effect=self.launchctl),
                  mock.patch.object(localmodel, "log"), mock.patch.object(localmodel.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)

    def launchctl(self, *args):
        self.calls.append(args[0])
        return NS(returncode=0, stdout=getattr(self, "launchd_state", ""), stderr="")

    def test_a_running_server_is_left_alone(self):
        with mock.patch.object(localmodel, "answers", return_value=True):
            localmodel.ensure("kiln's live")
        self.assertEqual(self.calls, [])

    def test_an_idle_server_is_started_and_waited_for(self):
        (self.dir / "com.shaft.model.plist").write_text("x")
        with mock.patch.object(localmodel, "answers", side_effect=[False, False, True]):
            localmodel.ensure("kiln's live")
        self.assertEqual(self.calls, ["kickstart"])

    def test_only_a_confirmed_stopped_job_rotates_its_log_before_kickstart(self):
        (self.dir / "com.shaft.model.plist").touch()
        path = self.dir / "com.shaft.model.log"
        contents = b"model output\n" * 100
        for state, statuses, should_rotate in (
            ("state = running\npid = 123", None, False),
            ("state = waiting", None, False),
            ("state = not running\nlast exit code = 70", None, False),
            ("state = not running", ["state = not running", "state = running\npid = 123"], False),
            ("state = not running\nlast exit code = 0", None, True),
        ):
            with self.subTest(state=state, statuses=statuses):
                self.calls.clear()
                path.write_bytes(contents)
                prints = iter(statuses or [state, state])

                def launchctl(command, *args):
                    self.calls.append(command)
                    if command == "print":
                        return NS(returncode=0, stdout=next(prints), stderr="")
                    self.assertEqual(bool(logs.archives(path)), should_rotate)
                    return NS(returncode=0, stdout="", stderr="")

                with mock.patch.object(localmodel, "answers", side_effect=[False, True]), \
                        mock.patch.object(localmodel, "_launchctl", side_effect=launchctl), \
                        mock.patch.multiple(logs, ROTATE_BYTES=512, KEEP_BYTES=128):
                    localmodel.ensure("example")
                self.assertEqual(self.calls[-1], "kickstart")
                if should_rotate:
                    archive, = logs.archives(path)
                    self.assertEqual(gzip.decompress(archive.read_bytes()) + path.read_bytes(), contents)
                else:
                    self.assertEqual(path.read_bytes(), contents)

    def test_the_scheduler_shortens_the_log_of_a_server_that_is_not_loaded(self):
        """A server booted out for good never starts, so the rotation before a start would never come."""
        path = self.dir / "com.shaft.model.log"
        contents = b"model output\n" * 100
        for answer, should_rotate in (
            (NS(returncode=113, stdout="", stderr='Bad request.\nCould not find service "com.shaft.model" in domain'), True),
            (NS(returncode=1, stdout="", stderr="Input/output error"), False),
        ):
            with self.subTest(answer=answer):
                path.write_bytes(contents)
                for old in logs.archives(path):
                    old.unlink()
                with mock.patch.object(localmodel, "_launchctl", return_value=answer), \
                        mock.patch.multiple(logs, ROTATE_BYTES=512, KEEP_BYTES=128):
                    localmodel.rotate_log()
                self.assertEqual(bool(logs.archives(path)), should_rotate)
                saved = b"".join(gzip.decompress(a.read_bytes()) for a in logs.archives(path))
                self.assertEqual(saved + path.read_bytes(), contents)

    def test_the_scheduler_never_waits_for_a_model_start(self):
        path = self.dir / "com.shaft.model.log"
        path.write_bytes(b"model output\n" * 100)
        with mock.patch.multiple(logs, ROTATE_BYTES=512, KEEP_BYTES=128), localmodel.starting_model(), \
                mock.patch.object(localmodel, "_launchctl", side_effect=AssertionError("it did not wait its turn")):
            localmodel.rotate_log()
        self.assertEqual(logs.archives(path), [])

    def test_failed_rotation_is_logged_and_the_model_still_starts(self):
        (self.dir / "com.shaft.model.plist").touch()
        (self.dir / "com.shaft.model.log").write_text("output")
        self.launchd_state = "state = not running"
        with mock.patch.object(localmodel, "answers", side_effect=[False, True]), \
                mock.patch.object(logs, "ROTATE_BYTES", 1), mock.patch.object(logs, "rotate", side_effect=OSError("disk full")):
            localmodel.ensure("example")
        self.assertEqual(self.calls, ["print", "kickstart"])
        localmodel.log.assert_any_call("com.shaft.model.log rotation failed: disk full")

    def test_not_installed_fails_and_says_how_to_install(self):
        with mock.patch.object(localmodel, "answers", return_value=False):
            with self.assertRaises(RuntimeError) as ctx:
                localmodel.ensure("kiln's live")
        self.assertIn("shaft model on", str(ctx.exception))

    def test_a_server_that_never_answers_fails_instead_of_hanging(self):
        (self.dir / "com.shaft.model.plist").write_text("x")
        with mock.patch.object(localmodel, "answers", return_value=False):
            with self.assertRaises(RuntimeError) as ctx:
                localmodel.ensure("kiln's live", timeout_s=0)
        self.assertIn("did not answer", str(ctx.exception))


class CallersTest(unittest.TestCase):
    """Every path that reaches the local server starts it first."""

    def test_the_gpu_fallback_starts_the_local_server(self):
        from supervisor import selfhosted
        opened = object()
        servers = {"gpu": {"url": "http://gpu-box.example:8080/v1", "sampling": {}, "think_budget": 0}}
        with mock.patch.object(selfhosted, "SERVERS", servers), mock.patch.object(selfhosted, "FALLBACK", LOCAL), \
                mock.patch.object(selfhosted, "_open", side_effect=[(None, "network: refused"), (opened, None)]), \
                mock.patch.object(localmodel, "ensure") as ensure:
            resp, label, _ = selfhosted.open_reply("shaft", {"model": "gpu/bonsai2", "messages": []})
        ensure.assert_called_once()
        self.assertIs(resp, opened)
        self.assertEqual(label, "gpu/bonsai2 (local fallback)")

    def test_a_fallback_whose_server_cannot_start_says_why(self):
        from supervisor import cloudllm, selfhosted
        servers = {"gpu": {"url": "http://gpu-box.example:8080/v1", "sampling": {}, "think_budget": 0}}
        with mock.patch.object(selfhosted, "SERVERS", servers), mock.patch.object(selfhosted, "FALLBACK", LOCAL), \
                mock.patch.object(selfhosted, "_open", side_effect=[(None, "network: refused")]) as op, \
                mock.patch.object(selfhosted, "_record"), \
                mock.patch.object(localmodel, "ensure", side_effect=RuntimeError("not installed: shaft model on")):
            with self.assertRaises(cloudllm.CloudError) as ctx:
                selfhosted.open_reply("shaft", {"model": "gpu/bonsai2", "messages": []})
        self.assertIn("shaft model on", str(ctx.exception))
        self.assertEqual(op.call_count, 1)   # the local server was not tried while down

    def test_a_run_of_an_instance_on_the_local_model_starts_it_and_a_cloud_one_does_not(self):
        from supervisor import runner

        class Stop(Exception):
            pass
        cfgs = {"kiln": {"LLM_BASE_URL": LOCAL}, "wisp": {"LLM_BASE_URL": "broker", "LLM_MODEL": "claude-opus-5-5"}}
        with mock.patch.object(runner, "instance_config", side_effect=cfgs.__getitem__), \
                mock.patch.object(runner, "Broker", side_effect=Stop), \
                mock.patch.object(localmodel, "ensure") as ensure:
            for name in cfgs:
                with self.assertRaises(Stop):
                    runner._launch(name, Path("/nonexistent"), "live", ["live"], None)
        ensure.assert_called_once_with("kiln's live")


class StatusTest(unittest.TestCase):
    NO_COST = {"caps": [], "judge_today_total": 0, "judge_alert": 10 ** 9}

    def _status(self, names: list[str], log_line: str = "") -> tuple[dict, str]:
        """The services and the panel's alert texts on a host whose instances are `names`, each on the local server.
        The alerts are computed inside the patches: panel.alerts reads the instances, SUP_DIR and the plist when it
        runs, so outside them it read the host's real instances/ (a kdtest pinned to :8780 raised the model alert)."""
        from supervisor import dashboard, panel
        sup = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (sup / "supervisor.log").write_text(log_line)
        with mock.patch("supervisor.version.service", return_value=None), \
                mock.patch.object(panel, "SUP_DIR", sup), mock.patch.object(panel, "instance_names", lambda: names), \
                mock.patch.object(panel, "instance_config", lambda n: {"LLM_BASE_URL": LOCAL}), \
                mock.patch.object(localmodel, "plist", return_value=Path(__file__)), \
                mock.patch.object(dashboard, "_scheduler_running", return_value=True):
            svcs = {s["name"]: s for s in dashboard.services()}
            alerts = panel.alerts({"services": list(svcs.values())}, cost=self.NO_COST)
        return svcs, " ".join(a["text"] for a in alerts)

    def test_an_idle_model_server_is_not_an_outage(self):
        svcs, texts = self._status([])   # no instance on it
        self.assertTrue(svcs["model"]["idle"])
        self.assertIn("starts on demand", svcs["model"]["detail"])
        self.assertFalse(svcs["api"]["idle"])   # only the model server runs on demand
        self.assertNotIn("service model", texts)

    def test_the_model_alert_reads_the_test_instances_not_the_hosts(self):
        """Regression: the alert ran after the patches were undone, so the result depended on the machine's real
        instances (kdtest on :8780 failed the idle test). A fixture instance on the server must raise it, by name."""
        _, texts = self._status(["fixture-inst"])
        self.assertIn("service model is not running: fixture-inst uses it (calls go to :8780)", texts)

    def test_missing_pack_start_failure_is_reported(self):
        pack = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pack"
        with mock.patch.object(bonsai_lora, "PACK", pack), \
                mock.patch.object(localmodel, "answers", return_value=False), \
                mock.patch.object(localmodel, "plist", return_value=Path(__file__)), \
                mock.patch.object(localmodel, "_launchctl", side_effect=AssertionError("launchctl called")), \
                mock.patch.object(localmodel, "log") as log:
            with self.assertRaises(RuntimeError) as ctx:
                localmodel.ensure("example")
        log.assert_called_once_with(f"{localmodel.START_FAILED} for example: {ctx.exception}")
        svcs, texts = self._status([], f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {log.call_args.args[0]}\n")
        self.assertFalse(svcs["model"]["idle"])
        for text in (svcs["model"]["detail"], texts):
            self.assertIn("its on-demand start failed", text)
            self.assertIn(str(pack), text)
            self.assertIn("generation_config.json", text)

    def test_an_uninstalled_model_server_is_still_an_outage(self):
        from supervisor import dashboard
        with mock.patch("supervisor.version.service", return_value=None), \
                mock.patch.object(localmodel, "plist", return_value=Path("/nonexistent.plist")), \
                mock.patch.object(dashboard, "_scheduler_running", return_value=True):
            svcs = {s["name"]: s for s in dashboard.services()}
        self.assertFalse(svcs["model"]["idle"])


if __name__ == "__main__":
    unittest.main()

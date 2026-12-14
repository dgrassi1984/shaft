"""Server restart through the paired API and CLI, with service operations replaced by test doubles."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from unittest import mock

from supervisor import __main__ as cli
from supervisor import actions, app_api, autonomy, core, deploy, panel, runner, server_restart, version, web
from supervisor.tests.test_app_api import AppTest, write_or_check_fixtures
from supervisor.tests.test_web import HOST, ME

ROUTE = "/app/v1/server/restart"
NOTHING_OPEN = {"conversations": 0, "replying": [], "cycles": []}


class ServerRestartTest(AppTest):
    def setUp(self):
        super().setUp()
        pids = {"api": 10, "scheduler": os.getpid(), "telegram": 20, "web": 30}
        self.touched = []
        self.forced = False

        def kickstart(name):
            self.touched.append(name)
            if self.forced:
                self.assertIsNone(autonomy.restart_request(), "a forced restart withdraws the drain request first")
            else:
                self.assertTrue(autonomy.restart_request(), "the scheduler drain must be requested first")
            pids[name] += 1

        def new_process(name, old):
            self.assertEqual((self.touched[-1], pids[name]), (name, old + 1))

        for attr, obj, kwargs in (
            ("SUP_DIR", autonomy, {"new": self.sup}),
            ("SUP_DIR", runner, {"new": self.sup}),
            ("SUP_DIR", actions, {"new": self.sup}),
            ("log", actions, {}),
            ("_launchctl", autonomy, {"side_effect": AssertionError("test called launchctl")}),
            ("installed", autonomy, {"return_value": True}),
            ("running", autonomy, {"return_value": True}),
            ("launchd_pid", autonomy, {"side_effect": pids.get}),
            ("_kickstart", deploy, {"side_effect": kickstart}),
            ("_new_process", deploy, {"side_effect": new_process}),
            ("git", version, {"return_value": subprocess.CompletedProcess([], 0, stdout="")}),
            ("scheduled_runs", panel, {"return_value": []}),
        ):
            p = mock.patch.object(obj, attr, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        version.SERVICES.mkdir()
        (version.SERVICES / "scheduler.json").write_text(json.dumps({
            "pid": os.getpid(), "commit": "abc1234", "settings": {"drain": True},
        }))

    def cli(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["restart", "--json", *extra])
        return code, out.getvalue()

    def post_with_worker(self):
        """Run the command's refusal handshake in-process. These calls must refuse before service work."""
        def start(force=False):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["restart", "--json", "--from-web"]), 1)
            row = json.loads(out.getvalue())
            raise server_restart.Refused(row["code"], row["error"])

        with mock.patch.object(server_restart, "start", side_effect=start):
            return self.api(ROUTE, "POST")

    def test_quiet_conversation_allows_web_last_and_scheduler_only_drains(self):
        with runner.Presence("wisp", "quiet"):
            self.assertEqual(self.cli(), (0, '{"ok": true}\n'))
        self.assertEqual(self.touched, ["api", "telegram", "web"])
        self.assertEqual(autonomy.restart_request()["pid"], os.getpid())
        self.assertEqual(self.get(ROUTE)["state"], "done")

    def test_reply_refuses_before_writing_a_restart_or_touching_services(self):
        with runner.Reply("wisp", "api"):
            denied = self.post_with_worker()
        self.error(denied, 409, "busy")
        self.assertIn(b"wisp is replying", denied.body)
        self.assertEqual(self.get(ROUTE)["state"], "idle")
        self.assertIsNone(autonomy.restart_request())
        self.assertEqual(self.touched, [])

    def test_a_message_that_came_while_the_web_answered_stops_it_before_the_api(self):
        """The barrier holds new conversations only: a message in an open one registers its reply in between."""
        with mock.patch.object(runner, "replying", side_effect=[[], ["api-1"]]), \
                mock.patch.object(core, "instance_names", return_value=["wisp"]):
            code, said = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("wisp is replying", said)
        self.assertEqual(self.touched, [])
        self.assertEqual(self.get(ROUTE)["state"], "failed")

    def test_a_service_that_does_not_come_back_is_a_failure_and_the_web_is_left_alone(self):
        with mock.patch.object(deploy, "_new_process", side_effect=deploy.StepFailed("api: no new process")):
            self.assertEqual(self.cli(), (1, '{"ok": false, "error": "api: no new process"}\n'))
        self.assertEqual(self.touched, ["api"])
        self.assertEqual(self.get(ROUTE)["error"], "api: no new process")

    def test_a_reply_still_being_settled_by_the_api_refuses_too(self):
        """The reply is over for its reader, but the API process still holds the instance to commit what it changed."""
        with mock.patch.object(runner, "busy_with", side_effect=lambda n: "api since 15:38" if n == "wisp" else None):
            self.error(self.post_with_worker(), 409, "busy")
        self.assertEqual(self.touched, [])
        with mock.patch.object(runner, "busy_with", return_value="live since 15:05"):   # a cycle is never in the way
            self.assertEqual(self.cli(), (0, '{"ok": true}\n'))

    def test_skips_stopped_and_uninstalled_services_and_preserves_a_pending_drain(self):
        first = autonomy.request_restart(os.getpid(), within_s=600)
        with mock.patch.object(autonomy, "running", side_effect=lambda n: n != "api"), \
                mock.patch.object(autonomy, "installed", side_effect=lambda n: n != "telegram"):
            self.assertEqual(self.cli(), (0, '{"ok": true}\n'))
        self.assertEqual(self.touched, ["web"])
        self.assertEqual(autonomy.restart_request(), first)

    def test_one_service_failure_is_reported_by_the_cli_and_get(self):
        with mock.patch.object(deploy, "_kickstart", side_effect=deploy.StepFailed("API replacement failed")):
            self.assertEqual(self.cli(), (1, '{"ok": false, "error": "API replacement failed"}\n'))
        answer = self.get(ROUTE)
        self.assertEqual((answer["pid"], answer["state"], answer["error"]),
                         (os.getpid(), "failed", "API replacement failed"))
        self.assertIsNotNone(answer["at"])

    def test_dead_running_record_reads_failed(self):
        autonomy._write_json(self.sup / "server-restart.json", {
            "pid": 987654, "state": "running", "at": 1796893200, "error": None,
        })
        with mock.patch.object(version, "_alive", side_effect=lambda pid: pid == os.getpid()):
            answer = self.get(ROUTE)
        self.assertEqual(answer, {"pid": os.getpid(), "state": "failed", "at": app_api.stamp(1796893200),
                                  "error": "The restart process stopped before it finished.", "stale": []})

    def test_second_post_refuses_during_restart(self):
        def while_running(at):
            self.assertEqual(self.get(ROUTE)["state"], "running")
            self.error(self.post_with_worker(), 409, "restarting")

        server_restart._run(while_running)
        self.assertEqual(self.touched, ["api", "telegram", "web"])

    def test_post_refuses_while_deploy_holds_its_lock(self):
        with deploy._one_at_a_time():
            self.error(self.post_with_worker(), 409, "restarting")
        self.assertEqual(self.touched, [])
        self.assertIsNone(autonomy.restart_request())

    def test_unpaired_requests_do_not_start_or_read_a_restart(self):
        with mock.patch.object(server_restart, "start") as start, mock.patch.object(server_restart, "status") as status:
            for method in ("GET", "POST"):
                self.error(self.api(ROUTE, method, bearer=False), 401, "unpaired")
        start.assert_not_called()
        status.assert_not_called()

    def test_stale_list_and_decoding_fixture(self):
        for service, pid, commit in (("api", os.getpid(), "old"), ("telegram", 987654, "old"),
                                     ("web", os.getpid(), "older")):
            (version.SERVICES / f"{service}.json").write_text(json.dumps({"pid": pid, "commit": commit}))

        def diff(*args, **kwargs):
            changed = "supervisor/example.py\n" if args[2] != "abc1234" else ""
            return subprocess.CompletedProcess(args, 0, stdout=changed)

        with mock.patch.object(version, "git", side_effect=diff), \
                mock.patch.object(version, "_alive", side_effect=lambda pid: pid == os.getpid()), \
                mock.patch.object(app_api, "os", mock.Mock(getpid=lambda: 12345)):
            answer = self.get(ROUTE)
        self.assertEqual(answer, {"pid": 12345, "state": "idle", "at": None, "error": None, "stale": ["api", "web"]})
        write_or_check_fixtures(self, {"server-restart": answer})

    def test_post_writes_running_response_before_releasing_child_in_its_own_session(self):
        child = (
            "import json, os, sys\n"
            "assert os.getpid() == os.getpgrp() == os.getsid(0)\n"
            "print(json.dumps({'ok': True, 'at': 1796893200}), flush=True)\n"
            "assert sys.stdin.read() == ''\n"
        )
        handler = web.Handler.__new__(web.Handler)
        handler.path = ROUTE
        handler.headers = {"host": HOST, "tailscale-user-login": ME,
                           "authorization": f"Bearer {self.device}.{self.secret}"}
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"POST {ROUTE} HTTP/1.1"
        handler.wfile = io.BytesIO()
        proc = None
        spawn_detached = actions._spawn_detached

        def spawn(*args, **kwargs):
            nonlocal proc
            proc = spawn_detached(*args, **kwargs)
            return proc

        def write(data):
            self.assertFalse(proc.stdin.closed)
            return io.BytesIO.write(handler.wfile, data)

        with mock.patch.object(actions, "_cli", return_value=[sys.executable, "-c", child]) as argv, \
                mock.patch.object(actions, "_spawn_detached", side_effect=spawn), \
                mock.patch.object(handler.wfile, "write", side_effect=write):
            handler.do_POST()
        argv.assert_called_once_with(["restart", "--json", "--from-web"])
        self.assertTrue(proc.stdin.closed)
        self.assertEqual(proc.wait(timeout=5), 0)
        headers, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        self.assertIn(b"200 OK", headers)
        self.assertEqual(json.loads(body), {"pid": os.getpid(), "state": "running", "at": app_api.stamp(1796893200),
                                            "error": None, "stale": []})

    # -- Restart now (force): the operator's choice to cut what is open instead of waiting for it --------------------

    def test_force_restarts_through_a_reply_and_restarts_the_scheduler_now(self):
        """The queued restart refuses during a reply and only drains the scheduler; forced, every service restarts now,
        the scheduler first, and no drain request is left for the new scheduler."""
        autonomy.request_restart(os.getpid(), within_s=600)       # a drain already queued is withdrawn, not waited on
        self.forced = True
        with runner.Reply("wisp", "api"), mock.patch.object(core, "instance_names", return_value=["wisp"]), \
                mock.patch.object(actions, "log_forced") as forced:
            self.assertEqual(self.cli("--force"), (0, '{"ok": true}\n'))
        self.assertEqual(self.touched, ["scheduler", "api", "telegram", "web"])
        self.assertIsNone(autonomy.restart_request())
        self.assertEqual(self.get(ROUTE)["state"], "done")
        forced.assert_called_once()
        self.assertIn("replying: wisp", forced.call_args.args[2])

    def test_force_on_a_reply_that_arrives_mid_restart_still_restarts_the_api(self):
        self.forced = True
        with mock.patch.object(runner, "replying", return_value=["api-1"]), \
                mock.patch.object(core, "instance_names", return_value=["wisp"]), \
                mock.patch.object(actions, "log_forced"):
            self.assertEqual(self.cli("--force"), (0, '{"ok": true}\n'))
        self.assertIn("api", self.touched)

    def test_post_force_reaches_the_command_and_a_bad_force_is_refused(self):
        with mock.patch.object(server_restart, "start", return_value=(1796893200, lambda: None)) as start:
            self.assertEqual(self.api(ROUTE, "POST", {"force": True}).status, 200)
            start.assert_called_once_with(True)
            start.reset_mock()
            self.assertEqual(self.api(ROUTE, "POST").status, 200)    # an empty body is the queued restart
            start.assert_called_once_with(False)
            start.reset_mock()
            self.error(self.api(ROUTE, "POST", {"force": "yes"}), 400, "bad_request")
            start.assert_not_called()

    def test_spawned_command_carries_force(self):
        def proc(*args, **kwargs):
            return mock.Mock(stdout=io.StringIO('{"ok": true, "at": 1796893200}\n'))

        with mock.patch.object(actions, "_spawn_detached", side_effect=proc) as spawn, \
                mock.patch.object(server_restart.select, "select", side_effect=lambda r, w, x, t: (r, w, x)), \
                mock.patch.object(server_restart.threading, "Thread"):
            server_restart.start(True)
            server_restart.start()
        self.assertEqual([c.args[0] for c in spawn.call_args_list],
                         [["restart", "--json", "--from-web", "--force"], ["restart", "--json", "--from-web"]])

    def test_get_counts_what_a_forced_restart_would_interrupt(self):
        """The apps' confirmation says how many conversations a Restart now cuts: the count comes from the GET."""
        with mock.patch.object(core, "instance_names", return_value=["wisp", "kite"]), \
                mock.patch.object(panel, "scheduled_runs", return_value=["kite (live since 13:50)"]), \
                runner.Presence("wisp", "one"), runner.Presence("wisp", "two"), runner.Presence("kite", "three"), \
                runner.Reply("wisp", "api"):
            self.assertNotIn("open", self.get(ROUTE))                # the 1 s restart poll never counts
            answer = self.get(ROUTE + "?open=1")
        self.assertEqual(answer["open"], {"conversations": 3, "replying": ["wisp"], "cycles": ["kite (live since 13:50)"]})

    def test_force_marks_a_waiting_drain_cancelled_so_settings_shows_no_stale_wait(self):
        autonomy.request_restart(os.getpid(), within_s=600)
        autonomy._write_json(autonomy._drain_path(), {"pid": os.getpid(), "at": 1, "state": "draining",
                                                      "waiting": ["wisp (live)"]})
        self.forced = True
        with mock.patch.object(actions, "log_forced"):
            self.assertEqual(self.cli("--force"), (0, '{"ok": true}\n'))
        self.assertEqual(autonomy.drain_status()["state"], "cancelled")
        self.assertIsNone(autonomy.draining_now())

    def test_force_never_kicks_a_scheduler_that_already_drained_and_relaunches_itself(self):
        """Codex review: drain_tick commits 'drained' and drops the request before relaunch(); a cancel then finds
        nothing, and a second kickstart could kill the fresh scheduler."""
        autonomy._write_json(autonomy._drain_path(), {"pid": os.getpid(), "at": 1, "state": "drained", "waiting": []})
        self.forced = True
        waited = []
        with mock.patch.object(actions, "log_forced"), \
                mock.patch.object(deploy, "_new_process", side_effect=lambda n, old: waited.append(n)):
            self.assertEqual(self.cli("--force"), (0, '{"ok": true}\n'))
        self.assertEqual(self.touched, ["api", "telegram", "web"])
        self.assertEqual(waited[0], "scheduler")

    def test_an_unreadable_run_list_never_blocks_the_count(self):
        with mock.patch.object(panel, "scheduled_runs", side_effect=OSError("no pgrep")):
            open_ = self.get(ROUTE + "?open=1")["open"]
        self.assertTrue(open_["cycles"][0].startswith("unknown:"))

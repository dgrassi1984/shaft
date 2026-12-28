"""Run directly with Python 3.12: fixture settings and services through the real /app/v1 dispatcher, no socket or app."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import fixture_server as fixture


class FixtureSettingsTest(unittest.TestCase):
    def test_fixture_refuses_repository_root_and_ancestors_before_writing(self):
        for base in (fixture.ROOT, *fixture.ROOT.parents):
            with self.subTest(base=base), mock.patch.object(Path, "mkdir", side_effect=AssertionError("wrote before refusal")), self.assertRaises(SystemExit):
                fixture.setup(base, 8899)

    def test_fixture_html_avoids_launchctl_and_real_secrets_and_settings_stay_isolated(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory:
            base = Path(directory).resolve()   # setup resolves it too: /var is /private/var on macOS
            previous = os.environ.get("SHAFT_SUPERVISOR_DIR")
            try:
                web, chat, messages, push = fixture.setup(base, 8899)
                from supervisor import actions, autonomy, core, dashboard, opconfig, version, web_config, web_settings
                for method in ("run", "Popen"):
                    mock.patch(f"subprocess.{method}", side_effect=AssertionError("fixture spawned a process")).start()

                # These HTML dependencies must never query launchctl or load PROJECT/.env.
                self.assertTrue(dashboard._scheduler_running())
                self.assertEqual(core.secrets_env(), {})
                self.assertEqual(web_settings.secrets_env(), {})
                self.assertTrue(next(s for s in dashboard.services() if s["name"] == "scheduler")["running"])
                html = str(web_settings.page_body({"settings": [], "file": "fixture"}, [], []))
                self.assertIn("none", html)

                def request(path, method="GET", data=None, token=None):
                    headers = {"host": "127.0.0.1:8899"}
                    if token:
                        headers["authorization"] = f"Bearer {token}"
                    if data is not None:
                        headers["content-type"] = "application/json"
                    response = web.respond(web.Request(method, path, headers,
                                                       json.dumps(data).encode() if data is not None else b""))
                    return response.status, json.loads(response.body)

                status, paired = request("/app/v1/pair", "POST", {"link": web.new_pairing("fixture-app"), "platform": "ios"})
                self.assertEqual(status, 200, paired)
                token = f"{paired['device']}.{paired['secret']}"

                def api(path, method="GET", data=None, expected=200):
                    status, body = request(path, method, data, token)
                    self.assertEqual(status, expected, body)
                    return body

                path = "/app/v1/settings/tundra"
                settings = api(path)
                self.assertEqual(settings["operator_name"]["value"], "Operator")
                for field, value in (("operator_name", "Fixture operator"), ("wake_interval", 0),
                                     ("effort", "high"), ("model", settings["model"]["choices"][0]["model"]),
                                     ("cloud_cap", 2.5), ("channel", "telegram"), ("cloud_cap", None)):
                    saved = api(path, "POST", {"field": field, "value": value, "expect": settings[field]["value"]})
                    self.assertEqual(saved["notes"], ["nothing to change"] if field == "model" else [])
                    settings = saved["settings"]
                    self.assertEqual(settings[field]["value"], value)
                self.assertEqual(settings["wake_on_messages"], {"value": False, "min_minutes": 5, "per_day": 20})
                self.assertIs(settings["wake_on_messages"]["value"], False)
                saved = api(path, "POST", {"field": "wake_on_messages", "value": True, "expect": False})
                self.assertEqual(saved["applies"], "now")
                self.assertIs(saved["settings"]["wake_on_messages"]["value"], True)
                self.assertIs(api(path)["wake_on_messages"]["value"], True)
                self.assertEqual(core.instance_root("tundra"), base / "instances" / "tundra")
                self.assertEqual(opconfig.instance_root("tundra"), base / "instances" / "tundra")
                self.assertEqual(core._tool_settings("tundra")["channel"], "telegram")
                self.assertNotIn("cloud_daily_usd", core._tool_settings("tundra"))
                # HTML access-page actions still need the limits/channel command stubs.
                self.assertEqual(web_config.run("limit", "tundra", {"limit": "cloud-cap", "value": "3.5"})[0], 200)
                self.assertEqual(core._tool_settings("tundra")["cloud_daily_usd"], 3.5)
                self.assertEqual(web_config.run("channel", "tundra", {"value": "web"})[0], 200)
                self.assertEqual(core._tool_settings("tundra")["channel"], "web")
                self.assertTrue(api(path + "/pause", "POST")["settings"]["paused"])
                active = [row["name"] for row in api("/app/v1/instances")["instances"]]
                self.assertNotIn("tundra", active)
                heartbeat = api("/app/v1/heartbeat")["instances"]
                self.assertEqual([row["name"] for row in heartbeat], active)
                self.assertTrue(all(len(row["hourly"]) == 24 for row in heartbeat))
                self.assertTrue(all([window["hours"] for window in row["windows"]] == [1, 24, 168]
                                    for row in heartbeat))
                self.assertFalse(api(path + "/resume", "POST")["settings"]["paused"])

                services = api("/app/v1/services")["services"]
                self.assertEqual([s["pid"] for s in services], [os.getpid(), os.getpid()])
                self.assertTrue(all(s["running"] for s in services))
                fixture.act(base, web, chat, messages, push, "services", ["busy", "tundra replying"])
                api("/app/v1/services/api/restart", "POST", expected=409)
                self.assertEqual(version.service("api", stale=False)["pid"], os.getpid())
                pending = api("/app/v1/services/scheduler/restart", "POST")["services"][1]["drain"]
                self.assertEqual(pending["waiting"], ["tundra replying"])
                at = autonomy.restart_request()["at"]
                api("/app/v1/services/scheduler/restart", "POST")
                self.assertEqual(autonomy.restart_request()["at"], at)
                api("/app/v1/services/scheduler/cancel", "POST")
                self.assertIsNone(autonomy.restart_request())
                self.assertEqual(api("/app/v1/services")["services"][1]["drain"]["state"], "cancelled")
                fixture.act(base, web, chat, messages, push, "services", ["busy"])
                restarted = api("/app/v1/services/api/restart", "POST")["services"][0]
                self.assertTrue(restarted["running"])
                self.assertNotEqual(restarted["pid"], os.getpid())
                api("/app/v1/services/scheduler/restart", "POST")
                fixture.act(base, web, chat, messages, push, "services", ["drain-end"])
                scheduler = api("/app/v1/services")["services"][1]
                self.assertTrue(scheduler["running"])
                self.assertNotEqual(scheduler["pid"], os.getpid())
                self.assertEqual(scheduler["drain"]["state"], "drained")
                # §19: the version gate's route, and an older server for driving the app's "needs a newer server".
                from supervisor import app_api
                # The fixture is the Mac app's loopback server (web.LOCAL): it also names its port and id (§19).
                self.assertEqual(api("/app/v1/version"), {"server": "fixture", "api": app_api.API_VERSION,
                                                          "local_port": web.PORT, "local_id": app_api.LOCAL_ID})
                fixture.act(base, web, chat, messages, push, "version", ["0", "v0.40.0"])
                self.assertEqual(api("/app/v1/version"), {"server": "v0.40.0", "api": 0})
                fixture.act(base, web, chat, messages, push, "version", ["missing"])
                self.assertEqual(api("/app/v1/version", expected=404)["error"]["code"], "not_found")
                self.assertEqual(request("/app/v1/version")[0], 401)   # still the device check first
                fixture.act(base, web, chat, messages, push, "version", [])
                self.assertEqual(api("/app/v1/version")["api"], app_api.API_VERSION)
                restart = "/app/v1/server/restart"
                self.assertEqual(api(restart)["state"], "idle")
                accepted = api(restart, "POST")
                self.assertEqual(accepted["state"], "running")
                self.assertEqual(api(restart, "POST", expected=409)["error"]["code"], "restarting")
                done = api(restart)
                self.assertEqual(done["state"], "done")
                self.assertNotEqual(done["pid"], accepted["pid"])
                fixture.act(base, web, chat, messages, push, "server-restart", ["fail", "Fixture failure."])
                self.assertEqual(api(restart, "POST")["state"], "running")
                failed = api(restart)
                self.assertEqual((failed["state"], failed["error"]), ("failed", "Fixture failure."))
                fixture.act(base, web, chat, messages, push, "server-restart", ["missing"])
                for method in ("GET", "POST"):
                    self.assertEqual(api(restart, method, expected=404)["error"]["code"], "not_found")
                    self.assertEqual(request(restart, method)[0], 401)
                fixture.act(base, web, chat, messages, push, "server-restart", [])
                self.assertEqual(api(restart, "POST")["state"], "running")
                self.assertEqual(api(restart)["state"], "done")
                # Access › Tailnet hosts and the Supervisor pane: the real verbs on this folder's settings file
                core.store_secret(core.INSTANCES / "tundra", "lab-readonly", "fixture-not-a-secret", ["lab.tail-net.ts.net"])
                core.SETTINGS_FILE.write_text(
                    'SHAFT_TAILNET_GRANTS={"tundra": ["lab.tail-net.ts.net:443", "nas.tail-net.ts.net:8443"]}\n')
                tailnet = api("/app/v1/access/tundra")["tailnet"]
                self.assertEqual(tailnet["hosts"], [{"host": "lab.tail-net.ts.net", "port": 443, "keys": ["lab-readonly"]},
                                                    {"host": "nas.tail-net.ts.net", "port": 8443, "keys": []}])
                granted = api("/app/v1/access/tundra", "POST", {"grant": "tailnet", "action": "grant",
                                                                 "what": "lab.tail-net.ts.net:8443"})
                self.assertIn({"host": "lab.tail-net.ts.net", "port": 8443, "keys": ["lab-readonly"]},
                              granted["tailnet"]["hosts"])
                listing = api("/app/v1/supervisor/settings")
                row = next(r for r in listing["settings"] if r["name"] == "SHAFT_TAILNET_GRANTS")
                self.assertEqual(row["source"], "file")
                self.assertEqual(listing["file"], str(base / "sup" / "settings.env"))
                saved = api("/app/v1/supervisor/settings", "POST", {"key": "SHAFT_OPERATOR_PER_DAY", "value": "5",
                                                                    "saw": None})
                self.assertIn("saved SHAFT_OPERATOR_PER_DAY", saved["said"])
                stale = api("/app/v1/supervisor/settings", "POST", {"key": "SHAFT_OPERATOR_PER_DAY", "value": "6",
                                                                    "saw": None}, expected=409)
                self.assertIn("changed since you looked", stale["error"]["message"])
                api("/app/v1/supervisor/settings", "POST", {"key": "SHAFT_WEB_PORT", "value": "1", "saw": None},
                    expected=409)                        # terminal-only: never from an app
                with self.assertRaises(ValueError):
                    actions.run_now(["unknown-fixture-verb"])
                with self.assertRaises(ValueError):        # a JSON verb with no fake never reaches the real runner
                    actions.run_json(["unknown-fixture-verb"])
                with self.assertRaises(AssertionError):
                    autonomy._launchctl("print", "anything")
            finally:
                mock.patch.stopall()
                if previous is None:
                    os.environ.pop("SHAFT_SUPERVISOR_DIR", None)
                else:
                    os.environ["SHAFT_SUPERVISOR_DIR"] = previous


if __name__ == "__main__":
    unittest.main()

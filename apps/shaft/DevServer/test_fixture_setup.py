"""Run directly with Python 3.12: the setup wizard's routes (docs/app-api.md §18) on the fixture server, through the real
/app/v1 dispatcher, no socket or app: what a developer drives the Mac app's wizard against."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import fixture_server as fixture

KEY = "sk-or-v1-fixture-never-written-91c3"


class FixtureSetupTest(unittest.TestCase):
    def test_add_google_account_through_loopback(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            base = Path(directory)
            web, *_ = fixture.setup(base, 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(path, method="GET", data=None, expected=200):
                response = web.respond(web.Request(method, f"/app/v1/{path}", headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, expected, response.body)
                return json.loads(response.body)

            self.assertEqual(api("google/clients"), {"clients": []})
            source = json.dumps({"installed": {"client_id": "example-id", "client_secret": "fixture-secret"}})
            api("google/clients", "POST", {"client": "corp", "json": source})
            self.assertEqual(api("google/clients"), {"clients": ["corp"]})
            self.assertNotIn("fixture-secret", (base / "setup.json").read_text())
            self.assertNotIn("example-id", (base / "setup.json").read_text())
            login = {"address": "wisp@example.com", "client": "corp"}
            path = "google/work/login"
            self.assertEqual(api(path, "DELETE"), {"state": "none"})
            self.assertEqual(api(path, "POST", login), {"url": "https://accounts.google.com/"})
            for _ in range(100):
                row = api(path)
                if row["state"] != "waiting":
                    break
                time.sleep(0.01)
            self.assertEqual(row["state"], "done")
            self.assertEqual(row["missing"], [])
            self.assertEqual(api(path, "DELETE"), {"state": "done", "granted": row["granted"], "missing": []})
            api(path, "POST", login, expected=409)
            access = api("access/tundra")
            self.assertEqual([a["alias"] for a in access["google_accounts"]], ["work"])
            for grant in ("mail", "calendar", "drive", "chat"):
                self.assertFalse(access[grant])

    def test_browser_tabs_access_uses_fixture_grants_and_live_links(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            web, *_ = fixture.setup(Path(directory), 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(path, method="GET", data=None, expected=200):
                response = web.respond(web.Request(method, f"/app/v1/{path}", headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, expected, response.body)
                return json.loads(response.body)

            def grant(kind, action="grant", **fields):
                return api("access/tundra", "POST", {"grant": kind, "action": action, **fields})["browser_tabs"]

            off = {"on": False, "alone": False, "act": False, "never": [], "linked": []}
            self.assertEqual(api("access/tundra")["browser_tabs"], off)
            self.assertEqual(api("browser"), {"browsers": []})
            self.assertEqual(grant("browser_tabs"), {**off, "on": True})
            self.assertTrue(grant("browser_tabs_alone")["alone"])
            self.assertTrue(grant("browser_act")["act"])
            self.assertFalse(grant("browser_act", "revoke")["act"])
            self.assertTrue(grant("browser_act")["act"])
            self.assertEqual(grant("browser_never", what="BANK.EXAMPLE")["never"], ["bank.example"])
            self.assertEqual(grant("browser_tabs", "revoke"),
                             {**off, "alone": True, "never": ["bank.example"]})
            self.assertFalse(grant("browser_tabs")["act"])
            self.assertEqual(grant("browser_tabs", "revoke"),
                             {**off, "alone": True, "never": ["bank.example"]})
            self.assertFalse(grant("browser_tabs_alone", "revoke")["alone"])
            self.assertEqual(grant("browser_never", "revoke", what="bank.example"), off)

            hello = {"host": "a" * 32, "browser": "Vivaldi", "version": "0.1.0", "all_sites": False}
            api("browser/link", "POST", hello)
            linked = api("browser")["browsers"]
            self.assertEqual(api("access/tundra")["browser_tabs"], {**off, "linked": linked})
            self.assertEqual([{k: row[k] for k in ("browser", "version", "all_sites", "outdated", "can_act")} for row in linked],
                             [{"browser": "Vivaldi", "version": "0.1.0", "all_sites": False, "outdated": True, "can_act": False}])
            api("browser/link", "POST", {**hello, "version": "0.3.0", "all_sites": True})
            row = api("access/tundra")["browser_tabs"]["linked"][0]
            self.assertEqual((row["all_sites"], row["outdated"], row["can_act"]), (True, False, False))
            api("browser/link", "POST", {**hello, "version": "0.4.0", "all_sites": True})
            row = api("access/tundra")["browser_tabs"]["linked"][0]
            self.assertEqual((row["all_sites"], row["outdated"], row["can_act"]), (True, False, True))

    def test_messenger_access_uses_only_fixture_conversations_and_states(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            base = Path(directory)
            web, chat, messages, push = fixture.setup(base, 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(path, method="GET", data=None, expected=200):
                response = web.respond(web.Request(method, f"/app/v1/{path}", headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, expected, response.body)
                return json.loads(response.body)

            def state(app, value):
                fixture.act(base, web, chat, messages, push, "messenger", [app, value])

            def grant(action, **which):
                return api("access/tundra", "POST", {"grant": "messenger", "app": "whatsapp",
                                                    "action": action, **which})["messengers"][1]

            state("signal", "needs-keychain")
            state("whatsapp", "absent")
            apps = api("access/tundra")["messengers"]
            self.assertEqual([app["state"] for app in apps], ["needs-keychain", "absent"])
            error = api("messengers/signal/chats", expected=409)["error"]
            self.assertEqual(error["message"], apps[0]["problem"])
            self.assertIn("Always Allow", api("messengers/signal/allow", "POST")["said"])
            state("signal", "ready")
            self.assertEqual(api("access/tundra")["messengers"][0]["state"], "ready")
            self.assertIsNone(api("messengers/signal/chats")["chats"][1]["last"])

            state("whatsapp", "ready")
            rows = api("messengers/whatsapp/chats")["chats"]
            self.assertEqual([c["id"] for c in rows], ["7a117a117a117a11", "4e404e404e404e40"])
            self.assertEqual(grant("grant", what="7a117a117a117a11")["chats"],
                             [{"id": "7a117a117a117a11", "name": "Trail group"}])
            self.assertTrue(grant("grant", all=True)["all"])
            state("whatsapp", "needs-disk-access")
            remaining = grant("revoke", all=True)
            self.assertFalse(remaining["all"])
            self.assertEqual(remaining["chats"][0]["id"], "7a117a117a117a11")
            self.assertEqual(grant("revoke", what="7a117a117a117a11")["chats"], [])
            watched = api("settings/tundra")["watch_messenger"]
            self.assertEqual(watched, {"value": "off", "choices": ["off", "inbox", "wake"]})
            saved = api("settings/tundra", "POST",
                        {"field": "watch_messenger", "value": "inbox", "expect": "off"})
            self.assertEqual(saved["settings"]["watch_messenger"]["value"], "inbox")

    def test_lists_the_names_of_saved_server_keys(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            web, *_ = fixture.setup(Path(directory), 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(method, path, body=b""):
                response = web.respond(web.Request(method, f"/app/v1/setup/{path}", headers, body))
                self.assertEqual(response.status, 200, response.body)
                return json.loads(response.body)

            self.assertEqual(api("GET", "secrets"), {"names": []})
            for name, value in (("SCRAPEBADGER_API_KEY", KEY), ("HF_TOKEN", "hf_example")):
                self.assertEqual(api("POST", "secret", json.dumps({"name": name, "value": value}).encode()),
                                 {"said": f"{name} saved"})
            self.assertEqual(api("GET", "secrets"), {"names": ["SCRAPEBADGER_API_KEY", "HF_TOKEN"]})

    def test_a_new_instance_then_its_deletion(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            web, *_ = fixture.setup(Path(directory), 8899)
            for method in ("run", "Popen"):
                mock.patch(f"subprocess.{method}", side_effect=AssertionError("fixture spawned a process")).start()
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(method, path, data=None):
                response = web.respond(web.Request(method, f"/app/v1/{path}", headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, 200, response.body)
                return json.loads(response.body)

            models = api("GET", "setup/models")
            self.assertIn(models["value"], [c["model"] for c in models["choices"]])
            api("POST", "setup/instance", {"name": "ledger", "operator": "Ada", "model": models["value"],
                                           "drive": "Keep the ledgers.", "autonomy": "own"})
            listed = api("GET", "instances")
            self.assertIn("ledger", [r["name"] for r in listed["instances"]] + [p["name"] for p in listed["paused"]])
            self.assertEqual(api("POST", "instances/ledger/delete", {"confirm": "ledger"}),
                             {"deleted": "ledger", "archive": ".supervisor/deleted/ledger-fixture.tar.gz"})
            listed = api("GET", "instances")
            self.assertNotIn("ledger", [r["name"] for r in listed["instances"]] + [p["name"] for p in listed["paused"]])

    def test_the_wizard_from_model_to_hello(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory:
            base = Path(directory).resolve()   # setup resolves it too: /var is /private/var on macOS
            previous = os.environ.get("SHAFT_SUPERVISOR_DIR")
            try:
                web, chat, messages, push = fixture.setup(base, 8899)
                from supervisor import actions, core
                for method in ("run", "Popen"):
                    mock.patch(f"subprocess.{method}", side_effect=AssertionError("fixture spawned a process")).start()

                def request(path, method="GET", data=None, token=None):
                    headers = {"host": "127.0.0.1:8899"}
                    if token:
                        headers["authorization"] = f"Bearer {token}"
                    if data is not None:
                        headers["content-type"] = "application/json"
                    response = web.respond(web.Request(method, path, headers,
                                                       json.dumps(data).encode() if data is not None else b""))
                    return response.status, json.loads(response.body)

                status, paired = request("/app/v1/pair", "POST", {"link": web.new_pairing("mac-app"), "platform": "macos"})
                self.assertEqual(status, 200, paired)
                token = f"{paired['device']}.{paired['secret']}"

                def api(path, method="GET", data=None, expected=200):
                    status, body = request(path, method, data, token)
                    self.assertEqual(status, expected, body)
                    return body

                # Model: OpenRouter is off without its key, and its check fails with the provider's words.
                used = api("/app/v1/setup/provider", "POST", {"provider": "openrouter"})
                self.assertEqual(used["covers"], [])
                self.assertIn("OPENROUTER_API_KEY", used["off"][0]["why"])
                self.assertEqual(used["model"], "openrouter/xiaomi/mimo-v2.6-pro")
                check = api("/app/v1/setup/provider/check", "POST", {"provider": "openrouter"})
                self.assertFalse(check["ok"])
                self.assertIn("401", check["models"][0]["error"])
                # The key: kept by name only, never its value anywhere in the fixture's folder.
                self.assertEqual(api("/app/v1/setup/secret", "POST", {"name": "OPENROUTER_API_KEY", "value": KEY}),
                                 {"said": "OPENROUTER_API_KEY saved"})
                for path in base.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(KEY, path.read_text(errors="ignore"), str(path))
                used = api("/app/v1/setup/provider", "POST", {"provider": "openrouter"})
                self.assertEqual(used["off"], [])
                self.assertIn("instances", used["covers"])
                self.assertTrue(api("/app/v1/setup/provider/check", "POST", {"provider": "openrouter"})["ok"])
                # Custom: the verb's own refusals, and a model whose name says fail fails its check.
                err = api("/app/v1/setup/provider", "POST", {"provider": "custom", "model": "m"}, expected=409)
                self.assertIn("--price-in", err["error"]["message"])
                used = api("/app/v1/setup/provider", "POST", {
                    "provider": "custom", "model": "big", "base_url": "http://127.0.0.1:9/v1", "price_in": 0,
                    "price_out": 0, "judge_model": "fail-judge", "judge_price_in": 0, "judge_price_out": 0})
                self.assertEqual(used["model"], "custom/big")
                self.assertEqual([o["function"] for o in used["off"]], ["describe"])
                rows = api("/app/v1/setup/provider/check", "POST", {"provider": "custom"})["models"]
                self.assertEqual([r["ok"] for r in rows], [True, False])
                api("/app/v1/setup/provider", "POST", {"provider": "codex"})
                self.assertTrue(api("/app/v1/setup/provider/check", "POST", {"provider": "codex"})["ok"])

                # Your instance: the drives, then the instance made here, paused until the first reply.
                drives = api("/app/v1/setup/drives")["drives"]
                self.assertEqual([d["id"] for d in drives], ["assistant", "research", "builder", "improve"])
                self.assertEqual(drives[3]["text"], fixture.TEMPLATE_DRIVE)
                made = api("/app/v1/setup/instance", "POST", {"name": "ledger", "operator": "Ada",
                                                              "model": "codex/gpt-6-astra", "drive": drives[0]["text"],
                                                              "autonomy": "own"})
                self.assertEqual(made, {"instance": "ledger", "done": ["new", "config", "drive"], "paused": True})
                self.assertEqual((base / "instances" / "ledger" / "drive.md").read_text().strip(), drives[0]["text"])
                # Paused until its first reply, it is listed under `paused`, not in the sidebar's `instances` (v0.64.0).
                listed = api("/app/v1/instances")
                self.assertIn("ledger", [i["name"] for i in listed["paused"]])
                self.assertNotIn("ledger", [i["name"] for i in listed["instances"]])
                settings = api("/app/v1/settings/ledger")
                self.assertTrue(settings["paused"])
                self.assertEqual(settings["operator_name"]["value"], "Ada")
                self.assertEqual(settings["model"]["value"], "codex/gpt-6-astra")
                # Asked again while it waits for its first reply (the app quit before it heard): finished, no second new.
                again = api("/app/v1/setup/instance", "POST", {"name": "ledger", "operator": "Ada",
                                                               "model": "codex/gpt-6-astra", "drive": drives[0]["text"],
                                                               "autonomy": "own"})
                self.assertEqual(again["done"], ["new", "config", "drive"])
                err = api("/app/v1/setup/instance", "POST", {"name": "wisp", "operator": "Ada",
                                                             "model": "codex/gpt-6-astra", "drive": "d",
                                                             "autonomy": "own"}, expected=409)
                self.assertIn("already exists", err["error"]["message"])
                err = api("/app/v1/setup/instance", "POST", {"name": "other", "operator": "Ada", "model": "m",
                                                             "drive": "d", "autonomy": "own"}, expected=400)
                self.assertIn("not a model an instance may run on", err["error"]["message"])   # refused before `new`
                self.assertFalse((core.INSTANCES / "other").exists())

                # Access (the wizard's non-Google rows): nothing granted yet; then a folder, the browser, web search
                # and a Telegram bot, each answered with the fresh access.
                none = api("/app/v1/access/ledger")
                self.assertEqual((none["folder"], none["browser"], none["web_search"], none["telegram"]),
                                 (None, {"installed": None, "run": True}, False, False))
                outside = Path(tempfile.mkdtemp())          # SHAFT's own tree may not be shared: this one may
                self.addCleanup(outside.rmdir)
                granted = api("/app/v1/access/ledger", "POST", {"grant": "folder", "action": "grant", "what": str(outside)})
                self.assertEqual(granted["folder"], str(outside.resolve()))
                self.assertEqual(granted["folders"], [{"label": outside.resolve().name, "path": str(outside.resolve())}])
                err = api("/app/v1/access/ledger", "POST", {"grant": "folder", "action": "grant",
                                                             "what": str(base / "nowhere")}, expected=409)
                self.assertIn("is not a directory", err["error"]["message"])
                self.assertEqual(api("/app/v1/access/ledger", "POST", {"grant": "browser", "action": "grant"})["browser"],
                                 {"installed": "1.58.0-fixture", "run": True})
                self.assertEqual(api("/app/v1/setup/secret", "POST", {"name": "SCRAPEBADGER_API_KEY", "value": KEY}),
                                 {"said": "SCRAPEBADGER_API_KEY saved"})
                err = api("/app/v1/setup/telegram", "POST", {"name": "ledger", "token": "bad-token"}, expected=409)
                self.assertIn("Telegram refused the token", err["error"]["message"])
                self.assertIn("ledger", api("/app/v1/setup/telegram", "POST",
                                            {"name": "ledger", "token": "123456:fixture-token-never-kept"})["said"])
                after = api("/app/v1/access/ledger")
                self.assertEqual((after["web_search"], after["telegram"]), (True, True))
                # Telegram on, then a pairing code the fixture "sends" to the bot: the status shows it land.
                status = api("/app/v1/setup/telegram/status/ledger")
                self.assertEqual((status["token"], status["bot"], status["service"], status["paired"]),
                                 (True, "ledger_fixture_bot", False, False))
                self.assertIn("installed", api("/app/v1/setup/telegram/service", "POST", {})["said"])
                mock.patch.object(fixture, "PAIR_AFTER_S", 0.2).start()     # stopped with the others below
                pair = api("/app/v1/setup/telegram/pair/ledger", "POST", {})
                self.assertRegex(pair["code"], r"^[0-9A-F]{8}$")
                self.assertTrue(pair["pairing"])
                for _ in range(100):
                    status = api("/app/v1/setup/telegram/status/ledger")
                    if status["paired"]:
                        break
                    time.sleep(0.05)
                self.assertEqual((status["paired"], status["account"], status["service"]),
                                 (True, "fixture_operator", True))
                self.assertIsNone(api("/app/v1/setup/telegram/pair/ledger", "POST", {})["code"])
                for path in base.rglob("*"):
                    if path.is_file():
                        self.assertNotIn("fixture-token-never-kept", path.read_text(errors="ignore"), str(path))

                # Google: no account until `act google` (the app's own local login); then the pickers' lists and the
                # grants, each answered with the fresh access; a refused label stops with the verb's words.
                err = api("/app/v1/google/google/labels", expected=409)
                self.assertIn("not logged in", err["error"]["message"])
                fixture.act(base, web, chat, messages, push, "google", [])
                self.assertEqual(api("/app/v1/google/google/labels")["labels"], fixture.GOOGLE_LABELS)
                cals = api("/app/v1/google/google/calendars")["calendars"]
                self.assertEqual([(c["id"], c["primary"]) for c in cals],
                                 [(fixture.ME, True), ("team@group.calendar.google.com", False)])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "mail", "action": "grant", "alias": "google",
                                                                "what": "Receipts"})
                self.assertEqual(granted["mail"], [{"account": "google", "label": "Receipts", "all": False, "draft": False}])
                self.assertEqual([a["alias"] for a in granted["google_accounts"]], ["google"])
                err = api("/app/v1/access/ledger", "POST", {"grant": "mail", "action": "grant", "alias": "google",
                                                            "what": "Refused here"}, expected=409)
                self.assertIn("no label 'Refused here'", err["error"]["message"])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "calendar", "action": "grant", "alias": "google",
                                                                "what": fixture.ME, "writable": True})
                self.assertEqual(granted["calendar"], [{"account": "google", "calendar": fixture.ME,
                                                        "name": fixture.ME, "write": True}])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "drive", "action": "grant", "alias": "google",
                                                                "all": True})
                self.assertEqual(granted["drive"], [{"account": "google", "reach": "all"}])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "chat", "action": "grant", "alias": "google"})
                self.assertEqual(granted["chat"], [{"account": "google", "send": False, "signed": False}])   # Chat drafts sent, signature: off
                # The wizard's downgrades and revocations: write off keeps the read; Drive back to its own files.
                granted = api("/app/v1/access/ledger", "POST", {"grant": "calendar", "action": "revoke",
                                                                "alias": "google", "what": fixture.ME, "writable": True})
                self.assertEqual(granted["calendar"], [{"account": "google", "calendar": fixture.ME,
                                                        "name": fixture.ME, "write": False}])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "drive", "action": "grant", "alias": "google"})
                self.assertEqual(granted["drive"], [{"account": "google", "reach": "own"}])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "chat", "action": "revoke", "alias": "google"})
                self.assertEqual(granted["chat"], [])
                granted = api("/app/v1/access/ledger", "POST", {"grant": "mail", "action": "revoke", "alias": "google",
                                                                "what": "Receipts"})
                self.assertEqual(granted["mail"], [])

                # How it works alone: the real first-reply verb on the fixture's marker, then a budget.
                self.assertEqual(api("/app/v1/setup/autonomy/ledger", "POST", {"then": "stay"}),
                                 {"instance": "ledger", "then": "stay"})
                marker = base / "sup" / "first-reply-ledger"
                self.assertEqual(json.loads(marker.read_text())["then"], "stay")
                saved = api("/app/v1/settings/ledger", "POST", {"field": "cloud_cap", "value": 4.0, "expect": None})
                self.assertEqual(saved["settings"]["cloud_cap"]["value"], 4.0)
                api("/app/v1/setup/autonomy/wisp", "POST", {"then": "stay"}, expected=409)   # never waited for one

                # Say hello: the hidden opening, answered in Main.
                hello = api("/app/v1/setup/hello/ledger", "POST", {})
                self.assertEqual(hello["said"], "ledger is writing its welcome")
                self.assertTrue(hello["chat"]["id"].startswith("web-"))
                again = api("/app/v1/setup/hello/ledger", "POST", {})        # Try again: that chat, nothing asked twice
                self.assertEqual(again, {"said": "ledger was asked for its welcome already", "chat": hello["chat"]})
                api("/app/v1/setup/autonomy/nobody", "POST", {"then": "stay"}, expected=404)

                with self.assertRaises(ValueError):
                    actions.run_json(["unknown-fixture-verb"])
                self.assertEqual(core.TEMPLATE, base / "template")
            finally:
                mock.patch.stopall()
                if previous is None:
                    os.environ.pop("SHAFT_SUPERVISOR_DIR", None)
                else:
                    os.environ["SHAFT_SUPERVISOR_DIR"] = previous


    def test_remarkable_pairing_and_access_use_fixture_state(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            web, *_ = fixture.setup(Path(directory), 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(path, method="GET", data=None, expected=200, remote=False):
                request_headers = {**headers, "tailscale-user-login": fixture.ME} if remote else headers
                response = web.respond(web.Request(method, f"/app/v1/{path}", request_headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, expected, response.body)
                return json.loads(response.body)

            def grant(action):
                return api("access/tundra", "POST", {"grant": "remarkable", "action": action})["remarkable"]

            status = api("remarkable")
            self.assertFalse(status["installed"])
            self.assertFalse(status["instances"]["tundra"])
            off = {"on": False, "paired": False, "connect_url": status["connect_url"]}
            self.assertEqual(api("access/tundra")["remarkable"], off)
            self.assertEqual(grant("grant"), {**off, "on": True})
            refused = api("remarkable/pair", "POST", {"code": "badcodes"}, expected=409)
            self.assertEqual(refused["error"]["message"], "the reMarkable cloud did not accept the code")
            self.assertFalse(api("remarkable")["paired"])
            remote = api("remarkable/pair", "POST", {"code": "abcdefgh"}, expected=403, remote=True)
            self.assertEqual(remote["error"]["code"], "local_only")

            paired = api("remarkable/pair", "POST", {"code": "abcdefgh"})
            self.assertTrue(paired["installed"])
            self.assertTrue(paired["paired"])
            self.assertIsNone(paired["problem"])
            self.assertEqual(api("access/tundra")["remarkable"], {**off, "on": True, "paired": True})
            self.assertTrue(api("remarkable", remote=True)["instances"]["tundra"])

            remote = api("remarkable/unpair", "POST", expected=403, remote=True)
            self.assertEqual(remote["error"]["code"], "local_only")
            self.assertFalse(api("remarkable/unpair", "POST")["paired"])
            self.assertEqual(api("access/tundra")["remarkable"], {**off, "on": True})
            self.assertEqual(grant("revoke"), off)
            self.assertFalse(api("remarkable")["instances"]["tundra"])

    def test_apple_reminders_access(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            web, *_ = fixture.setup(Path(directory), 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(path, method="GET", data=None, expected=200):
                response = web.respond(web.Request(method, f"/app/v1/{path}", headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, expected, response.body)
                return json.loads(response.body)

            def grant(action, **which):
                return api("access/tundra", "POST", {"grant": "apple_reminders", "action": action,
                                                    **which})["apple_reminders"]

            self.assertEqual(api("access/tundra")["apple_reminders"]["state"], "needs-reminders")
            api("apple-reminders/allow", "POST")
            access = api("access/tundra")["apple_reminders"]
            self.assertEqual(access["state"], "ready")
            self.assertEqual(len(access["lists"]), 3)
            api("access/tundra", "POST", {"grant": "apple_reminders", "action": "grant", "what": "Shopping"},
                expected=409)
            self.assertTrue(grant("grant", what="list-family")["lists"][1]["granted"])
            self.assertFalse(grant("revoke", what="list-family")["lists"][1]["granted"])
            self.assertTrue(grant("grant", all=True)["all"])
            api("access/tundra", "POST", {"grant": "apple_reminders", "action": "revoke", "what": "list-family"},
                expected=409)
            self.assertFalse(grant("revoke", all=True)["all"])

    def test_printers_access_uses_fixture_printers(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory, mock.patch.dict(os.environ):
            self.addCleanup(mock.patch.stopall)
            web, *_ = fixture.setup(Path(directory), 8899)
            device, secret = web.add_device("mac-app", "operator@local", "macos")
            headers = {"host": "127.0.0.1:8899", "authorization": f"Bearer {device}.{secret}",
                       "content-type": "application/json"}

            def api(path, method="GET", data=None, expected=200):
                response = web.respond(web.Request(method, f"/app/v1/{path}", headers,
                                                   json.dumps(data).encode() if data is not None else b""))
                self.assertEqual(response.status, expected, response.body)
                return json.loads(response.body)

            acc = api("access/tundra")
            self.assertFalse(acc["printing"])
            self.assertIsNone(acc["printers_problem"])
            self.assertEqual([p["name"] for p in acc["printers"]], ["Office_Laser", "Photo_Inkjet"])
            self.assertTrue(all(not p["granted"] and p["present"] for p in acc["printers"]))

            # Grant individual printer and refuse an unknown one
            acc = api("access/tundra", "POST", {"grant": "printer", "action": "grant", "what": "Photo_Inkjet"})
            self.assertTrue(acc["printing"])
            self.assertEqual({p["name"]: p["granted"] for p in acc["printers"]},
                             {"Office_Laser": False, "Photo_Inkjet": True})
            api("access/tundra", "POST", {"grant": "printer", "action": "grant", "what": "NoSuch"}, expected=409)

            # Plain printing grant allows default (Office_Laser)
            acc = api("access/tundra", "POST", {"grant": "printing", "action": "grant"})
            self.assertEqual({p["name"]: p["granted"] for p in acc["printers"]},
                             {"Office_Laser": True, "Photo_Inkjet": True})

            # Revoke one, then revoke all
            acc = api("access/tundra", "POST", {"grant": "printer", "action": "revoke", "what": "Photo_Inkjet"})
            self.assertEqual({p["name"]: p["granted"] for p in acc["printers"]},
                             {"Office_Laser": True, "Photo_Inkjet": False})
            acc = api("access/tundra", "POST", {"grant": "printing", "action": "revoke"})
            self.assertFalse(acc["printing"])
            self.assertTrue(all(not p["granted"] for p in acc["printers"]))


if __name__ == "__main__":
    unittest.main()

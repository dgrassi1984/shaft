"""Run directly with Python 3.12: fixture /app/v1/keys routes through the real dispatcher, no socket or app."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import fixture_server as fixture


class FixtureKeysTest(unittest.TestCase):
    def test_instance_keys_routes_work_for_paired_devices_and_never_return_values(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-keys-") as directory:
            base = Path(directory).resolve()
            previous = os.environ.get("SHAFT_SUPERVISOR_DIR")
            try:
                web, _chat, _messages, _push = fixture.setup(base, 8899)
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

                # Paired as an iOS (tailnet) device: not loopback-only.
                status, ios = request("/app/v1/pair", "POST", {"link": web.new_pairing("iphone-app"), "platform": "ios"})
                self.assertEqual(status, 200, ios)
                ios_token = f"{ios['device']}.{ios['secret']}"

                # Unpaired request is rejected first.
                self.assertEqual(request("/app/v1/keys/tundra")[0], 401)
                self.assertEqual(request("/app/v1/keys/missing", token=ios_token)[0], 404)

                # Seeded keys on tundra, sorted by name; empty on wisp.
                status, listed = request("/app/v1/keys/tundra", token=ios_token)
                self.assertEqual(status, 200, listed)
                self.assertEqual([k["name"] for k in listed["keys"]],
                                 ["drive", "github", "lightbulb", "petshop", "roverbot", "sitter"])
                self.assertEqual(listed["keys"][0]["kind"], "google")
                self.assertEqual(listed["keys"][0]["address"], "assistant@example.com")
                self.assertEqual(listed["keys"][1]["kind"], "key")
                self.assertIsNone(listed["keys"][1]["address"])
                self.assertNotIn("Ex4mple-S1tter!9876", json.dumps(listed))
                sitter_row = listed["keys"][5]
                self.assertEqual(sitter_row["kind"], "account")
                self.assertEqual(sitter_row["hosts"], ["sitter.example"])
                self.assertEqual(sitter_row["address"], "operator@example.com")
                self.assertEqual(sitter_row["account"], {"state": "used"})

                login_row = listed["keys"][3]
                self.assertEqual(login_row["kind"], "login")
                self.assertIsNone(login_row["address"])
                login = login_row["login"]
                self.assertEqual(login["state"], "waiting")
                self.assertEqual(login["needs"], ["username", "password"])
                self.assertEqual(login["hosts"], ["api.petshop.example"])
                self.assertEqual(login["url"], "https://api.petshop.example/user/login")
                self.assertIn("MD5", login["uses"][1])
                login_path = "/app/v1/keys/tundra/login"
                typed = {"name": "petshop", "username": " operator ", "password": "wrong", "digest": login["digest"]}
                self.assertEqual(request(login_path, "POST", typed)[0], 401)
                self.assertEqual(request(login_path, "POST", dict(typed, password=""), token=ios_token)[0], 400)
                status, stale = request(login_path, "POST", dict(typed, digest="0" * 32), token=ios_token)
                self.assertEqual(status, 409, stale)
                self.assertEqual(stale["error"]["code"], "changed")
                self.assertNotIn(typed["password"], json.dumps(stale))

                status, failed = request(login_path, "POST", typed, token=ios_token)
                self.assertEqual(status, 200, failed)
                row = failed["keys"][3]
                self.assertEqual(row["address"], "operator")
                self.assertEqual(row["login"]["state"], "failed")
                self.assertTrue(row["login"]["problem"])
                self.assertNotIn(typed["password"], json.dumps(failed))

                corrected = dict(typed, username="", password=" sample-password ")
                status, ready = request(login_path, "POST", corrected, token=ios_token)
                self.assertEqual(status, 200, ready)
                self.assertEqual(ready["keys"][3]["address"], "operator")
                self.assertEqual(ready["keys"][3]["login"]["state"], "ready")
                self.assertIsNone(ready["keys"][3]["login"]["problem"])
                self.assertNotIn(corrected["password"].strip(), json.dumps(ready))
                status, unchanged = request(login_path, "POST", dict(corrected, password=""), token=ios_token)
                self.assertEqual((status, unchanged), (200, ready))
                status, refused = request("/app/v1/keys/tundra", "POST", {
                    "name": "petshop", "value": "example", "hosts": ["api.petshop.example"], "replace": True,
                }, token=ios_token)
                self.assertEqual(status, 409, refused)
                self.assertEqual(refused["error"]["code"], "refused")

                def lightbulb(payload):
                    return next(key["login"] for key in payload["keys"] if key["name"] == "lightbulb")

                code_login = lightbulb(listed)
                self.assertEqual(code_login["needs"], ["username"])
                self.assertEqual(code_login["code"], {"sends": True, "sent": False})
                status, pending = request(login_path, "POST", {
                    "name": "lightbulb", "username": "operator", "digest": code_login["digest"],
                }, token=ios_token)
                self.assertEqual(status, 200, pending)
                self.assertEqual(lightbulb(pending)["state"], "code")
                self.assertTrue(lightbulb(pending)["code"]["sent"])

                code_path = "/app/v1/keys/tundra/code"
                status, warning = request(code_path, "POST", {"name": "lightbulb"}, token=ios_token)
                self.assertEqual(status, 200, warning)
                self.assertIn("warning", warning)
                status, refused = request(code_path, "POST", {"name": "lightbulb", "code": "000000"}, token=ios_token)
                self.assertEqual(status, 200, refused)
                self.assertEqual(lightbulb(refused)["state"], "code")
                self.assertTrue(lightbulb(refused)["problem"])
                self.assertNotIn("000000", lightbulb(refused)["problem"])
                status, signed_in = request(code_path, "POST", {"name": "lightbulb", "code": "0A-234"}, token=ios_token)
                self.assertEqual(status, 200, signed_in)
                self.assertEqual(lightbulb(signed_in)["state"], "ready")
                self.assertFalse(lightbulb(signed_in)["code"]["sent"])
                self.assertNotIn("0A-234", json.dumps(signed_in))

                status, empty = request("/app/v1/keys/wisp", token=ios_token)
                self.assertEqual(status, 200, empty)
                self.assertEqual(empty, {"keys": []})

                # Add a key with URL normalization and defaults; secret value never appears in response.
                secret = "tok-fixture-never-echoed-9876"
                status, added = request("/app/v1/keys/tundra", "POST", {
                    "name": "linear",
                    "value": f"  {secret}  ",
                    "hosts": ["https://api.linear.app/graphql", "uploads.linear.app"],
                }, token=ios_token)
                self.assertEqual(status, 200, added)
                self.assertNotIn(secret, json.dumps(added))
                self.assertEqual([k["name"] for k in added["keys"]],
                                 ["drive", "github", "lightbulb", "linear", "petshop", "roverbot", "sitter"])
                linear = next(k for k in added["keys"] if k["name"] == "linear")
                self.assertEqual(linear["hosts"], ["api.linear.app", "uploads.linear.app"])
                self.assertEqual((linear["header"], linear["scheme"]), ("Authorization", "Bearer"))

                def rover(payload):
                    return next(key["login"] for key in payload["keys"] if key["name"] == "roverbot")

                devices_path = "/app/v1/keys/tundra/devices"
                find = {"name": "roverbot"}
                waiting = rover(listed)
                self.assertEqual(waiting["cloud"]["servers"], ["mqtt.example.com:8883"])
                self.assertEqual(waiting["cloud"]["devices"], [])
                self.assertEqual(request(devices_path, "POST", find)[0], 401)
                self.assertEqual(request(devices_path, "POST", find, token=ios_token)[0], 404)

                sign_in = dict(find, username="operator", password="fixture-password", digest=waiting["digest"])
                for unacknowledged in (sign_in, dict(sign_in, cloud=False)):
                    status, refused = request(login_path, "POST", unacknowledged, token=ios_token)
                    self.assertEqual(status, 409, refused)
                    self.assertEqual(refused["error"]["code"], "refused")
                    self.assertEqual(
                        refused["error"]["message"],
                        "This login is for cloud devices: update the SHAFT app to read what it does before you approve it.",
                    )
                self.assertEqual(request(login_path, "POST", dict(sign_in, cloud=1), token=ios_token)[0], 400)
                status, after_refusals = request("/app/v1/keys/tundra", token=ios_token)
                self.assertEqual(status, 200, after_refusals)
                self.assertEqual(rover(after_refusals), waiting)

                sign_in["cloud"] = True
                status, signed_in = request(login_path, "POST", sign_in, token=ios_token)
                self.assertEqual(status, 200, signed_in)
                self.assertNotIn("fixture-password", json.dumps(signed_in))
                ready = rover(signed_in)
                self.assertEqual(ready["state"], "ready")
                self.assertEqual([d["id"] for d in ready["cloud"]["devices"]], ["abc", "xyz"])
                self.assertFalse(any(d["allowed"] for d in ready["cloud"]["devices"]))
                self.assertFalse(ready["cloud"]["commands"])

                grant = dict(find, digest=ready["digest"], devices=["abc"], commands=True)
                for invalid in (
                    dict(grant, devices=["bad,id"]),
                    dict(grant, devices=["unknown"]),
                    dict(grant, commands=1),
                    dict(grant, digest="short"),
                    dict(grant, extra=True),
                ):
                    status, rejected = request(devices_path, "POST", invalid, token=ios_token)
                    self.assertEqual(status, 400, rejected)

                status, stale = request(devices_path, "POST", dict(grant, digest="0" * 32), token=ios_token)
                self.assertEqual(status, 409, stale)
                self.assertEqual(stale["error"]["code"], "changed")
                status, granted = request(devices_path, "POST", grant, token=ios_token)
                self.assertEqual(status, 200, granted)
                status, found = request(devices_path, "POST", find, token=ios_token)
                self.assertEqual(status, 200, found)
                self.assertEqual(rover(granted), rover(found))
                self.assertEqual([d["id"] for d in rover(found)["cloud"]["devices"] if d["allowed"]], ["abc"])
                self.assertTrue(rover(found)["cloud"]["commands"])

                status, cleared = request(devices_path, "POST", dict(grant, devices=[], commands=False), token=ios_token)
                self.assertEqual(status, 200, cleared)
                self.assertFalse(any(d["allowed"] for d in rover(cleared)["cloud"]["devices"]))
                self.assertFalse(rover(cleared)["cloud"]["commands"])
                status, failed = request(login_path, "POST", dict(sign_in, password="wrong"), token=ios_token)
                self.assertEqual(status, 200, failed)
                self.assertEqual(rover(failed)["state"], "failed")
                status, warning = request(devices_path, "POST", find, token=ios_token)
                self.assertEqual(status, 200, warning)
                self.assertEqual(warning["warning"], rover(failed)["problem"])

                # Duplicate name without replace -> 409 exists.
                status, exists = request("/app/v1/keys/tundra", "POST", {
                    "name": "linear", "value": "other-val", "hosts": ["api.linear.app"],
                }, token=ios_token)
                self.assertEqual(status, 409, exists)
                self.assertEqual(exists["error"]["code"], "exists")

                # Duplicate name with replace=True -> 200 with custom header and empty scheme.
                status, replaced = request("/app/v1/keys/tundra", "POST", {
                    "name": "linear", "value": "new-val", "hosts": ["api.linear.app"],
                    "header": "X-Api-Key", "scheme": "", "replace": True,
                }, token=ios_token)
                self.assertEqual(status, 200, replaced)
                linear = next(k for k in replaced["keys"] if k["name"] == "linear")
                self.assertEqual((linear["header"], linear["scheme"]), ("X-Api-Key", ""))
                self.assertNotIn("new-val", json.dumps(replaced))

                # Google login name -> 409 refused even with replace=True.
                status, refused = request("/app/v1/keys/tundra", "POST", {
                    "name": "drive", "value": "new-val", "hosts": ["docs.googleapis.com"], "replace": True,
                }, token=ios_token)
                self.assertEqual(status, 409, refused)
                self.assertEqual(refused["error"]["code"], "refused")

                # Bad inputs -> 400 bad_request, never containing the value.
                bad_secret = "bad\nline-secret-42"
                for payload in (
                    {"name": "BadName", "value": "ok", "hosts": ["api.example.com"]},
                    {"name": "ok", "value": bad_secret, "hosts": ["api.example.com"]},
                    {"name": "ok", "value": "   ", "hosts": ["api.example.com"]},
                    {"name": "ok", "value": "ok", "hosts": ["not a host"]},
                    {"name": "ok", "value": "ok", "hosts": ["api.example.com"], "header": "Bad Header"},
                    {"name": "ok", "value": "ok", "hosts": ["api.example.com"], "scheme": "Line\nBreak"},
                ):
                    status, bad = request("/app/v1/keys/tundra", "POST", payload, token=ios_token)
                    self.assertEqual(status, 400, (payload, bad))
                    self.assertEqual(bad["error"]["code"], "bad_request")
                    self.assertNotIn("secret-42", json.dumps(bad))

                # Account routes: reveal, change (blank keeps), replace refusal, never leaking in list/errors.
                reveal_path = "/app/v1/keys/tundra/reveal"
                account_path = "/app/v1/keys/tundra/account"
                self.assertEqual(request(reveal_path, "POST", {"name": "sitter"})[0], 401)
                self.assertEqual(request(account_path, "POST", {"name": "sitter"})[0], 401)

                # Non-account keys and missing keys -> 404 not_found on reveal and account.
                for non_account in ("github", "drive", "petshop", "missing"):
                    status, body = request(reveal_path, "POST", {"name": non_account}, token=ios_token)
                    self.assertEqual(status, 404, (non_account, body))
                    self.assertEqual(body["error"]["code"], "not_found")
                    status, body = request(account_path, "POST", {"name": non_account, "username": "x"}, token=ios_token)
                    self.assertEqual(status, 404, (non_account, body))
                    self.assertEqual(body["error"]["code"], "not_found")

                # Replace on account -> 409 refused even with replace=True.
                status, refused = request("/app/v1/keys/tundra", "POST", {
                    "name": "sitter", "value": "example", "hosts": ["sitter.example"], "replace": True,
                }, token=ios_token)
                self.assertEqual(status, 409, refused)
                self.assertEqual(refused["error"]["code"], "refused")

                # Reveal returns the stored credentials with Cache-Control: no-store.
                raw_reveal = web.respond(web.Request(
                    "POST", reveal_path,
                    {"host": "127.0.0.1:8899", "authorization": f"Bearer {ios_token}", "content-type": "application/json"},
                    json.dumps({"name": "sitter"}).encode(),
                ))
                self.assertEqual(raw_reveal.status, 200)
                self.assertEqual(raw_reveal.headers.get("Cache-Control"), "no-store")
                revealed = json.loads(raw_reveal.body)
                self.assertEqual(revealed, {
                    "name": "sitter",
                    "username": "operator@example.com",
                    "password": "Ex4mple-S1tter!9876",
                })

                # Change username only: keeps existing password, marks registered, never echoes password.
                status, renamed = request(account_path, "POST", {
                    "name": "sitter", "username": "  new-user@sitter.example  ",
                }, token=ios_token)
                self.assertEqual(status, 200, renamed)
                self.assertNotIn("Ex4mple-S1tter!9876", json.dumps(renamed))
                sitter_after = next(k for k in renamed["keys"] if k["name"] == "sitter")
                self.assertEqual(sitter_after["address"], "new-user@sitter.example")
                self.assertEqual(sitter_after["account"], {"state": "registered"})
                status, after_rename = request(reveal_path, "POST", {"name": "sitter"}, token=ios_token)
                self.assertEqual((status, after_rename), (200, {
                    "name": "sitter",
                    "username": "new-user@sitter.example",
                    "password": "Ex4mple-S1tter!9876",
                }))

                # Change password only (blank username keeps): never echoes new password in keys response.
                new_secret = "R0tated-S1tter!4321"
                status, rotated = request(account_path, "POST", {
                    "name": "sitter", "username": "   ", "password": new_secret,
                }, token=ios_token)
                self.assertEqual(status, 200, rotated)
                self.assertNotIn(new_secret, json.dumps(rotated))
                status, after_rotate = request(reveal_path, "POST", {"name": "sitter"}, token=ios_token)
                self.assertEqual((status, after_rotate), (200, {
                    "name": "sitter",
                    "username": "new-user@sitter.example",
                    "password": new_secret,
                }))

                # Bad account change inputs -> 400 bad_request, never echoing the bad password.
                for bad_body in (
                    {"name": "sitter", "extra": True},
                    {"name": "BadName"},
                    {"name": "sitter", "username": "line1\nline2"},
                    {"name": "sitter", "password": "secret-line1\nline2"},
                ):
                    status, bad = request(account_path, "POST", bad_body, token=ios_token)
                    self.assertEqual(status, 400, (bad_body, bad))
                    self.assertEqual(bad["error"]["code"], "bad_request")
                    self.assertNotIn("secret-line1", json.dumps(bad))

                # Delete missing key -> 404 not_found.
                status, missing = request("/app/v1/keys/tundra/delete", "POST", {"name": "nope"}, token=ios_token)
                self.assertEqual(status, 404, missing)
                self.assertEqual(missing["error"]["code"], "not_found")

                # Delete ordinary key, google key, login key and account key -> 200 fresh list.
                status, after_linear = request("/app/v1/keys/tundra/delete", "POST", {"name": "linear"}, token=ios_token)
                self.assertEqual(status, 200, after_linear)
                self.assertEqual([k["name"] for k in after_linear["keys"]],
                                 ["drive", "github", "lightbulb", "petshop", "roverbot", "sitter"])

                status, after_drive = request("/app/v1/keys/tundra/delete", "POST", {"name": "drive"}, token=ios_token)
                self.assertEqual(status, 200, after_drive)
                self.assertEqual([k["name"] for k in after_drive["keys"]],
                                 ["github", "lightbulb", "petshop", "roverbot", "sitter"])
                status, after_login = request("/app/v1/keys/tundra/delete", "POST", {"name": "petshop"}, token=ios_token)
                self.assertEqual(status, 200, after_login)
                self.assertEqual([k["name"] for k in after_login["keys"]],
                                 ["github", "lightbulb", "roverbot", "sitter"])
                status, after_sitter = request("/app/v1/keys/tundra/delete", "POST", {"name": "sitter"}, token=ios_token)
                self.assertEqual(status, 200, after_sitter)
                self.assertEqual([k["name"] for k in after_sitter["keys"]], ["github", "lightbulb", "roverbot"])
                self.assertEqual(request(reveal_path, "POST", {"name": "sitter"}, token=ios_token)[0], 404)
            finally:
                mock.patch.stopall()
                if previous is None:
                    os.environ.pop("SHAFT_SUPERVISOR_DIR", None)
                else:
                    os.environ["SHAFT_SUPERVISOR_DIR"] = previous


if __name__ == "__main__":
    unittest.main()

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
                self.assertEqual([k["name"] for k in listed["keys"]], ["drive", "github", "petshop"])
                self.assertEqual(listed["keys"][0]["kind"], "google")
                self.assertEqual(listed["keys"][0]["address"], "assistant@example.com")
                self.assertEqual(listed["keys"][1]["kind"], "key")
                self.assertIsNone(listed["keys"][1]["address"])

                login_row = listed["keys"][2]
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
                row = failed["keys"][2]
                self.assertEqual(row["address"], "operator")
                self.assertEqual(row["login"]["state"], "failed")
                self.assertTrue(row["login"]["problem"])
                self.assertNotIn(typed["password"], json.dumps(failed))

                corrected = dict(typed, username="", password=" sample-password ")
                status, ready = request(login_path, "POST", corrected, token=ios_token)
                self.assertEqual(status, 200, ready)
                self.assertEqual(ready["keys"][2]["address"], "operator")
                self.assertEqual(ready["keys"][2]["login"]["state"], "ready")
                self.assertIsNone(ready["keys"][2]["login"]["problem"])
                self.assertNotIn(corrected["password"].strip(), json.dumps(ready))
                status, unchanged = request(login_path, "POST", dict(corrected, password=""), token=ios_token)
                self.assertEqual((status, unchanged), (200, ready))
                status, refused = request("/app/v1/keys/tundra", "POST", {
                    "name": "petshop", "value": "example", "hosts": ["api.petshop.example"], "replace": True,
                }, token=ios_token)
                self.assertEqual(status, 409, refused)
                self.assertEqual(refused["error"]["code"], "refused")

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
                self.assertEqual([k["name"] for k in added["keys"]], ["drive", "github", "linear", "petshop"])
                linear = next(k for k in added["keys"] if k["name"] == "linear")
                self.assertEqual(linear["hosts"], ["api.linear.app", "uploads.linear.app"])
                self.assertEqual((linear["header"], linear["scheme"]), ("Authorization", "Bearer"))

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

                # Delete missing key -> 404 not_found.
                status, missing = request("/app/v1/keys/tundra/delete", "POST", {"name": "nope"}, token=ios_token)
                self.assertEqual(status, 404, missing)
                self.assertEqual(missing["error"]["code"], "not_found")

                # Delete ordinary key and google key -> 200 fresh list.
                status, after_linear = request("/app/v1/keys/tundra/delete", "POST", {"name": "linear"}, token=ios_token)
                self.assertEqual(status, 200, after_linear)
                self.assertEqual([k["name"] for k in after_linear["keys"]], ["drive", "github", "petshop"])

                status, after_drive = request("/app/v1/keys/tundra/delete", "POST", {"name": "drive"}, token=ios_token)
                self.assertEqual(status, 200, after_drive)
                self.assertEqual([k["name"] for k in after_drive["keys"]], ["github", "petshop"])
                status, after_login = request("/app/v1/keys/tundra/delete", "POST", {"name": "petshop"}, token=ios_token)
                self.assertEqual(status, 200, after_login)
                self.assertEqual([k["name"] for k in after_login["keys"]], ["github"])
            finally:
                mock.patch.stopall()
                if previous is None:
                    os.environ.pop("SHAFT_SUPERVISOR_DIR", None)
                else:
                    os.environ["SHAFT_SUPERVISOR_DIR"] = previous


if __name__ == "__main__":
    unittest.main()

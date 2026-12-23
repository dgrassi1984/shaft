"""Run directly with Python 3.12: fixture /app/v1/urgent-alerts routes through the real dispatcher, no socket or app."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import fixture_server as fixture


class FixtureUrgentAlertsTest(unittest.TestCase):
    def test_urgent_alerts_routes_cover_list_cancel_and_errors(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-urgent-alerts-") as directory:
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

                status, ios = request("/app/v1/pair", "POST", {"link": web.new_pairing("iphone-app"), "platform": "ios"})
                self.assertEqual(status, 200, ios)
                ios_token = f"{ios['device']}.{ios['secret']}"

                # Auth and unknown instance.
                self.assertEqual(request("/app/v1/urgent-alerts/tundra")[0], 401)
                self.assertEqual(request("/app/v1/urgent-alerts/missing", token=ios_token)[0], 404)

                # Seeded alerts on tundra: active, ended (expired / instance / operator), and devices; empty on wisp.
                status, listed = request("/app/v1/urgent-alerts/tundra", token=ios_token)
                self.assertEqual(status, 200, listed)
                self.assertEqual([a["id"] for a in listed["alerts"]], ["u4", "u5"])
                self.assertEqual(listed["alerts"][0]["sent_count"], 1)
                self.assertIsNotNone(listed["alerts"][0]["last_sent_at"])
                self.assertEqual(listed["alerts"][1]["sent_count"], 0)
                self.assertIsNone(listed["alerts"][1]["last_sent_at"])
                self.assertEqual([a["id"] for a in listed["ended"]], ["u3", "u2", "u1"])
                self.assertEqual([a["ended_by"] for a in listed["ended"]], ["expired", "instance", "operator"])
                self.assertEqual(listed["devices"][0]["platform"], "ios")
                self.assertEqual(listed["devices"][0]["time_sensitive"], "enabled")

                status, empty = request("/app/v1/urgent-alerts/wisp", token=ios_token)
                self.assertEqual(status, 200, empty)
                self.assertEqual(empty["alerts"], [])
                self.assertEqual(empty["ended"], [])
                self.assertTrue(empty["devices"])

                # Cancel moves an active alert to the top of ended; cancelling again -> 409 refused.
                status, after_cancel = request("/app/v1/urgent-alerts/tundra/cancel", "POST", {"id": "u5"}, token=ios_token)
                self.assertEqual(status, 200, after_cancel)
                self.assertEqual([a["id"] for a in after_cancel["alerts"]], ["u4"])
                self.assertEqual(after_cancel["ended"][0]["id"], "u5")
                self.assertEqual(after_cancel["ended"][0]["ended_by"], "operator")
                self.assertIsNotNone(after_cancel["ended"][0]["ended_at"])

                status, already = request("/app/v1/urgent-alerts/tundra/cancel", "POST", {"id": "u5"}, token=ios_token)
                self.assertEqual(status, 409, already)
                self.assertEqual(already["error"]["code"], "refused")

                # Bad payloads -> 400; missing id -> 404.
                for payload in ({"id": ""}, {"id": "bad"}, {"id": 12}, {"id": "u4", "extra": 1}):
                    status, bad = request("/app/v1/urgent-alerts/tundra/cancel", "POST", payload, token=ios_token)
                    self.assertEqual(status, 400, (payload, bad))
                    self.assertEqual(bad["error"]["code"], "bad_request")

                status, missing = request("/app/v1/urgent-alerts/tundra/cancel", "POST", {"id": "u999"}, token=ios_token)
                self.assertEqual(status, 404, missing)
                self.assertEqual(missing["error"]["code"], "not_found")
            finally:
                mock.patch.stopall()
                if previous is None:
                    os.environ.pop("SHAFT_SUPERVISOR_DIR", None)
                else:
                    os.environ["SHAFT_SUPERVISOR_DIR"] = previous


if __name__ == "__main__":
    unittest.main()

"""Run directly with Python 3.12: fixture /app/v1/orders routes through the real dispatcher, no socket or app."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import fixture_server as fixture


class FixtureOrdersTest(unittest.TestCase):
    def test_standing_orders_routes_cover_list_add_drop_restore_and_errors(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-orders-") as directory:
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
                self.assertEqual(request("/app/v1/orders/tundra")[0], 401)
                self.assertEqual(request("/app/v1/orders/missing", token=ios_token)[0], 404)

                # Seeded orders on tundra: both active kinds and both dropped kinds; empty on wisp.
                status, listed = request("/app/v1/orders/tundra", token=ios_token)
                self.assertEqual(status, 200, listed)
                self.assertEqual(listed["max_text"], 1000)
                self.assertEqual(listed["max_orders"], 40)
                self.assertEqual([o["id"] for o in listed["orders"]], ["o28", "o31"])
                self.assertEqual(listed["orders"][0]["by"], "operator")
                self.assertEqual(listed["orders"][0]["refusals"], 2)
                self.assertEqual(listed["orders"][1]["by"], "instance")
                self.assertEqual(listed["orders"][1]["refusals"], 0)
                self.assertEqual([o["id"] for o in listed["dropped"]], ["o30", "o29"])
                self.assertEqual(listed["dropped"][0]["dropped_by"], "instance")
                self.assertTrue(listed["dropped"][0]["asked"])
                self.assertEqual(listed["dropped"][1]["replaced_by"], "o31")

                status, empty = request("/app/v1/orders/wisp", token=ios_token)
                self.assertEqual(status, 200, empty)
                self.assertEqual(empty, {"orders": [], "dropped": [], "max_text": 1000, "max_orders": 40})

                # Add a multi-line standing order; adding the same text again is a no-op 200.
                multiline = "Always include the date in meeting notes.\nKeep action items at the top."
                status, added = request("/app/v1/orders/tundra", "POST", {"text": multiline}, token=ios_token)
                self.assertEqual(status, 200, added)
                self.assertEqual([o["id"] for o in added["orders"]], ["o28", "o31", "o32"])
                self.assertEqual(added["orders"][-1]["text"], multiline)
                self.assertEqual(added["orders"][-1]["by"], "operator")

                status, duplicate = request("/app/v1/orders/tundra", "POST", {"text": multiline}, token=ios_token)
                self.assertEqual(status, 200, duplicate)
                self.assertEqual([o["id"] for o in duplicate["orders"]], ["o28", "o31", "o32"])

                # Case-insensitive / casefold duplicates are also no-op 200.
                status, case_dup = request("/app/v1/orders/tundra", "POST", {"text": multiline.upper()}, token=ios_token)
                self.assertEqual(status, 200, case_dup)
                self.assertEqual([o["id"] for o in case_dup["orders"]], ["o28", "o31", "o32"])

                status, street = request("/app/v1/orders/wisp", "POST", {"text": "Use Straße spelling."}, token=ios_token)
                self.assertEqual(status, 200, street)
                self.assertEqual([o["id"] for o in street["orders"]], ["o1"])
                status, fold_dup = request("/app/v1/orders/wisp", "POST", {"text": "USE STRASSE SPELLING."}, token=ios_token)
                self.assertEqual(status, 200, fold_dup)
                self.assertEqual([o["id"] for o in fold_dup["orders"]], ["o1"])

                # Dropping > 20 orders limits only the answer to 20; dropping an older one again is 409, not 404.
                status, _ = request("/app/v1/orders/wisp/drop", "POST", {"id": "o1"}, token=ios_token)
                self.assertEqual(status, 200)
                for i in range(2, 23):
                    status, created = request("/app/v1/orders/wisp", "POST", {"text": f"Temporary rule {i}"}, token=ios_token)
                    self.assertEqual(status, 200, created)
                    oid = created["orders"][-1]["id"]
                    status, after = request("/app/v1/orders/wisp/drop", "POST", {"id": oid}, token=ios_token)
                    self.assertEqual(status, 200, after)
                    self.assertLessEqual(len(after["dropped"]), 20)
                status, wisp_listed = request("/app/v1/orders/wisp", token=ios_token)
                self.assertEqual(status, 200, wisp_listed)
                self.assertEqual(len(wisp_listed["dropped"]), 20)
                self.assertNotIn("o1", [o["id"] for o in wisp_listed["dropped"]])
                status, old_dropped = request("/app/v1/orders/wisp/drop", "POST", {"id": "o1"}, token=ios_token)
                self.assertEqual(status, 409, old_dropped)
                self.assertEqual(old_dropped["error"]["code"], "refused")

                # Bad add payloads -> 400 bad_request.
                for payload in (
                    {"text": ""},
                    {"text": "   \n  "},
                    {"text": "a" * 1001},
                    {"text": 42},
                    {"text": "Valid", "extra": True},
                ):
                    status, bad = request("/app/v1/orders/tundra", "POST", payload, token=ios_token)
                    self.assertEqual(status, 400, (payload, bad))
                    self.assertEqual(bad["error"]["code"], "bad_request")

                # Drop moves the order to the top of dropped; dropping again -> 409 refused.
                status, after_drop = request("/app/v1/orders/tundra/drop", "POST", {"id": "o32"}, token=ios_token)
                self.assertEqual(status, 200, after_drop)
                self.assertEqual([o["id"] for o in after_drop["orders"]], ["o28", "o31"])
                self.assertEqual(after_drop["dropped"][0]["id"], "o32")
                self.assertEqual(after_drop["dropped"][0]["dropped_by"], "operator")
                self.assertIsNotNone(after_drop["dropped"][0]["dropped_at"])

                status, already = request("/app/v1/orders/tundra/drop", "POST", {"id": "o32"}, token=ios_token)
                self.assertEqual(status, 409, already)
                self.assertEqual(already["error"]["code"], "refused")

                # Bad drop payloads -> 400; missing id -> 404.
                for payload in ({"id": ""}, {"id": "bad"}, {"id": 12}, {"id": "o28", "extra": 1}):
                    status, bad = request("/app/v1/orders/tundra/drop", "POST", payload, token=ios_token)
                    self.assertEqual(status, 400, (payload, bad))
                    self.assertEqual(bad["error"]["code"], "bad_request")

                status, missing = request("/app/v1/orders/tundra/drop", "POST", {"id": "o999"}, token=ios_token)
                self.assertEqual(status, 404, missing)
                self.assertEqual(missing["error"]["code"], "not_found")

                # Restore is POST /orders/<n> with a dropped order's text -> gets a new id.
                restored_text = listed["dropped"][0]["text"]
                status, restored = request("/app/v1/orders/tundra", "POST", {"text": restored_text}, token=ios_token)
                self.assertEqual(status, 200, restored)
                self.assertEqual(restored["orders"][-1]["id"], "o33")
                self.assertEqual(restored["orders"][-1]["text"], restored_text)

                # Reaching max_orders -> 409 refused on wisp.
                for i in range(40):
                    status, _ = request("/app/v1/orders/wisp", "POST", {"text": f"Rule {i}"}, token=ios_token)
                    self.assertEqual(status, 200)
                status, full = request("/app/v1/orders/wisp", "POST", {"text": "One too many"}, token=ios_token)
                self.assertEqual(status, 409, full)
                self.assertEqual(full["error"]["code"], "refused")
            finally:
                mock.patch.stopall()
                if previous is None:
                    os.environ.pop("SHAFT_SUPERVISOR_DIR", None)
                else:
                    os.environ["SHAFT_SUPERVISOR_DIR"] = previous


if __name__ == "__main__":
    unittest.main()

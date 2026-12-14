"""Run directly with Python 3.12: exercise Contacts through the fixture's /app/v1 dispatcher."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import fixture_server as fixture


class FixtureContactsTest(unittest.TestCase):
    def test_reinvite_expired_contact(self):
        with tempfile.TemporaryDirectory(prefix="shaft-fixture-test-") as directory:
            base = Path(directory).resolve()
            with mock.patch.dict(os.environ):
                try:
                    web, chat, messages, push = fixture.setup(base, 8899)
                    from supervisor import contacts, contacts_setup

                    if named := os.environ.get("SHAFT_CONTACTS_PYTHON"):
                        mock.patch.object(contacts_setup, "python", return_value=Path(named)).start()
                    elif not contacts_setup.python().is_file():
                        contacts_setup.setup()

                    def request(path, method="GET", data=None, token=None):
                        headers = {"host": "127.0.0.1:8899"}
                        if token:
                            headers["authorization"] = f"Bearer {token}"
                        if data is not None:
                            headers["content-type"] = "application/json"
                        response = web.respond(web.Request(method, path, headers,
                                                           json.dumps(data).encode() if data is not None else b""))
                        body = json.loads(response.body)
                        self.assertEqual(response.status, 200, body)
                        return body

                    paired = request("/app/v1/pair", "POST", {"link": web.new_pairing("fixture-app"), "platform": "ios"})
                    token = f"{paired['device']}.{paired['secret']}"
                    path = "/app/v1/contacts"

                    output = StringIO()
                    with redirect_stdout(output):
                        fixture.act(base, web, chat, messages, push, "contact-ended", [])
                    listing = request(path, token=token)
                    self.assertTrue(listing["ready"])
                    self.assertTrue(listing["can_invite"])
                    self.assertEqual(listing["mailbox"], "https://mailbox.example")
                    old, = listing["contacts"]
                    self.assertEqual(output.getvalue(), f"contact {old['id']}: Robin\n")
                    self.assertEqual((old["name"], old["instance"], old["side"]), ("Robin", "tundra", "invited"))
                    self.assertEqual((old["state"], old["reason"]), ("ended", "expired"))
                    topic, = old["topics"]
                    self.assertEqual(topic["name"], "Business plan")
                    self.assertTrue(topic["note"])
                    self.assertEqual(topic["documents"], [])

                    result = request(f"{path}/{old['id']}/reinvite", "POST", {}, token)
                    new = result["contact"]
                    self.assertNotEqual(new["id"], old["id"])
                    self.assertEqual((new["name"], new["instance"]), ("Robin", "tundra"))
                    self.assertEqual(new["topics"], old["topics"])
                    self.assertEqual(new["state"], "invited")
                    self.assertTrue(new["invite"].startswith("https://mailbox.example/i#"))
                    # Check the listing without starting a background poll in this test's temporary directory.
                    with mock.patch.object(contacts, "tick"):
                        self.assertEqual(request(path, token=token)["contacts"], [new])

                    invited = request(path + "/invite", "POST", {"name": "Jamie", "instance": "tundra"}, token)["contact"]
                    self.assertEqual(invited["state"], "invited")
                    self.assertTrue(invited["invite"].startswith("https://mailbox.example/i#"))
                finally:
                    mock.patch.stopall()


if __name__ == "__main__":
    unittest.main()

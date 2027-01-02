"""Saved accounts, their linked logins and the operator's terminal commands."""
import io
import json
import string
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import accounts, core, logins, redact
from supervisor import __main__ as cli


class AccountStoreTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.root / "supervisor"))
        self.enterContext(mock.patch.object(cli, "instance_root", return_value=self.root))

    def make(self, name="example", **kwargs):
        return accounts.make(self.root, name, "shop.example", "operator@example.com", **kwargs)

    def cli(self, *args, stdin="", tty=False):
        stdout = io.StringIO()
        stdout.isatty = lambda: tty
        with mock.patch("sys.stdin", io.StringIO(stdin)), mock.patch("sys.stdout", stdout), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = cli.main(["secret", "example", *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_password_policy_and_metadata(self):
        for name, length, symbols in (("default", 20, True), ("long", 64, True), ("short", 12, False)):
            shown = self.make(name, length=length, symbols=symbols)
            secret = accounts.get(self.root, name)["password"]
            self.assertEqual(len(secret), length)
            self.assertTrue(all(set(secret) & set(group)
                                for group in (string.ascii_uppercase, string.ascii_lowercase, string.digits)))
            self.assertEqual(bool(set(secret) & set(accounts.SYMBOLS)), symbols)
            self.assertLessEqual(set(secret), set(string.ascii_letters + string.digits + accounts.SYMBOLS))
            self.assertEqual(shown["state"], "new")
            self.assertNotIn(secret, repr(shown))
            self.assertNotIn(secret, core.describe_key(name, accounts.get(self.root, name)))
            self.assertEqual(redact.instance_values(self.root)[secret], name)

    def test_invalid_args_and_collision_with_every_key_kind(self):
        for username in ("", "user\nname", "a" * 255):
            with self.assertRaises(ValueError):
                accounts.make(self.root, "example", "shop.example", username)
        for kwargs in ({"length": 11}, {"length": 65}, {"length": True}, {"symbols": "false"}):
            with self.assertRaises(ValueError):
                self.make(**kwargs)
        ordinary = lambda: core.store_secret(self.root, "example", "key-value", ["shop.example"])
        google = lambda: core.store_google_key(self.root, "example", {"kind": "google", "client": "example",
            "address": "operator@example.com", "refresh_token": "fixture-token", "scope": "test", "hosts": ["shop.example"]})
        login = lambda: logins.propose(self.root, "example", logins.recipe(
            ["shop.example"], send={"headers": {"X-Key": "{{password}}"}}))
        for create in (ordinary, google, login, self.make):
            with self.subTest(create=create):
                create()
                with self.assertRaises(core.KeyExists):
                    self.make()
                core.delete_secret(self.root, "example")
        self.make()
        with self.assertRaises(core.KeyExists):
            ordinary()
        with self.assertRaises(core.KeyExists):
            google()
        with self.assertRaises(ValueError):
            login()

    def test_instance_can_only_delete_a_new_account(self):
        self.make()
        self.assertTrue(core.delete_instance_secret(self.root, "example"))
        self.make()
        accounts.mark_used(self.root, "example")
        with self.assertRaisesRegex(ValueError, "Only the operator"):
            core.delete_instance_secret(self.root, "example")
        accounts.mark_registered(self.root, "example")
        accounts.mark_used(self.root, "example")
        self.assertEqual(accounts.get(self.root, "example")["state"], "registered")
        with self.assertRaisesRegex(ValueError, "Only the operator"):
            core.delete_instance_secret(self.root, "example")
        self.assertTrue(core.delete_secret(self.root, "example"))

    def test_fill_approves_the_named_account_and_change_drops_sessions(self):
        def recipe(account=None):
            return logins.recipe(["api.shop.example"], send={"headers": {"Authorization": "Basic {{basic}}"}},
                                 account=account)

        rec = recipe("example")
        self.assertNotEqual(logins.digest(rec), logins.digest(recipe()))
        self.assertNotEqual(logins.digest(rec), logins.digest(recipe("other")))
        with self.assertRaisesRegex(ValueError, "no usable account"):
            logins.propose(self.root, "api", rec)
        self.make()
        self.assertEqual(logins.propose(self.root, "api", rec), "waiting")
        shown = logins.shown(core.read_secrets(self.root)["api"])
        self.assertEqual((shown["account"], shown["needs"]), ("example", []))
        self.assertIn("password", " ".join(shown["uses"]).lower())
        with self.assertRaises(logins.Changed):
            logins.fill(self.root, "api", "", "", logins.digest(recipe()))
        with self.assertRaisesRegex(ValueError, "blank"):
            logins.fill(self.root, "api", "", "unexpected", shown["digest"])
        logins.fill(self.root, "api", "", "", shown["digest"])
        old = core.read_secrets(self.root)["api"]
        self.assertEqual(old["password"], accounts.get(self.root, "example")["password"])
        core._change_secrets(self.root, lambda store: store["api"].update(session={"tokens": {"s": "test-token"}}))
        accounts.change(self.root, "example", "new@example.com", "Replacement!84")
        after = core.read_secrets(self.root)["api"]
        self.assertEqual((after["username"], after["password"]), ("new@example.com", "Replacement!84"))
        self.assertNotEqual(old["filled"], after["filled"])
        self.assertNotIn("session", after)
        core.delete_secret(self.root, "example")
        after = core.read_secrets(self.root)["api"]
        self.assertNotIn("password", after)
        self.assertEqual(logins.shown(after)["state"], "waiting")

    def test_cli_change_uses_stdin_and_only_a_terminal_can_show(self):
        self.make()
        secret = accounts.get(self.root, "example")["password"]
        for flags, tty in (((), False), (("--json",), True)):
            code, out, err = self.cli("show", "example", *flags, tty=tty)
            self.assertNotEqual(code, 0)
            self.assertNotIn(secret, out + err)
        self.assertEqual(self.cli("show", "example", tty=True), (0, secret + "\n", ""))
        short = "Short!7"
        code, result, err = self.cli("account", "example", "--json", stdin=json.dumps({"password": short}))
        self.assertNotEqual(code, 0)
        self.assertIn("8 to 1024 characters", result + err)
        self.assertNotIn(short, result + err)
        self.assertEqual(accounts.get(self.root, "example")["password"], secret)
        password = "Test!008"
        code, result, err = self.cli("account", "example", "--json", stdin=json.dumps({"password": password}))
        self.assertEqual(code, 0)
        self.assertNotIn(password, result + err)
        self.assertEqual(json.loads(result)["keys"][0]["account"], {"state": "registered"})
        self.assertEqual(accounts.get(self.root, "example")["password"], password)
        self.assertEqual(redact.instance_values(self.root)[password], "example")
        self.assertEqual(self.cli("account", "example", "--json", stdin="{}")[0], 0)
        self.assertEqual(accounts.get(self.root, "example")["password"], password)
        logged = (self.root / "supervisor" / "supervisor.log").read_text()
        self.assertIn("operator showed the password", logged)
        for value in (secret, password):
            self.assertNotIn(value, logged)

    def test_damaged_account_cannot_hide_other_keys_or_lose_its_protection(self):
        self.make("good")
        core._change_secrets(self.root, lambda store: store.update(
            broken={"kind": "account", "hosts": 4, "state": ["used"], "password": "MaskThisAnyway"}))
        self.assertIsNone(accounts.get(self.root, "broken"))
        code, out, _ = self.cli("list", "--json")
        self.assertEqual(code, 0)
        self.assertEqual([row["name"] for row in json.loads(out)["keys"]], ["broken", "good"])
        self.assertNotIn("MaskThisAnyway", out)
        self.assertIn("MaskThisAnyway", redact.instance_values(self.root))
        with self.assertRaises(ValueError):
            core.delete_instance_secret(self.root, "broken")

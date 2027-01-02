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
        # Deleted and made again, it would be approved as the one the operator saw in the login's request.
        logins.propose(self.root, "api", logins.recipe(["api.shop.example"], send={"headers": {
            "Authorization": "Basic {{basic}}"}}, account="example"))
        with self.assertRaisesRegex(ValueError, "delete that login first"):
            core.delete_instance_secret(self.root, "example")
        core.delete_instance_secret(self.root, "api")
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
        self.assertEqual(accounts.get(self.root, "example")["state"], "used")   # it once stayed "new": deletable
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

    def test_reading_an_account_login_on_a_terminal_does_not_approve_it(self):
        """With nothing to type, `secret <n> login <key>` once approved and sent the password as soon as it was run."""
        self.make()
        logins.propose(self.root, "api", logins.recipe(["api.other.example"], send={"headers": {
            "Authorization": "Basic {{basic}}"}}, account="example"))
        stdin = mock.Mock(isatty=lambda: True)
        for said, filled in (("", False), ("n", False), ("y", True)):
            out = io.StringIO()
            with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", out), \
                    mock.patch("builtins.input", return_value=said) as asked, \
                    mock.patch.object(logins, "session", return_value=None):
                cli.main(["secret", "example", "login", "api"])
            asked.assert_called_once()
            self.assertIn("saved account example, allowed on shop.example", out.getvalue())
            self.assertEqual("password" in core.read_secrets(self.root)["api"], filled)

    def test_an_app_that_cannot_show_the_account_cannot_approve_it(self):
        self.make()
        logins.propose(self.root, "api", logins.recipe(["api.other.example"], send={"headers": {
            "Authorization": "Basic {{basic}}"}}, account="example"))
        code, out, err = self.cli("login", "api", "--json", stdin="{}")
        self.assertNotEqual(code, 0)
        self.assertIn("update the SHAFT app", out + err)
        self.assertNotIn("password", core.read_secrets(self.root)["api"])

    def test_mask_knows_every_usual_spelling(self):
        """A form leaves `*` alone where Python writes %2A, and encodeURIComponent leaves `!` too: both once leaked."""
        secret = "Ab1*!@x+z&12\"3é"
        for text in (secret, "Ab1*%21%40x%2Bz%2612%223%C3%A9", "Ab1*!%40x%2bz%2612%223%c3%a9", "Ab1%2A%21%40x%2Bz%2612%223%C3%A9",
                     "Ab1*!%2540x%252Bz%252612%25223%25C3%25A9", "Ab1&#42;&#33;&#x40;x+z&amp;12&quot;3&eacute;",
                     json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1],
                     "%41%62%31*!@x+z%2612%22%33%C3%A9", "&#65;b&#x31;*!@x+z&12\"3é", "\\u0041b1*!@x+z&12\"3é",
                     "Ab1*!@x+z\\u002612\\u00223\\u00E9", "Ab1*!@x+z\\x2612\\x223é"):
            with self.subTest(text=text):
                self.assertEqual(accounts.mask({"a": [f"<{text}>"]}, {secret: "example"}), {"a": ["<(hidden)>"]})
        for other, kept in (("Ab1*!@x+z&12 3é", secret), ("Καλημέρα", "ΚΑΛΗΜΈΡΑ")):
            self.assertEqual(accounts.mask(other, {kept: "example"}), other)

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

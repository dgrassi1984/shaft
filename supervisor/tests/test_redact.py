"""#104: secrets reached episodes and broker.log in plain text."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_hex
from unittest import mock

from supervisor import broker, core, gate, protected, redact


class RedactTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "example"
        self.root.mkdir()
        self.value = token_hex(24)
        self.enterContext(mock.patch.object(core, "read_secrets", return_value={"example_key": {"value": self.value}}))
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.logged = self.enterContext(mock.patch.object(core, "log"))

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_scrub_mind(self):
        now = datetime.now()
        since = now - timedelta(days=1, seconds=1)
        episode = self.write(f"memory/episodes/{now:%Y-%m-%d}.jsonl", json.dumps({"text": self.value}) + "\n")
        previous = self.write(f"memory/episodes/{since:%Y-%m-%d}.jsonl", json.dumps({"text": self.value}) + "\n")
        journal = self.write("memory/journal.md", self.value + "\n")
        message = self.write("memory/messages/new.md", self.value + "\n")
        outside = self.base / "outside.md"
        os.link(journal, outside)
        (message.parent / "link.md").symlink_to(outside)

        self.assertEqual(redact.scrub_mind("example", self.root, since, {"memory/journal.md": 0}), 4)
        for path in (episode, previous):
            self.assertEqual(json.loads(path.read_text()), {"text": "[redacted:example_key]"})
        for path in (journal, message):
            self.assertEqual(path.read_text(), "[redacted:example_key]\n")
        self.assertEqual(outside.read_text(), self.value + "\n")
        self.logged.assert_called_once_with("example: redacted 4 secret value(s) in its mind files")
        self.assertEqual(redact.scrub_mind("example", self.root, since, {"memory/journal.md": 0}), 0)

    def test_scrub_mind_distinguishes_archived_and_older_messages(self):
        old = self.write("memory/messages/old.md", self.value)
        inbox = self.write("inbox/message.md", self.value)
        since = datetime.now()
        archived = inbox.rename(old.with_name("new.md"))

        self.assertEqual(redact.scrub_mind("example", self.root, since), 1)
        self.assertEqual(archived.read_text(), "[redacted:example_key]")
        self.assertEqual(old.read_text(), self.value)

    def test_broker_log_scrubs_before_clipping(self):
        path = self.base / "broker.log"
        supervisor_value = token_hex(24)
        b = broker.Broker("example", self.base, {"example_key": supervisor_value}, path, root=self.root, share=False)
        auth, password = token_hex(24), token_hex(24) + ' a "quoted" word' + "\\"
        b._log("http_request " + json.dumps({"Authorization": f"Bearer {auth}", "password": password,
                                             "note": self.value}))
        b._log("http_request " + json.dumps({"body": json.dumps({"PassWd": password})}))
        b._log(f"Authorization: Bearer {auth}")
        b._log(f"supervisor credential {supervisor_value}")
        with mock.patch.object(b, "_http_request", return_value="OK"):
            b.call("http_request", {"url": "https://example.com/" + "x" * 115 + self.value})
        log = path.read_text()
        self.assertTrue(all(value not in log for value in (auth, password.split()[0], self.value[:12], supervisor_value)))
        self.assertIn('"Authorization": "[redacted]", "password": "[redacted]", "note": "[redacted:example_key]"', log)
        self.assertIn("Authorization: Bearer [redacted]", log)

    def test_gate_refuses_a_secret_in_changed_code(self):
        project = self.base / "project"
        project.mkdir()
        self.root.rmdir()
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        subprocess.run(["git", "-C", str(project), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                        "commit", "-q", "--allow-empty", "-m", "initial"], check=True)
        subprocess.run(["git", "-C", str(project), "worktree", "add", "-qb", "example", str(self.root)], check=True)
        code = self.write("shaft/example.py", "setting = 'safe'\n")
        core.git_wt(self.root, "add", "shaft/example.py", project=project)
        core.git_wt(self.root, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "add code", project=project)
        code.write_text(f"setting = {self.value!r}\n")
        candidate = gate.snapshot(self.root)
        code.write_text("setting = 'safe change'\n")
        with mock.patch.object(core, "PROJECT", project), \
                mock.patch.object(gate, "committed_tree", return_value=(project, "test")), \
                mock.patch.object(gate, "_test_profile", return_value=self.base / "unused.sb"), \
                mock.patch.object(gate, "_supervisor_tests", return_value=("", "", None, None, None, False)), \
                mock.patch("supervisor.pyenv.python", return_value="python3"):
            with protected.copy(candidate, self.base / "protected", "example", instance=self.root) as tree:
                ok, report = gate.run_tests(tree, self.base, env_root=self.root, data_root=self.root)
            self.assertFalse(ok)
            self.assertTrue(report.secret_leak)
            self.assertIn("shaft/example.py", report)
            self.assertIn("example_key", report)
            self.assertTrue(self.value not in report)
            self.assertTrue(gate.run_tests(self.root, self.base)[0])


class RunnerHookTest(unittest.TestCase):
    """#104: a run's mind files are scrubbed before its commit, from the sizes taken when it started."""

    def test_the_snapshot_marks_the_journal_and_the_scrub_uses_it(self):
        from supervisor import runner
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "memory").mkdir()
        (root / "memory" / "journal.md").write_text("old entry\n")
        with mock.patch.object(runner, "_personality", return_value=""), \
                mock.patch.object(runner.gate, "snapshot", return_value={}):
            before = runner._snapshot(root)
        self.assertEqual(before["marks"], {"memory/journal.md": len("old entry\n")})
        began, sizes = before["started"], before["marks"]
        earlier, later = began - timedelta(hours=1), began + timedelta(hours=1)
        for committed, since, marks in (((later, {"memory/journal.md": 99}), began, sizes),
                                        ((earlier, {"memory/journal.md": 3}), earlier, {"memory/journal.md": 3}),
                                        (None, datetime(2000, 1, 1), {})):       # never committed: all of it
            with self.subTest(committed=committed), mock.patch.object(redact, "scrub_mind") as scrub, \
                    mock.patch("supervisor.mind.committed", return_value=committed):
                runner._scrub_mind("example", root, before)
            scrub.assert_called_once_with("example", root, since, marks, {})

    def test_a_failed_scrub_is_logged_never_the_runs_end(self):
        from supervisor import runner
        with mock.patch.object(redact, "scrub_mind", side_effect=OSError("disk")), \
                mock.patch.object(runner, "log") as log:
            runner._scrub_mind("example", Path("/nonexistent"), {})
        self.assertIn("secrets NOT scrubbed", log.call_args.args[0])

    def test_only_what_the_run_appended_to_the_journal_is_read(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        value = token_hex(24)
        journal = root / "memory" / "journal.md"
        journal.parent.mkdir(parents=True)
        old = value + "\n" + "x" * 2000 + "\n"   # before the run, far behind the mark: left for a one-off cleanup
        journal.write_text(old + "new entry " + value + "\n")
        with mock.patch.object(core, "read_secrets", return_value={"k": {"value": value}}), \
                mock.patch.object(core, "secrets_env", return_value={}), mock.patch.object(core, "log"):
            n = redact.scrub_mind("example", root, datetime.now(), {"memory/journal.md": len(old)})
        self.assertEqual(n, 1)
        self.assertEqual(journal.read_text(), old + "new entry [redacted:k]\n")


class RedactVerbTest(unittest.TestCase):
    def test_the_verb_scrubs_every_file_once_under_the_run_lock(self):
        from supervisor import __main__ as cli
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        value = token_hex(24)
        old = root / "memory" / "episodes" / "2026-11-13.jsonl"
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps({"text": value}) + "\n")
        (root / "memory" / "journal.md").write_text(value + "\n")
        with mock.patch.object(core, "read_secrets", return_value={"k": {"value": value}}), \
                mock.patch.object(core, "secrets_env", return_value={}), mock.patch.object(core, "log"), \
                mock.patch.object(core, "instance_root", return_value=root), \
                mock.patch.object(core, "commit_state") as commit, \
                mock.patch.object(cli, "run_lock") as lock, \
                mock.patch("builtins.print"):
            self.assertEqual(cli.main(["redact", "example"]), 0)
        lock.assert_called_once()
        commit.assert_called_once_with("example", "redact", [])
        self.assertNotIn(value, old.read_text() + (root / "memory" / "journal.md").read_text())


class IdentitiesAreNotSecretsTest(unittest.TestCase):
    def test_login_addresses_and_client_ids_are_never_redacted(self):
        """2026-12-01: SHAFT_API_LOGINS (the operator's login email) was scrubbed as a secret from 2,833 places in an
        instance's memory, so every mention of the operator's address became [redacted:SHAFT_API_LOGINS]."""
        env = {"SHAFT_API_LOGINS": "someone@example.com", "GMAIL_HOME_CLIENT_ID": "1234567890-abc.apps.example",
               "GMAIL_HOME_CLIENT_SECRET": token_hex(16), "SHAFT_API_KEY": token_hex(16)}
        values = redact.secret_values(env=env)
        self.assertEqual(sorted(values.values()), ["GMAIL_HOME_CLIENT_SECRET", "SHAFT_API_KEY"])
        text, n = redact.scrub("mail someone@example.com about 1234567890-abc.apps.example", values)
        self.assertEqual(n, 0)

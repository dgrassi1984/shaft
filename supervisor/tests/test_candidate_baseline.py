"""#106: an instance's live-data test failing before the change reverted unrelated changes."""
from unittest import mock

from supervisor import baseline, core, gate, runner, sandbox
from supervisor.tests.test_run_transaction import RunTransactionCase, git


OWN_TEST = """from pathlib import Path
import unittest

class Notes(unittest.TestCase):
    def test_rows(self):
        mode = Path('config.env').read_text().strip()
        for row in Path('notes/rows').read_text().splitlines():
            self.assertTrue(row.isdigit(), f'{Path.cwd()} ({mode}): invalid row {row}')
"""
TEST_PATH = "tests/test_notes.py"
CHANGE = "shaft/feature.py"


class CandidateBaselineTest(RunTransactionCase):
    def setUp(self):
        super().setUp()
        sup = self.project / ".supervisor"
        for module in (runner, core):
            self.enterContext(mock.patch.object(module, "SUP_DIR", sup))
            self.enterContext(mock.patch.object(module, "PROJECT", self.project))
        self.enterContext(mock.patch.object(core, "INSTANCES", self.root.parent))
        self.logged = self.enterContext(mock.patch.object(runner, "log"))
        self.enterContext(mock.patch("supervisor.metrics.start_probation"))
        self.enterContext(mock.patch.object(gate, "committed_tree", return_value=(self.project, "fixture")))
        self.enterContext(mock.patch.object(gate, "_supervisor_tests", return_value=("", "", None, None, None, False)))
        self.enterContext(mock.patch.object(sandbox, "wrap", side_effect=lambda profile, argv: argv))
        (self.root / "shaft/plugin_runner.py").write_text("")  # fixture plugin check passes
        (self.root / "tests").mkdir()
        (self.root / TEST_PATH).write_text(OWN_TEST)
        (self.root / "notes").mkdir()
        (self.root / "notes/rows").write_text("missing date\n")
        (self.root / "config.env").write_text("MODE=old\n")
        git(self.root, "add", "tests", "shaft", "config.env")
        git(self.root, "commit", "-qm", "approved tests")
        self.before = runner._snapshot(self.root)
        (self.root / CHANGE).write_text("enabled = True\n")

    def settle(self, expected, writes=()):
        outcome = {}
        self.assertTrue(runner._settle(self.root.name, self.root, "live", self.before, [],
                                       config_writes=writes, outcome=outcome))
        self.assertEqual(outcome["result"], expected)
        self.assertEqual((self.root / CHANGE).exists(), expected == "kept")
        self.assertEqual((self.root / TEST_PATH).read_text(), OWN_TEST)
        self.assertEqual(self.code_status(), "")

    def test_same_live_data_failure_keeps_and_approves_change(self):
        self.settle("kept")
        self.assertEqual(git(self.root, "show", f"HEAD:{CHANGE}"), "enabled = True\n")
        self.assertEqual(baseline.unapproved(self.root.name, self.root, gate.snapshot(self.root)), {})
        note = "kept: its only failures fail the same way before the change: FAIL: test_rows"
        self.assertIn(note, self.logs())
        self.assertIn(note, (self.root / "memory/journal.md").read_text())

    def test_additional_failure_reverts_change(self):
        with (self.root / TEST_PATH).open("a") as f:
            f.write("    def test_added(self):\n        self.fail('new failure')\n")
        self.settle("candidate-failed")

    def test_different_message_reverts_change(self):
        # Both versions read the same row. Only the config write changes its failure message.
        (self.root / "config.env").write_text("MODE=new\n")
        writes = [{"key": "MODE", "old": "MODE=old", "new": "MODE=new"}]
        self.settle("candidate-failed", writes)
        self.assertEqual((self.root / "config.env").read_text(), "MODE=old\n")

    def test_baseline_error_reverts_change(self):
        with mock.patch.object(gate, "own_tests_failures", side_effect=OSError("baseline unreadable")) as run:
            self.settle("candidate-failed")
        run.assert_called_once()

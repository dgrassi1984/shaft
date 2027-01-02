"""Where account_new sits beside the secret_* tools in the tool-name lists."""
import importlib
import sys
import unittest
from unittest import mock


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global tools, cards, llm, surprises, loopguard
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    tools = importlib.import_module("shaft.tools")
    cards = importlib.import_module("shaft.cards")
    llm = importlib.import_module("shaft.llm")
    surprises = importlib.import_module("shaft.surprises")
    loopguard = importlib.import_module("shaft.loopguard")


class AccountNewListsTest(unittest.TestCase):
    def test_state_changing_counts_it(self):
        # It stores a key: completed() must record it as evidence (tools.completed), and the loop
        # guard must never count a successful call as an unchanged repeat (loopguard.Guard.effect).
        self.assertIn("account_new", tools.STATE_CHANGING)
        self.assertNotIn("account_new", loopguard.READS)

    def test_cards_family_holds_it(self):
        # A failed history of account_new holds the next call for the operator's card, like secret_login.
        self.assertEqual(cards.family("account_new", "{}"), "account_new")

    def test_arguments_are_never_respaced(self):
        # Its arguments are names: respace would split a username like "rossi72" into "rossi 72".
        self.assertIn("account_new", llm.CODE_TOOLS)

    def test_mentioning_it_is_inward(self):
        # A surprise about my key tool is about my machinery, not the outside world.
        self.assertIsNotNone(surprises.INWARD.search("it called account_new"))

    def test_secrets_refusal_names_it(self):
        self.assertIn("account_new", tools.PROTECTED_DIRS["secrets"])


if __name__ == "__main__":
    unittest.main()

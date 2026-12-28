"""What a cycle starts with: short heads of the stats and digests, and no add-on that lost its trial."""
import importlib
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def setUpModule():
    global config, prompts, State
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    config, prompts = (importlib.import_module(f"shaft.{name}") for name in ("config", "prompts"))
    State = importlib.import_module("shaft.state").State


class LightStartTest(unittest.TestCase):
    def test_the_workspace_and_the_attention_field_are_off_unless_switched_on(self):
        with TemporaryDirectory() as d:
            env = {"LLM_BASE_URL": "x", "LLM_MODEL": "m"}
            cfg = config.load(Path(d), environ=env)
            self.assertEqual((cfg.WORKSPACE, cfg.ATTENTION_SCHEMA), ("off", "off"))
            cfg = config.load(Path(d), environ={**env, "WORKSPACE": "relevance", "ATTENTION_SCHEMA": "on"})
            self.assertEqual((cfg.WORKSPACE, cfg.ATTENTION_SCHEMA), ("relevance", "on"))

    def test_stats_keep_their_first_4000_characters_and_digests_their_last_2500(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            for folder in ("self", "memory"):
                (root / folder).mkdir()
            (root / "self/stats.md").write_text("FIRST " + "s" * 9000)
            (root / "memory/digests.md").write_text("d" * 9000 + " LAST")
            values = {name: default for name, (_, default) in config.FIELDS.items()}
            values.update(NAME="test", CONTEXT_CHARS=0)
            shown = prompts.context_sections(State(root), config.Config(root, values), datetime(2026, 12, 28, 9))
        self.assertTrue(shown["stats"].startswith("FIRST "))
        self.assertIn(" LAST", shown["digests"])
        self.assertLess(len(shown["stats"]), 4200)
        self.assertLess(len(shown["digests"]), 2700)
        self.assertGreater(len(shown["stats"]), 3800)


if __name__ == "__main__":
    unittest.main()

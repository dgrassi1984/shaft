import importlib
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock


def setUpModule():
    global config, talk
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    config = importlib.import_module("shaft.config")
    talk = importlib.import_module("shaft.talk")


UNKNOWN = "I do not know which screen Sam sent this message from; do not go by an earlier message's."
NOW = "It is now Thursday 2026-12-24 09:00."


class SurfaceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = talk.State(self.root)
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        values.update(NAME="example", LLM_MODEL="codex/example", OPERATOR_NAME="Sam")
        self.cfg = config.Config(self.root, values)
        self.client = mock.Mock()
        self.client.stream.return_value = talk.agent.Reply(content="Yes.")
        self.enterContext(mock.patch.dict(os.environ, {}, clear=True))
        self.enterContext(mock.patch.object(talk.clock, "now", return_value=datetime(2026, 12, 24, 9)))
        self.view = self.enterContext(mock.patch.object(talk, "JsonView")).return_value
        self.view.reopened = self.view.sessionless = False       # the plan answered, in the session it had
        self.enterContext(mock.patch.object(talk.memory, "recall", return_value=""))
        self.enterContext(mock.patch.object(talk.corrections, "closest", return_value=""))
        self.enterContext(mock.patch.object(talk.background, "said"))
        self.messages = []

    def answer(self, text="Hello.", held=None, voice=True, **fields):
        self.messages.append({"role": "user", "content": text})
        talk.answer(self.cfg, self.state, self.client,
                    {"talk_id": "talk-1", "messages": self.messages, "voice": voice, **fields}, held)
        self.messages.append({"role": "assistant", "content": "Yes."})
        sent = [msg for msg in self.client.stream.call_args.args[0] if msg["role"] in ("system", "user")]
        return sent[0]["content"], sent[-1]["content"]

    def surfaces(self):
        path = self.state.episodes_dir / "2026-12-24.jsonl"
        episodes = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertTrue(all("surface" not in e for e in episodes if e["role"] == "assistant"))
        return [e.get("surface") for e in episodes if e["role"] == "user"]

    def context(self, text):
        return talk.prompts.TURN_CONTEXT.format(operator="Sam", context=text)

    def test_held_switches_keep_system_and_prompt_key(self):
        """#559: changing screens could restart the model session, or leave the previous screen in context."""
        held = {}
        places = (("iphone", "the iPhone app"), ("carplay", "the car's screen (CarPlay)"),
                  ("watch", "the Apple Watch"), ("mac", "the Mac app"))
        with mock.patch.object(talk.prompts, "system_prompt", wraps=talk.prompts.system_prompt) as render:
            for on, place in places:
                system, user = self.answer(held=held, surface={"on": on})
                if on == "iphone":
                    prompt, key = system, held["asked"]
                self.assertEqual((system, held["asked"]), (prompt, key))
                self.assertNotIn("sent this message from", system)
                self.assertIn(f"Sam sent this message from {place}.", user)
                self.assertEqual(user.count("sent this message from"), 1)
            system, user = self.answer(held=held)
            self.assertEqual((system, held["asked"]), (prompt, key))
            self.assertEqual(user, self.context(NOW + "\n\n" + UNKNOWN) + "Hello.")
        render.assert_called_once()
        self.assertIs(held["surface"], True)
        self.assertEqual(self.surfaces(), ["iphone", "carplay", "watch", "mac", "unknown"])

    def test_legacy_requests_keep_their_bytes(self):
        """#559: a client that never reports a screen could start receiving screen text in every turn."""
        _, user = self.answer()
        self.assertEqual(user.encode(), b"Hello.")
        held = {}
        for _ in range(2):
            _, user = self.answer(held=held)
            self.assertEqual(user.encode(), (self.context(NOW) + "Hello.").encode())
        self.assertNotIn("surface", held)
        self.assertEqual(self.surfaces(), [None, None, None])

    def test_typed_reply_and_newer_screen(self):
        """#559: a typed reply could lose the note, or a newer supervisor's screen string could reach the model."""
        system, user = self.answer(voice=False, surface={"on": "ipad", "can": ["cards", "directions", "future"]})
        self.assertNotIn("the iPad app", system)
        self.assertIn("Sam sent this message from the iPad app.", user)
        self.assertIn("There it can show cards and open directions, but cannot open documents.", user)
        self.assertIn("There is room for detail", user)
        self.assertIn("What I write is also read on other devices.", user)
        self.assertNotIn("future", user)
        _, user = self.answer(voice=False, surface={"on": "future", "can": ["cards"]})
        self.assertEqual(user, self.context(UNKNOWN) + "Hello.")
        self.assertEqual(self.surfaces(), ["ipad", "unknown"])

    def test_interjections_share_one_context_and_keep_surface_turn_local(self):
        """#559: typed interjections could lose the screen, or a spoken one could get two context blocks."""
        held = {}
        interjections = talk.Interjections(self.cfg, self.state, "talk-1", "an app", self.view, held)
        interjections.path.parent.mkdir()
        spoken = {"text": "Spoken", "voice": True, "manner": "The last word rose.",
                  "surface": {"on": "watch", "can": []}}
        typed = {"text": "Typed", "surface": {"on": "mac", "can": ["cards", "documents", "directions"]}}
        legacy = {"text": "Legacy"}
        interjections.path.write_text("".join(json.dumps(line) + "\n" for line in (spoken, typed, legacy)))
        first, second, third = [msg["content"] for msg in interjections()]
        for text in (first, second, third):
            self.assertEqual(text.count("[SHAFT, about this moment"), 1)
        self.assertIn("The last word rose.", first)
        self.assertIn("Sam sent this message from the Apple Watch.", first)
        self.assertIn("It cannot show a card, open a document or open directions there.", first)
        self.assertIn("it must work without a card or a document.", first)
        self.assertIn("Sam sent this message from the Mac app.", second)
        self.assertIn("It can show cards, open documents and open directions there.", second)
        self.assertNotIn("The last word rose.", second)
        self.assertIn(UNKNOWN, third)
        self.assertEqual(self.surfaces(), ["watch", "mac", "unknown"])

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
    """The real module, whatever stub of `shaft` another test file left in sys.modules; put back at the end."""
    global config, talk
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    config = importlib.import_module("shaft.config")
    talk = importlib.import_module("shaft.talk")


WORDS = "  The {blue} one? }\n"
MANNER = "Pause before {blue}.\nEnding pitch rises. {"
RECALLED = "\n\nRecalled context."
CORRECTION = "\n\nRelated correction."


class SpokenMannerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = talk.State(self.root)
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        values.update(NAME="test", LLM_MODEL="codex/example", OPERATOR_NAME="Sam")
        self.cfg = config.Config(self.root, values)
        self.client = mock.Mock()
        self.client.stream.return_value = talk.agent.Reply(content="Yes.")
        self.enterContext(mock.patch.dict(os.environ, {}, clear=True))
        self.enterContext(mock.patch.object(talk.clock, "now", return_value=datetime(2026, 12, 24, 9)))
        self.view = self.enterContext(mock.patch.object(talk, "JsonView")).return_value
        self.view.reopened = self.view.sessionless = False       # the plan answered, in the session it had
        self.recall = self.enterContext(mock.patch.object(talk.memory, "recall", return_value=RECALLED))
        self.closest = self.enterContext(mock.patch.object(talk.corrections, "closest", return_value=CORRECTION))
        self.said = self.enterContext(mock.patch.object(talk.background, "said"))
        self.request = {"voice": True, "talk_id": "talk-1", "messages": [{"role": "user", "content": WORDS}]}

    def answer(self, held=None, **fields):
        talk.answer(self.cfg, self.state, self.client, {**self.request, **fields}, held)
        return [m for m in self.client.stream.call_args.args[0] if m["role"] in ("system", "user")]

    def episodes(self):
        path = self.state.episodes_dir / "2026-12-24.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def context(self, text):
        return talk.prompts.TURN_CONTEXT.format(operator=self.cfg.OPERATOR_NAME, context=text)

    def test_one_reply_keeps_manner_separate_and_limits_it(self):
        manner = MANNER.ljust(4000, "é")
        system, user = self.answer(manner=manner + "truncated")
        note = talk.prompts.MANNER_NOTE.format(lines=manner)
        self.assertEqual(user["content"], self.context(note) + WORDS + RECALLED + CORRECTION)
        self.assertNotIn(MANNER, system["content"])
        operator, assistant = self.episodes()
        self.assertEqual(operator["content"], WORDS)
        self.assertEqual(operator["manner"], manner)
        self.assertNotIn("manner", assistant)
        self.assertEqual(self.recall.call_args.args, (self.root, WORDS))
        self.closest.assert_called_once_with(self.root, WORDS)
        self.said.assert_called_once_with(self.root, "talk-1", WORDS, "Yes.")

    def test_missing_and_ignored_manner_keep_message_bytes(self):
        for fields in ({}, {"manner": MANNER, "voice": False}, {"manner": MANNER, "voice": 1},
                       {"manner": [MANNER]}, {"manner": ""}):
            with self.subTest(fields=fields):
                _, user = self.answer(**fields)
                self.assertEqual(user["content"].encode(), (WORDS + RECALLED + CORRECTION).encode())
                self.assertNotIn("manner", self.episodes()[-2])

    def test_held_turn_context_keeps_prompt_key_and_history(self):
        held = {}
        threads = {"role": "system", "content": talk.THREADS_DIGEST + "One other thread."}
        messages = [threads, *self.request["messages"]]
        with mock.patch.object(talk.prompts, "system_prompt", wraps=talk.prompts.system_prompt) as render:
            system, user = self.answer(held, messages=messages, manner=MANNER)
            key = held["asked"]
            following = {"role": "user", "content": "Thanks"}
            next_system, history, next_user = self.answer(
                held, messages=[*messages, {"role": "assistant", "content": "Yes."}, following])
        render.assert_called_once()
        self.assertEqual(next_system, system)
        self.assertEqual(held["asked"], key)
        self.assertNotIn(MANNER, system["content"])
        context = "It is now Thursday 2026-12-24 09:00.\n\n" + threads["content"]
        note = talk.prompts.MANNER_NOTE.format(lines=MANNER)
        self.assertEqual(user["content"], self.context(context + "\n\n" + note) + WORDS + RECALLED + CORRECTION)
        self.assertEqual(history, self.request["messages"][0])
        self.assertEqual(next_user["content"], self.context(context) + "Thanks" + RECALLED + CORRECTION)

    def test_interjection_keeps_manner_separate(self):
        interjections = talk.Interjections(self.cfg, self.state, "talk-1", "an app", self.view)
        interjections.path.parent.mkdir()
        spoken = {"text": "The {red} one?", "voice": True, "manner": MANNER}
        typed = {"text": "Or both?", "voice": False, "manner": MANNER}
        interjections.path.write_text("\n".join(json.dumps(line) for line in (spoken, typed)) + "\n")
        spoken_message, typed_message = interjections()
        marker = "[Sam sent this while you were still replying]\n\n"
        note = talk.prompts.MANNER_NOTE.format(lines=MANNER)
        self.assertEqual(spoken_message["content"], self.context(note) + marker + spoken["text"] + CORRECTION)
        self.assertEqual(typed_message["content"], marker + typed["text"] + CORRECTION)
        self.assertEqual(interjections.heard, [spoken["text"], typed["text"]])
        self.assertEqual(self.view.heard.call_args_list, [mock.call(text) for text in interjections.heard])
        self.assertEqual(self.closest.call_args_list, [mock.call(self.root, text) for text in interjections.heard])
        first, second = self.episodes()
        self.assertEqual(first["content"], spoken["text"])
        self.assertEqual(first["manner"], MANNER)
        self.assertEqual(second["content"], typed["text"])
        self.assertNotIn("manner", second)

"""A changed spoken history must open the model session again before the next reply."""
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock


def setUpModule():
    """The real module, whatever stub of `shaft` another test file left in sys.modules; put back at the end."""
    global talk
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    talk = importlib.import_module("shaft.talk")


class ChangedWarmTest(unittest.TestCase):
    def test_prepare_opens_again_on_the_corrected_history(self):
        cfg = SimpleNamespace(LLM_MODEL="codex/example", OPERATOR_NAME="the operator", VOICE_REASONING_EFFORT="")
        state = SimpleNamespace(root=None)
        client = mock.Mock()
        client.stream.return_value = SimpleNamespace(content="ok", tool_calls=[])
        toolbox = mock.Mock()
        toolbox.specs.return_value = []
        prompt = "The kept system prompt."
        held = {"system": prompt, "asked": "key"}
        history = [{"role": "user", "content": "Question"}, {"role": "assistant", "content": "One. Unheard."}]
        updated = [history[0], {"role": "assistant", "content": "One.\n\n[Interrupted here.]"}]
        with (mock.patch.object(talk, "_answer_toolbox", return_value=toolbox),
              mock.patch.object(talk, "_answer_prompt", return_value=prompt),
              mock.patch.object(talk.recovery, "unwritten_context"),
              mock.patch.object(talk.memory, "search")):
            request = {"messages": history, "type": "warm", "voice": True}
            ready = talk.prepare(cfg, state, request, held, client)
            self.assertEqual(client.stream.call_count, 1)
            ready = talk.prepare(cfg, state, request, ready, client)
            self.assertEqual(client.stream.call_count, 1)
            ready = talk.prepare(cfg, state, {**request, "messages": updated, "changed": True}, ready, client)
            self.assertEqual(client.stream.call_count, 2)
        messages = client.stream.call_args.args[0]
        self.assertEqual(messages, [{"role": "system", "content": prompt}, *updated,
                                    {"role": "user", "content": talk.OPENING}])
        next_message = {"role": "user", "content": "Continue"}
        self.assertEqual(talk._opened(ready, prompt, toolbox, [*updated, next_message]),
                         [*updated, {"role": "user", "content": talk.OPENING},
                          {"role": "assistant", "content": "ok"}, next_message])

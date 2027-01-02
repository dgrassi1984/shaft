"""A changed spoken history must open the model session again before the next reply."""
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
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


class StoppedCallsTest(unittest.TestCase):
    """A message sent in two pieces stops the reply to the first. What that reply had begun was nowhere in the
    conversation when the Stop cut its events off, and the whole message asked for it again."""

    def setUp(self):
        self.held, self.told = {}, []
        self.cfg = SimpleNamespace(LLM_MODEL="codex/example", OPERATOR_NAME="the operator", NAME="Example", CONTEXT=0)
        self.state = mock.Mock(root=Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.state.journal_entries.return_value = []
        toolbox = mock.Mock(log=[], root=self.state.root, reply_plan={}, cycles_inbox=set())
        toolbox.specs.return_value = []
        toolbox.loop_guard.record.return_value = {}

        def context(cfg, state, talk_id, held, threads, message_context, cycles):
            self.told.append(message_context)
            return ""
        for name, stand_in in (("_answer_toolbox", mock.Mock(return_value=toolbox)), ("_answer_prompt", mock.Mock(return_value="P")),
                               ("_turn_context", context), ("archive_read_inbox", mock.Mock())):
            self.enterContext(mock.patch.object(talk, name, stand_in))
        for module, name, value in ((talk.memory, "recall", ""), (talk.corrections, "closest", ""), (talk.background, "said", None)):
            self.enterContext(mock.patch.object(module, name, return_value=value))
        self.enterContext(mock.patch.object(talk.images, "with_attached", side_effect=lambda text, *a, **k: text))
        self.enterContext(mock.patch.object(sys, "stdout"))

    def reply(self, *calls, stopped=False):
        """One spoken reply whose tools begin `calls`: (name, arguments, how it ended or None while it runs)."""
        def respond(client, cfg, toolbox, turn, view, *args, **kwargs):
            for name, args, ok in calls:
                view.tool_start(name, args)
                if ok is not None:
                    view.tool_end(name, args, bool(ok), ok if isinstance(ok, str) else "sent" if ok else "ERROR: no")
            return None if stopped else SimpleNamespace(content="Done.", said="", tool_calls=[], reasoning="", usage={})
        with mock.patch.object(talk, "_respond", respond):
            talk.answer(self.cfg, self.state, None, {"messages": [{"role": "user", "content": "Write to Ann"}], "voice": True}, self.held)
        return self.told[-1]

    def test_the_next_message_says_what_the_stopped_reply_had_begun(self):
        self.reply(("send_message", '{"text": "Hi"}', True), ("remind", '{"at": "noon"}', None), stopped=True)
        told = self.reply()
        self.assertIn('- send_message {"text": "Hi"}: it answered: sent', told)
        self.assertIn('- remind {"at": "noon"}: no result known, it may have been done', told)
        self.assertIn("I do none of it a second time", told)
        self.assertNotIn("send_message", self.reply())           # said once

    def test_replies_stopped_in_a_row_are_told_together(self):
        self.reply(("send_message", "{}", True), stopped=True)
        self.reply(("remind", "{}", False), stopped=True)
        told = self.reply()
        self.assertIn("- send_message {}: it answered: sent", told)
        self.assertIn("- remind {}: failed: ERROR: no", told)

    def test_a_call_that_was_held_or_only_read_is_not_said_to_be_done(self):
        """Bug guarded (Codex review): a message held before it ran was told as done, and so never sent; and a dozen reads
        pushed the one call that mattered out of the list."""
        self.reply(("send_message", "{}", True), *[("read_file", '{"path": "a.md"}', True)] * 30,
                   ("remind", "{}", f"{talk.cards.HELD} look first"), stopped=True)
        told = self.reply()
        self.assertIn("- send_message {}: it answered: sent", told)
        for left_out in ("read_file", "remind", "earlier calls"):
            self.assertNotIn(left_out, told)

    def test_a_call_that_waits_for_the_operator_is_told_in_its_own_words_never_as_done(self):
        """Bug guarded (pre-gate review): a command waiting on its card was told as done."""
        waits = "request d-0123456789ab is on a card in front of the operator. Nothing has run. If approved, call action_approved."
        self.reply(("shortcut_run", '{"name": "Lights"}', waits), stopped=True)
        told = self.reply()
        self.assertIn(f'- shortcut_run {{"name": "Lights"}}: it answered: {waits}', told)
        self.assertIn("has done nothing yet", told)
        self.assertNotIn(": done", told)

    def test_nothing_is_said_when_nothing_was_begun_or_the_reply_ended(self):
        self.reply(stopped=True)
        self.assertNotIn("cut short", self.reply(("send_message", "{}", True)))
        self.assertNotIn("cut short", self.reply())

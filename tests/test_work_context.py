import importlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

URL = "http://broker.invalid"
HEADING = "\n\n## My work that belongs to the operator's groups\n\n"


def setUpModule():
    """The real modules, whatever stub of `shaft` another test file left in sys.modules; put back at the end."""
    global agent, broker, config, live, memory, prompts, State
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent, broker, config, live, memory, prompts = (
        importlib.import_module(f"shaft.{name}") for name in ("agent", "broker", "config", "live", "memory", "prompts"))
    State = importlib.import_module("shaft.state").State


class BrokerWorkContextTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"SHAFT_BROKER_URL": URL}, clear=True))
        self.urlopen = self.enterContext(patch("urllib.request.urlopen"))

    def test_served_text(self):
        text = "Use the source {confirmed} for this job.\n"
        self.urlopen.return_value = io.BytesIO(json.dumps({"ok": True, "text": text}).encode())
        self.assertEqual(broker.work_context(), text)
        self.urlopen.assert_called_once()
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.full_url, URL + "/work-context")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(self.urlopen.call_args.kwargs, {"timeout": 5})

    def test_no_supervisor(self):
        del os.environ["SHAFT_BROKER_URL"]
        self.assertIsNone(broker.work_context())
        self.urlopen.assert_not_called()

    def test_old_supervisor_and_request_errors(self):
        for error in (HTTPError(URL + "/work-context", 404, "Not Found", {}, io.BytesIO(b"")),
                      URLError("unreachable"), TimeoutError("timed out")):
            with self.subTest(error=error):
                self.urlopen.side_effect = error
                self.assertIsNone(broker.work_context())

    def test_missing_blank_and_malformed_answers(self):
        for answer in (None, [], {}, {"ok": True}, {"ok": True, "text": None}, {"ok": True, "text": 42},
                       {"ok": True, "text": ""}, {"ok": True, "text": " \n\t"},
                       {"text": "context"}, {"ok": False, "text": "context"}, {"ok": 1, "text": "context"}):
            with self.subTest(answer=answer):
                self.urlopen.return_value = io.BytesIO(json.dumps(answer).encode())
                self.assertIsNone(broker.work_context())
        self.urlopen.return_value = io.BytesIO(b"not JSON")
        self.assertIsNone(broker.work_context())


class LiveWorkContextTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = State(self.root)
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        values.update(NAME="test", CONFIDENCE_MODE="noconfirm", CURIOSITY_EVERY_CYCLES=0,
                      WORKSPACE="off", GOAL_SLATE="off", HANDOFF="off", BRIEFING="off")
        self.cfg = config.Config(self.root, values)
        self.enterContext(patch.dict(os.environ, {"SHAFT_BROKER_URL": URL}, clear=True))
        self.enterContext(patch.object(memory, "recall", return_value="\n\nMy recalled context."))

    def first_messages(self, texts):
        work = iter(texts)
        messages_seen = []

        def urlopen(request, timeout):
            answers = {"/tools": {"tools": []}, "/location": {"location": None}, "/envelope": {"envelope": None}}
            path = request.full_url.removeprefix(URL)
            answer = {"ok": True, "text": next(work)} if path == "/work-context" else answers[path]
            return io.BytesIO(json.dumps(answer).encode())

        def run(client, messages, toolbox, *, on_resume, **kwargs):
            for i in range(len(texts)):
                if i:
                    on_resume()
                self.assertNotIn(HEADING, messages[0]["content"])
                messages_seen.append(messages[1]["content"])
            return agent.Outcome(None, "steps", 0)

        with patch("urllib.request.urlopen", side_effect=urlopen) as request, patch.object(agent, "run", run):
            live.run(self.cfg, self.state, None)
        calls = [c for c in request.call_args_list if c.args[0].full_url == URL + "/work-context"]
        self.assertEqual(len(calls), len(texts))
        return messages_seen

    def assert_context(self, prompt, baseline, text):
        instructions = prompts.live_instructions(self.cfg).format(
            operator=self.cfg.OPERATOR_NAME, steps=self.cfg.MAX_STEPS_LIVE,
            inbox=live.inbox_view([], self.cfg.INBOX_CHARS)[0], briefing="", handoff="", slate="")
        section = HEADING + text
        self.assertNotIn(HEADING, baseline)
        self.assertEqual(prompt.count(HEADING), 1)
        self.assertIn(section, prompt)
        self.assertIn(instructions, prompt)
        self.assertGreaterEqual(prompt.index(HEADING), prompt.index(instructions) + len(instructions))
        self.assertLessEqual(prompt.index(section) + len(section), prompt.index("\n\nConfidence mode:"))
        self.assertEqual(prompt.replace(section, "", 1), baseline)

    def test_no_context_keeps_original_prompt(self):
        self.assertNotIn(HEADING, self.first_messages([None])[0])

    def test_context_is_shown_verbatim(self):
        text = "Today's job: use {source} and the decision {confirmed}.\nA literal unmatched { also survives."
        prompt, baseline = self.first_messages([text, None])
        self.assert_context(prompt, baseline, text)

    def test_refresh_reads_current_context(self):
        first, updated, baseline = self.first_messages(["First group", "Updated group", None])
        self.assert_context(first, baseline, "First group")
        self.assert_context(updated, baseline, "Updated group")
        self.assertNotIn("First group", updated)

    def test_open_waits_are_shown_with_what_to_do_about_them(self):
        """With the tool: the rule, and what is open. Without it (an older supervisor, or switched off): nothing."""
        tool = {"type": "function", "function": {"name": "wait_for", "description": "", "parameters": {
            "type": "object", "properties": {}}}}
        text = "1 open wait:\nwait-1 (until Fri): an {answer}"
        for tools, answer in (([tool], text), ([tool], ""), ([], None)):
            seen = []

            def urlopen(request, timeout):
                path = request.full_url.removeprefix(URL)
                if path == "/waits" and answer is None:
                    raise HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b""))
                answers = {"/tools": {"tools": tools}, "/location": {"location": None}, "/envelope": {"envelope": None},
                           "/work-context": {"ok": True, "text": ""}, "/waits": {"ok": True, "text": answer}}
                return io.BytesIO(json.dumps(answers[path]).encode())

            def run(client, messages, toolbox, *, on_resume, **kwargs):
                seen.append(messages[1]["content"])
                return agent.Outcome(None, "steps", 0)

            with self.subTest(tools=len(tools), answer=answer), patch("urllib.request.urlopen", side_effect=urlopen), \
                    patch.object(agent, "run", run):
                live.run(self.cfg, self.state, None)
                rule = prompts.WAITS.format(operator=self.cfg.OPERATOR_NAME)
                self.assertEqual(seen[0].count(rule), len(tools))
                self.assertEqual(text in seen[0], answer == text)

    def test_the_answer_to_a_wait_is_shown_whole(self):
        """It is archived after the cycle: its note and handle must be in front of me, whatever the budget."""
        name, note = "20261231-100000-000000-from-supervisor-wait-3.md", "note " * 300
        text = f"From: supervisor (waits)\nTo: test\nKind: wait\n\n{note}\nwork/aaa111"
        shown, listed = live.inbox_view([("20261231-090000-000000-from-wren.md", "word " * 900), (name, text)], 500)
        self.assertIn(note.strip(), shown)
        self.assertIn("work/aaa111", shown)
        self.assertIn(name, listed)

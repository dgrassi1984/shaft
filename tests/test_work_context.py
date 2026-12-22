import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from shaft import agent, broker, config, live, memory, prompts
from shaft.state import State


URL = "http://broker.invalid"
HEADING = "\n\n## My work that belongs to the operator's groups\n\n"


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

    def expected(self, section=""):
        return (prompts.live_instructions(self.cfg).format(
            operator=self.cfg.OPERATOR_NAME, steps=self.cfg.MAX_STEPS_LIVE,
            inbox=live.inbox_view([], self.cfg.INBOX_CHARS)[0], briefing="", handoff="", slate="")
            + section
            + "\n\nConfidence mode: noconfirm. Declare confidence 0-100. No confirm step or base rate is shown."
            + "\n\n## My operational envelope (from the supervisor, at the start of this cycle)\n\n"
            + prompts.envelope_text(None, None) + "\n\nMy recalled context.")

    def test_no_context_keeps_original_prompt(self):
        self.assertEqual(self.first_messages([None]), [self.expected()])

    def test_context_is_shown_verbatim(self):
        text = "Today's job: use {source} and the decision {confirmed}.\nA literal unmatched { also survives."
        self.assertEqual(self.first_messages([text]), [self.expected(HEADING + text)])

    def test_refresh_reads_current_context(self):
        self.assertEqual(self.first_messages(["First group", "Updated group", None]),
                         [self.expected(HEADING + "First group"), self.expected(HEADING + "Updated group"),
                          self.expected()])

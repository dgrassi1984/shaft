"""#200: a live cycle that was still preparing when a reply to the operator took the instance waits at its first step,
then starts with a prompt rebuilt from what the conversation changed, not the one it read before it."""
from __future__ import annotations

import os
import signal
import unittest
from unittest import mock

from supervisor.tests.test_autonomy_gaps_template import InstanceFixture

from shaft import live, pausing   # noqa: E402 — the fixture module puts template/ on sys.path


class RefreshAfterPreparingTest(InstanceFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        old = signal.getsignal(signal.SIGUSR1)
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        self.addCleanup(
            pausing._state.update, {"installed": False, "requested": False, "in_call": False, "cycle": False}
        )

    def cycle(self, paused_while_preparing: bool) -> list[dict]:
        fake, client = self.model([{"content": "nothing to do"}])
        self.fake_broker(lambda name, **args: "")
        pausing.install(refreshes=True)
        said = iter(["before the reply", "after the reply"])

        def opening(cfg, state, toolbox):   # what the conversations not written up yet hold at each reading
            text = next(said)
            if paused_while_preparing and text == "before the reply":
                os.kill(os.getpid(), signal.SIGUSR1)   # the reply came while the cycle was still reading
                pausing._state["requested"] = True      # (the handler runs at once; said again for any interleaving)
            return text
        with mock.patch.object(live, "opening", side_effect=opening):
            live.run(self.cfg, self.state, client)
        return fake.requests

    def test_the_first_model_call_has_the_conversation_held_during_preparation(self):
        requests = self.cycle(paused_while_preparing=True)
        self.assertEqual(requests[0]["messages"][0]["content"], "after the reply")

    def test_a_cycle_no_reply_interrupted_reads_its_prompt_once(self):
        requests = self.cycle(paused_while_preparing=False)
        self.assertEqual(requests[0]["messages"][0]["content"], "before the reply")


if __name__ == "__main__":
    unittest.main()

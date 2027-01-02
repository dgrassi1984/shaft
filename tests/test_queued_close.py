"""Closing queued work in a live cycle, including reports that need a correction."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def setUpModule():
    global agent, config, live, Reply, LLMError, Truncated, State
    modules = mock.patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    agent, config, live = (importlib.import_module(f"shaft.{name}") for name in ("agent", "config", "live"))
    llm = importlib.import_module("shaft.llm")
    Reply, LLMError, Truncated = llm.Reply, llm.LLMError, llm.Truncated
    State = importlib.import_module("shaft.state").State


MESSAGE = "20261101-091500-000000-from-operator.md"
READY = "20261101-091501-000000-from-self.md"
WAITING = "20261101-091502-000000-from-self.md"
REPORT = {
    "what_happened": "Checked the shed.", "criterion_met": "partial", "learned": "The roof leaks.",
    "delivered_via": "none", "surprises": [{"expected": "Dry floor", "observed": "Puddle", "so_what": "Check the roof"}],
    "resolves": [{"id": "s1101-0915-1", "how": "Looked under the bench"}],
    "doubts": [{"step": 1, "what": "Could not see the ridge"}], "unfinished": ["Find the leak"],
    "next_action": {"action": "Check the ridge", "revise_if": "It rains"},
}
PROMISE = {"promise": "Check the roof", "criterion": "Send the inspection result",
           "due": "tomorrow", "made_to": "operator"}


def row(file, outcome="settled", how="Checked on site"):
    return {"file": file, "outcome": outcome, "how": how}


def finish(queued, **fields):
    return [{"name": "finish_cycle", "arguments": json.dumps({**REPORT, "queued": queued, **fields})}]


class QueuedCloseTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = State(self.root)
        (self.root / ".tmp").mkdir()
        (self.root / "inbox").mkdir()
        self.seed_operator_message()
        values = {name: default for name, (_, default) in config.FIELDS.items()}
        values.update(NAME="test", WORKSPACE="off", CONFIDENCE_MODE="noconfirm", FORECAST="off", FIRST_ERROR="off",
                      GOAL_SLATE="off", HANDOFF="off", BRIEFING="off", CURIOSITY_EVERY_CYCLES=0, INBOX_CHARS=4000,
                      COMMITMENTS="on", DOUBTS="on", OUTCOME_CARDS="off", RESULTS_KEEP_TURNS=0)
        self.values = values
        self.enterContext(mock.patch.dict(os.environ, {"SHAFT_ROOT": str(self.root)}, clear=True))
        self.told = []
        self.description = ""

    def seed_operator_message(self):
        # Each cycle needs an operator source for its promise and archives the message it reads.
        (self.root / "inbox" / MESSAGE).write_text("From: operator\nDate: 2026-11-01\n\nCheck the shed.")

    def queue(self, *files):
        for file in files:
            (self.root / "inbox" / file).write_text(
                "From: self\nKind: queued from conversation\nDate: 2026-11-01\n\nInspect the shed.")

    def cycle(self, *turns, steps):
        def complete(messages, max_tokens, purpose, *, tools):
            i = len(self.told)
            self.told.append([m["content"] for m in messages if m["role"] == "tool"])
            self.description = next(t["function"]["parameters"]["properties"]["queued"]["description"]
                                    for t in tools if t["function"]["name"] == "finish_cycle")
            turn = turns[i]
            if callable(turn):
                turn = turn()
            return Reply("Done" if not turn else "", tool_calls=[dict(c, id=f"{i}-{j}") for j, c in enumerate(turn)])

        cfg = config.Config(self.root, {**self.values, "MAX_STEPS_LIVE": steps})
        live.run(cfg, self.state, mock.Mock(complete=complete))
        return self.state.last_episode()

    def results(self, episode):
        return [e["result"] for e in episode["tools"] if e["tool"] == "finish_cycle"]

    def promises(self):
        path = self.root / live.commitments.FILE
        return [json.loads(line)["promise"] for line in path.read_text().splitlines()] if path.exists() else []

    def archived(self, file):
        return (self.root / "memory" / "messages" / file).is_file()

    def assertWaiting(self, file):
        self.assertIn("Left: 1", (self.root / "inbox" / file).read_text())
        self.assertFalse(self.archived(file))

    def assertRefused(self, result, *parts):
        self.assertTrue(result.startswith("ERROR:"), result)
        for part in parts:
            self.assertIn(part, result)

    def withdraw_ready(self):
        with mock.patch.object(live.background, "running", return_value={"pid": os.getpid(), "inbox": [READY]}):
            result = live.background.control(self.root, "shed", {"action": "stop", "task": READY, "text": "No need"})
        self.assertIn("at its next step", result)

    def test_ordinary_inbox_message_is_ignored_and_archived_as_read(self):
        episode = self.cycle(finish([{"file": f"inbox/{MESSAGE}"}]), steps=1)
        self.assertEqual(episode["ended_by"], "control")
        self.assertIn(f"not queued work, so nothing to close: {MESSAGE}", self.results(episode)[0])
        self.assertTrue(self.archived(MESSAGE))
        self.assertIn("Messages read", self.state.read(self.state.journal))
        self.assertNotIn("queued_refused", episode)
        self.assertNotIn("Entries of queued", self.state.read(self.state.journal))
        self.assertIn("[waiting, left by N cycles]", self.description)
        self.assertIn("handed over", self.description)

    def assertDraft(self, episode):
        self.assertEqual(episode["finish"], {**REPORT, "queued": [row(READY)]})
        self.assertEqual(episode["queued_closed"], [row(READY)])
        self.assertEqual(episode["inbox_left"], [WAITING])
        self.assertEqual([r["file"] for r in episode["queued_refused"]], [WAITING])
        self.assertIn("Entries of queued I got wrong, left out", self.state.read(self.state.journal))
        self.assertWaiting(WAITING)
        self.assertTrue(self.archived(READY))

    def test_identical_refused_finish_on_the_last_turn(self):
        self.queue(READY, WAITING)
        wrong = finish([row(READY), row(WAITING, "invalid")])
        episode = self.cycle(wrong, wrong, steps=2)
        self.assertEqual(self.results(episode)[-1], agent.NOT_RUN)
        self.assertDraft(episode)

    def test_two_identical_calls_in_one_last_answer(self):
        self.queue(READY, WAITING)
        wrong = finish([row(READY), row(WAITING, "invalid")])
        episode = self.cycle(wrong + wrong, steps=1)
        self.assertEqual(self.results(episode)[-1], agent.NOT_RUN)
        self.assertDraft(episode)

    def test_repeating_uses_draft(self):
        self.queue(READY, WAITING)
        wrong = finish([row(READY), row(WAITING, "invalid")])
        episode = self.cycle(wrong * 3, steps=1)
        self.assertEqual(episode["ended_by"], "repeating")
        self.assertDraft(episode)

    def test_out_of_steps_uses_draft_and_records_promise_once(self):
        self.queue(READY, WAITING)
        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")], commitments=[PROMISE]), steps=1)
        self.assertEqual(episode["ended_by"], "steps")
        self.assertEqual(self.promises(), [PROMISE["promise"]])
        self.assertEqual(len(episode["finish"].pop("commitments")), 1)
        self.assertDraft(episode)

    def test_deadline_uses_draft(self):
        self.queue(READY, WAITING)
        with mock.patch.object(agent, "time_left", side_effect=lambda: 1 if self.told else None):
            episode = self.cycle(finish([row(READY), row(WAITING, "invalid")]), [], steps=4)
        self.assertEqual(episode["wrapped_up"], "deadline")
        self.assertDraft(episode)

    def test_corrected_call_replaces_draft_and_records_promise_once(self):
        self.queue(READY, WAITING)

        def corrected():
            self.assertEqual(self.promises(), [])
            self.assertRefused(self.told[-1][0], WAITING, "outcome", "kept as a draft", "whole report",
                               "keep the right entries", "correct or take out the wrong")
            return finish([row(WAITING)], commitments=[PROMISE], what_happened="Checked the roof.")

        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")], commitments=[PROMISE]), corrected, steps=2)
        self.assertEqual(episode["ended_by"], "control")
        self.assertEqual(episode["finish"]["what_happened"], "Checked the roof.")
        self.assertEqual(episode["queued_closed"], [row(WAITING)])
        self.assertNotIn("queued_refused", episode)
        self.assertNotIn("Entries of queued", self.state.read(self.state.journal))
        self.assertWaiting(READY)
        self.assertTrue(self.archived(WAITING))
        self.assertEqual(self.promises(), [PROMISE["promise"]])

    def test_later_refusal_replaces_draft(self):
        self.queue(READY, WAITING)
        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")], commitments=[PROMISE]),
                             finish([row(WAITING), row(READY, how="")], what_happened="Checked the roof."), steps=2)
        self.assertEqual(episode["finish"]["what_happened"], "Checked the roof.")
        self.assertEqual(episode["queued_closed"], [row(WAITING)])
        self.assertEqual([r["file"] for r in episode["queued_refused"]], [READY])
        self.assertEqual(self.promises(), [])

    def test_invalid_criterion_retry_keeps_earlier_draft(self):
        self.queue(READY, WAITING)
        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")]),
                             finish([row(WAITING)], criterion_met="maybe"), steps=2)
        self.assertRefused(self.results(episode)[-1], "criterion_met")
        self.assertDraft(episode)

    def test_same_outcome_keeps_first_row(self):
        self.queue(READY)
        episode = self.cycle(finish([row(READY), row(f"inbox/{READY}", how="A second explanation")]), steps=1)
        self.assertEqual(episode["ended_by"], "control")
        self.assertEqual(episode["queued_closed"], [row(READY)])

    def test_conflicting_outcomes_leave_file_open(self):
        self.queue(READY, WAITING)
        episode = self.cycle(finish([row(WAITING), row(READY), row(WAITING, "dropped"), row(WAITING)]), steps=1)
        self.assertEqual(episode["queued_closed"], [row(READY)])
        self.assertRefused(self.results(episode)[0], WAITING, "different outcomes")
        self.assertWaiting(WAITING)

    def test_any_wrong_row_leaves_its_file_open_in_either_order(self):
        self.queue(WAITING)
        good = row(WAITING)
        bad_rows = [row(WAITING, "invalid"), {"file": WAITING, "how": "Looked"}, row(WAITING, how=" "),
                    row(WAITING, "committed"), row(WAITING, "dropped")]
        for bad in bad_rows:
            for rows in ([good, bad], [bad, good]):
                with self.subTest(rows=rows):
                    with self.assertRaises(ValueError) as error:
                        live.check_queued(rows, {WAITING: ""}, self.state)
                    self.assertEqual(error.exception.closed, [])

    def test_failed_ledger_read_leaves_file_open_even_with_a_valid_duplicate(self):
        cid = "c1101-0915-1"
        ledger = {cid: {"status": "open"}}
        rows = [row(WAITING, "committed", cid), row(WAITING, "committed", f"See {cid}")]
        for reads in ([ledger, OSError("could not read ledger")], [OSError("could not read ledger"), ledger]):
            with self.subTest(reads=reads), mock.patch.object(live.commitments, "fold", side_effect=reads):
                with self.assertRaisesRegex(ValueError, "could not read ledger") as error:
                    live.check_queued(rows, {WAITING: ""}, self.state)
                self.assertEqual(error.exception.closed, [])

    def test_unknown_file_with_no_work_to_close(self):
        episode = self.cycle(finish([row("unknown.md")]), steps=1)
        self.assertRefused(self.results(episode)[0], "unknown.md", "is not in this cycle's inbox", "no files can be closed")
        self.assertEqual(episode["queued_refused"][0]["file"], "unknown.md")

    def test_mixed_rows_report_each_error_and_keep_right_rows(self):
        self.queue(READY, WAITING)
        episode = self.cycle(finish([row(MESSAGE), row(READY), row("unknown.md"), {"file": WAITING},
                                     row(WAITING, how=" "), row(WAITING, "committed"), 17]), steps=1)
        result = self.results(episode)[0]
        self.assertRefused(result, READY, WAITING, "unknown.md", "outcome", "non-empty how", "open commitment",
                           "queued entry 7: must be an object")
        self.assertNotIn(MESSAGE, result)
        self.assertEqual(episode["queued_closed"], [row(READY)])
        self.assertEqual(len(episode["queued_refused"]), 5)
        self.assertWaiting(WAITING)

    def test_queued_must_be_an_array(self):
        self.queue(WAITING)
        episode = self.cycle(finish({"file": WAITING}), steps=1)
        self.assertRefused(self.results(episode)[0], "queued must be an array", WAITING)
        self.assertNotIn("queued: queued", self.results(episode)[0])
        self.assertEqual(episode["finish"], REPORT)
        self.assertWaiting(WAITING)

    def test_blank_file_is_reported_by_entry_number(self):
        episode = self.cycle(finish([row(""), row(" \t "), row("inbox/ ")]), steps=1)
        self.assertEqual(episode["queued_refused"],
                         [{"file": f"queued entry {i}", "why": "needs a file name"} for i in range(1, 4)])

    def test_refusal_text_bounds_errors_and_available_files(self):
        self.queue(*(f"20261101-091501-{i:06d}-from-self.md" for i in range(90)))
        episode = self.cycle(finish([row(f"unknown-{i:03d}.md") for i in range(100)]), [], steps=2)
        result = self.told[-1][0]
        self.assertRefused(result, "unknown-000.md", "files that can be closed here", "finish_cycle")
        self.assertLess(len(result.split("\n\n")[0]), 3300)
        self.assertNotIn("unknown-099.md", result)
        self.assertNotIn("20261101-091501-000089-from-self.md", result)
        self.assertEqual(len(episode["queued_refused"]), 100)

    def test_ledger_read_error_does_not_discard_other_rows(self):
        self.queue(READY, WAITING)

        def broken_ledger():
            self.enterContext(mock.patch.object(live.commitments, "fold", side_effect=OSError("could not read ledger")))
            return finish([row(WAITING, "committed", "c1101-0915-1"), row(READY)])

        episode = self.cycle(broken_ledger, steps=1)
        self.assertRefused(self.results(episode)[0], WAITING, "could not read ledger")
        self.assertDraft(episode)

    def test_withdrawn_work_drops_out_of_draft(self):
        self.queue(READY, WAITING)

        def withdraw():
            self.withdraw_ready()
            return [{"name": "declare_intent", "arguments": "{}"}]

        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")]), withdraw, [], steps=3)
        self.assertEqual(episode["finish"], REPORT)
        self.assertEqual(episode["queued_closed"], [])
        self.assertEqual(episode["inbox_left"], [WAITING])
        self.assertTrue(self.archived(READY))
        self.assertWaiting(WAITING)

    def test_withdrawal_in_last_turn_drops_out_of_draft(self):
        self.queue(READY, WAITING)

        def withdraw():
            self.withdraw_ready()
            return []

        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")]), withdraw, steps=2)
        self.assertEqual(episode["finish"], REPORT)
        self.assertEqual(episode["queued_closed"], [])
        self.assertTrue(self.archived(READY))

    def test_withdrawal_before_finish_with_ordinary_message_and_right_row(self):
        self.queue(READY, WAITING)

        def withdraw():
            self.withdraw_ready()
            return [{"name": "declare_intent", "arguments": "{}"}]

        episode = self.cycle(withdraw, finish([row(f"inbox/{READY}"), row(MESSAGE), row(WAITING)]), steps=2)
        self.assertEqual(episode["ended_by"], "control")
        self.assertEqual(episode["queued_closed"], [row(WAITING)])
        self.assertNotIn("queued_refused", episode)
        self.assertIn(MESSAGE, self.results(episode)[0])
        self.assertNotIn(READY, self.results(episode)[0])

    def test_delivered_reply_after_draft_takes_precedence(self):
        self.queue(READY, WAITING)
        path = self.root / "inbox" / READY
        path.write_text("Conversation: web-shed\n" + path.read_text())
        spec = live._spec("send_message", "Send a message", {"conversation": live.S, "text": live.S})
        receipt = ("delivered to the operator (note) as part of the thread «Shed»; "
                   "message_file 20261101-091503-000000-from-test.md")
        declare = [{"name": "declare_intent", "arguments": json.dumps(
            {"goal": "Check the shed", "success_criterion": "Send the result", "confidence": 80, "origin": "self"})}]
        send = [{"name": "send_message", "arguments": json.dumps({"conversation": "web-shed", "text": "Roof leaks"})}]
        with mock.patch.object(live.Toolbox, "_discover_broker", return_value={"send_message": spec}), \
                mock.patch.object(live.broker, "call", return_value=receipt) as deliver:
            episode = self.cycle(declare, finish([row(READY), row(WAITING, "invalid")]), send, [], steps=4)
        deliver.assert_called_once_with("send_message", conversation="web-shed", text="Roof leaks")
        self.assertEqual(episode["finish"], REPORT)
        self.assertEqual(episode["queued_closed"], [row(READY, "answered", f"send_message: {receipt.split()[-1]}")])
        self.assertTrue(self.archived(READY))

    def test_operator_correction_after_draft_leaves_piece_open(self):
        self.queue(READY, WAITING)

        def correct():
            with mock.patch.object(live.background, "running", return_value={"pid": os.getpid(), "inbox": [READY]}):
                result = live.background.control(self.root, "shed", {"action": "tell", "task": READY, "text": "Check the barn"})
            self.assertIn("at its next step", result)
            return [{"name": "declare_intent", "arguments": "{}"}]

        episode = self.cycle(finish([row(READY), row(WAITING, "invalid")]), correct, [], steps=3)
        self.assertEqual(episode["finish"], REPORT)
        self.assertEqual(episode["queued_closed"], [])
        self.assertEqual(episode["inbox_left"], [READY, WAITING])
        self.assertWaiting(READY)

    def test_model_failure_preserves_draft_without_closing_work(self):
        self.queue(READY, WAITING)

        def fail():
            raise LLMError("The model failed.")

        with self.assertRaises(LLMError):
            self.cycle(finish([row(READY), row(WAITING, "invalid")], commitments=[PROMISE]), fail, steps=2)
        episode = self.state.last_episode()
        self.assertEqual(episode["ended_by"], "llm_error")
        self.assertEqual(episode["finish"]["queued"], [row(READY)])
        self.assertEqual(episode["queued_closed"], [])
        self.assertEqual(episode["inbox_left"], [READY, WAITING])
        self.assertFalse(self.archived(READY))
        self.assertNotIn("Left:", (self.root / "inbox" / READY).read_text())
        self.assertEqual(self.promises(), [])

    # A draft's rows were right when I made it: the ledger may say otherwise by the time it becomes my report.
    def promise_then_draft(self):
        made = live.commitments.add(self.root, {**PROMISE, "inbox_file": MESSAGE}, "cycle", live.clock.now())
        self.cid = live.commitments.ID.search(made)[0]
        return finish([row(READY, "committed", self.cid), row(WAITING, "invalid")])

    def test_commitment_cancelled_after_draft_leaves_its_work_open(self):
        self.queue(READY, WAITING)

        def cancel():
            return [{"name": "settle_commitment", "arguments": json.dumps(
                {"id": self.cid, "status": "void", "evidence": "No longer needed"})}]

        episode = self.cycle(self.promise_then_draft, cancel, [], steps=3)
        self.assertIn("settled", self.told[-1][-1])
        self.assertEqual(episode["finish"], REPORT)
        self.assertEqual(episode["queued_closed"], [])
        self.assertEqual(episode["inbox_left"], [READY, WAITING])
        self.assertEqual([r["file"] for r in episode["queued_refused"]], [WAITING, READY])
        self.assertIn("open commitment", episode["queued_refused"][1]["why"])
        self.assertWaiting(READY)
        self.assertWaiting(WAITING)

    def test_commitment_still_open_closes_its_work_from_the_draft(self):
        self.queue(READY, WAITING)
        episode = self.cycle(self.promise_then_draft, [], steps=2)
        self.assertEqual(episode["queued_closed"], [row(READY, "committed", self.cid)])
        self.assertTrue(self.archived(READY))
        self.assertWaiting(WAITING)

    def test_promise_that_cannot_be_written_keeps_the_report(self):
        bad = {**PROMISE, "promise": "Check the roof \ud800"}
        for rows, closed in (([row(READY)], "accepted"), ([row(READY), row(WAITING, "invalid")], "draft")):
            with self.subTest(closed):
                self.told.clear()
                self.seed_operator_message()
                self.queue(READY, WAITING)
                episode = self.cycle(finish(rows, commitments=[bad, PROMISE]), steps=1)
                noted = episode["finish"].pop("commitments")
                self.assertRefused(noted[0], "commitment not recorded", "UnicodeEncodeError")
                self.assertIn("recorded, due", noted[1])
                self.assertEqual(episode["finish"], {**REPORT, "queued": [row(READY)]})
                self.assertEqual(episode["queued_closed"], [row(READY)])
                self.assertTrue(self.archived(READY))
                self.assertWaiting(WAITING)
                self.assertIn("Checked the shed.", self.state.read(self.state.journal))
        self.assertEqual(self.promises(), [PROMISE["promise"]] * 2)

    def test_unexpected_promise_error_keeps_the_report(self):
        self.queue(READY, WAITING)
        with mock.patch.object(live.commitments, "add", side_effect=RuntimeError("no ledger today")):
            episode = self.cycle(finish([row(READY), row(WAITING, "invalid")], commitments=[PROMISE]), steps=1)
        self.assertRefused(episode["finish"].pop("commitments")[0], "no ledger today")
        self.assertDraft(episode)

    def test_unexpected_ledger_error_while_checking_rows_keeps_the_report(self):
        self.queue(READY, WAITING)

        def broken_ledger():
            self.enterContext(mock.patch.object(live.commitments, "fold", side_effect=ValueError("odd ledger")))
            return finish([row(WAITING, "committed", "c1101-0915-1"), row(READY)])

        episode = self.cycle(broken_ledger, steps=1)
        self.assertRefused(self.results(episode)[0], WAITING, "odd ledger")
        self.assertDraft(episode)

    def test_file_that_cannot_be_checked_stays_open_and_keeps_the_report(self):
        self.queue(READY, WAITING)
        real = Path.is_file

        def is_file(path, *args, **kwargs):
            if path == self.root / "inbox" / READY:
                raise PermissionError("inbox is closed")
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "is_file", is_file):
            episode = self.cycle(finish([row(READY), row(WAITING, "invalid")]), steps=1)
        self.assertEqual(episode["finish"], REPORT)
        self.assertEqual(episode["queued_closed"], [])
        self.assertIn("inbox is closed", next(r["why"] for r in episode["queued_refused"] if r["file"] == READY))
        self.assertWaiting(READY)

    def test_text_no_file_can_hold_keeps_the_cycle(self):
        declare = [{"name": "declare_intent", "arguments": json.dumps(
            {"goal": "Check \ud800", "success_criterion": "Send the result", "confidence": 80, "origin": "self"})}]
        for rows in ([], [row("unknown.md")]):
            with self.subTest(rows=rows):
                self.told.clear()
                out = []
                real = live.run
                with mock.patch.object(live, "run", lambda *a: out.append(real(*a))):
                    episode = self.cycle(declare, finish(rows, what_happened="Checked \ud800 the shed."), steps=2)
                self.assertEqual(episode["finish"]["what_happened"], "Checked ? the shed.")
                self.assertIn("Checked ? the shed.", self.state.read(self.state.journal))
                out[0].encode("utf-8")      # printed by the caller

    def test_error_in_a_closing_step_keeps_the_report(self):
        broken = {"my count of what waits": (live, "leave_queued"), "my surprises": (live.surprises, "fold"),
                  "what I read whole": (live, "read_whole"), "my journal": (live.State, "append_journal")}
        for what, (where, name) in broken.items():
            for bad in ([], [row("unknown.md")]):
                with self.subTest(what, draft=bool(bad)):
                    self.told.clear()
                    self.queue(READY, WAITING)
                    broken_step = mock.patch.object(where, name, side_effect=RuntimeError("out of ink"))

                    def report():       # the same step may serve the start of a cycle too
                        broken_step.start()
                        return finish([row(READY), *bad])

                    try:
                        episode = self.cycle(report, steps=1)
                    finally:
                        broken_step.stop()
                    self.assertEqual(episode["finish"], {**REPORT, "queued": [row(READY)]})
                    self.assertEqual(episode["closing_errors"], [f"{what}: RuntimeError: out of ink"])
                    self.assertTrue(self.archived(READY))
                    self.assertFalse(self.archived(WAITING))

    def test_second_finish_after_an_accepted_one_is_refused(self):
        self.queue(READY)
        for second in (finish([row(MESSAGE)], commitments=[PROMISE], what_happened="Went home."),
                       finish([row("unknown.md")], what_happened="Went home.")):
            with self.subTest(second=second):
                self.told.clear()
                self.seed_operator_message()
                self.queue(READY)
                before = len(self.promises())
                episode = self.cycle(finish([row(READY)], commitments=[PROMISE]) + second, steps=3)
                self.assertEqual(episode["ended_by"], "control")
                self.assertRefused(self.results(episode)[1], "already")
                self.assertEqual(episode["finish"]["what_happened"], REPORT["what_happened"])
                self.assertEqual(episode["queued_closed"], [row(READY)])
                self.assertNotIn("queued_refused", episode)
                self.assertEqual(len(self.promises()), before + 1)

    def test_cancelled_commitment_leaves_work_open_though_another_is_named(self):
        self.queue(READY, WAITING)
        ids = []

        def draft():
            for _ in range(2):
                made = live.commitments.add(self.root, {**PROMISE, "inbox_file": MESSAGE}, "cycle", live.clock.now())
                ids.append(live.commitments.ID.search(made)[0])
            return finish([row(READY, "committed", f"Held by {ids[0]}, beside {ids[1]}"), row(WAITING, "invalid")])

        def cancel():
            return [{"name": "settle_commitment", "arguments": json.dumps(
                {"id": ids[0], "status": "void", "evidence": "No longer needed"})}]

        episode = self.cycle(draft, cancel, [], steps=3)
        self.assertEqual(episode["queued_closed"], [])
        self.assertIn(ids[0], next(r["why"] for r in episode["queued_refused"] if r["file"] == READY))
        self.assertWaiting(READY)

    def test_cut_off_correction_keeps_the_draft(self):
        self.queue(READY, WAITING)

        def cut_off():
            raise Truncated("The answer was cut off.")

        with self.assertRaises(Truncated):
            self.cycle(finish([row(READY), row(WAITING, "invalid")], commitments=[PROMISE]), cut_off, steps=3)
        episode = self.state.last_episode()
        self.assertIsNotNone(episode)
        self.assertEqual(episode["finish"]["what_happened"], REPORT["what_happened"])
        self.assertEqual(episode["queued_closed"], [])
        self.assertEqual(episode["inbox_left"], [READY, WAITING])
        self.assertFalse(self.archived(READY))
        self.assertEqual(self.promises(), [])

    def test_goal_that_is_not_text_is_refused_and_the_report_kept(self):
        for field in ("goal", "success_criterion"):
            with self.subTest(field):
                self.told.clear()
                declare = [{"name": "declare_intent", "arguments": json.dumps(
                    {"goal": "Check the shed", "success_criterion": "Send the result", "confidence": 80,
                     "origin": "self", field: {"task": "inspect"}})}]
                episode = self.cycle(declare, finish([]), steps=2)
                self.assertRefused(self.told[1][0], "goal", "text")
                self.assertEqual(episode["finish"], REPORT)


if __name__ == "__main__":
    unittest.main()

"""#686, the instance's side: work the operator asks for aloud while a cycle is running is done by that cycle at its next
step, and he can correct or withdraw it. Before, it waited for the cycle to end."""
from __future__ import annotations

import contextlib
import io
import json
import os
import threading
import unittest
from unittest import mock

from supervisor.tests.test_autonomy_gaps_template import InstanceFixture
from supervisor.tests.test_background_template import BackgroundCase
from supervisor.tests.fakellm import FakeLLM

from shaft import agent, background, config, live, talk   # noqa: E402 — the fixture module puts template/ on sys.path
from shaft.llm import Client, Truncated      # noqa: E402
from shaft.state import State     # noqa: E402

if not hasattr(background, "hand_over"):
    raise unittest.SkipTest("template/ predates #686 (work asked for aloud goes to the cycle at work): merge it first")

NAME = "20270101-100000-000000-aaaaaaaa-from-self.md"
TASK = ("From: me\nTo: me\nKind: queued from conversation\nConversation: api-t1 — answer in it\nAsked: aloud\n"
        "Date: 2027-01-01 10:00\n\nFind which battery fits the lamp.\n\nWhy: asked aloud\n")
INTENT = ("declare_intent", {"goal": "Tidy the reading list", "success_criterion": "Three links dropped",
                             "confidence": 60, "origin": "self"})


def finish(**more):
    return ("finish_cycle", {"what_happened": "Done.", "criterion_met": "yes", "learned": "-", "delivered_via": "none", **more})


class CycleTakesItTest(InstanceFixture, unittest.TestCase):
    def cycle(self, replies, at: dict[int, callable], left: float | None = None):
        """One live cycle; `at[n]()` happens while the model writes its n-th answer."""
        sent = []

        def broker(name, **args):
            sent.append((name, args))
            nth = sum(n == "send_message" for n, _ in sent)      # two messages are two files, as they are
            return (f"delivered to the operator (note) as part of the thread «Lamp»; message_file m{nth}.md; "
                    "thread_ids web-lamp api-t1") if name == "send_message" else "ok"
        self.fake_broker(broker)
        fake, client = self.model([r if isinstance(r, dict) else {"tool_calls": r} for r in replies])
        fake.on_request = lambda body: at.get(len(fake.requests), lambda: None)()
        with mock.patch.object(agent, "time_left", return_value=left):
            live.run(self.cfg, self.state, client)
        return fake.requests, sent, self.state.last_episode()

    def leave(self, **note) -> None:
        folder = self.root / ".tmp"
        folder.mkdir(exist_ok=True)
        with (folder / f"notes-{os.getpid()}.jsonl").open("a") as f:
            f.write(json.dumps({"talk_id": "api-t1", **note}) + "\n")

    def ask(self) -> None:
        (self.root / "inbox" / NAME).write_text(TASK)
        self.leave(kind="asked", file=NAME)

    def test_a_cycle_at_work_does_it_now_and_answers_before_it_ends(self):
        said = lambda: self.leave(kind="said", asked="And the weather?", answered="Sunny.")   # noqa: E731
        bodies, sent, episode = self.cycle(
            [[INTENT], [("send_message", {"to": "operator", "conversation": "api-t1", "text": "The AA one."})], [finish()]],
            {1: self.ask, 2: said})
        told = json.dumps(bodies[1]["messages"], ensure_ascii=False)
        for part in ("Find which battery fits the lamp.", f"inbox/{NAME}", "before I go on with my own goal"):
            self.assertIn(part, told)
        self.assertNotIn("Find which battery", json.dumps(bodies[0]["messages"]))
        # What was said afterwards is answered already; the work is not, and the cycle must not take it for that.
        self.assertIn(f"is still to do: {NAME}", json.dumps(bodies[2]["messages"]))
        self.assertEqual([name for name, _ in sent if name == "send_message"], ["send_message"])
        self.assertEqual(episode["queued_closed"], [{"file": NAME, "outcome": "answered", "how": "send_message: m1.md"}])
        self.assertEqual(episode["intent"]["goal"], "Tidy the reading list")
        self.assertFalse((self.root / "inbox" / NAME).exists(), "done, and the next cycle would do it again")

    def test_one_the_cycle_did_not_get_to_stays_for_the_next(self):
        _, _, episode = self.cycle([[INTENT], [finish()]], {1: self.ask})
        self.assertEqual(episode["inbox_left"], [NAME])
        self.assertIn("Left: 1", (self.root / "inbox" / NAME).read_text())

    def test_a_cycle_about_to_end_leaves_it_whole_to_the_next(self):
        bodies, _, episode = self.cycle([[INTENT], [finish()]], {1: self.ask}, left=agent.WRAP_UP_RESERVE_S + live.TAKE_S - 1)
        self.assertNotIn("Find which battery", json.dumps(bodies[1]["messages"]))
        self.assertNotIn("inbox_left", episode)
        self.assertEqual((self.root / "inbox" / NAME).read_text(), TASK)

    def test_withdrawn_work_is_left_and_not_done_by_a_later_cycle(self):
        def withdraw():
            live.archive_inbox(self.state, [NAME])
            self.leave(kind="withdrawn", file=NAME, text="I found it")
        bodies, _, episode = self.cycle([[INTENT], [("list_files", {"path": "inbox"})], [finish()]],
                                        {1: self.ask, 2: withdraw})
        self.assertIn(f"withdrew the work in inbox/{NAME}", json.dumps(bodies[2]["messages"]))
        self.assertNotIn("inbox_left", episode)
        self.assertEqual(list((self.root / "inbox").glob("*.md")), [])

    def test_naming_withdrawn_work_at_the_end_does_not_keep_the_rest_open(self):
        """Seen live: finish_cycle was refused for the withdrawn file, and the work done beside it stayed queued."""
        other = NAME.replace("aaaaaaaa", "bbbbbbbb")

        def both():
            self.ask()
            (self.root / "inbox" / other).write_text(TASK)
            self.leave(kind="asked", file=other)

        def withdraw():
            live.archive_inbox(self.state, [NAME])
            self.leave(kind="withdrawn", file=NAME, text="no")
        rows = [{"file": n, "outcome": "answered", "how": "sent"} for n in (NAME, other)]
        _, _, episode = self.cycle([[INTENT], [("list_files", {"path": "inbox"})], [finish(queued=rows)]],
                                   {1: both, 2: withdraw})
        self.assertEqual([row["file"] for row in episode["queued_closed"]], [other])
        self.assertEqual(list((self.root / "inbox").glob("*.md")), [])

    def test_a_message_sent_before_it_was_asked_does_not_close_it(self):
        """Review of #686: counted at the end, an earlier message into the conversation closed work nobody had done."""
        early = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "Your list is tidy."})
        _, _, episode = self.cycle([[INTENT], [early], [("list_files", {"path": "inbox"})], [finish()]], {3: self.ask})
        self.assertEqual((episode["queued_closed"], episode["inbox_left"]), ([], [NAME]))
        self.assertTrue((self.root / "inbox" / NAME).exists(), "lost: no cycle would ever do it")
        self.assertEqual(episode["inbox_handed"], [NAME])

    def test_the_next_piece_of_the_same_conversation_does_not_reopen_the_one_answered(self):
        """Review of #686: the piece about to be taken made the earlier answer ambiguous, and it was never counted."""
        other = NAME.replace("aaaaaaaa", "bbbbbbbb")

        def more():
            (self.root / "inbox" / other).write_text(TASK)
            self.leave(kind="asked", file=other)
        answer = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "The AA one."})
        _, _, episode = self.cycle([[INTENT], [answer], [("list_files", {"path": "inbox"})], [finish()]],
                                   {1: self.ask, 3: more})
        self.assertEqual([row["file"] for row in episode["queued_closed"]], [NAME])
        self.assertEqual(episode["inbox_left"], [other])

    def test_an_answer_written_before_it_was_withdrawn_or_corrected_is_not_sent(self):
        answer = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "The AA one."})
        for action, words in (("stop", "withdrew the work"), ("tell", "the desk lamp")):
            with self.subTest(action=action):
                def change():
                    background.control(self.root, "t1", {"action": action, "text": "the desk lamp", "task": NAME})
                with mock.patch.object(background, "leave", lambda root, kind, talk_id, **more:
                                       self.leave(kind=kind, **more)), \
                        mock.patch.object(background, "in_hand", return_value=[NAME]):
                    bodies, sent, episode = self.cycle([[INTENT], [answer], [finish()]], {1: self.ask, 2: change})
                self.assertEqual([n for n, _ in sent if n == "send_message"], [])
                self.assertIn(words, json.dumps(bodies[2]["messages"]))
                self.assertEqual((self.root / "inbox" / NAME).exists(), action == "tell")
                (self.root / "inbox" / NAME).unlink(missing_ok=True)
                (self.root / ".tmp" / f"notes-{os.getpid()}.jsonl").unlink()

    OTHER = NAME.replace("aaaaaaaa", "bbbbbbbb")
    ANSWER = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "The AA one."})
    LOOK, LOOK_AGAIN = (("list_files", {"path": p}) for p in ("inbox", "notes"))

    def ask_other(self) -> None:
        (self.root / "inbox" / self.OTHER).write_text(TASK.replace("battery", "bulb"))
        self.leave(kind="asked", file=self.OTHER)

    def change(self, action: str) -> None:
        """A reply corrects or withdraws NAME, for a cycle that has it in hand."""
        with mock.patch.object(background, "leave", lambda root, kind, talk_id, **more: self.leave(kind=kind, **more) or True), \
                mock.patch.object(background, "in_hand", return_value=[NAME, self.OTHER]):
            background.control(self.root, "t1", {"action": action, "text": "the desk lamp", "task": NAME})

    def outcome(self, episode: dict) -> tuple[list[str], list[str], list[str]]:
        """(closed, left, still in the inbox)"""
        return ([row["file"] for row in episode["queued_closed"]], episode["inbox_left"],
                sorted(p.name for p in (self.root / "inbox").glob("*.md")))

    def test_corrected_after_its_answer_it_is_open_again_though_the_cycle_read_it(self):
        """Release review of #686: the earlier answer closed it at the end, and the correction was lost."""
        for start in ("asked", "waiting"):
            with self.subTest(start=start):
                if start == "waiting":
                    (self.root / "inbox" / NAME).write_text(TASK)
                bodies, _, episode = self.cycle([[INTENT], [self.ANSWER], [self.LOOK], [self.LOOK_AGAIN], [finish()]],
                                                {**({1: self.ask} if start == "asked" else {}), 3: lambda: self.change("tell")})
                self.assertEqual(self.outcome(episode), ([], [NAME], [NAME]))
                told = bodies[3]["messages"][-1]["content"]
                self.assertIn("the desk lamp", told)
                self.assertNotIn("do not answer them again", told)
                text = (self.root / "inbox" / NAME).read_text()
                self.assertIn("Correction, which comes before", text)
                self.assertNotIn("Conversation-Written", text, "the next cycle would take it for answered")
                (self.root / "inbox" / NAME).unlink()
                (self.root / ".tmp" / f"notes-{os.getpid()}.jsonl").unlink()

    def test_answered_again_after_the_correction_it_is_done(self):
        again = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "For the desk lamp, AAA."})
        _, _, episode = self.cycle([[INTENT], [self.ANSWER], [self.LOOK], [again], [finish()]],
                                   {1: self.ask, 3: lambda: self.change("tell")})
        self.assertEqual(self.outcome(episode), ([NAME], [], []))

    def test_corrected_after_its_answer_it_stays_when_the_model_then_fails(self):
        cut = {"content": "x", "finish_reason": "length"}
        with self.assertRaises(Truncated):
            self.cycle([[INTENT], [self.ANSWER], [self.LOOK], cut, cut], {1: self.ask, 3: lambda: self.change("tell")})
        self.assertTrue((self.root / "inbox" / NAME).exists(), "the correction was lost")

    def test_withdrawing_one_of_two_does_not_close_the_other_with_an_earlier_message(self):
        def both():
            self.ask()
            self.ask_other()
        _, _, episode = self.cycle([[INTENT], [self.ANSWER], [self.LOOK], [self.LOOK_AGAIN], [finish()]],
                                   {1: both, 3: lambda: self.change("stop")})
        self.assertEqual(self.outcome(episode), ([], [self.OTHER], [self.OTHER]))

    def test_more_about_the_piece_answered_does_not_close_the_next(self):
        more = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "Two per pack."})
        _, _, episode = self.cycle([[INTENT], [self.ANSWER], [self.LOOK], [more], [finish()]], {1: self.ask, 3: self.ask_other})
        self.assertEqual(self.outcome(episode), ([NAME], [self.OTHER], [self.OTHER]))

    def test_one_that_comes_too_late_does_not_reopen_the_one_answered(self):
        self.cfg.MAX_STEPS_LIVE = live.TAKE_STEPS + 2
        _, _, episode = self.cycle([[INTENT], [self.ANSWER], [self.LOOK], [self.LOOK_AGAIN], [finish()]],
                                   {1: self.ask, 4: self.ask_other})
        self.assertEqual(self.outcome(episode), ([NAME], [], [self.OTHER]))
        self.assertEqual(episode["inbox_handed"], [NAME])

    def test_corrected_as_the_cycle_ends_it_stays_for_the_next(self):
        """A correction nobody has read: what was sent answered the work as it was before."""
        answer = ("send_message", {"to": "operator", "conversation": "api-t1", "text": "The AA one."})
        with mock.patch.object(background.Notes, "corrected", return_value={NAME}):
            _, _, episode = self.cycle([[INTENT], [answer], [finish()]], {1: self.ask})
        self.assertEqual((episode["queued_closed"], episode["inbox_left"]), ([], [NAME]))
        self.assertTrue((self.root / "inbox" / NAME).exists())

    def test_work_withdrawn_while_its_headers_are_written_does_not_come_back(self):
        """The cycle had read the file and wrote it again after the reply had archived it."""
        (self.root / "inbox" / NAME).write_text(TASK)
        order, real = [], live._atomic_write

        def write(path, text):
            stop = threading.Thread(target=lambda: order.append(background.control(
                self.root, "t1", {"action": "stop", "text": "no", "task": NAME})))
            stop.start()
            stop.join(0.3)
            order.append("written")
            real(path, text)
            self.addCleanup(stop.join)
            self.stopping = stop
        with mock.patch.object(live, "_atomic_write", write):
            live.leave_queued(self.state, NAME, "")
        self.stopping.join(5)
        self.assertEqual(order[0], "written", "the withdrawal did not wait for the write")
        self.assertFalse((self.root / "inbox" / NAME).exists(), "withdrawn work was there again")

    def test_a_cycle_out_of_steps_leaves_it_to_the_next(self):
        self.cfg.MAX_STEPS_LIVE = live.TAKE_STEPS
        bodies, _, episode = self.cycle([[INTENT], [finish()]], {1: self.ask})
        self.assertNotIn("Find which battery", json.dumps(bodies[1]["messages"]))
        self.assertNotIn("inbox_handed", episode)

    def test_withdrawn_before_the_cycle_took_it_is_never_begun(self):
        def both():
            self.ask()
            live.archive_inbox(self.state, [NAME])
            self.leave(kind="withdrawn", file=NAME, text="no")
        bodies, _, _ = self.cycle([[INTENT], [finish()]], {1: both})
        self.assertNotIn(NAME, json.dumps(bodies[1]["messages"]))


class ReplySideTest(BackgroundCase):
    def answer(self, voice: bool, works_beside: bool = False) -> tuple[str, str]:
        """(what the reply's queue call returned, the queued file's name)"""
        cfg = config.load(self.root, environ={"LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "fake"})
        fake = FakeLLM([{"tool_calls": [("queue_for_next_cycle", {"task": "Find the battery", "why": "asked"})]},
                        {"content": "I am on it."}])
        self.addCleanup(fake.close)
        with mock.patch.dict(os.environ, {"SHAFT_ROOT": str(self.root)}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            talk.answer(cfg, State(self.root), Client(fake.url, "m", "", 30, self.root / "u.jsonl"),
                        {"messages": [{"role": "user", "content": "Which battery?"}], "talk_id": "api-t1",
                         "voice": voice, "works_beside": works_beside}, {})
        (path,) = (self.root / "inbox").glob("*-from-self.md")
        return fake.requests[1]["messages"][-1]["content"], path.name

    def notes(self, pid: int) -> list[dict]:
        path = self.root / ".tmp" / f"notes-{pid}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_asked_aloud_it_goes_to_the_cycle_at_work(self):
        pid = self.cycle(goal="Tidy")
        said, name = self.answer(voice=True)
        self.assertIn("takes it at its next step", said)
        self.assertEqual(self.notes(pid)[0], {"kind": "asked", "talk_id": "api-t1", "file": name})
        text = (self.root / "inbox" / name).read_text()
        self.assertIn("\nAsked: aloud\n", text)
        self.assertIn("Handle this as soon as you read it and answer", text)

    def test_with_no_cycle_it_says_whether_one_starts_now(self):
        for beside, expected in ((True, "starts on it as soon as this reply is over"), (False, "for my next cycle")):
            with self.subTest(beside=beside):
                said, name = self.answer(voice=True, works_beside=beside)
                self.assertIn(expected, said)
                (self.root / "inbox" / name).unlink()

    def test_a_typed_request_is_left_for_the_next_cycle(self):
        pid = self.cycle(goal="Tidy")
        said, name = self.answer(voice=False)
        self.assertIn("for my next cycle", said)
        self.assertNotIn("asked", [n["kind"] for n in self.notes(pid)])
        text = (self.root / "inbox" / name).read_text()
        self.assertNotIn("Asked:", text)
        self.assertIn("Handle this in your next live cycle and answer", text)

    def test_one_piece_of_work_is_corrected_or_withdrawn_and_the_cycle_goes_on(self):
        for begun in (False, True):
            with self.subTest(begun=begun):
                path = self.root / "inbox" / NAME
                path.write_text(TASK)
                pid = self.cycle(goal="Tidy", inbox=[NAME] if begun else [])
                status = background.control(self.root, "t1", {"action": "status"})
                self.assertEqual("Find which battery" in status, not begun)
                background.control(self.root, "t1", {"action": "tell", "text": "The desk lamp", "task": f"inbox/{NAME}"})
                self.assertIn("Correction, which comes before what is below: The desk lamp\n\nFind which", path.read_text())
                self.assertTrue(live.is_queued(NAME, path.read_text()))
                background.control(self.root, "t1", {"action": "stop", "text": "Not needed", "task": NAME})
                self.assertFalse(path.exists())
                self.assertEqual([n["kind"] for n in self.notes(pid)], ["tell", "withdrawn"] if begun else [])
                again = background.control(self.root, "t1", {"action": "stop", "text": "Not needed", "task": NAME})
                self.assertTrue(again.startswith("ERROR"), again)

    def test_a_cycle_that_could_not_be_told_is_said_so(self):
        (self.root / "inbox" / NAME).write_text(TASK)
        self.cycle(goal="Tidy", inbox=[NAME])
        with mock.patch.object(background, "leave", return_value=False):
            said = background.control(self.root, "t1", {"action": "tell", "text": "The desk lamp", "task": NAME})
        self.assertIn("could not be told", said)

    def test_only_queued_work_can_be_withdrawn(self):
        other = self.root / "inbox" / "20270101-from-operator.md"
        other.write_text("From: operator\n\nHello\n")
        (self.root / "notes" / NAME).write_text(TASK)
        for task in (other.name, f"../notes/{NAME}"):
            self.assertTrue(background.control(self.root, "t1", {"action": "stop", "text": "x", "task": task}).startswith("ERROR"))
        self.assertTrue(other.exists() and (self.root / "notes" / NAME).exists())


if __name__ == "__main__":
    unittest.main()

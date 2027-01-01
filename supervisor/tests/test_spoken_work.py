"""Work queued while answering aloud can wake a cycle as soon as the reply lets go."""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import alongside, api, autonomy, core, jobs, runner, spoken_work
from supervisor.tests import test_api as base

NAME, TALK = "kiln", "api-example"
TURN = datetime(2026, 12, 31, 12)
AFTER = TURN + timedelta(microseconds=1)


class SpokenWorkTest(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup, self.root = project / "state", project / NAME
        self.sup.mkdir()
        self.inbox = self.root / "inbox"
        self.inbox.mkdir(parents=True)
        (self.root / "shaft").mkdir()
        (self.root / ".git").touch()
        for module in (api, autonomy, core, jobs, runner):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(core, "INSTANCES", project))
        self.enterContext(mock.patch.object(autonomy, "STATE", self.sup / "schedule.json"))
        self.enterContext(mock.patch.object(alongside, "ON", True))
        self.config = self.root / "config.env"
        self.config.write_text("LLM_BASE_URL=broker\nWAKE_INTERVAL_MINUTES=120\n")

    def queue(self, stamp=AFTER, talk=TALK, token="abcd1234", kind="queued from conversation"):
        path = self.inbox / f"{stamp:%Y%m%d-%H%M%S-%f}-{token}-from-self.md"
        path.write_text(f"From: {NAME}\nKind: {kind}\nConversation: {talk} — answer in it\n\nCheck the report.\n")
        return path

    def turn(self, voice=True, exit_code=0, cowork=False):
        """Real handler and reply registration, with the agent replaced by one that writes its queue file."""
        handler = api.Handler.__new__(api.Handler)
        handler.headers, handler.wfile = {}, io.BytesIO()
        handler.conversations = mock.Mock(talks={TALK: {}}, lock=threading.Lock())
        handler.conversations._key.return_value = handler.conversations.talk_id.return_value = TALK
        handler.live, handler.holds = mock.Mock(), mock.Mock()
        handler.reply_queue = api.ReplyQueue()
        handler.send_response, handler.send_header, handler.end_headers = mock.Mock(), mock.Mock(), mock.Mock()
        threads, requests, at_scan = [], [], []

        def thread(**kw):
            t = threading.Thread(**kw)
            threads.append(t)
            return t

        def run(name, kind, args, *, driver, **kw):
            with runner.run_lock(name, wait=False, kind=kind):
                self.queue()
                proc = base.FakeProc()
                if exit_code:
                    proc.stdout = io.StringIO("")
                    proc.stderr = io.StringIO("terminated")
                driver(proc)
                requests.append(json.loads(proc.stdin.kept))
                return exit_code

        def scan(*args):
            at_scan.append((runner.replying(NAME), runner.busy_with(NAME), handler.wfile.getvalue(), args))
            return scan_files(*args)

        scan_files = spoken_work.files
        with mock.patch.object(api, "threading", mock.Mock(wraps=threading, Thread=thread)), \
                mock.patch.object(api, "datetime", wraps=datetime) as clock, \
                mock.patch.object(api.Handler, "voice", None), mock.patch.object(api, "run_agent", run), \
                mock.patch.object(spoken_work, "files", scan):
            clock.now.return_value = TURN
            handler._chat(NAME, [{"role": "user", "content": "Check the report."}], True, "test",
                          voice=voice, cowork=cowork)
            for t in threads:
                t.join(5)
                self.assertFalse(t.is_alive())
        request, = requests
        return request, handler.wfile.getvalue(), at_scan

    def test_voice_turn_asks_now_after_reply_and_lock_are_released(self):
        self.queue(TURN - timedelta(microseconds=1))
        first = self.queue(TURN)
        request, stream, scans = self.turn(cowork=True)
        self.assertIs(request["works_beside"], True)
        self.assertEqual(scans, [([], None, stream, (self.root, TALK, TURN))])
        self.assertTrue(stream.endswith(b"data: [DONE]\n\n"))
        req = jobs.pending_wakes()[NAME]
        self.assertIs(req["now"], True)
        self.assertEqual(req["by"], [f"spoken work {first.name}",
                                     "spoken work 20261231-120000-000001-abcd1234-from-self.md"])

    def test_stopped_voice_turn_still_asks_now(self):
        _, stream, _ = self.turn(exit_code=-15)
        self.assertIn(b'"kind": "interrupted"', stream)
        self.assertIs(jobs.pending_wakes()[NAME]["now"], True)

    def test_typed_turn_leaves_its_work_for_the_next_cycle(self):
        request, _, scans = self.turn(voice=False)
        self.assertNotIn("works_beside", request)
        self.assertEqual(scans, [])
        self.assertEqual(jobs.pending_wakes(), {})

    def test_paused_instance_neither_promises_nor_requests_a_wake(self):
        (self.sup / f"paused-{NAME}").touch()
        request, _, _ = self.turn()
        self.assertNotIn("works_beside", request)
        self.assertEqual(jobs.pending_wakes(), {})

    def test_interval_zero_neither_promises_nor_requests_a_wake(self):
        self.config.write_text("LLM_BASE_URL=broker\nWAKE_INTERVAL_MINUTES=0\n")
        request, _, _ = self.turn()
        self.assertNotIn("works_beside", request)
        self.assertEqual(jobs.pending_wakes(), {})

    def test_no_promise_when_cycles_cannot_run_beside_or_interval_raises(self):
        with mock.patch.object(alongside, "allowed", return_value=False):
            request, _, _ = self.turn()
        self.assertNotIn("works_beside", request)
        with mock.patch.object(autonomy, "wake_interval", side_effect=OSError("unreadable")):
            request, stream, _ = self.turn()
        self.assertNotIn("works_beside", request)
        self.assertTrue(stream.endswith(b"data: [DONE]\n\n"))
        self.assertIn("could not ask a wake for spoken work", (self.sup / "supervisor.log").read_text())

    def test_files_require_this_conversation_its_kind_and_a_stamp_from_this_turn(self):
        keep = self.queue(TURN)
        self.queue(TURN - timedelta(microseconds=1))
        self.queue(talk=TALK + "-other", token="abcd1235")
        wrong_kind = self.queue(kind="job", token="abcd1236")
        with wrong_kind.open("a") as f:
            f.write("Kind: queued from conversation\n")
        self.assertEqual(spoken_work.files(self.root, TALK, TURN), [keep.name])

    def test_files_do_not_follow_links(self):
        original = self.queue()
        target = original.rename(self.root / "outside.md")
        original.symlink_to(target)
        self.assertEqual(spoken_work.files(self.root, TALK, TURN), [])
        original.unlink()
        target.rename(original)
        self.inbox.rename(self.root / "other-inbox")
        self.inbox.symlink_to(self.root / "other-inbox")
        self.assertEqual(spoken_work.files(self.root, TALK, TURN), [])

    def test_now_clears_not_before_and_stays_set_after_a_paced_request(self):
        later = TURN + timedelta(hours=1)
        jobs.request_wake(NAME, "message from example", later)
        self.assertIn("not_before", jobs.pending_wakes()[NAME])
        jobs.request_wake(NAME, "spoken work something.md", later, now=True)
        jobs.request_wake(NAME, "message from another", later)
        req = jobs.pending_wakes()[NAME]
        self.assertIs(req["now"], True)
        self.assertNotIn("not_before", req)

    def tick(self, children=None):
        start = mock.Mock()
        jobs.tick({} if children is None else children, TURN, start, [NAME], autonomy._awake_for_cycle)
        return start

    def test_running_cycle_can_close_the_file_before_the_pending_wake_starts(self):
        queued = self.queue()
        spoken_work.asked(NAME, TALK, TURN)
        start = self.tick({f"wake {NAME}": (mock.Mock(), 0)})
        start.assert_not_called()
        self.assertIn(NAME, jobs.pending_wakes())
        queued.unlink()
        self.tick().assert_not_called()
        self.assertEqual(jobs.pending_wakes(), {})
        self.assertIn("dropped — already done by the cycle that was running",
                      (self.sup / "supervisor.log").read_text())

    def test_a_request_added_while_an_older_one_is_dropped_is_kept(self):
        """Both reasons for dropping a wake: a cycle began after it, or its work is done."""
        for began_after in (True, False):
            with self.subTest(began_after=began_after):
                jobs.take_wake(NAME)
                jobs.request_wake(NAME, spoken_work.WHY + "20261231-120000-000001-abcd1234-from-self.md", now=True)
                stamp = (datetime.now() + timedelta(seconds=5)).isoformat(timespec="seconds") if began_after else ""
                real, started = jobs.take_wake, []

                def late(name, **kw):
                    with mock.patch.object(jobs, "take_wake", real):
                        jobs.request_wake(NAME, "another", now=True)
                    return real(name, **kw)
                with mock.patch.object(jobs, "take_wake", late), mock.patch.object(
                        autonomy, "_state", return_value={"cycles": {NAME: stamp}}):
                    jobs.tick({}, datetime.now(), started.append, [NAME], lambda n: None)
                self.assertEqual(started, [])
                self.assertIn("another", jobs.pending_wakes()[NAME]["by"])

    def test_a_wake_skipped_as_busy_asks_again_only_while_the_work_waits(self):
        path = self.queue()
        with mock.patch.object(autonomy, "run_agent", side_effect=autonomy.Busy("busy")), \
                mock.patch.object(autonomy, "_awake", return_value="a battery"):
            autonomy.wake(NAME)
            self.assertNotIn(NAME, jobs.pending_wakes(), "typed work keeps to the timed wakes")
            path.write_text(path.read_text().replace("\n\n", "\nAsked: aloud\n\n", 1))
            autonomy.wake(NAME)
        self.assertEqual(jobs.pending_wakes()[NAME]["by"], [spoken_work.WHY + path.name])

    def test_work_still_in_inbox_starts_one_cycle(self):
        closed = self.queue(TURN)
        self.queue()
        spoken_work.asked(NAME, TALK, TURN)
        closed.unlink()
        children = {}
        self.tick(children).assert_called_once_with(["wake", NAME])
        self.assertIn(f"wake {NAME}", children)
        self.assertEqual(jobs.pending_wakes(), {})

    def test_mixed_reasons_start_even_after_the_file_is_closed(self):
        queued = self.queue()
        spoken_work.asked(NAME, TALK, TURN)
        jobs.request_wake(NAME, "message from example")
        queued.unlink()
        self.tick().assert_called_once_with(["wake", NAME])

    def test_an_unreadable_inbox_starts_the_wake(self):
        self.queue()
        spoken_work.asked(NAME, TALK, TURN)
        with mock.patch.object(spoken_work.os, "listdir", side_effect=PermissionError("unreadable")):
            self.tick().assert_called_once_with(["wake", NAME])

    def rest(self, children=None, last=float("-inf"), after_sleep=None):
        now = 0

        def sleep(seconds):
            nonlocal now
            now += seconds
            if after_sleep:
                after_sleep(now)

        clock = mock.Mock(monotonic=lambda: now, sleep=sleep)
        with mock.patch.object(autonomy, "time", clock):
            early = autonomy._rest(10, children or {}, last)
        return now, early

    def test_rest_picks_up_new_work_within_one_second_even_with_an_ended_child(self):
        def ask(now):
            if now == 1:
                jobs.request_wake(NAME, "spoken work something.md", now=True)

        child = mock.Mock(**{"poll.return_value": 0})
        self.assertEqual(self.rest({f"wake {NAME}": (child, 0)}, after_sleep=ask), (1, 1))

    def test_rest_waits_while_a_reply_is_written_and_wakes_between_turns(self):
        jobs.request_wake(NAME, "spoken work something.md", now=True)
        with runner.Reply(NAME, alongside.TALKING):
            with runner.Reply(NAME, "api"):
                self.assertEqual(self.rest(), (10, float("-inf")))
            self.assertEqual(self.rest(), (1, 1))

    def test_rest_does_not_wake_for_ordinary_requests_or_held_instances(self):
        jobs.request_wake(NAME, "message from example")
        self.assertEqual(self.rest(), (10, float("-inf")))
        jobs.request_wake(NAME, "spoken work something.md", now=True)
        for flag in (self.sup / "paused", self.sup / f"paused-{NAME}"):
            with self.subTest(flag=flag.name):
                flag.touch()
                self.assertEqual(self.rest(), (10, float("-inf")))
                flag.unlink()
        child = mock.Mock(**{"poll.return_value": None})
        for key in (f"update {NAME}", f"wake {NAME}"):
            with self.subTest(key=key):
                self.assertEqual(self.rest({key: (child, 0)}), (10, float("-inf")))

    def test_rest_limits_early_returns_and_survives_a_check_error(self):
        jobs.request_wake(NAME, "spoken work something.md", now=True)
        self.assertEqual(self.rest(last=0), (5, 5))
        pending = jobs.pending_wakes()
        with mock.patch.object(jobs, "pending_wakes", side_effect=[OSError("try again"), pending]):
            self.assertEqual(self.rest(), (2, 2))

"""Living waits (waits.py): the right event resumes the work once, a deadline says only what is known, and nothing is
lost between the event and the instance."""
from __future__ import annotations

import unittest
from datetime import timedelta
from unittest import mock

from supervisor import battery, core, jobs, messages, urgent_alerts, waits, watch
from supervisor.tests import test_idle_exit as ledgers
from supervisor.tests.test_watch import ME, SECRETS, T0, TAG, WatchCase, message

ALICE = "Alice Example <alice@example.com>"


class WaitCase(WatchCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(messages, "SUP_DIR", self.sup))
        self.config(WATCH_MAIL="inbox")
        self.run_pass(0)

    def at(self, minutes: float):
        return (T0 + timedelta(minutes=minutes)).astimezone()

    def wait(self, minutes: float = 0, **fields) -> dict:
        given = {"what": "Alice's answer about the lease", "note": "Draft ready; next step: fill in the date.",
                 "until": self.at(600).isoformat(), "source": "mail", "handle": "work/aaa111", **fields}
        return waits.record("wisp", now=self.at(minutes), **given)

    def sweep(self, minutes: float, cycle: float | None = None) -> None:
        cycles = {} if cycle is None else {"wisp": (T0 + timedelta(minutes=cycle)).isoformat(timespec="seconds")}
        waits.sweep(self.at(minutes), ["wisp"], cycles)

    def state(self, wid: str = "wait-1") -> str:
        return next(w["state"] for w in waits.rows("wisp") if w["id"] == wid)


class EventTest(WaitCase):
    def test_the_answer_brings_back_the_note_and_wakes_once(self):
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        self.run_pass(1)
        [msg] = self.inbox()                              # the ordinary watch message does not repeat it
        for part in ("From: supervisor (waits)", "Kind: wait", "Alice's answer about the lease",
                     "next step: fill in the date", "work/aaa111 · from Alice Example", "mail_read("):
            self.assertIn(part, msg)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 met"])   # even with WATCH_MAIL=inbox
        self.assertEqual(self.state(), "met")
        self.g.add("m2", "aaa111", [TAG], ALICE, "Re: Lease")          # a second answer is ordinary mail
        self.run_pass(2)
        self.assertEqual(sum("supervisor (waits)" in m for m in self.inbox()), 1)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 met"])

    def test_what_the_operator_writes_or_another_thread_is_not_the_answer(self):
        self.wait()
        self.g.add("m1", "aaa111", [TAG, "SENT"], f"Operator <{ME}>", "Re: Lease")
        self.g.add("m2", "bbb222", [TAG], ALICE, "Something else")
        self.run_pass(1)
        self.assertEqual(self.state(), "open")
        self.assertEqual(self.wakes(), {})

    def test_a_person_alone_matches_any_thread_and_only_them(self):
        self.wait(handle="", person="alice@example.com")
        self.g.add("m1", "bbb222", [TAG], "alice@example.com <mallory@example.net>", "Hello")   # a name is no address
        self.run_pass(1)
        self.assertEqual(self.state(), "open")
        self.g.add("m2", "ccc333", [TAG], ALICE, "Hello")
        self.run_pass(2)
        self.assertEqual(self.state(), "met")

    def test_who_wrote_it(self):
        for person, who, expected in (("alice example", ALICE, True), ("alice", "Alicent <a@example.com>", False),
                                      ("@example.com", ALICE, True), ("@example.com", "x@notexample.com", False),
                                      ("Alice <alice@example.com>", "alice@example.com", True), ("Bob", "Bob", True)):
            with self.subTest(person=person, who=who):
                self.assertEqual(waits.wrote(person, who), expected)

    def test_a_reply_without_the_label_of_its_thread_is_found(self):
        """Gmail gives a reply no label: on an account watched by label the history never names it."""
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG, "SENT"], f"Operator <{ME}>", "Lease")]
        self.wait()
        self.run_pass(1)
        self.assertEqual(self.state(), "open")
        late = message("m1", "aaa111", ["INBOX"], ALICE, "Re: Lease")
        late["internalDate"] = str(int(self.at(1.5).timestamp() * 1000))
        self.g.threads["aaa111"].append(late)
        self.run_pass(2)
        self.assertEqual(self.state(), "met")

    def test_a_failure_of_the_waits_costs_no_ordinary_message(self):
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        with mock.patch.object(waits, "take", side_effect=RuntimeError("broken store")):
            self.run_pass(1)
        [msg] = self.inbox()
        self.assertIn("supervisor (mail watch)", msg)
        self.assertIn("broken store", self.logged())

    def test_switched_off_by_the_operator_it_takes_nothing(self):
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        with mock.patch.object(core, "tool_access", return_value=({"wait_for"}, {})):
            self.run_pass(1)
            self.sweep(700)
        self.assertEqual(self.state(), "open")


class DeadlineTest(WaitCase):
    def test_nothing_came(self):
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG, "SENT"], f"Operator <{ME}>", "Lease")]
        self.wait()
        self.sweep(599)
        self.assertEqual(self.state(), "open")
        self.run_pass(601)
        self.sweep(601)
        [msg] = self.inbox()
        self.assertIn("Nothing you were waiting for had arrived by", msg)
        self.assertIn("never chase anyone yourself", msg)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 expired"])

    def test_a_mailbox_that_could_not_be_read_is_never_silence(self):
        self.wait()
        self.run_pass(300)
        self.g.fail["gmail:history"] = 500
        self.run_pass(601)
        self.sweep(601)
        self.assertEqual(self.state(), "open")            # a last chance to read it first
        self.sweep(612)
        [msg] = self.inbox()
        self.assertIn("could not check whether it arrived", msg)
        self.assertIn("work/AssistantAccess was not read up to then", msg)
        self.assertNotIn("had arrived by", msg)

    def test_a_hole_in_the_watch_is_told(self):
        self.wait()
        self.g.oldest = self.g.hid + 5                    # Gmail forgot the history: the watch starts over
        self.g.hid += 10
        self.run_pass(300)
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("was watched only from", self.inbox()[0])

    def test_a_conversation_under_no_watched_label_is_told(self):
        self.g.threads["bbb222"] = [message("m0", "bbb222", ["INBOX"], ALICE, "Hidden")]
        self.wait(handle="work/bbb222")
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("under none of the labels", self.inbox()[0])

    def test_an_answer_that_came_during_a_pause_wins_over_the_deadline(self):
        """After the pause the deadline is long past, but the mailbox is read again before anything is said."""
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        self.sweep(900)
        self.assertEqual(self.state(), "open")
        self.run_pass(901)
        self.assertEqual(self.state(), "met")

    def test_a_grant_or_a_watch_taken_away_ends_it_and_says_so(self):
        self.wait()
        self.config(WATCH_MAIL="off")
        self.sweep(1)
        self.assertEqual(self.state(), "lost")
        self.assertIn("WATCH_MAIL is off", self.inbox()[0])


class DeliveryTest(WaitCase):
    def met(self) -> None:
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        self.run_pass(1)

    def received(self):
        return waits.rows("wisp")[0]["received_at"]

    def test_a_dropped_wake_is_asked_again_until_a_cycle_has_seen_it(self):
        self.met()
        jobs.take_wake("wisp")                            # dropped: the instance was paused
        self.sweep(5)
        self.assertEqual(self.wakes(), {})
        self.sweep(20)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 met"])
        jobs.take_wake("wisp")
        self.sweep(40, cycle=21)
        self.assertEqual(self.wakes(), {})
        self.assertIsNotNone(self.received())

    def test_closed_by_the_cycle_that_used_it_no_other_starts(self):
        self.met()
        waits.close("wisp", "wait-1", "instance", "done")
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.wakes(), {})
        self.assertEqual(self.state(), "met")             # what became of it stays on record

    def test_another_reason_to_wake_survives_a_close(self):
        self.met()
        jobs.request_wake("wisp", "watch-mail")
        waits.close("wisp", "wait-1", "instance")
        self.assertEqual(self.wakes()["wisp"]["by"], ["watch-mail"])

    def test_a_running_cycle_is_told(self):
        self.met()
        [note] = urgent_alerts.notes("wisp", "2020-01-01T00:00:00")
        self.assertIn('wait_close(id="wait-1")', note["text"])


class RecordTest(WaitCase):
    def refused(self, text: str, **fields) -> None:
        with self.assertRaisesRegex(waits.Refused, text):
            self.wait(**fields)

    def test_what_it_refuses(self):
        self.refused("until is needed", until="soon")
        self.refused("in the future", until=self.at(-5).isoformat())
        self.refused("at most 90 days", until=self.at(60 * 24 * 91).isoformat())
        self.refused("note is needed", note=" ")
        self.refused("handle .* person", handle="")
        self.refused("source is one of", source="fax")
        self.refused("not its thread", handle="work/draft/r-1")
        self.refused("no mail is granted to you on home", handle="home/aaa111")
        self.config(WATCH_MAIL="off")
        self.refused("WATCH_MAIL is off")
        self.assertEqual(waits.rows("wisp"), [])

    def test_one_wait_for_one_thing_and_a_cap(self):
        self.wait()
        self.refused("wait-1 already waits for this")
        with mock.patch.object(waits, "OPEN_MAX", 1):
            self.refused("already 1 open waits", handle="work/bbb222")

    def test_waiting_again_keeps_the_note(self):
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "I will answer tomorrow")
        self.run_pass(1)
        self.refused("until is needed", id="wait-1", until="", what="", note="", source="", handle="")
        again = waits.record("wisp", id="wait-1", until=self.at(900).isoformat(), now=self.at(2))
        self.assertEqual((again["state"], again["times"]), ("open", 2))
        self.assertIn("fill in the date", again["note"])
        self.assertEqual(self.inbox(), [])                # its message is answered
        self.g.add("m2", "aaa111", [TAG], ALICE, "Here it is")
        self.run_pass(3)
        self.assertEqual(self.state(), "met")

    def test_an_answer_told_while_the_run_was_going_is_pointed_out(self):
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        self.run_pass(5)
        row = self.wait(6)
        self.assertEqual(waits.already("wisp", row, self.at(1).isoformat()), "work/aaa111")
        self.assertEqual(waits.already("wisp", row, self.at(6).isoformat()), "")

    def test_an_unreadable_store_is_an_error_not_an_empty_one(self):
        self.wait()
        waits.path("wisp").write_text("{broken")
        with self.assertRaisesRegex(RuntimeError, "could not be read"):
            waits.listing("wisp")
        self.sweep(1)
        self.sweep(2)
        self.assertEqual(self.logged().count("could not be read"), 1)

    def test_what_the_instance_is_shown(self):
        self.assertEqual(waits.summary("wisp"), "")
        self.wait()
        self.assertRegex(waits.summary("wisp"), r"^1 open wait, the next expires .*\nwait-1 \(until .*\): Alice's")


class ToolTest(ledgers.IsolatedCase):
    ARGS = {"what": "An answer", "note": "Then file it", "until": "2099-01-01", "source": "mail", "person": "Alice"}

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(waits, "DAYS_MAX", 100_000))
        self.enterContext(mock.patch.object(watch, "_wait_problem", return_value=""))

    def test_a_conversation_is_kept_with_the_wait(self):
        b = self.box()
        b.run_kind, b.talk_id = "api", "api-example"
        answer = b.call("wait_for", self.ARGS)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(waits.listing("ember")[0]["talk"], "api-example")
        self.assertIn("read_thread(id=\"api-example\")", waits._met(waits.listing("ember")[0], "x"))
        self.assertTrue(b.call("wait_close", {"id": "wait-1"})["ok"])
        self.assertEqual(waits.listing("ember"), [])

    def test_a_replay_answers_alike_and_saves_nothing(self):
        live, replay = self.box().call("wait_for", self.ARGS), self.box(replay=True)
        waits.path("ember").unlink()
        self.assertEqual(replay.call("wait_for", self.ARGS), live)
        self.assertEqual(replay.call("wait_close", {"id": "wait-1"}), {"ok": True, "result": "Closed wait-1."})
        self.assertFalse(waits.path("ember").exists())

    def test_the_tool_lists_name_both(self):
        for tool in ("wait_for", "wait_close"):
            self.assertIn(tool, battery.EXAM_OFF)
            self.assertIn(tool, jobs.OFF_IN_JOBS)


if __name__ == "__main__":
    unittest.main()

"""Living waits (waits.py): the right event resumes the work once, a deadline says only what is known, and nothing is
lost between the event and the instance."""
from __future__ import annotations

import json
import unittest
from datetime import timedelta
from unittest import mock

from supervisor import battery, core, google, jobs, mail, messages, urgent_alerts, waits, watch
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

    def sent_at(self, minutes: float, mid: str) -> dict:
        """Alice's reply in the thread, unlabelled as Gmail leaves it, at a time of the test's clock."""
        return {**message(mid, "aaa111", ["INBOX"], ALICE, "Re: Lease"),
                "internalDate": str(int(self.at(minutes).timestamp() * 1000))}

    def sweep(self, minutes: float, awake: bool = False) -> None:
        waits.sweep(self.at(minutes), ["wisp"], lambda name: awake)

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
                                      ("example", "Bob <bob@example.com>", False), ("alice", "alice@example.com", True),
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
        self.wait(handle="", person="Alice")
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        with mock.patch.object(waits, "take", side_effect=RuntimeError("broken store")):
            self.run_pass(1)
        [msg] = self.inbox()
        self.assertIn("supervisor (mail watch)", msg)
        self.assertIn("broken store", self.logged())
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)                                   # and the deadline does not claim that nothing came
        self.assertIn("could not check", self.inbox()[-1])

    def test_an_awaited_thread_makes_up_for_a_failure(self):
        """The thread is read back to the wait's start on every pass, so the answer still resumes the work."""
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        with mock.patch.object(waits, "take", side_effect=RuntimeError("broken store")):
            self.run_pass(1)
        self.run_pass(2)
        self.assertEqual(self.state(), "met")

    def test_switched_off_by_the_operator_it_takes_nothing(self):
        self.wait(handle="", person="Alice")
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        with mock.patch.object(core, "tool_access", return_value=({"wait_for"}, {})):
            self.run_pass(1)
            self.sweep(700)
            self.assertEqual(self.state(), "open")
        self.run_pass(701)
        self.sweep(701)
        self.sweep(712)
        self.assertIn("switched off for a time", self.inbox()[-1])

    def test_an_answer_from_someone_else_is_not_told_every_minute(self):
        """An unlabelled reply that does not fit the wait is read on every pass: it is never news of the label."""
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease"),
                                    message("m1", "aaa111", ["INBOX"], "Bob <bob@example.com>", "Re: Lease")]
        self.wait(person="alice@example.com")
        self.g.threads["aaa111"][0]["internalDate"] = "1"
        for minute in (1, 2, 3):
            self.run_pass(minute)
        self.assertEqual((self.inbox(), self.wakes(), self.state()), ([], {}, "open"))

    def test_an_awaited_thread_that_fails_costs_the_label_nothing(self):
        self.wait()
        self.g.fail["gmail:threads/aaa111"] = 500
        self.g.add("m1", "bbb222", [TAG], ALICE, "Something else")
        self.run_pass(1)
        self.run_pass(601)
        [msg] = self.inbox()
        self.assertIn("work/bbb222", msg)
        self.assertEqual(self.logged().count("an awaited thread was not read"), 1)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("that conversation could not be read", self.inbox()[-1])

    def test_an_answer_beside_a_labelled_message_of_someone_else_is_seen(self):
        """The label's history names the thread for Bob's message alone; Alice's reply in it has no label."""
        self.wait(person="alice@example.com")
        self.g.add("m1", "aaa111", ["INBOX"], ALICE, "Re: Lease")
        self.g.add("m2", "aaa111", [TAG], "Bob <bob@example.com>", "Re: Lease")
        self.run_pass(1)
        self.assertEqual(self.state(), "met")

    def test_a_label_revoked_while_the_pass_reads_delivers_nothing(self):
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        changes = watch._changes

        def revoked(*args):
            got = changes(*args)
            core.set_mail_grants("wisp", [{"account": "work", "label": "Other"}])
            return got
        with mock.patch.object(watch, "_changes", revoked):
            self.run_pass(1)
        self.assertEqual((self.inbox(), self.state()), ([], "open"))

    def test_the_operators_other_account_is_the_operator(self):
        with mock.patch.object(google, "operator_addresses", return_value={"me@example.org"}):
            self.wait()
            self.g.add("m1", "aaa111", [TAG], "Operator <me@example.org>", "Re: Lease")
            self.run_pass(1)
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
        self.wait(handle="", person="Alice")
        self.g.oldest = self.g.hid + 5                    # Gmail forgot the history: the watch starts over
        self.g.hid += 10
        self.run_pass(300)
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("watched without a break only from", self.inbox()[0])

    def test_an_awaited_thread_is_read_across_a_hole(self):
        """The thread itself is read back to the wait's start, so there the answer cannot have been missed."""
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG, "SENT"], f"Operator <{ME}>", "Lease")]
        self.wait()
        self.g.oldest = self.g.hid + 5
        self.g.hid += 10
        self.run_pass(300)
        self.run_pass(601)
        self.sweep(601)
        self.assertIn("Nothing you were waiting for had arrived", self.inbox()[0])

    def test_mail_still_to_be_read_is_not_silence(self):
        self.wait(handle="", person="Alice")
        with mock.patch.object(mail, "history", return_value=({}, "1001", False)):
            self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("was not read up to then", self.inbox()[0])

    def test_one_of_two_labels_taken_away_is_named(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": label} for label in ("AssistantAccess", "Other")])
        self.run_pass(0)
        self.wait(handle="", person="Alice")
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("work/Other is no longer watched", self.inbox()[0])

    def test_a_conversation_under_no_watched_label_is_told(self):
        self.g.threads["bbb222"] = [message("m0", "bbb222", ["INBOX"], ALICE, "Hidden")]
        self.wait(handle="work/bbb222")
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("not among those watched", self.inbox()[0])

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


class ConversationsTest(WaitCase):
    """What the chat readers keep for a deadline: a conversation not watched all along is never called silent."""

    def messenger(self, chats: set, st: dict) -> dict:
        from types import SimpleNamespace as Of
        store = Of(conversations=lambda: [Of(id=k, key=k, name=k) for k in ("anna", "boris")],
                   arrived=lambda watched, mark, floor: ([], 7))
        with mock.patch("supervisor.messengers.store", return_value=store):
            return watch._messenger("wisp", {"account": "signal", "chats": chats}, None, st, {}, self.at(5))[1]

    def test_a_conversation_granted_meanwhile_is_watched_from_now(self):
        st = {"mark": 7, "chats": ["anna"], "read_at": self.at(4).isoformat()}
        self.assertNotIn("from", self.messenger({"anna"}, st))
        self.assertIn("from", self.messenger({"anna", "boris"}, st))

    def test_a_conversation_that_is_gone_is_hidden(self):
        held = [{"source": s, "handle": h} for s, h in (("messenger", "signal/anna"), ("messenger", "signal/zoe"),
                                                        ("gchat", "work/AAA"), ("gchat", "work/BBB"))]
        with mock.patch.object(waits, "listing", return_value=held):
            self.assertEqual(watch._hidden("wisp", "messenger", "signal", {"anna"}), ["signal/zoe"])
            self.assertEqual(watch._hidden("wisp", "gchat", "work", {"AAA"}), ["work/BBB"])

    def test_by_person_a_conversation_taken_away_is_told(self):
        wait = {"handle": "", "person": "Anna", "places": ["signal/anna", "signal/boris"],
                "since": self.at(0).isoformat(), "until": self.at(9).isoformat()}
        with mock.patch.object(watch, "_wait_grants", return_value=[{"account": "signal", "chats": {"anna"}}]):
            self.assertEqual(watch._wait_unread("wisp", "messenger", wait),
                             "a conversation granted then is no longer watched for you")


class DeliveryTest(WaitCase):
    def met(self) -> None:
        self.wait()
        self.g.add("m1", "aaa111", [TAG], ALICE, "Re: Lease")
        self.run_pass(1)

    def received(self):
        return waits.rows("wisp")[0]["received_at"]

    def test_a_dropped_wake_is_asked_again_until_the_message_is_read(self):
        """A cycle that began and failed has read nothing: only the inbox says that it was read."""
        self.met()
        jobs.take_wake("wisp")                            # dropped: the instance was paused
        self.sweep(5)
        self.assertEqual(self.wakes(), {})
        self.sweep(20)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 met"])
        jobs.take_wake("wisp")
        self.sweep(45)                                    # less and less often
        self.sweep(60, awake=True)                        # a cycle that may be reading it
        self.assertEqual(self.wakes(), {})
        self.sweep(60)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 met"])
        jobs.take_wake("wisp")
        next((self.project / "instances/wisp/inbox").glob("*.md")).unlink()
        self.sweep(600)
        self.assertEqual(self.wakes(), {})
        self.assertIsNotNone(self.received())

    def test_closed_by_the_cycle_that_used_it_no_other_starts(self):
        self.met()
        waits.close("wisp", "wait-1", "instance", "done")
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.wakes(), {})
        self.assertEqual(self.state(), "met")             # what became of it stays on record
        with self.assertRaisesRegex(waits.Refused, "closed already"):
            waits.close("wisp", "wait-1", "operator")

    def test_moving_the_deadline_forgets_no_gap(self):
        self.wait(handle="", person="Alice")
        with mock.patch.object(waits, "off", return_value=True):
            self.sweep(1)
        waits.record("wisp", id="wait-1", until=self.at(900).isoformat(), now=self.at(2))
        self.run_pass(901)
        self.sweep(901)
        self.sweep(912)
        self.assertIn("switched off for a time", self.inbox()[-1])

    def test_a_failed_take_leaves_no_awaited_thread_read(self):
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease")]
        self.wait()
        self.g.add("m1", "aaa111", ["INBOX"], ALICE, "Re: Lease")
        with mock.patch.object(waits, "take", side_effect=RuntimeError("broken store")):
            self.run_pass(601)
        self.assertIn("could not be read", watch._wait_unread("wisp", "mail", waits.listing("wisp")[0]))

    def test_a_store_that_cannot_be_written_keeps_the_message(self):
        self.met()
        with mock.patch("supervisor.order._write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            waits.record("wisp", id="wait-1", until=self.at(900).isoformat(), now=self.at(2))
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(self.wakes()["wisp"]["by"], ["wait-1 met"])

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
        row = self.wait(6, handle="", person="alice@example.com", began=self.at(1).isoformat())
        self.assertEqual(row["came"], "work/aaa111")
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertIn("had come before you recorded it (work/aaa111)", self.inbox()[-1])
        self.assertEqual(self.wait(620, until=self.at(900).isoformat(), began=self.at(615).isoformat())["came"], "")

    def test_an_unlabelled_answer_during_the_run_that_records_the_wait_resumes_it(self):
        """The cycle has read the thread and works; the reply comes; only then is the wait recorded."""
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease"), self.sent_at(3, "m1")]
        self.run_pass(4)
        self.wait(6, began=self.at(1).isoformat())
        self.run_pass(7)
        self.assertEqual(self.state(), "met")

    def test_what_came_between_the_message_and_waiting_again_counts(self):
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease"), self.sent_at(1, "m1")]
        self.wait()
        self.run_pass(2)
        self.assertEqual(self.state(), "met")
        self.g.threads["aaa111"].append(self.sent_at(4, "m2"))
        self.run_pass(5)
        again = waits.record("wisp", id="wait-1", until=self.at(900).isoformat(), now=self.at(9), began=self.at(8).isoformat())
        self.assertEqual(again["state"], "open")
        self.run_pass(10)
        self.assertEqual(self.state(), "met")
        waits.record("wisp", id="wait-1", until=self.at(900).isoformat(), now=self.at(11), began=self.at(0).isoformat())
        self.run_pass(12)                                 # and the answer it had already is not met again
        self.assertEqual(self.state(), "open")

    def test_a_cursor_from_before_the_waits_starts_counting(self):
        for p in (self.sup / "watch/wisp").glob("mail-*.json"):
            st = json.loads(p.read_text())
            p.write_text(json.dumps({k: v for k, v in st.items() if k not in ("from", "read_at")}))
        self.run_pass(1)
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease")]
        [state] = [json.loads(p.read_text()) for p in (self.sup / "watch/wisp").glob("mail-*.json")]
        self.assertEqual(state["from"], watch._stamp(self.at(1)))

    def test_a_person_alone_under_a_label_is_never_silence(self):
        """Gmail labels no reply: one in a labelled thread is not in the label's history."""
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease"), self.sent_at(3, "m1")]
        row = self.wait(1, handle="", person="alice@example.com")
        self.assertIn("naming the thread", watch.wait_warning("wisp", "mail", row))
        self.run_pass(601)
        self.sweep(601)
        self.sweep(612)
        self.assertNotIn("Nothing you were waiting for", self.inbox()[-1])
        self.assertIn("carries no label of its own", self.inbox()[-1])

    def test_a_thread_under_no_watched_label_is_said_at_once(self):
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease")]
        with mock.patch.object(core, "secrets_env", return_value=SECRETS):
            self.assertEqual(watch.wait_warning("wisp", "mail", self.wait()), "")
            row = self.wait(handle="work/bbb222")
            self.assertIn("under no label watched for you now (work/", watch.wait_warning("wisp", "mail", row))

    def test_an_old_message_read_for_another_wait_is_not_the_answer(self):
        self.g.threads["aaa111"] = [message("m0", "aaa111", [TAG], ALICE, "Lease"), self.sent_at(5, "m1")]
        self.wait(person="bob@example.com")
        self.wait(200, handle="", person="alice@example.com", what="Another answer")
        self.wait(200, handle="work/aaa111", person="alice@example.com", what="A later one in the same thread")
        self.run_pass(201)
        self.assertEqual({w["state"] for w in waits.rows("wisp")}, {"open"})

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

    def test_a_replay_refuses_a_second_close_too(self):
        replay = self.box(replay=True)
        replay.call("wait_for", self.ARGS)
        self.assertIn("Closed", str(replay.call("wait_close", {"id": "wait-1"})))
        self.assertIn("closed already", str(replay.call("wait_close", {"id": "wait-1"})))

    def test_a_replay_never_sees_the_waits_of_today(self):
        self.box().call("wait_for", self.ARGS)
        live, replay = self.box(), self.box(replay=True)
        live.grants_allowed = replay.grants_allowed = True
        self.assertIn("wait-1", str(live.tool_specs()))
        self.assertEqual(replay.open_waits(), "")
        self.assertNotIn("wait-1", str(replay.tool_specs()))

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

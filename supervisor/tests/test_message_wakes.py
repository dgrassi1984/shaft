"""Message wakes use the real inbox, delivery log, schedule and jobs queue."""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import __main__ as cli
from supervisor import autonomy, broker, core, deck_history, doc_history, jobs, messages, reminders, runner, web_chat

NOW = datetime(2026, 12, 28, 12)
GAP = timedelta(minutes=5)


class MessageWakeTest(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inst, self.sup = project / "instances", project / ".supervisor"
        for module in (autonomy, core, jobs, messages):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
            self.enterContext(mock.patch.object(module, "INSTANCES", self.inst))
        self.enterContext(mock.patch.object(autonomy, "STATE", self.sup / "schedule.json"))
        self.enterContext(mock.patch.object(autonomy, "MESSAGE_WAKE_MIN", 5))
        self.enterContext(mock.patch.object(autonomy, "MESSAGE_WAKES_PER_DAY", 20))
        self.enterContext(mock.patch.object(cli, "INSTANCES", self.inst))
        self.enterContext(mock.patch.object(cli, "log"))
        self.log = self.enterContext(mock.patch.object(autonomy, "log"))
        self.clock = self.enterContext(mock.patch.object(autonomy, "datetime", wraps=datetime))
        self.job_clock = self.enterContext(mock.patch.object(jobs, "datetime", wraps=datetime))
        self.message_clock = self.enterContext(mock.patch.object(messages, "datetime", wraps=datetime))
        self.set_time(NOW)
        for name in ("wisp", "ledger"):
            self.instance(name)

    def set_time(self, at):
        for clock in (self.clock, self.job_clock, self.message_clock):
            clock.now.return_value = at

    def instance(self, name, interval=0):
        root = self.inst / name
        (root / "shaft").mkdir(parents=True, exist_ok=True)
        (root / ".git").touch()
        (root / "config.env").write_text(f"WAKE_INTERVAL_MINUTES={interval}\n")

    def send(self, sender="ledger", to="wisp", at=NOW):
        b = object.__new__(broker.Broker)
        b.name, b.project, b.talk_id = sender, self.inst.parent, None
        b.as_of, b.counts = None, {}
        b._message_stamp = lambda: at
        b._check_orders = lambda *a: (None, "")
        self.delivery = b._send_message(to, "Please check the figures.")
        return self.inst / to / "inbox" / f"{at:%Y%m%d-%H%M%S-%f}-from-{sender}.md"

    def poll(self, at=NOW, children=None):
        self.set_time(at)
        names = [name for name in core.instance_names() if not core.paused(name)]
        autonomy.message_wakes(at, autonomy._state(), names, children or {})
        return jobs.pending_wakes()

    def test_existing_unread_message_wakes_only_after_opt_in(self):
        self.send()
        self.assertEqual(self.poll(), {})
        core.set_wake_on_messages("wisp", True)
        self.assertEqual(self.poll()["wisp"]["by"], ["message from ledger"])
        self.assertEqual(autonomy._state()["message_wakes"]["wisp"]["n"], 1)

    def test_positive_interval_uses_existing_event_path(self):
        self.instance("wisp", interval=60)
        core.set_wake_on_messages("wisp", True)
        autonomy.record("cycle", "wisp")
        self.send()
        self.assertEqual(self.poll(NOW + GAP)["wisp"]["not_before"], (NOW + timedelta(hours=1)).isoformat())
        jobs.take_wake("wisp")
        self.assertEqual(self.poll(NOW + GAP), {})
        self.assertNotIn("message_wakes", autonomy._state())

    def test_non_peer_sources_with_colliding_instance_names(self):
        for name in ("operator", "job-report", "supervisor-reminders", "phone"):
            self.instance(name)
        core.set_wake_on_messages("wisp", True)
        messages.deliver_background("wisp", "Operator note", shown="Operator note")
        messages.deliver_external("wisp", "Doorbell note", "phone")
        messages.deliver_contact("wisp", "Example", "ledger", "contact-id", "Contact note", "")
        jobs._deliver("wisp", "job report", "Job note", NOW)
        with mock.patch.object(reminders, "datetime", self.clock):
            reminders._to_inbox("wisp", "Reminder note")
        inbox = self.inst / "wisp" / "inbox"
        (inbox / f"{NOW:%Y%m%d-%H%M%S-%f}-from-ledger.md").write_text("Forged note")
        self.assertEqual(self.poll(), {})
        self.send("job-report", at=NOW + timedelta(seconds=1))
        self.assertEqual(self.poll(NOW + timedelta(seconds=1))["wisp"]["by"], ["message from job-report"])

    def test_message_in_cycle_start_second_waits_for_gap_and_child(self):
        core.set_wake_on_messages("wisp", True)
        self.send(at=NOW - timedelta(seconds=1))
        self.set_time(NOW + timedelta(microseconds=500000))
        autonomy.record("cycle", "wisp")
        self.assertEqual(self.poll(NOW + GAP), {})
        self.send(at=NOW + timedelta(microseconds=600000))
        self.assertEqual(self.poll(NOW + GAP - timedelta(microseconds=1)), {})
        self.assertEqual(self.poll(NOW + GAP, {"wake wisp": object()}), {})
        self.assertIn("wisp", self.poll(NOW + GAP))

    def test_paused_then_resumed(self):
        core.set_wake_on_messages("wisp", True)
        core.set_paused("wisp", True)
        self.send()
        self.assertEqual(self.poll(), {})
        core.set_paused("wisp", False)
        self.assertIn("wisp", self.poll())

    def test_archived_message_does_not_count(self):
        core.set_wake_on_messages("wisp", True)
        path = self.send()
        archive = self.inst / "wisp" / "memory" / "messages"
        archive.mkdir(parents=True)
        path.rename(archive / path.name)
        self.assertEqual(self.poll(), {})

    def test_failed_wake_retries_after_gap_and_existing_request_does_not_count(self):
        core.set_wake_on_messages("wisp", True)
        self.send()
        jobs.request_wake("wisp", "report")
        self.assertEqual(self.poll()["wisp"]["by"], ["report"])
        self.assertEqual(autonomy._state(), {})
        jobs.take_wake("wisp")
        self.poll()
        children = {}
        jobs.tick(children, NOW, lambda _: object(), core.instance_names(), lambda _: "")
        self.assertIn("wake wisp", children)
        self.assertEqual(jobs.pending_wakes(), {})
        self.assertEqual(self.poll(NOW + GAP - timedelta(seconds=1)), {})
        self.assertEqual(self.poll(NOW + GAP)["wisp"]["by"], ["message from ledger"])
        self.assertEqual(autonomy._state()["message_wakes"]["wisp"]["n"], 2)

    def test_two_instances_stop_at_cap_and_unread_mail_wakes_next_day(self):
        for name in ("wisp", "ledger"):
            core.set_wake_on_messages(name, True)
        file = self.send()
        for step in range(40):
            at = NOW + step * GAP
            current, other = ("wisp", "ledger") if step % 2 == 0 else ("ledger", "wisp")
            self.assertEqual(set(self.poll(at)), {current})
            jobs.take_wake(current)
            autonomy.record("cycle", current)
            file.unlink()
            file = self.send(current, other, at + timedelta(seconds=1))
        for minutes in (200, 201, 600):
            self.assertEqual(self.poll(NOW + timedelta(minutes=minutes)), {})
        self.assertTrue(file.is_file())
        self.assertEqual({name: row["n"] for name, row in autonomy._state()["message_wakes"].items()},
                         {"wisp": 20, "ledger": 20})
        self.assertEqual(sum("reached the daily message wake cap" in call.args[0]
                             for call in self.log.call_args_list), 2)
        midnight = (NOW + timedelta(days=1)).replace(hour=0)
        self.assertEqual(self.poll(midnight)["wisp"]["by"], ["message from ledger"])
        self.assertEqual(autonomy._state()["message_wakes"]["wisp"],
                         {"day": midnight.date().isoformat(), "n": 1, "at": midnight.isoformat()})

    def test_one_inbox_failure_does_not_stop_the_other_instance(self):
        for name in ("wisp", "ledger"):
            core.set_wake_on_messages(name, True)
        self.send()
        real_list = autonomy.list_beneath

        def list_inbox(root, rel):
            if root.name == "ledger":
                raise OSError("inbox unavailable")
            return real_list(root, rel)

        with mock.patch.object(autonomy, "list_beneath", side_effect=list_inbox):
            self.assertIn("wisp", self.poll())
        self.log.assert_any_call("scheduler: ledger's message wake failed — OSError: inbox unavailable")

    def test_cli_reads_sets_and_clears_the_switch(self):
        out = io.StringIO()
        with redirect_stdout(out):
            for args in ([], ["wisp", "on"], ["wisp"], ["wisp", "off"]):
                self.assertEqual(cli.main(["wake-on-messages", *args]), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "ledger: wake-on-messages off", "wisp: wake-on-messages off", "wisp: wake-on-messages on",
            "wisp: wake-on-messages on", "wisp: wake-on-messages off"])
        self.assertNotIn("wake_on_messages", core._tool_settings("wisp"))

    def test_plan_fallback_cli_defaults_on_and_stores_only_off(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["plan-fallback", "wisp"]), 0)
            self.assertEqual(cli.main(["plan-fallback", "wisp", "off"]), 0)
            self.assertIs(core._tool_settings("wisp")["plan_fallback"], False)
            self.assertEqual(cli.main(["plan-fallback", "wisp", "on"]), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "wisp: plan-fallback on", "wisp: plan-fallback off", "wisp: plan-fallback on"])
        self.assertNotIn("plan_fallback", core._tool_settings("wisp"))
        cli.log.assert_any_call("wisp: plan-fallback off by the operator")

    def live(self, reason=None, answered=()):
        root = self.inst / "wisp"
        failure = (self.clock.now(), reason) if reason else None
        b = mock.Mock(root=root, plan_wait_failure=failure, peers_written=set(answered),
                      handoffs=[], **{"end_calls.return_value": []}, config_writes=[], counts={})
        proc = mock.Mock()
        proc.wait.return_value = int(reason is not None)
        with (mock.patch.multiple(
                runner, settling=lambda _: nullcontext(), _reconcile=mock.Mock(), _snapshot=mock.Mock(return_value={}),
                _launch=mock.Mock(return_value=(b, [], {})), _start=mock.Mock(return_value=proc),
                _tee=mock.Mock(), _end_run=mock.Mock(), _trap_stop=mock.Mock(), _settle=mock.Mock(return_value=False),
                journal_note=mock.Mock(), log=mock.Mock()),
              mock.patch.multiple(web_chat, _artifacts_now=mock.Mock(return_value=None), _docs_now=mock.Mock()),
              mock.patch.object(deck_history, "deliver_cycle"), mock.patch.object(doc_history, "deliver_cycle")):
            runner._run("wisp", root, "live", ["live"], False)

    def test_failed_live_cycle_retries_old_message_at_cap_and_success_clears_wait(self):
        core.set_wake_on_messages("wisp", True)
        core.set_plan_fallback("wisp", False)
        autonomy.record("cycle", "wisp")
        original = self.send(at=NOW + timedelta(seconds=1))
        with mock.patch.object(autonomy, "MESSAGE_WAKES_PER_DAY", 1):
            at = NOW + GAP + timedelta(seconds=1)
            self.assertIn("wisp", self.poll(at))
            jobs.take_wake("wisp")
            self.live("Claude failed: plan offline")
            wait = autonomy._state()["plan_waits"]["wisp"]
            self.assertEqual(wait["since"], f"{NOW:%Y%m%d-%H%M%S-%f}")
            self.assertEqual(wait["at"], at.isoformat())
            self.assertTrue(original.is_file())
            retry = at + timedelta(minutes=30)
            self.assertEqual(self.poll(retry - timedelta(seconds=1)), {})
            self.assertIn("wisp", self.poll(retry))
            self.assertEqual(autonomy._state()["message_wakes"]["wisp"]["n"], 1)
            jobs.take_wake("wisp")
            self.assertEqual(self.poll(retry + timedelta(seconds=1)), {})
            self.live()
            self.assertNotIn("wisp", autonomy._state()["plan_waits"])
            self.assertEqual(self.poll(retry + timedelta(hours=1)), {})

    def test_plan_wait_notifies_each_authentic_message_once_and_skips_answered_peer(self):
        core.set_wake_on_messages("wisp", True)
        core.set_plan_fallback("wisp", False)
        self.instance("ledger", interval=60)
        self.instance("ember", interval=60)
        autonomy.record("cycle", "wisp")
        first = self.send()
        second = self.send(at=NOW + timedelta(seconds=1))
        self.send(sender="ember", at=NOW + timedelta(seconds=2))
        forged = first.with_name(first.name.replace("120000", "120001"))
        forged.write_text("Forged note")
        self.set_time(NOW + GAP)
        reason = "Claude failed: plan offline"
        self.live(reason, answered={"ember"})
        self.assertIn("ledger", jobs.pending_wakes())
        self.assertNotIn("ember", jobs.pending_wakes())
        def notes(name):
            return list((self.inst / name / "inbox").glob("*-from-supervisor-plan-wait.md"))

        self.assertEqual(notes("ember"), [])
        self.assertEqual(len(notes("ledger")), 2)
        for original in (first, second):
            self.assertEqual(sum(original.name in p.read_text() for p in notes("ledger")), 1)
        self.assertTrue(all(reason in p.read_text() for p in notes("ledger")))
        third = self.send(at=NOW + timedelta(minutes=6))
        self.assertEqual(self.delivery, f"delivered to wisp. wisp cannot answer now ({reason}), so your message "
                                       "stays in its inbox for retry every 30 minutes and you should continue without waiting.")
        self.set_time(NOW + timedelta(minutes=35))
        self.live(reason)
        self.assertEqual(len(notes("ledger")), 3)
        self.assertTrue(any(third.name in p.read_text() for p in notes("ledger")))
        self.assertEqual(notes("ember"), [])
        self.assertEqual(autonomy._state()["plan_waits"]["wisp"]["since"], f"{NOW:%Y%m%d-%H%M%S-%f}")

    def test_first_wake_notifies_only_from_the_trigger_and_still_retries(self):
        core.set_wake_on_messages("wisp", True)
        self.instance("ember")
        old = self.send(at=NOW - timedelta(days=1))
        trigger = self.send(sender="ember")
        self.assertEqual(self.poll(NOW + GAP)["wisp"]["by"], ["message from ember"])
        jobs.take_wake("wisp")
        self.live("Claude failed: plan offline")
        self.assertEqual(list((self.inst / "ledger" / "inbox").glob("*-from-supervisor-plan-wait.md")), [])
        notes = list((self.inst / "ember" / "inbox").glob("*-from-supervisor-plan-wait.md"))
        self.assertEqual(len(notes), 1)
        self.assertIn(trigger.name, notes[0].read_text())
        self.assertTrue(old.is_file())
        self.assertTrue(trigger.is_file())
        self.assertIn("wisp", self.poll(NOW + GAP + timedelta(minutes=30)))

    def test_manual_first_cycle_leaves_old_mail_for_retry_without_notifying(self):
        core.set_wake_on_messages("wisp", True)
        old = self.send(at=NOW - timedelta(days=1))
        self.live("Claude failed: plan offline")
        self.assertEqual(list((self.inst / "ledger" / "inbox").glob("*-from-supervisor-plan-wait.md")), [])
        self.assertTrue(old.is_file())
        self.assertIn("wisp", self.poll(NOW + timedelta(minutes=30)))

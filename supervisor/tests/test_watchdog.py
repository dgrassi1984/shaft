"""#103: services down 12 h 44 min on 2026-11-24 with no alert."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import __main__ as cli
from supervisor import apns, autonomy, commitments, core, deploy, reminders, watchdog, web, webpush


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.sup = Path(tmp)
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(autonomy, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(core, "log"))
        self.enterContext(mock.patch.object(autonomy, "log"))
        self.running = self.enterContext(mock.patch.object(autonomy, "running", return_value=False))
        self.enterContext(mock.patch.object(autonomy, "scheduler_installed", return_value=True))
        self.restart = self.enterContext(mock.patch.object(autonomy, "service", return_value=0))
        self.now = self.enterContext(mock.patch.object(watchdog.time, "time"))
        self.enterContext(mock.patch.object(web, "devices", return_value={"phone": {}, "tablet": {}}))
        self.enterContext(mock.patch.object(apns, "devices", return_value={"phone": {}, "tablet": {}, "old": {}}))
        self.send = self.enterContext(mock.patch.object(apns, "_send_one", return_value="200: "))
        self.start = datetime(2026, 11, 24, 22, 28).timestamp()
        self.heartbeat(self.start)

    def heartbeat(self, at):
        autonomy._write_json(self.sup / "scheduler-heartbeat", {"at": at})

    def check(self, minutes):
        self.now.return_value = self.start + 60 * minutes
        self.assertEqual(cli.main(["watchdog", "check"]), 0)

    def test_one_restart_one_alert_and_one_recovery(self):
        self.check(5)    # first look: the outage is measured from here
        self.check(19)
        self.restart.assert_not_called()
        self.check(20)   # 15 min not running: started once, judged at the next check
        self.restart.assert_called_once_with("scheduler", "start")
        self.send.assert_not_called()
        self.check(25)
        self.restart.assert_called_once()
        sent = [(call.args[0], webpush.apns_payload(call.args[2], 0)["aps"]) for call in self.send.call_args_list]
        self.assertEqual([device for device, _ in sent], ["phone", "tablet"])
        for _, payload in sent:
            self.assertEqual(payload["alert"]["title"], "SHAFT is stopped")
            self.assertIn("22:28", payload["alert"]["body"])   # last heartbeat, not the first look
            self.assertEqual(payload["interruption-level"], "time-sensitive")
            self.assertNotIn("mutable-content", payload)

        self.running.return_value = True
        self.check(26)  # a PID alone does not establish recovery
        self.assertEqual(self.send.call_count, 2)
        self.heartbeat(self.start + 27 * 60)
        self.check(28)
        self.check(30)
        self.assertEqual([c.args[2]["title"] for c in self.send.call_args_list[2:]],
                         ["SHAFT is running again (down 22:28–22:55)"] * 2)

    def test_a_running_scheduler_that_stopped_ticking_is_reported_never_restarted(self):
        self.running.return_value = True   # a restart would end every wake and sleep it runs
        self.check(1)    # still fresh
        self.check(16)   # stale: first look
        self.check(31)
        self.restart.assert_not_called()
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("running but not ticking", self.send.call_args.args[2]["body"])

    def test_after_the_mac_slept_an_old_heartbeat_is_no_outage(self):
        self.running.return_value = True
        self.check(600)                       # ten hours asleep: the heartbeat is old at the first look
        self.heartbeat(self.start + 600 * 60 + 30)
        self.check(605)
        self.check(625)
        self.restart.assert_not_called()
        self.send.assert_not_called()

    def test_an_alert_no_device_took_is_sent_again_at_the_next_check(self):
        self.running.return_value = True
        self.send.return_value = "not sent: network down"
        self.check(16)
        self.check(31)
        self.assertEqual(self.send.call_count, 2)
        self.send.return_value = "200: "
        self.check(36)
        self.check(41)
        self.assertEqual(self.send.call_count, 4)   # sent once more, then not again

    def test_a_record_from_before_the_mac_slept_starts_over(self):
        self.running.return_value = True
        self.check(16)                        # stale: a record starts
        self.check(16 + 600)                  # woken ten hours later, before the scheduler's first tick
        self.send.assert_not_called()
        self.heartbeat(self.start + (16 + 600) * 60 + 20)
        self.check(16 + 605)
        self.send.assert_not_called()

    def test_no_alert_or_restart_during_fresh_drain(self):
        (self.sup / "scheduler-drain.json").write_text(json.dumps({"state": "drained", "at": self.start}))
        self.check(15)
        self.check(29)
        self.send.assert_not_called()
        self.restart.assert_not_called()
        self.check(30)   # the drain is 30 min old: no longer a reason to wait
        self.restart.assert_called_once_with("scheduler", "start")
        self.check(35)
        self.assertEqual(self.send.call_count, 2)

    def test_a_drain_waiting_past_30_minutes_for_its_runs_is_no_outage_until_its_deadline(self):
        self.running.return_value = True
        (self.sup / "scheduler-drain.json").write_text(json.dumps(
            {"state": "draining", "at": self.start, "deadline": self.start + 130 * 60}))
        for minute in range(16, 135, 5):   # every five minutes, as launchd runs it
            self.check(minute)
        self.send.assert_not_called()
        self.restart.assert_not_called()
        self.check(140)   # past its deadline: the drain gave up, and a scheduler that still does not tick is told
        self.assertEqual(self.send.call_count, 2)

    def test_services_only_deploy_lock_expires_even_if_still_held(self):
        self.now.return_value = self.start
        with deploy._one_at_a_time():
            self.check(15)
            self.check(29)
            self.send.assert_not_called()
            self.restart.assert_not_called()
            self.check(30)
            self.check(35)
        self.assertEqual(self.send.call_count, 2)

    def test_startup_lists_only_due_items_in_one_note_per_instance(self):
        self.now.return_value = self.start + 60 * 45
        due = datetime.fromtimestamp(self.start + 60).astimezone().isoformat()
        later = datetime.fromtimestamp(self.start + 3600).astimezone().isoformat()
        items = {
            "c1124-2228-1": {"made_to": "operator", "status": "overdue", "promise": "Send the brief", "due": due},
            "c1124-2228-2": {"made_to": "operator", "status": "open", "promise": "Later promise", "due": later},
            "c1124-2228-3": {"made_to": "self", "status": "overdue", "promise": "Private promise", "due": due},
        }
        reminder = {"title": "Call the operator", "fire_at": due, "fired_for": None}
        with mock.patch.object(autonomy, "instance_names", return_value=["example", "other"]), \
                mock.patch.object(commitments, "ledger", side_effect=lambda n, _: items if n == "example" else {}), \
                mock.patch.object(reminders, "listing", side_effect=lambda n, **_: [reminder] if n == "example" else []), \
                mock.patch.object(reminders, "_to_inbox") as inbox:
            autonomy._scheduler_heartbeat(first=True)
            autonomy._scheduler_heartbeat(first=True)
        self.assertEqual(inbox.call_count, 1)
        name, note = inbox.call_args.args
        self.assertEqual(name, "example")
        self.assertIn("Send the brief", note)
        self.assertNotIn("Call the operator", note)   # the first tick fires it: listed here it would be told twice
        self.assertNotIn("Later promise", note)
        self.assertNotIn("Private promise", note)

    def test_plist_runs_as_a_timed_one_shot(self):
        plist = autonomy._plist("watchdog")
        self.assertEqual(plist["Label"], "com.shaft.watchdog")
        self.assertEqual(plist["ProgramArguments"][-2:], ["watchdog", "check"])
        self.assertEqual(plist["StartInterval"], 300)
        self.assertIs(plist["RunAtLoad"], True)
        self.assertIs(plist["KeepAlive"], False)

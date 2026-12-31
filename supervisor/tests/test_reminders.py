"""Reminder storage, broker tools, due delivery to the operator and instance, and the app API."""
from __future__ import annotations

import io
import json
import os
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from unittest import mock

from supervisor import autonomy, broker, core, messages, reminders, webpush
from supervisor.__main__ import main
from supervisor.tests import test_app_api

INSTANCE = "wisp"


def iso(delta: timedelta) -> str:
    return (datetime.now().astimezone() + delta).isoformat(timespec="seconds")


class RemindersTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.enterContext(mock.patch.object(core, "log", lambda *_: None))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log", root=self.inst / INSTANCE,
                                    share=True)

    def switch(self, on: bool) -> None:
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["reminders", INSTANCE, "on" if on else "off"]), 0)

    def offered(self) -> set[str]:
        return {s["function"]["name"] for s in self.broker.tool_specs()} & set(broker.REMINDER_TOOLS)

    def make(self, **kw) -> dict:
        args = {"title": "Send the slides", "due_at": iso(timedelta(hours=1)), **kw}
        r = self.broker.call("reminder_create", args)
        self.assertTrue(r["ok"], r)
        return reminders.listing(INSTANCE)[0]

    # -- the operator's switch -------------------------------------------------------------------------------------
    def test_off_by_default_neither_offered_nor_run(self):
        self.assertEqual(self.offered(), set())
        r = self.broker.call("reminder_create", {"title": "x", "due_at": iso(timedelta(hours=1))})
        self.assertFalse(r["ok"])
        self.assertIn("not switched on", r["error"])
        self.assertEqual(reminders.listing(), [])

    def test_switched_on_offers_all_five_and_off_again_refuses_the_next_call(self):
        self.switch(True)
        # the place reminder needs his location too (test_place_reminders)
        self.assertEqual(self.offered(), set(broker.REMINDER_TOOLS) - set(broker.LOCATION_REMINDER_TOOLS))
        row = self.make()
        self.switch(False)
        self.assertFalse(self.broker.call("reminder_list", {})["ok"])
        # what it set stays: it still falls due and the operator still finishes it
        self.assertEqual(reminders.get(row["id"])["status"], "open")

    def test_battery_exam_never_gets_reminders(self):
        self.switch(True)
        exam = broker.Broker(INSTANCE, self.sup, {}, self.sup / "b.log", root=self.inst / INSTANCE, share=False)
        self.assertFalse(exam.call("reminder_list", {})["ok"])

    # -- the instance's tools ----------------------------------------------------------------------------------------
    def test_regression_an_instance_made_reminder_always_notifies_the_operator(self):
        self.switch(True)
        row = self.make()
        self.assertIs(row["notify_operator"], True)
        spec = broker.SPECS["reminder_create"]["function"]
        self.assertNotIn("notify_operator", spec["parameters"]["properties"])

    def test_reminder_create_describes_operator_use_and_where_follow_ups_belong(self):
        description = broker.SPECS["reminder_create"]["function"]["description"]
        for phrase in ("for the operator only", "goals", "notes", "commit_to"):
            self.assertIn(phrase, description)

    def test_an_instance_cannot_update_a_reminder_to_disable_operator_notifications(self):
        self.switch(True)
        row = self.make()
        spec = broker.SPECS["reminder_update"]["function"]
        self.assertNotIn("notify_operator", spec["parameters"]["properties"])
        result = self.broker.call("reminder_update", {"id": row["id"], "notify_operator": False})
        self.assertFalse(result["ok"], result)
        self.assertIn("notify_operator", result["error"])
        self.assertIs(reminders.get(row["id"])["notify_operator"], True)

    def test_create_list_update_complete(self):
        self.switch(True)
        row = self.make(body="the Q4 deck")
        self.assertEqual((row["status"], row["created_by"]), ("open", "instance"))
        listed = self.broker.call("reminder_list", {})["result"]
        self.assertIn(row["id"], listed)
        later = iso(timedelta(hours=3))
        self.assertTrue(self.broker.call("reminder_update", {"id": row["id"], "due_at": later})["ok"])
        self.assertEqual(reminders.get(row["id"])["due_at"], later)
        r = self.broker.call("reminder_complete", {"id": row["id"], "note": "sent them"})
        self.assertTrue(r["ok"], r)
        done = reminders.get(row["id"])
        self.assertEqual((done["status"], done["completed_by"], done["note"]), ("done", INSTANCE, "sent them"))

    def test_broker_creates_lists_and_updates_a_reminder_without_a_date(self):
        self.switch(True)
        spec = broker.SPECS["reminder_create"]["function"]
        self.assertEqual(spec["parameters"]["required"], ["title"])
        made = self.broker.call("reminder_create", {"title": "Check the draft", "timezone": "Mars/Base"})
        self.assertTrue(made["ok"], made)
        self.assertIn("no date. The operator is not notified.", made["result"])
        row, = reminders.listing(INSTANCE)
        self.assertEqual((row["due_at"], row["fire_at"], row["due"]), (None, None, False))
        self.assertIn("Check the draft — no date", self.broker.call("reminder_list", {})["result"])
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["reminders"]), 0)
        self.assertIn("Check the draft — no date", output.getvalue())

        later = iso(timedelta(hours=3))
        result = self.broker.call("reminder_update", {"id": row["id"], "due_at": later})
        self.assertIn(f"fires {later}. The operator is notified then.", result["result"])
        reminders.snooze(row["id"], by="operator", preset="1h")
        result = self.broker.call("reminder_update", {"id": row["id"], "due_at": ""})
        self.assertIn("no date. The operator is not notified.", result["result"])
        cleared = reminders.get(row["id"])
        self.assertEqual((cleared["status"], cleared["due_at"], cleared["snoozed_until"], cleared["fire_at"]),
                         ("open", None, None, None))

    def test_listing_orders_timed_undated_and_finished_and_counts_each(self):
        now = datetime.now().astimezone().replace(microsecond=0)
        with mock.patch.object(reminders, "_now", return_value=now - timedelta(hours=2)) as clock:
            first = reminders.create(None, "First undated", "", by="operator")
            due = reminders.create(None, "Due", (now - timedelta(hours=1)).isoformat(), by="operator")
            clock.return_value = now
            second = reminders.create(None, "Second undated", None, by="operator")
            later = reminders.create(None, "Later", (now + timedelta(hours=1)).isoformat(), by="operator")
            finished = reminders.create(None, "Finished", None, by="operator")
            reminders.finish(finished["id"], "done", by="operator")
            self.assertEqual([r["id"] for r in reminders.listing(status="all")],
                             [r["id"] for r in (due, later, second, first, finished)])
            self.assertEqual(reminders.counts(), {"due": 1, "open": 2, "undated_open": 2, "kept": 5})

    def test_refuses_a_past_time_a_bad_zone_and_an_empty_title(self):
        self.switch(True)
        for args in ({"title": "x", "due_at": iso(-timedelta(minutes=1))},
                     {"title": "x", "due_at": iso(timedelta(days=2))[:19], "timezone": "Mars/Base"},
                     {"title": "x", "due_at": iso(timedelta(days=400))},
                     {"title": "  ", "due_at": iso(timedelta(hours=1))}, {"title": "x", "due_at": "tomorrow"}):
            self.assertFalse(self.broker.call("reminder_create", args)["ok"], args)
        self.assertEqual(reminders.listing(), [])

    def test_a_naive_time_with_a_zone_is_that_zone(self):
        self.switch(True)
        from zoneinfo import ZoneInfo
        day = (datetime.now() + timedelta(days=40)).replace(hour=9, minute=0, second=0, microsecond=0)
        row = self.make(due_at=day.isoformat(), timezone="America/New_York")
        self.assertEqual(row["due_at"], day.replace(tzinfo=ZoneInfo("America/New_York")).isoformat())

    def test_at_most_five_creates_per_run(self):
        self.switch(True)
        for i in range(broker.REMINDER_CREATES_PER_RUN):
            self.make(title=f"r{i}")
        r = self.broker.call("reminder_create", {"title": "one more", "due_at": iso(timedelta(hours=1))})
        self.assertFalse(r["ok"])
        self.assertIn("at most", r["error"])

    def test_an_instance_touches_only_its_own_and_never_finishes_the_operators(self):
        self.switch(True)
        other = reminders.create("other", "theirs", iso(timedelta(hours=1)), by="other")
        mine_by_op = reminders.create(INSTANCE, "the operator's", iso(timedelta(hours=1)), by="operator")
        self.assertIn("no reminder", self.broker.call("reminder_complete", {"id": other["id"], "note": "x"})["error"])
        r = self.broker.call("reminder_cancel", {"id": mine_by_op["id"], "reason": "x"})
        self.assertIn("only he", r["error"])
        self.assertNotIn(other["id"], self.broker.call("reminder_list", {"status": "all"})["result"])

    def test_completing_needs_a_note(self):
        self.switch(True)
        row = self.make()
        self.assertFalse(self.broker.call("reminder_complete", {"id": row["id"], "note": ""})["ok"])

    # -- falling due ---------------------------------------------------------------------------------------------------
    def due_now(self) -> dict:
        return reminders.create(INSTANCE, "Call back", iso(timedelta(minutes=5)), by=INSTANCE)

    def fire(self, after: timedelta = timedelta(minutes=6)):
        wakes = []
        with mock.patch.object(autonomy, "event_wake", lambda n, why, **k: wakes.append((n, why))), \
                mock.patch.object(webpush, "notify") as notify:
            fired = reminders.fire_due(datetime.now().astimezone() + after)
        return fired, wakes, notify

    def inbox(self) -> list[str]:
        return [p.read_text() for p in sorted((self.inst / INSTANCE / "inbox").glob("*.md"))]

    def test_falling_due_pushes_at_once_and_defers_instance_delivery(self):
        row = self.due_now()
        fired, wakes, notify = self.fire()
        self.assertEqual((fired, wakes), (1, []))
        notify.assert_called_once()
        self.assertEqual(self.inbox(), [])
        claimed, = reminders.claim_untold(datetime.now().astimezone() + timedelta(minutes=6))
        self.assertEqual((claimed["id"], claimed["told_for"]), (row["id"], row["due_at"]))

    def test_legacy_silent_reminder_uses_inbox_fallback_without_push(self):
        quiet = self.due_now()
        with reminders._store(True) as rows:
            rows[quiet["id"]]["notify_operator"] = False
        reminders.update(quiet["id"], by=INSTANCE, body="Updated body")
        fired, wakes, notify = self.fire()
        self.assertEqual((fired, wakes), (1, []))
        notify.assert_not_called()
        fired, wakes, notify = self.fire(timedelta(minutes=17))
        self.assertEqual(fired, 0)
        self.assertEqual(wakes, [(INSTANCE, f"reminder {quiet['id']} due")])
        notify.assert_not_called()
        note = next(t for t in self.inbox() if quiet["id"] in t)
        self.assertIn("From: supervisor (reminders)", note)   # never dressed as the operator's message
        self.assertIn("The operator was not notified.", note)
        self.assertIs(reminders.get(quiet["id"])["notify_operator"], False)

    def test_reminder_list_marks_an_older_silent_reminder_among_notifying_ones(self):
        """Review 2026-12-01: once notify_operator left the tools, reminder_list showed a silent row (made before every
        reminder notified the operator) like the others, though it still reaches only the instance."""
        self.switch(True)
        loud = reminders.create(INSTANCE, "Sign the lease", iso(timedelta(hours=1)), by=INSTANCE)
        quiet = reminders.create(INSTANCE, "Old self note", iso(timedelta(hours=2)), by=INSTANCE)
        with reminders._store(True) as rows:
            rows[quiet["id"]]["notify_operator"] = False
        listed = self.broker.call("reminder_list", {})["result"]
        line = {r["id"]: next(l for l in listed.splitlines() if r["id"] in l) for r in (loud, quiet)}
        self.assertIn("does not notify the operator", line[quiet["id"]])
        self.assertNotIn("does not notify the operator", line[loud["id"]])

    def test_regression_each_fire_time_fires_once_not_every_tick(self):
        """Bug guarded: a due reminder re-sent on every scheduler tick (30 s) until finished."""
        self.due_now()
        self.assertEqual(self.fire()[0], 1)
        fired, wakes, notify = self.fire(timedelta(minutes=7))
        self.assertEqual((fired, wakes), (0, []))
        notify.assert_not_called()

    def test_a_snooze_fires_again_at_its_time(self):
        row = self.due_now()
        self.fire()
        reminders.snooze(row["id"], by="operator", preset="1h")
        self.assertEqual(self.fire()[0], 0)
        self.assertEqual(self.fire(timedelta(minutes=70))[0], 1)

    def test_the_operators_own_reminder_notifies_him_without_an_instance(self):
        row = reminders.create(None, "Dentist", iso(timedelta(minutes=5)), by="operator")
        fired, wakes, notify = self.fire()
        self.assertEqual((fired, wakes), (1, []))
        notify.assert_called_once()
        self.assertEqual(reminders.reminder_of(notify.call_args.args[0]), row["id"])
        self.fire(timedelta(minutes=7))[2].assert_not_called()

    def test_done_and_cancelled_never_fire(self):
        a, b = self.due_now(), self.due_now()
        reminders.finish(a["id"], "done", by="operator")
        reminders.finish(b["id"], "cancelled", by="operator")
        self.assertEqual(self.fire()[0], 0)

    # -- review 2026-11-30 regressions ---------------------------------------------------------------------------
    def test_regression_an_instance_cannot_move_or_snooze_the_operators_reminder_for_it(self):
        """Bug: the instance could move the operator's reminder a year ahead."""
        self.switch(True)
        mine = reminders.create(INSTANCE, "the operator's", iso(timedelta(hours=1)), by="operator")
        for tool, args in (("reminder_update", {"due_at": iso(timedelta(days=300))}),
                           ("reminder_update", {"title": "changed"})):
            self.assertIn("only he", self.broker.call(tool, {"id": mine["id"], **args})["error"])
        with self.assertRaises(reminders.Refused):
            reminders.snooze(mine["id"], by=INSTANCE, instance=INSTANCE, preset="1h")
        self.assertEqual(reminders.get(mine["id"])["due_at"], mine["due_at"])

    def test_regression_a_reopened_reminder_past_its_time_fires_again(self):
        """Bug: reopen kept fired_for, so a reopened past reminder never fired again."""
        row = self.due_now()
        self.assertEqual(self.fire()[0], 1)
        reminders.finish(row["id"], "done", by="operator")
        reminders.reopen(row["id"], by="operator")
        self.assertEqual(self.fire()[0], 1)

    def test_regression_a_malformed_row_never_holds_back_the_others(self):
        """Bug: an offset-less time in one row made fire_due fire nothing; a missing field raised after the claims."""
        good = self.due_now()
        path = self.sup / "reminders" / "reminders.json"
        data = json.loads(path.read_text())
        data["reminders"]["r-20261130-0000bad1"] = {"id": "r-20261130-0000bad1", "instance": INSTANCE, "status": "open",
                                                   "due_at": "2026-01-01T09:00:00"}
        data["reminders"]["r-20261130-0000bad2"] = {"id": "r-20261130-0000bad2", "status": "open"}
        path.write_text(json.dumps(data))
        fired, wakes, _ = self.fire()
        self.assertEqual((fired, wakes), (1, []))
        claimed, = reminders.claim_untold(datetime.now().astimezone() + timedelta(minutes=6))
        self.assertEqual(claimed["id"], good["id"])

    def test_regression_tomorrow_keeps_nine_oclock_across_a_dst_change(self):
        """Bug: the Tomorrow preset carried today's UTC offset, so the night before DST it fired at 10:00."""
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Rome"
        time.tzset()
        try:
            row = reminders.create(None, "x", iso(timedelta(hours=1)), by="operator")
            eve = datetime(2026, 3, 28, 20, 0).astimezone()
            with mock.patch.object(reminders, "_now", return_value=eve):
                got = reminders.snooze(row["id"], by="operator", preset="tomorrow")
            self.assertEqual(got["snoozed_until"], "2026-03-29T09:00:00+02:00")
        finally:
            os.environ.pop("TZ") if old is None else os.environ.__setitem__("TZ", old)
            time.tzset()

    def test_calendar_snoozes_keep_the_local_hour_across_a_dst_change(self):
        self.addCleanup(time.tzset)
        self.enterContext(mock.patch.dict(os.environ, {"TZ": "Europe/Rome"}))
        time.tzset()
        row = reminders.create(None, "x", iso(timedelta(hours=1)), by="operator")
        eve = datetime(2026, 3, 28, 20, 0).astimezone()
        with mock.patch.object(reminders, "_now", return_value=eve):
            for preset, expected in (("3d", "2026-03-31T20:00:00+02:00"), ("1w", "2026-04-04T20:00:00+02:00")):
                with self.subTest(preset=preset):
                    got = reminders.snooze(row["id"], by="operator", preset=preset)
                    self.assertEqual(got["snoozed_until"], expected)

    def test_wall_snoozes_choose_the_next_time_in_the_selected_zone(self):
        self.addCleanup(time.tzset)
        self.enterContext(mock.patch.dict(os.environ, {"TZ": "UTC"}))
        time.tzset()
        row = reminders.create(None, "x", iso(timedelta(hours=1)), by="operator")
        for preset, current, expected in (
            ("evening", "2026-03-28T17:59:59+00:00", "2026-03-28T19:00:00+01:00"),
            ("evening", "2026-03-28T18:00:00+00:00", "2026-03-29T19:00:00+02:00"),
            ("evening", "2026-03-28T20:00:00+00:00", "2026-03-29T19:00:00+02:00"),
            ("saturday", "2026-03-28T07:59:59+00:00", "2026-03-28T09:00:00+01:00"),
            ("saturday", "2026-03-28T08:00:00+00:00", "2026-04-04T09:00:00+02:00"),
            ("saturday", "2026-03-28T08:30:00+00:00", "2026-04-04T09:00:00+02:00"),
            ("monday", "2026-03-28T22:00:00+00:00", "2026-03-30T09:00:00+02:00"),
            ("monday", "2026-03-30T06:59:59+00:00", "2026-03-30T09:00:00+02:00"),
            ("monday", "2026-03-30T07:00:00+00:00", "2026-04-06T09:00:00+02:00"),
            ("tomorrow", "2026-03-28T23:10:00+00:00", "2026-03-30T09:00:00+02:00"),
        ):
            with self.subTest(preset=preset, now=current), \
                    mock.patch.object(reminders, "_now", return_value=datetime.fromisoformat(current)):
                got = reminders.snooze(row["id"], by="operator", preset=preset, tz="Europe/Rome")
                self.assertEqual(got["fire_at"], expected)

    def test_calendar_snooze_uses_the_requested_zone_and_dates_an_undated_reminder(self):
        self.addCleanup(time.tzset)
        self.enterContext(mock.patch.dict(os.environ, {"TZ": "UTC"}))
        time.tzset()
        row = reminders.create(None, "x", None, by="operator")
        now = datetime(2026, 3, 28, 23, 10, 42, 900000).astimezone()
        with mock.patch.object(reminders, "_now", return_value=now):
            got = reminders.snooze(row["id"], by="operator", preset="3d", tz="Europe/Rome")
        self.assertEqual((got["status"], got["due_at"], got["fire_at"]),
                         ("open", "2026-04-01T00:10:42+02:00", "2026-04-01T00:10:42+02:00"))

    def test_calendar_snooze_refuses_an_unknown_zone(self):
        row = reminders.create(None, "x", None, by="operator")
        with self.assertRaisesRegex(reminders.Refused, "unknown time zone"):
            reminders.snooze(row["id"], by="operator", preset="1w", tz="Unknown/Zone")

    def test_regression_a_stale_notification_cannot_finish_a_moved_reminder(self):
        """Bug: Done on an old notification completed a reminder moved since; the button sends the firing it showed."""
        row = self.due_now()
        self.fire()
        shown = reminders.get(row["id"])["fired_for"]
        reminders.update(row["id"], by="operator", due_at=iso(timedelta(days=1)))
        with self.assertRaises(reminders.Refused):
            reminders.finish(row["id"], "done", by="operator", fired_for=shown)
        self.assertEqual(reminders.get(row["id"])["status"], "open")

    def test_regression_finished_reminders_leave_after_thirty_days_without_a_new_one(self):
        """Bug: only create() pruned, so the last finished reminder stayed (and kept the entry) forever."""
        row = reminders.create(None, "x", iso(timedelta(hours=1)), by="operator")
        reminders.finish(row["id"], "done", by="operator")
        self.fire(timedelta(days=31))
        self.assertIsNone(reminders.get(row["id"]))

    def test_regression_a_deleted_instance_is_never_recreated_by_its_reminder(self):
        row = reminders.create("gone", "x", iso(timedelta(minutes=5)), by="operator")
        fired, _, notify = self.fire()
        self.assertEqual(fired, 1)
        self.assertEqual(reminders.reminder_of(notify.call_args.args[0]), row["id"])
        fired, wakes, notify = self.fire(timedelta(minutes=17))
        self.assertEqual((fired, wakes), (0, []))
        notify.assert_not_called()
        self.assertFalse((self.inst / "gone").exists())

    # -- trial replays -------------------------------------------------------------------------------------------------
    def test_a_replay_checks_but_never_saves(self):
        self.switch(True)
        replay = broker.ReplayBroker.__new__(broker.ReplayBroker)
        replay.as_of = datetime.now()
        replay._tags = mock.Mock()
        replay._tag = lambda tag: None
        out = broker.ReplayBroker._reminder_create(replay, title="x", due_at=iso(timedelta(hours=1)))
        self.assertIn("set", out)
        self.assertIn("The operator is notified then.", out)
        self.assertNotEqual(out, broker.ReplayBroker._reminder_create(replay, title="x", due_at=iso(timedelta(hours=1))))
        replay.name = INSTANCE
        with self.assertRaises(reminders.Refused):   # a reminder it never had is not "done"
            broker.ReplayBroker._reminder_complete(replay, id="r-20261130-ffffffff", note="x")
        # a reminder finished after the replayed start reads as still open in the replay
        row = reminders.create(INSTANCE, "y", iso(timedelta(hours=2)), by=INSTANCE)
        replay.as_of = datetime.now() + timedelta(seconds=1)
        with mock.patch.object(reminders, "_now", return_value=datetime.now().astimezone() + timedelta(minutes=1)):
            reminders.finish(row["id"], "done", by="operator")
        self.assertIn(f"{row['id']} [open]", broker.ReplayBroker._reminder_list(replay, "active"))
        self.assertEqual(reminders.listing(), [])
        with self.assertRaises(reminders.Refused):
            broker.ReplayBroker._reminder_create(replay, title="x", due_at=iso(-timedelta(hours=1)))

    def test_replay_simulates_reminders_without_dates(self):
        replay = broker.ReplayBroker.__new__(broker.ReplayBroker)
        replay.name = INSTANCE
        replay._tag = mock.Mock()
        undated = reminders.create(INSTANCE, "Undated", None, by=INSTANCE)
        dated = reminders.create(INSTANCE, "Dated", iso(timedelta(hours=2)), by=INSTANCE)
        replay.as_of = datetime.now()
        before = reminders.listing()
        self.assertIn("no date. The operator is not notified.", replay._reminder_create(title="New"))
        self.assertIn("no date. The operator is not notified.", replay._reminder_update(id=dated["id"], due_at=""))
        self.assertIn(f"{undated['id']} [open] Undated — no date", replay._reminder_list())
        self.assertEqual(reminders.listing(), before)
        self.assertEqual(replay._tag.call_args_list, [mock.call("simulated: not saved")] * 2)

    # -- the apps' API -------------------------------------------------------------------------------------------------
    def test_app_lists_creates_snoozes_and_completes(self):
        self.switch(True)
        made = self.get_post("/app/v1/reminders", {"title": "Pay rent", "due_at": iso(timedelta(hours=2)),
                                                   "instance": INSTANCE})["reminder"]
        self.assertEqual((made["created_by"], made["notify_operator"]), ("operator", True))
        got = self.get("/app/v1/reminders")
        self.assertEqual(([r["id"] for r in got["reminders"]], got["open"], got["enabled"]),
                         ([made["id"]], 1, [INSTANCE]))
        self.assertEqual(self.get("/app/v1/instances")["reminders"],
                         {"due": 0, "open": 1, "undated_open": 0, "kept": 1, "enabled": True})
        snoozed = self.get_post(f"/app/v1/reminders/{made['id']}/snooze", {"preset": "tomorrow",
                                                                           "expect_rev": made["rev"]})["reminder"]
        self.assertEqual(snoozed["status"], "snoozed")
        self.error(self.api(f"/app/v1/reminders/{made['id']}/complete", "POST", {"expect_rev": made["rev"]}),
                   409, "refused")
        done = self.get_post(f"/app/v1/reminders/{made['id']}/complete", {"expect_rev": snoozed["rev"]})["reminder"]
        self.assertEqual((done["status"], done["completed_by"]), ("done", "operator"))

    def test_app_splits_undated_rows_by_original_due_time(self):
        path = "/app/v1/reminders"
        dated = self.get_post(path, {"title": "Dated", "due_at": iso(timedelta(minutes=30))})["reminder"]
        undated = self.get_post(path, {"title": "Undated"})["reminder"]
        snoozed = self.get_post(path, {"title": "Snoozed", "due_at": None, "instance": INSTANCE})["reminder"]
        snoozed = self.get_post(f"{path}/{snoozed['id']}/snooze", {"preset": "1h"})["reminder"]
        finished = self.get_post(path, {"title": "Finished", "due_at": ""})["reminder"]
        finished = self.get_post(f"{path}/{finished['id']}/complete", {})["reminder"]
        got = self.get(path)
        self.assertEqual(got["reminders"], [dated, snoozed])
        self.assertTrue(all(r["due_at"] is not None and r["fire_at"] is not None for r in got["reminders"]))
        self.assertEqual(got["undated"], [undated, finished])
        # Regression: a snoozed row kept a null due_at: a released app failed on its Done and never listed it.
        self.assertEqual((snoozed["status"], snoozed["due_at"]), ("open", snoozed["fire_at"]))
        self.assertEqual((got["due"], got["open"], got["undated_open"], got["kept"]), (0, 2, 1, 4))
        self.assertEqual(self.get("/app/v1/instances")["reminders"]["undated_open"], 1)
        self.assertEqual(self.get(f"{path}?instance={INSTANCE}&status=open")["undated"], [])
        self.assertEqual(self.get(f"{path}?status=done")["undated"], [finished])

    def test_app_accepts_timezone_with_every_snooze_preset(self):
        path = "/app/v1/reminders"
        row = self.get_post(path, {"title": "Dated", "due_at": iso(timedelta(hours=1))})["reminder"]
        now = datetime.fromisoformat("2026-03-28T23:10:00+00:00")
        with mock.patch.object(reminders, "_now", return_value=now):
            for preset, expected in (
                ("15m", "2026-03-28T23:25:00+00:00"),
                ("1h", "2026-03-29T00:10:00+00:00"),
                ("3h", "2026-03-29T02:10:00+00:00"),
                ("3d", "2026-04-01T00:10:00+02:00"),
                ("1w", "2026-04-05T00:10:00+02:00"),
                ("tomorrow", "2026-03-30T09:00:00+02:00"),
                ("evening", "2026-03-29T19:00:00+02:00"),
                ("saturday", "2026-04-04T09:00:00+02:00"),
                ("monday", "2026-03-30T09:00:00+02:00"),
            ):
                with self.subTest(preset=preset):
                    got = self.get_post(f"{path}/{row['id']}/snooze",
                                        {"preset": preset, "timezone": "Europe/Rome"})["reminder"]
                    self.assertEqual(got["fire_at"], expected)

    def test_app_update_leaves_an_omitted_due_time_and_clears_null_or_empty(self):
        path = "/app/v1/reminders"
        at = iso(timedelta(hours=1))
        made = self.get_post(path, {"title": "Dated", "due_at": at})["reminder"]
        update = f"{path}/{made['id']}/update"
        self.assertEqual(self.get_post(update, {"title": "Renamed"})["reminder"]["due_at"], at)
        for value in (None, ""):
            with self.subTest(value=value):
                cleared = self.get_post(update, {"due_at": value})["reminder"]
                self.assertEqual((cleared["due_at"], cleared["fire_at"]), (None, None))
                self.assertEqual(self.get_post(update, {"due_at": at})["reminder"]["fire_at"], at)

    def test_app_refuses_an_unknown_instance_and_a_past_time(self):
        self.error(self.api("/app/v1/reminders", "POST", {"title": "x", "due_at": iso(timedelta(hours=1)),
                                                         "instance": "nobody"}), 400, "bad_request")
        self.error(self.api("/app/v1/reminders", "POST", {"title": "x", "due_at": iso(-timedelta(hours=1))}),
                   409, "refused")

    def test_app_update_refuses_notify_operator(self):
        self.switch(True)
        row = self.make()
        url = f"/app/v1/reminders/{row['id']}/update"
        for value in (False, True, None):
            with self.subTest(value=value):
                result = self.api(url, "POST", {"title": "Changed", "notify_operator": value})
                err = self.error(result, 400, "bad_request")
                self.assertIn("notify_operator", err["message"])
        self.assertEqual(reminders.get(row["id"]), row)

    def test_access_grant_switches_reminders(self):
        self.assertFalse(self.get(f"/app/v1/access/{INSTANCE}")["reminders"])
        self.ran.clear()
        with mock.patch("supervisor.actions.run_now", side_effect=lambda args, **k: (self.switch(True), (True, ""))[1]):
            self.get_post(f"/app/v1/access/{INSTANCE}", {"grant": "reminders", "action": "grant"})
        self.assertTrue(core.reminders_enabled(INSTANCE))

    def test_a_reminder_push_carries_its_id_for_the_app(self):
        payload = webpush.apns_payload({"title": "t", "url": reminders.reminder_url("r-20261130-0123abcd")}, 0)
        self.assertEqual(payload["reminder"], "r-20261130-0123abcd")

    def get_post(self, path: str, data: dict) -> dict:
        r = self.api(path, "POST", data)
        self.assertEqual(r.status, 200, r.body)
        return json.loads(r.body)

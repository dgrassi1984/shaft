"""Place reminders: an instance's reminder (or note to itself) that fires when the operator's iPhone reports him
arriving inside a circle, only while that instance may see his location."""
from __future__ import annotations

import io
import threading
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from unittest import mock

from supervisor import broker, core, location, reminder_threads, reminders, webpush
from supervisor.__main__ import main
from supervisor.tests import test_app_api

INSTANCE = "wisp"
SHOP = {"latitude": 45.4642, "longitude": 9.19}          # the circle's centre
NEAR = {"latitude": 45.4651, "longitude": 9.19}          # ~100 m north of it
FAR = {"latitude": 45.4842, "longitude": 9.19}           # ~2.2 km north of it


def now_iso(delta: timedelta = timedelta()) -> str:
    return (datetime.now().astimezone() + delta).isoformat(timespec="seconds")


class PlaceRemindersTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.enterContext(mock.patch.object(core, "log", lambda *_: None))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log", root=self.inst / INSTANCE,
                                    share=True)

    def shaft(self, *args: str) -> None:
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(list(args)), 0)

    def on(self, reminders_on=True, location_on=True) -> None:
        self.shaft("reminders", INSTANCE, "on" if reminders_on else "off")
        self.shaft("location", INSTANCE, "on" if location_on else "off")

    def offered(self) -> set[str]:
        return {s["function"]["name"] for s in self.broker.tool_specs()}

    def make(self, **kw) -> dict:
        args = {"title": "Buy milk", "place": "the shop", **SHOP, **kw}
        r = self.broker.call("reminder_on_arrival", args)
        self.assertTrue(r["ok"], r)
        return reminders.listing(INSTANCE)[0]

    def report(self, where: dict, kind="arrived", at: str | None = None, platform="ios", accuracy=30.0) -> dict:
        return location.record({"kind": kind, "at": at or now_iso(), "accuracy_m": accuracy, **where}, "phone",
                               platform)

    # -- the switches ----------------------------------------------------------------------------------------------
    def test_offered_only_with_reminders_and_location_both_on(self):
        self.on(reminders_on=True, location_on=False)
        self.assertNotIn("reminder_on_arrival", self.offered())
        r = self.broker.call("reminder_on_arrival", {"title": "x", "place": "y", **SHOP})
        self.assertFalse(r["ok"])
        self.assertIn("location", r["error"])
        self.on()
        self.assertIn("reminder_on_arrival", self.offered())

    def test_checks_the_circle(self):
        self.on()
        for bad in ({"latitude": 91}, {"longitude": "9.1"}, {"radius_m": 50}, {"radius_m": True}, {"place": ""}):
            r = self.broker.call("reminder_on_arrival", {"title": "x", "place": "y", **SHOP, **bad})
            self.assertFalse(r["ok"], bad)
        self.assertEqual(reminders.listing(), [])

    def test_creation_warns_only_when_background_detection_is_unavailable(self):
        self.on()
        for state, fix in ((None, ""), ("on", ""), ("off", "turn on Share my location with Always"),
                           ("permission", "set the iOS location permission to Always")):
            with self.subTest(state=state):
                if state:
                    location.set_background(state, "phone")
                r = self.broker.call("reminder_on_arrival", {"title": "x", "place": "the shop", **SHOP})
                self.assertTrue(r["ok"], r)
                if fix:
                    self.assertIn("cannot detect arrivals now", r["result"])
                    self.assertIn("only if he writes from it when there", r["result"])
                    self.assertIn("SHAFT on the iPhone › Settings › Location", r["result"])
                    self.assertIn(fix, r["result"])
                else:
                    self.assertNotIn("cannot detect arrivals", r["result"])
        self.assertEqual(len(reminders.listing(INSTANCE)), 4)

    def test_list_warns_once_at_the_end_only_for_waiting_places(self):
        self.on()
        location.set_background("off", "phone")
        self.assertNotIn("cannot detect arrivals", self.broker.call("reminder_list", {})["result"])
        self.make()
        self.make(title="Also buy bread")
        said = self.broker.call("reminder_list", {})["result"]
        self.assertEqual(said.count("cannot detect arrivals now"), 1)
        self.assertIn("cannot detect arrivals now", said.splitlines()[-1])
        self.report(NEAR)
        self.assertNotIn("cannot detect arrivals", self.broker.call("reminder_list", {})["result"])

    def test_replay_creation_and_list_use_background_as_of_and_do_not_create(self):
        self.on()
        self.make()
        location.set_background("permission", "phone")
        at = datetime.fromisoformat(location.background()["at"])
        replay = broker.ReplayBroker(INSTANCE, self.sup, {}, self.sup / "replay.log",
                                     state_root=self.inst / INSTANCE, start_commit="", as_of=at,
                                     cache={}, cache_lock=threading.Lock(), billed=INSTANCE,
                                     tools_log=self.sup / "tools.log")
        for as_of, warning in ((at - timedelta(microseconds=1), False), (at, True)):
            replay.as_of = as_of
            self.assertEqual("cannot detect arrivals now" in replay._reminder_on_arrival("x", "the shop", **SHOP),
                             warning)
            self.assertEqual("cannot detect arrivals now" in replay._reminder_list(), warning)
        self.assertEqual(len(reminders.listing(INSTANCE)), 1)

    # -- firing --------------------------------------------------------------------------------------------------------
    def test_regression_an_arrival_inside_fires_it_at_once_for_the_web_pass(self):
        self.on()
        row = self.make()
        self.assertIsNone(row["due_at"])
        self.assertEqual(row["place"]["radius_m"], reminders.DEFAULT_RADIUS_M)
        self.report(FAR)
        self.assertIsNone(reminders.get(row["id"])["fired_for"], "a report 2 km away fired it")
        webpush.notify.assert_not_called()
        self.report(NEAR)
        webpush.notify.assert_called_once()
        self.assertEqual(reminders.reminder_of(webpush.notify.call_args.args[0]), row["id"])
        fired = reminders.get(row["id"])
        self.assertIsNotNone(fired["fired_for"], "an arrival inside the circle did not fire it")
        self.assertEqual(fired["due_at"], fired["fired_for"])
        self.assertIsNotNone(fired["arrived_at"])
        # the web pass claims it right away: no wait for the scheduler's tick
        claimed = reminders.claim_untold(datetime.now().astimezone())
        self.assertEqual([r["id"] for r in claimed], [row["id"]])
        self.assertIn("the shop", reminders._instance_note(claimed[0]))
        # it fires once: a second arrival changes nothing
        self.report(NEAR)
        self.assertEqual(reminders.get(row["id"])["fired_for"], fired["fired_for"])
        webpush.notify.assert_called_once()

    def test_the_mac_a_departure_a_late_report_or_location_off_never_fire_it(self):
        self.on()
        row = self.make()
        self.report(NEAR, platform="macos")
        self.report(NEAR, kind="left")
        self.report(NEAR, at=now_iso(-reminders.ARRIVAL_FRESH - timedelta(minutes=5)))
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        self.shaft("location", INSTANCE, "off")
        self.report(NEAR)
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        self.assertEqual(location.state([INSTANCE])["places"], [], "a place watched for an instance that is off")
        self.shaft("location", INSTANCE, "on")
        self.assertEqual([p["id"] for p in location.state([INSTANCE])["places"]], [row["id"]])
        self.report(NEAR)
        self.assertIsNotNone(reminders.get(row["id"])["fired_for"])
        self.assertEqual(location.state([INSTANCE])["places"], [], "a fired place still watched")

    def test_a_note_to_itself_never_pushes_the_operator(self):
        self.on()
        row = self.make(for_operator=False)
        self.assertFalse(row["notify_operator"])
        self.report(NEAR)
        webpush.notify.assert_not_called()
        fired = reminders.get(row["id"])
        self.assertFalse(reminders._needs_push({**fired, "told_for": None, "pushed_for": None}))
        self.assertIn("note to yourself", reminders._instance_note(fired))

    def test_regression_made_while_he_is_there_fires_only_after_he_leaves_and_comes_back(self):
        self.on()
        self.report(NEAR)
        row = self.make()
        self.report(NEAR, kind="moved")
        self.assertIsNone(reminders.get(row["id"])["fired_for"], "fired while he never left")
        self.report(NEAR, kind="left")
        self.report(NEAR)
        self.assertIsNotNone(reminders.get(row["id"])["fired_for"])

    def test_a_coarse_fix_never_fires_but_the_phones_region_entry_does(self):
        self.on()
        row = self.make()
        self.report(SHOP, accuracy=1000.0)
        self.assertIsNone(reminders.get(row["id"])["fired_for"], "a 1 km fix fired a 200 m circle")
        self.report(SHOP, accuracy=200.0)   # the iPhone's region entry: the circle's centre, its radius as accuracy
        self.assertIsNotNone(reminders.get(row["id"])["fired_for"])

    def test_reopen_waits_again_and_a_snooze_is_not_worded_as_an_arrival(self):
        self.on()
        row = self.make()
        self.report(NEAR)
        fired = reminders.get(row["id"])
        snoozed = reminders.snooze(row["id"], by="operator", preset="1h")
        with reminders._store() as rows:
            raw = dict(rows[row["id"]])
        self.assertIn("reports him at", reminders._instance_note({**raw, "status": "open",
                                                                  "fired_for": raw["due_at"]}))
        self.assertNotIn("reports him at", reminders._instance_note({**raw, "fired_for": snoozed["fire_at"]}))
        reminders.finish(row["id"], "done", by="operator")
        again = reminders.reopen(row["id"], by="operator")
        self.assertIsNone(again["due_at"])
        self.assertIsNone(again["arrived_at"])
        self.assertEqual(reminders._claim_due(datetime.now().astimezone() + timedelta(hours=2)), [],
                         "a reopened place reminder fired again without an arrival")
        self.assertIsNotNone(fired["arrived_at"])

    def test_the_run_log_never_holds_the_coordinates(self):
        self.on()
        self.make()
        log = (self.sup / "broker.log").read_text()
        self.assertIn("reminder_on_arrival", log)
        self.assertNotIn(str(SHOP["latitude"]), log)
        self.assertNotIn("the shop", log)

    def test_already_there_is_said_and_time_changes_are_refused_before_arrival(self):
        self.on()
        self.report(NEAR)
        r = self.broker.call("reminder_on_arrival", {"title": "x", "place": "the shop", **SHOP})
        self.assertTrue(r["ok"], r)
        self.assertIn("already", r["result"])
        rid = reminders.listing(INSTANCE)[0]["id"]
        self.assertFalse(self.broker.call("reminder_update", {"id": rid, "due_at": now_iso(timedelta(hours=1))})["ok"])
        with self.assertRaises(reminders.Refused):
            reminders.snooze(rid, by="operator", preset="1h")
        self.assertIn("fires when he arrives at the shop", self.broker.call("reminder_list", {})["result"])

    def test_the_app_api_returns_places_and_fires_on_a_report(self):
        self.on()
        row = self.make()
        state = self.get("/app/v1/location")
        self.assertEqual([p["id"] for p in state["places"]], [row["id"]])
        r = self.api("/app/v1/location", "POST", {"kind": "moved", "at": now_iso(), "accuracy_m": 65.0, **NEAR})
        self.assertEqual(r.status, 200, r.body)
        self.assertIsNotNone(reminders.get(row["id"])["fired_for"])

    def test_counts_with_reminder_create_per_run(self):
        self.on()
        for i in range(broker.REMINDER_CREATES_PER_RUN):
            self.assertTrue(self.broker.call("reminder_on_arrival",
                                             {"title": f"x{i}", "place": "p", **SHOP})["ok"])
        r = self.broker.call("reminder_create", {"title": "y", "due_at": now_iso(timedelta(hours=1))})
        self.assertFalse(r["ok"])

    def test_thread_note_for_a_place_names_it(self):
        self.on()
        row = self.make()
        self.report(NEAR)
        fired = reminders.get(row["id"])
        self.assertIn("the shop", reminders._instance_note(fired, threaded=True))
        self.assertTrue(callable(reminder_threads.run_pass))

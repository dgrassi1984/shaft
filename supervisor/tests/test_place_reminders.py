"""Arrival, departure and car reminders fire for the instance while it has location access."""
from __future__ import annotations

import io
import json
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

    def make(self, tool="reminder_on_arrival", **kw) -> dict:
        args = {"title": "Buy milk", "place": "the shop", **SHOP, **kw}
        r = self.broker.call(tool, args)
        self.assertTrue(r["ok"], r)
        return reminders.listing(INSTANCE)[0]

    def report(self, where: dict, kind="arrived", at: str | None = None, platform="ios", accuracy=30.0) -> dict:
        return location.record({"kind": kind, "at": at or now_iso(), "accuracy_m": accuracy, **where}, "phone",
                               platform)

    # -- the switches ----------------------------------------------------------------------------------------------
    def test_offered_only_with_reminders_and_location_both_on(self):
        for reminders_on, location_on in ((True, False), (False, True), (True, True)):
            self.on(reminders_on, location_on)
            self.broker.counts.clear()
            for tool in broker.LOCATION_REMINDER_TOOLS:
                with self.subTest(tool=tool, reminders_on=reminders_on, location_on=location_on):
                    enabled = reminders_on and location_on
                    self.assertEqual(tool in self.offered(), enabled)
                    if not enabled:
                        args = {"title": "x"}
                        if tool in broker.PLACE_REMINDER_TOOLS:
                            args.update(place="the shop", **SHOP)
                        result = self.broker.call(tool, args)
                        self.assertFalse(result["ok"])
                        self.assertIn("location" if reminders_on else "switched on", result["error"])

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
        left = replay.call("reminder_on_leaving", {"title": "x", "place": "the shop", **SHOP})
        car = replay.call("reminder_in_car", {"title": "x", "for_operator": False})
        self.assertTrue(left["ok"], left)
        self.assertTrue(car["ok"], car)
        self.assertIn("fires when he leaves the shop", left["result"])
        self.assertIn("cannot detect departures", left["result"])
        self.assertIn("fires when he gets in the car", car["result"])
        self.assertIn("In the car", car["result"])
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

    def test_departure_when_he_is_already_there(self):
        self.on()
        self.report(NEAR, at=now_iso(-timedelta(minutes=2)))
        made = datetime.now().astimezone() - timedelta(minutes=1)
        with mock.patch.object(reminders, "_now", return_value=made):
            row = self.make("reminder_on_leaving")
        self.assertEqual(row["moment"], "leave")
        self.assertEqual([p["moment"] for p in reminders.places()], ["leave"])
        self.report(NEAR, kind="moved")
        self.report(NEAR, kind="left", platform="macos")
        self.report(NEAR, kind="left", at=now_iso(-timedelta(minutes=2)))
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        self.shaft("location", INSTANCE, "off")
        self.report(NEAR, kind="left")
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        self.shaft("location", INSTANCE, "on")
        event = self.report(NEAR, kind="left")
        fired = reminders.get(row["id"])
        self.assertEqual(fired["arrived_at"], event["at"])
        self.assertEqual(fired["due_at"], fired["fired_for"])
        self.assertIn("he left the shop", reminders._instance_note(fired))
        self.report(FAR, kind="left")
        webpush.notify.assert_called_once()
        self.assertEqual(reminders.places(), [])

    def test_departure_waits_to_see_him_there_then_a_distant_fix_can_confirm_he_left(self):
        self.on()
        made = datetime.now().astimezone() - reminders.ARRIVAL_FRESH - timedelta(minutes=2)
        with mock.patch.object(reminders, "_now", return_value=made):
            row = self.make("reminder_on_leaving", for_operator=False)
        self.report(FAR, kind="left")
        self.report(NEAR, kind="left")
        self.report(NEAR, platform="macos")
        self.report(NEAR, at=now_iso(-reminders.ARRIVAL_FRESH - timedelta(minutes=1)))
        self.report(FAR, kind="left")
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        self.report(NEAR, at=now_iso(-timedelta(minutes=1)))
        self.report(FAR, kind="left", at=now_iso(-timedelta(minutes=2)))
        self.report(FAR, kind="left", accuracy=4000.0)
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        self.report(FAR, kind="left")
        self.assertIn("Your note to yourself", reminders._instance_note(reminders.get(row["id"])))
        webpush.notify.assert_not_called()
        log = (self.sup / "broker.log").read_text()
        self.assertIn("reminder_on_leaving", log)
        self.assertNotIn(str(SHOP["latitude"]), log)
        self.assertNotIn("the shop", log)

    def test_a_whole_visit_since_the_wait_began_is_a_departure(self):
        """iOS often tells of a visit only once it is over: he was never seen there, yet he came and left."""
        self.on()
        made = datetime.now().astimezone() - timedelta(minutes=20)
        with mock.patch.object(reminders, "_now", return_value=made):
            row = self.make("reminder_on_leaving")
        visit = {"kind": "left", "at": now_iso(-timedelta(minutes=1)), "accuracy_m": 30.0}
        location.record({**visit, **NEAR, "arrived_at": now_iso(-timedelta(minutes=25))}, "phone", "ios")
        location.record({**visit, **FAR, "arrived_at": now_iso(-timedelta(minutes=10))}, "phone", "ios")
        self.assertIsNone(reminders.get(row["id"])["fired_for"])
        location.record({**visit, **NEAR, "at": now_iso(), "arrived_at": now_iso(-timedelta(minutes=10))}, "phone",
                        "ios")
        self.assertIsNotNone(reminders.get(row["id"])["fired_for"])

    def test_a_phone_clock_ahead_does_not_fire_a_car_reminder_made_later(self):
        self.on()
        now = datetime.now().astimezone()
        with mock.patch.object(reminders, "_now", return_value=now + timedelta(seconds=30)):
            self.assertTrue(self.broker.call("reminder_in_car", {"title": "Bring a bag"})["ok"])
        self.assertEqual(reminders.in_car(now + timedelta(minutes=2), now=now), [])

    # -- the review of the moments (PR 683) --------------------------------------------------------------------------
    def clock(self) -> None:
        self.t = datetime.now().astimezone()
        for module in (reminders, location):
            self.enterContext(mock.patch.object(module, "_now", side_effect=lambda: self.t))

    def note(self, tool="reminder_in_car", **kw) -> dict:
        self.broker.counts.clear()
        before = {r["id"] for r in reminders.listing(INSTANCE, "all")}
        r = self.broker.call(tool, {"title": "Check", "for_operator": False, **kw})
        self.assertTrue(r["ok"], r)
        return next(r for r in reminders.listing(INSTANCE) if r["id"] not in before)

    def fires(self, row: dict) -> bool:
        return bool(reminders.get(row["id"])["fired_for"])

    def later(self, **kw) -> str:
        self.t += timedelta(**kw)
        return self.t.isoformat()

    def test_regression_its_own_notes_wake_it_once_in_half_an_hour_and_ten_times_a_day(self):
        self.on()
        self.clock()
        fired = 0
        for _ in range(30):                          # a connection a minute, and it asks again each time
            row = self.note() if not reminders.car_waiting() else row
            location.set_car(self.later(minutes=1), "phone")
            fired += self.fires(row)
        self.assertEqual(fired, 1)
        self.assertTrue(reminders.car_waiting())     # the one past the limit still waits
        location.set_car(self.later(minutes=2), "phone")
        self.assertTrue(self.fires(row))
        for n in range(3, 13):
            row = self.note() if not reminders.car_waiting() else row
            location.set_car(self.later(minutes=31), "phone")
            self.assertEqual(self.fires(row), n <= 10, n)
        mine = reminders.create_moment(INSTANCE, "Bring a bag", moment="car", at_place=None, notify_operator=True)
        location.set_car(self.later(minutes=1), "phone")
        self.assertTrue(self.fires(mine))            # the operator's reminders have no limit
        self.assertFalse(self.fires(row))
        location.set_car(self.later(hours=24), "phone")
        self.assertTrue(self.fires(row))

    def test_regression_a_border_crossed_again_and_again_wakes_it_once_and_other_moments_still_do(self):
        self.on()
        self.clock()
        circle = {"accuracy": 200.0}
        for tool, kinds in (("reminder_on_leaving", ("moved", "left")), ("reminder_on_arrival", ("left", "moved"))):
            fired = 0
            for i in range(20):
                if not reminders.places():
                    row = self.note(tool, place="home", **{**SHOP, "latitude": SHOP["latitude"] + i % 2 * 0.0005})
                for kind in kinds:
                    self.later(seconds=30)
                    self.report({k: row["place"][k] for k in SHOP}, kind=kind, at=self.t.isoformat(), **circle)
                fired += self.fires(row)
            self.assertEqual(fired, 1, tool)
            reminders.finish(row["id"], "cancelled", by="operator")
        other = self.note("reminder_on_leaving", place="gym", **FAR)
        self.later(seconds=30)
        self.report(FAR, at=self.t.isoformat(), **circle)
        self.later(seconds=30)
        self.report(FAR, kind="left", at=self.t.isoformat(), **circle)
        self.assertTrue(self.fires(other))

    def test_regression_location_switched_off_after_the_firing_tells_the_instance_nothing(self):
        self.on()
        self.clock()
        rows = [self.note(), self.note(for_operator=True)]
        location.set_car(self.later(minutes=1), "phone")
        self.assertTrue(all(self.fires(r) for r in rows))
        self.shaft("location", INSTANCE, "off")
        with mock.patch.object(reminder_threads, "_tell") as tell, mock.patch.object(reminders, "_to_inbox") as inbox:
            reminder_threads.run_pass(self.t)
            self.later(minutes=11)
            reminders.fire_due(self.t)
        tell.assert_not_called()
        inbox.assert_not_called()
        webpush.notify.assert_called_once()          # his own notification tells him, not the instance

    def test_regression_with_location_off_the_list_shows_no_place_nor_moment(self):
        self.on()
        self.clock()
        waiting = [self.note(tool, place="the shop", **SHOP) for tool in broker.PLACE_REMINDER_TOOLS]
        waiting.append(self.note())
        gone = self.note(title="Bring a bag")
        location.set_car(self.later(minutes=1), "phone")
        with reminders._store(True) as rows:         # fired by hand: the four above went by the same connection
            rows[waiting[2]["id"]].update(arrived_at=None, due_at=None, fired_for=None)
        moment = reminders.get(gone["id"])["fire_at"]
        self.assertIn("45.4642", self.broker.call("reminder_list", {})["result"])
        self.shaft("location", INSTANCE, "off")
        location.set_background("off", "phone")
        shown = [self.broker.call("reminder_list", {"status": "all"})["result"]]
        shown.append(self.broker.call("reminder_update", {"id": gone["id"], "title": "Bring two bags"})["result"])
        shown.append(self.broker.call("reminder_update", {"id": waiting[0]["id"], "body": "x"})["result"])
        refused = self.broker.call("reminder_update", {"id": waiting[1]["id"], "due_at": now_iso(timedelta(hours=1))})
        self.assertFalse(refused["ok"])
        shown.append(refused["error"])
        for text in shown:
            for secret in ("the shop", "45.46", "9.19", " m)", "car", "leaves", "arrives", moment[11:16], "iPhone"):
                self.assertNotIn(secret, text)
        self.assertEqual(shown[0].count("you cannot see while your location access is off"), 3)

    def test_regression_leaving_the_small_circle_does_not_leave_the_large_one_around_it(self):
        self.on()
        self.clock()
        self.report(SHOP, at=self.t.isoformat())
        self.later(seconds=1)
        small = self.note("reminder_on_leaving", place="home", **SHOP, radius_m=100, for_operator=True)
        large = self.note("reminder_on_leaving", place="town", **SHOP, radius_m=2000, for_operator=True)
        back = self.note("reminder_on_arrival", place="town", **SHOP, radius_m=2000, for_operator=True)
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat(), accuracy=100.0)
        self.assertEqual([self.fires(r) for r in (small, large, back)], [True, False, False])
        self.later(minutes=1)
        self.report({**SHOP, "latitude": SHOP["latitude"] + 0.009}, at=self.t.isoformat())     # 1 km away, in town
        self.assertFalse(self.fires(back))           # it never saw him leave town
        self.later(minutes=1)
        location.record({"kind": "left", "at": self.t.isoformat(), "accuracy_m": 30.0, **NEAR,
                         "arrived_at": (self.t - timedelta(seconds=30)).isoformat()}, "phone", "ios")
        self.assertFalse(self.fires(large))          # nor does a visit ending in town
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat(), accuracy=2000.0)
        self.assertTrue(self.fires(large))
        self.later(minutes=1)
        self.report(SHOP, kind="moved", at=self.t.isoformat(), accuracy=2000.0)
        self.assertTrue(self.fires(back))

    def test_leaving_the_large_circle_leaves_the_small_one_in_it_and_entering_it_does_not_enter_the_small(self):
        self.on()
        self.clock()
        inner = self.note("reminder_on_arrival", place="home", **SHOP, radius_m=100)
        outer = self.note("reminder_on_arrival", place="block", **SHOP, radius_m=200)
        self.later(minutes=1)
        self.report(SHOP, kind="moved", at=self.t.isoformat(), accuracy=200.0)
        self.assertEqual([self.fires(inner), self.fires(outer)], [False, True])
        self.later(minutes=1)
        self.report(SHOP, kind="moved", at=self.t.isoformat(), accuracy=100.0)
        self.assertFalse(self.fires(inner))          # the same moment within half an hour: it waits for the next
        self.later(minutes=31)
        leave = [self.note("reminder_on_leaving", place="home", **SHOP, radius_m=r) for r in (100, 200)]
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat(), accuracy=200.0)
        self.assertEqual([self.fires(r) for r in leave], [True, True])

    def test_regression_a_fired_car_reminder_moved_to_tomorrow_is_not_worded_as_the_car(self):
        self.on()
        self.clock()
        row = self.note(for_operator=True)
        location.set_car(self.later(minutes=1), "phone")
        self.assertIn("got in the car", reminders._instance_note(reminders.get(row["id"])))
        reminders.update(row["id"], by=INSTANCE, instance=INSTANCE,
                         due_at=(self.t + timedelta(days=1)).isoformat(timespec="seconds"))
        self.shaft("location", INSTANCE, "off")      # a time he set is told whatever his location switch says
        self.later(days=1, seconds=5)
        with mock.patch.object(reminder_threads, "_tell") as tell:
            reminders.fire_due(self.t)
            reminder_threads.run_pass(self.t)
        tell.assert_called_once()
        note = reminders._instance_note(tell.call_args.args[1])
        self.assertIn("is due now", note)
        self.assertNotIn("in the car", note)

        reminders.finish(row["id"], "done", by="operator")
        due = reminders.get(row["id"])["due_at"]
        self.assertEqual(reminders.reopen(row["id"], by="operator")["due_at"], due)

    def test_regression_its_own_note_cannot_be_moved_to_a_time(self):
        """PR 683, second review: moved a minute ahead after each firing, one note woke it 20 more times uncounted."""
        self.on()
        self.clock()
        row = self.note()
        location.set_car(self.later(minutes=1), "phone")
        self.assertNotIn("reminder_update", reminders._instance_note(reminders.get(row["id"])))
        due = (self.t + timedelta(minutes=1)).isoformat(timespec="seconds")
        r = self.broker.call("reminder_update", {"id": row["id"], "due_at": due})
        self.assertFalse(r["ok"])
        self.assertIn("takes no time", r["error"])
        self.assertTrue(self.broker.call("reminder_update", {"id": row["id"], "title": "Check again"})["ok"])

    def test_regression_made_after_entering_a_larger_circle_he_is_not_yet_in_the_small_one(self):
        self.on()
        self.clock()
        outer = self.note("reminder_on_arrival", place="block", **SHOP, radius_m=200, for_operator=True)
        self.later(minutes=1)
        self.report(SHOP, kind="moved", at=self.t.isoformat(), accuracy=200.0)
        self.assertTrue(self.fires(outer))
        self.later(seconds=1)
        leave = self.note("reminder_on_leaving", place="home", **SHOP, radius_m=100, for_operator=True)
        arrive = self.note("reminder_on_arrival", place="home", **SHOP, radius_m=100, for_operator=True)
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat(), accuracy=200.0)
        self.assertFalse(self.fires(leave))
        self.later(minutes=1)
        self.report(SHOP, kind="moved", at=self.t.isoformat(), accuracy=100.0)
        self.assertTrue(self.fires(arrive))
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat(), accuracy=100.0)
        self.assertTrue(self.fires(leave))

    def test_regression_a_coarse_visit_end_does_not_leave_a_circle_over_200_m(self):
        self.on()
        self.clock()
        self.report(SHOP, at=self.t.isoformat())
        self.later(seconds=1)
        rows = [self.note("reminder_on_leaving", place="x", **SHOP, radius_m=r, for_operator=True)
                for r in (200, 300, 500)]
        self.later(minutes=1)
        location.record({"kind": "left", "at": self.t.isoformat(), "accuracy_m": 300.0, **NEAR,
                         "arrived_at": (self.t - timedelta(minutes=30)).isoformat()}, "phone", "ios")
        self.assertEqual([self.fires(r) for r in rows], [True, False, False])

    def test_regression_a_late_fix_from_before_he_left_is_not_an_arrival(self):
        self.on()
        self.clock()
        self.report(SHOP, at=self.t.isoformat())
        self.later(seconds=1)
        row = self.note("reminder_on_arrival", place="home", **SHOP, for_operator=True)
        inside = self.later(minutes=1)
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat())
        self.report(SHOP, kind="moved", at=inside)
        self.assertFalse(self.fires(row))
        self.later(minutes=1)
        self.report(SHOP, at=self.t.isoformat())
        self.assertTrue(self.fires(row))

    def test_with_location_off_a_snoozed_reminder_since_done_does_not_show_its_moment(self):
        self.on()
        self.clock()
        row = self.note(for_operator=True)
        location.set_car(self.later(minutes=1), "phone")
        moment = reminders.get(row["id"])["due_at"]
        snoozed = reminders.snooze(row["id"], by="operator", preset="1h")["fire_at"]
        self.shaft("location", INSTANCE, "off")
        self.assertIn(snoozed, self.broker.call("reminder_list", {})["result"])
        self.later(hours=1, seconds=5)
        reminders.fire_due(self.t)
        reminders.finish(row["id"], "done", by="operator")
        self.assertNotIn(moment, self.broker.call("reminder_list", {"status": "all"})["result"])

    def test_a_deletion_while_a_connection_is_being_handled_stops_it_firing(self):
        self.on()
        self.clock()
        row = self.note()
        at = self.later(minutes=1)
        real = reminders.in_car

        def deleted_first(*args):
            location.forget()
            return real(*args)
        with mock.patch.object(reminders, "in_car", side_effect=deleted_first):
            location.set_car(at, "phone")
        self.assertFalse(self.fires(row))
        self.assertIsNone(location.car())

    def test_an_arrival_waiting_for_him_to_leave_is_watched_as_a_departure_until_he_has(self):
        """A 500 m circle: no visit's end says he left it, so the iPhone must report that very edge."""
        self.on()
        self.clock()
        self.report(SHOP, at=self.t.isoformat())
        self.later(seconds=1)
        row = self.note("reminder_on_arrival", place="office", **SHOP, radius_m=500)
        self.assertEqual([p["moment"] for p in reminders.places()], ["leave"])
        self.later(minutes=1)
        self.report(SHOP, kind="left", at=self.t.isoformat(), accuracy=500.0)
        self.assertEqual([p["moment"] for p in reminders.places()], ["arrive"])
        self.later(minutes=1)
        self.report(SHOP, kind="moved", at=self.t.isoformat(), accuracy=500.0)
        self.assertTrue(self.fires(row))

    def test_one_car_connection_sends_one_notification_for_all_its_reminders(self):
        self.on()
        self.clock()
        rows = [self.note(for_operator=True, title=t) for t in ("Bring a bag", "Call the office")]
        self.note()
        webpush.notify.return_value = []
        webpush.notify.side_effect = OSError("no network")
        location.set_car(self.later(minutes=1), "phone")
        self.assertEqual(webpush.notify.call_count, 1)
        webpush.notify.side_effect, webpush.notify.return_value = None, ["phone"]
        self.later(minutes=2)
        reminders.fire_due(self.t)                   # the retry groups them too
        reminders.fire_due(self.t)
        self.assertEqual(webpush.notify.call_count, 2)
        event = webpush.notify.call_args.args[0]
        self.assertEqual(event["title"], "2 reminders")
        self.assertEqual(event["body"], f"{INSTANCE}: Bring a bag. {INSTANCE}: Call the office")
        self.assertIs(event["grouped"], True)
        self.assertNotIn("reminder_at", event)
        self.assertEqual(reminders.reminder_of(event), rows[0]["id"])

    def test_forgetting_the_location_forgets_the_car(self):
        self.on()
        location.set_car(now_iso(), "phone")
        self.assertIsNotNone(location.car())
        location.forget()
        self.assertIsNone(location.car())

    def test_car_connection_only_fires_waiting_reminders_made_before_it(self):
        self.on()
        at = datetime.now().astimezone()
        with mock.patch.object(reminders, "_now", return_value=at - timedelta(seconds=2)):
            result = self.broker.call("reminder_in_car", {"title": "Bring a bag"})
            before = reminders.listing(INSTANCE)[0]
        self.assertIn("Settings › Location › In the car", result["result"])
        with mock.patch.object(reminders, "_now", return_value=at + timedelta(seconds=1)):
            result = self.broker.call("reminder_in_car", {"title": "Check the route", "for_operator": False})
            after = next(r for r in reminders.listing(INSTANCE) if r["id"] != before["id"])
        self.assertIsNone(before["place"])
        self.assertIsNone(before["due_at"])
        self.assertEqual(before["moment"], "car")
        self.assertEqual(reminders.places(), [])
        self.assertTrue(reminders.car_waiting())
        self.shaft("location", INSTANCE, "off")
        self.assertFalse(reminders.car_waiting())
        self.assertEqual(reminders.in_car(at, now=at), [])
        self.shaft("location", INSTANCE, "on")
        self.assertEqual(reminders.in_car(at, now=at + timedelta(minutes=11)), [])
        path = "/app/v1/location/car"
        for _ in range(2):
            response = self.api(path, "POST", {"at": at.isoformat()})
            self.assertEqual(response.status, 200, response.body)
            self.assertTrue(json.loads(response.body)["car_waiting"])
        self.assertEqual(reminders.in_car(at, now=at), [])
        self.assertIsNone(reminders.get(after["id"])["fired_for"])
        fired = reminders.get(before["id"])
        self.assertEqual(fired["due_at"], fired["fired_for"])
        self.assertEqual(fired["arrived_at"], at.isoformat())
        note = reminders._instance_note(fired)
        self.assertIn("got in the car", note)
        self.assertIn("send_message", note)
        self.assertIn("short notification", note)
        webpush.notify.assert_called_once()
        result = self.broker.call("reminder_in_car", {"title": "Check the directions"})
        self.assertTrue(result["ok"], result)
        self.assertNotIn("In the car", result["result"])

    def test_new_moments_refuse_time_changes_while_waiting_and_reopen_waiting(self):
        self.on()
        made = datetime.now().astimezone() - timedelta(minutes=1)
        with mock.patch.object(reminders, "_now", return_value=made):
            leave = self.make("reminder_on_leaving")
            result = self.broker.call("reminder_in_car", {"title": "Bring a bag"})
            self.assertTrue(result["ok"], result)
        car = next(r for r in reminders.listing(INSTANCE) if r["moment"] == "car")
        for row, phrase in ((leave, "fires when he leaves the shop"), (car, "fires when he gets in the car")):
            rid = row["id"]
            self.assertIn(phrase, self.broker.call("reminder_list", {})["result"])
            with self.assertRaisesRegex(reminders.Refused, phrase):
                reminders.snooze(rid, by="operator", preset="1h")
            with self.assertRaisesRegex(reminders.Refused, phrase):
                reminders.update(rid, by="operator", due_at=now_iso(timedelta(hours=1)))
            reminders.finish(rid, "done", by="operator")
            again = reminders.reopen(rid, by="operator")
            self.assertIsNone(again["due_at"])
            self.assertIsNone(again["arrived_at"])
        self.assertEqual(reminders.in_car(made + timedelta(seconds=1)), [])

    def test_legacy_rows_have_no_moment_and_still_fire(self):
        self.on()
        arrival = self.make()
        timed = reminders.create(INSTANCE, "Buy bread", now_iso(timedelta(hours=1)), by=INSTANCE)
        with reminders._store(True) as rows:
            for row in rows.values():
                row.pop("moment")
        self.assertEqual([p["moment"] for p in reminders.places()], ["arrive"])
        self.assertIsNone(reminders.get(timed["id"])["moment"])
        self.report(NEAR)
        self.assertIsNotNone(reminders.get(arrival["id"])["fired_for"])
        self.assertIsNone(reminders.get(timed["id"])["fired_for"])

    def test_thread_note_for_a_place_names_it(self):
        self.on()
        row = self.make()
        self.report(NEAR)
        fired = reminders.get(row["id"])
        self.assertIn("the shop", reminders._instance_note(fired, threaded=True))
        self.assertTrue(callable(reminder_threads.run_pass))

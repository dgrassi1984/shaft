"""The operator's location: the store (checks, retention, forgetting), what an instance is told and when (the per-instance
switch, battery exams, trial replays), the broker's GET /location, the CLI, the app API and the template's prompts."""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
import urllib.request
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import broker, core, location
from supervisor.__main__ import main
from supervisor.tests import test_app_api

INSTANCE = "wisp"


def iso(delta: timedelta = timedelta()) -> str:
    return (datetime.now().astimezone() + delta).isoformat(timespec="seconds")


def report(**kw) -> dict:
    return {"latitude": 45.464211, "longitude": 9.190005, "accuracy_m": 35.0, "at": iso(-timedelta(minutes=8)),
            "kind": "arrived", "place": {"name": "Casa", "address": "Via Torino 1", "locality": "Milano",
                                         "country": "Italy"}, **kw}


class LocationTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.logged: list[str] = []
        self.enterContext(mock.patch.object(core, "log", self.logged.append))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log", root=self.inst / INSTANCE,
                                    share=True)

    def switch(self, on: bool) -> str:
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["location", INSTANCE, "on" if on else "off"]), 0)
        return out.getvalue()

    # -- the store ---------------------------------------------------------------------------------------------------
    def test_checks_refuse_what_a_device_should_never_send(self):
        bad = [({"extra": 1}, "unknown field"), ({"kind": "teleported"}, "kind"),
               ({"latitude": 91}, "latitude"), ({"longitude": True}, "longitude"),
               ({"accuracy_m": float("nan")}, "accuracy_m"), ({"latitude": 10 ** 400}, "latitude"),
               ({"longitude": float("inf")}, "longitude"), ({"at": "2026-12-04T09:00:00"}, "offset"),
               ({"at": iso(timedelta(hours=1))}, "future"), ({"at": iso(-timedelta(days=8))}, "older"),
               ({"arrived_at": iso(-timedelta(hours=1))}, "only with kind left"),
               ({"kind": "left", "arrived_at": iso()}, "after at"),
               ({"place": {"name": 3}}, "place.name"), ({"place": {"street": "x"}}, "place is")]
        for change, said in bad:
            with self.subTest(change=change), self.assertRaises(location.Refused) as e:
                location.record(report(**change), "iphone")
            self.assertIn(said, str(e.exception))
        self.assertEqual(location.reports(), [])

    def test_record_keeps_the_row_logs_no_place_and_prunes_old_rows(self):
        row = location.record(report(), "iphone-app")
        self.assertEqual((row["kind"], row["device"], row["place"]["locality"]), ("arrived", "iphone-app", "Milano"))
        self.assertTrue(all("Milano" not in line and "45.46" not in line for line in self.logged), self.logged)
        old = {**row, "received_at": (datetime.now().astimezone() - timedelta(days=9)).isoformat()}
        with location._store(write=True) as rows:
            rows.insert(0, old)
        location.record(report(kind="moved", place=None), "iphone-app")
        kept = location.reports()
        self.assertEqual([r["kind"] for r in kept], ["arrived", "moved"])
        self.assertNotIn("place", kept[-1])

    def test_a_store_it_cannot_read_is_never_written_over(self):
        folder = core.SUP_DIR / "location"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "history.json").write_text("{not json")
        with self.assertRaises(RuntimeError):
            location.record(report(), "iphone")
        self.assertEqual((folder / "history.json").read_text(), "{not json")

    def test_expired_rows_leave_the_file_at_a_read_and_a_replay_never_sees_them(self):
        """Review finding: with no new report the file kept expired rows, and a replay dated near their receipt
        still showed them; retention runs on the wall clock, before any replay cutoff."""
        row = location.record(report(), "iphone")
        received = datetime.now().astimezone() - timedelta(days=9)
        path = core.SUP_DIR / "location" / "history.json"
        path.write_text(json.dumps({"reports": [{**row, "received_at": received.isoformat()}]}))
        self.assertIsNone(location.text(received + timedelta(minutes=1)))   # a replay of a cycle nine days ago
        self.assertEqual(json.loads(path.read_text())["reports"], [])        # and the read pruned the file

    def test_received_at_keeps_microseconds_for_replays_started_the_same_second(self):
        row = location.record(report(), "iphone")
        received = datetime.fromisoformat(row["received_at"])
        self.assertIn(".", row["received_at"])
        self.assertIsNone(location.text(received - timedelta(microseconds=1)))
        self.assertIsNotNone(location.text(received))

    def test_forget_deletes_a_store_it_cannot_parse_and_abandoned_copies(self):
        folder = core.SUP_DIR / "location"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "history.json").write_text("{not json")
        (folder / ".history-abandoned").write_text('{"reports": [{"latitude": 45.46}]}')
        self.assertEqual(location.forget(), 0)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [".lock", "forgotten.json"])
        self.assertEqual(list(json.loads((folder / "forgotten.json").read_text())), ["at"])

    def test_regression_nothing_from_before_a_deletion_is_kept_when_it_arrives_after_it(self):
        """PR 683 review: a car connection still on its way was written again after the operator had deleted it all."""
        self.switch(True)
        before = iso(-timedelta(minutes=1))
        location.forget()
        with mock.patch("supervisor.reminders.in_car") as fire, mock.patch("supervisor.reminders.arrived") as arrived:
            self.assertEqual(self.api("/app/v1/location/car", "POST", {"at": before}).status, 200)
            self.assertEqual(self.api("/app/v1/location", "POST", report()).status, 200)
        fire.assert_not_called()
        arrived.assert_not_called()
        self.assertIsNone(location.car())
        self.assertEqual(location.reports(), [])
        after = iso(timedelta(seconds=1))
        location.record(report(at=after, kind="left", arrived_at=before), "phone")
        self.assertNotIn("arrived_at", location.reports()[0])      # a visit across the deletion: only its end is new
        self.assertNotIn("there since", location.text())
        location.set_car(after, "phone")
        location.record(report(at=after), "phone")
        self.assertEqual(location.car()["at"], after)
        self.assertEqual(len(location.reports()), 2)

    def test_regression_the_car_connection_is_kept_only_while_an_instance_may_see_it_and_for_a_day(self):
        """PR 683 review: car.json was written with location off for every instance, and never expired."""
        file = core.SUP_DIR / "location" / "car.json"
        location.set_car(iso(), "phone")
        self.assertFalse(file.exists())
        self.switch(True)
        at = iso()
        location.set_car(at, "phone")
        self.assertEqual(location.car(), {"at": at, "device": "phone"})
        self.switch(False)
        self.assertIsNone(location.car())
        self.switch(True)
        now = datetime.now().astimezone()
        with mock.patch.object(location, "_now", return_value=now + timedelta(hours=23)):
            self.assertIsNotNone(location.car())
        with mock.patch.object(location, "_now", return_value=now + timedelta(hours=24, minutes=1)):
            self.assertIsNone(location.car())
            self.assertIsNone(location.car(now))           # a replay does not bring it back either
            location.reports()
        self.assertFalse(file.exists())

    def test_forget_deletes_every_report(self):
        location.record(report(), "iphone")
        location.record(report(kind="moved"), "iphone")
        self.assertEqual(location.forget(), 2)
        self.assertEqual(location.reports(), [])
        self.assertIsNone(location.text())

    def test_background_survives_forget_and_logs_only_state_changes(self):
        self.assertIsNone(location.background())
        with self.assertRaises(location.Refused):
            location.set_background("unknown", "iphone")
        location.set_background("off", "iphone")
        location.set_background("off", "other phone")
        self.assertEqual(len(self.logged), 1)
        self.assertEqual(location.background()["device"], "other phone")
        location.set_background("on", "other phone")
        self.assertEqual(len(self.logged), 2)
        before = location.background()
        self.assertEqual((before["state"], before["device"]), ("on", "other phone"))
        self.assertIsNotNone(datetime.fromisoformat(before["at"]).utcoffset())
        location.record(report(), "iphone")
        self.assertEqual(location.forget(), 1)
        self.assertEqual(location.state([])["background"], before)

    def test_unreadable_background_is_unknown_to_state_and_text(self):
        location.record(report(), "iphone")
        (self.sup / "location" / "background.json").write_text("{not json")
        self.assertIsNone(location.state([])["background"])
        self.assertIn("arrives somewhere, leaves, or moves far", location.text())
        self.assertTrue(any("background" in line and "unreadable" in line for line in self.logged))

    # -- what an instance is told -------------------------------------------------------------------------------------
    def test_text_background_wording_and_replay_cutoff(self):
        location.record(report(), "iphone")
        self.assertIn("arrives somewhere, leaves, or moves far", location.text())
        for state, reason in (("off", "background sharing is off"), ("permission", "lacks the Always permission")):
            with self.subTest(state=state):
                location.set_background(state, "iphone")
                at = datetime.fromisoformat(location.background()["at"])
                self.assertIn("arrives somewhere, leaves, or moves far",
                              location.text(at - timedelta(microseconds=1)))
                said = location.text(at)
                self.assertIn("His iPhone reports only when he writes from it", said)
                self.assertIn(reason, said)
                self.assertIn("he may have moved since", said)
        location.set_background("on", "iphone")
        self.assertIn("arrives somewhere, leaves, or moves far", location.text())

    def test_text_says_the_last_place_its_age_what_came_before_and_that_it_is_private(self):
        location.record(report(kind="left", at=iso(-timedelta(hours=3)), arrived_at=iso(-timedelta(hours=5)),
                               place={"name": "Ufficio", "locality": "Milano"}), "iphone")
        location.record(report(), "iphone")
        said = location.text()
        self.assertTrue(said.startswith("Last report: he arrived at Casa (Via Torino 1, Milano, Italy) "
                                        "[45.4642, 9.1900 ±35 m] at "), said)
        self.assertIn("(8 min ago)", said)
        self.assertIn("Before that: he left Ufficio (Milano)", said)
        self.assertIn("there since", said)
        self.assertIn("private", said)

    def test_a_late_report_sits_where_it_happened_and_after_left_he_is_not_still_there(self):
        """Review finding: a visit sent late was shown as the last place, and after "left" the text said he was
        probably still there."""
        location.record(report(kind="moved", at=iso(-timedelta(minutes=5)), place={"name": "Stazione"}), "iphone")
        location.record(report(kind="arrived", at=iso(-timedelta(minutes=50)), place={"name": "Casa"}), "iphone")
        said = location.text()
        self.assertTrue(said.startswith("Last report: he was near Stazione"), said)
        self.assertIn("Before that: he arrived at Casa", said)
        self.assertIn("probably still where it last said", said)
        location.record(report(kind="left", at=iso(-timedelta(minutes=1)), place={"name": "Stazione"}), "iphone")
        said = location.text()
        self.assertTrue(said.startswith("Last report: he left Stazione"), said)
        self.assertNotIn("probably still", said)
        self.assertIn("unknown until the next report", said)

    def test_a_replay_sees_only_what_was_known_at_its_cycle_start(self):
        location.record(report(place={"name": "Casa"}), "iphone")
        before = datetime.now().astimezone() - timedelta(minutes=1)
        self.assertIsNone(location.text(before))
        self.assertIsNone(location.text(before.replace(tzinfo=None)))   # the broker's naive local as_of
        self.assertIn("Casa", location.text())

    def test_off_by_default_then_only_while_switched_on(self):
        location.record(report(), "iphone")
        self.assertIsNone(self.broker.operator_location())
        self.assertIn("location on", self.switch(True))
        self.assertIn("Casa", self.broker.operator_location())
        self.switch(False)
        self.assertIsNone(self.broker.operator_location())

    def test_battery_exam_never_sees_it(self):
        location.record(report(), "iphone")
        self.switch(True)
        exam = broker.Broker(INSTANCE, self.sup, {}, self.sup / "b.log", root=self.inst / INSTANCE, share=False)
        self.assertIsNone(exam.operator_location())

    def test_a_broken_store_gives_no_location_instead_of_a_failed_prompt(self):
        self.switch(True)
        folder = core.SUP_DIR / "location"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "history.json").write_text("[]garbage")
        self.assertIsNone(self.broker.operator_location())

    def test_broker_http_location_costs_no_call_and_needs_the_token(self):
        location.record(report(), "iphone")
        self.switch(True)
        url = self.broker.start()
        self.addCleanup(self.broker.stop)
        calls = self.broker.calls
        request = urllib.request.Request(url + "/location", headers={"X-Shaft-Token": self.broker.token})
        with urllib.request.urlopen(request, timeout=5) as response:
            got = json.load(response)
        self.assertTrue(got["ok"])
        self.assertIn("Casa", got["location"])
        self.assertEqual(self.broker.calls, calls)
        request = urllib.request.Request(url + "/location", headers={"X-Shaft-Token": "wrong"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(error.exception.code, 403)

    # -- the CLI -------------------------------------------------------------------------------------------------------
    def test_cli_lists_switches_and_the_last_report_and_forgets(self):
        self.switch(True)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["location"]), 0)
        self.assertIn(f"{INSTANCE}: location on", out.getvalue())
        self.assertIn("0 report(s) kept", out.getvalue())
        location.record(report(), "iphone")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["location"]), 0)
            self.assertEqual(main(["location", "forget"]), 0)
        self.assertIn("last: Last report: he arrived at Casa", out.getvalue())
        self.assertNotIn("His iPhone", out.getvalue())
        self.assertIn("1 location report(s) deleted", out.getvalue())

    # -- the apps' API ------------------------------------------------------------------------------------------------
    def test_app_reports_reads_and_forgets(self):
        self.assertEqual(self.get("/app/v1/location"),
                         {"last": None, "instances": [], "days": location.DAYS, "places": [], "background": None,
                          "car": None, "car_waiting": False})
        r = self.api("/app/v1/location", "POST", report())
        self.assertEqual(r.status, 200, r.body)
        got = json.loads(r.body)
        self.assertEqual((got["last"]["kind"], got["last"]["device"]), ("arrived", "iphone-app"))
        self.error(self.api("/app/v1/location", "POST", report(kind="flew")), 400, "bad_request")
        self.error(self.api("/app/v1/location", "POST", report(), bearer=False), 401, "unpaired")
        r = self.api("/app/v1/location", "DELETE")
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(json.loads(r.body)["forgotten"], 1)
        self.assertIsNone(self.get("/app/v1/location")["last"])

    def test_app_background_route_accepts_only_the_three_states_from_paired_iphones(self):
        path = "/app/v1/location/background"
        for data in ({}, {"state": "on", "extra": 1}, {"state": "unknown"}, {"state": None}, {"state": []},
                     {"state": True}, []):
            with self.subTest(data=data):
                self.error(self.api(path, "POST", data), 400, "bad_request")
        self.error(self.api(path, "POST", {"state": "on"}, bearer=False), 401, "unpaired")
        mac, secret = self.pair_app("mac-app", platform="macos")
        self.error(self.api(path, "POST", {"state": "on"}, bearer=f"Bearer {mac}.{secret}"), 400, "bad_request")
        self.assertIsNone(self.get("/app/v1/location")["background"])
        for state in ("off", "permission", "on"):
            r = self.api(path, "POST", {"state": state})
            self.assertEqual(r.status, 200, r.body)
            got = self.get("/app/v1/location")
            self.assertEqual(json.loads(r.body), got)
            self.assertEqual((got["background"]["state"], got["background"]["device"]), (state, "iphone-app"))

    def test_app_car_route_requires_an_ios_pairing_and_exactly_an_offset_time(self):
        path = "/app/v1/location/car"
        at = iso()
        for data in ({}, {"at": at, "extra": 1}, {"at": "bad"}, {"at": "2026-12-31T12:00:00"},
                     {"at": None}, {"at": iso(timedelta(minutes=6))}, []):
            with self.subTest(data=data):
                self.error(self.api(path, "POST", data), 400, "bad_request")
        self.error(self.api(path, "POST", {"at": at}, bearer=False), 401, "unpaired")
        mac, secret = self.pair_app("mac-app", platform="macos")
        self.error(self.api(path, "POST", {"at": at}, bearer=f"Bearer {mac}.{secret}"), 400, "bad_request")
        self.assertIsNone(self.get("/app/v1/location")["car"])

    def test_regression_a_car_connection_that_could_not_fire_is_asked_for_again_and_then_fires_once(self):
        """PR 683 review: the connection was kept before the reminders were read, so the phone got 200 and a repeat of
        it was ignored: the reminder was lost."""
        path = "/app/v1/location/car"
        self.switch(True)
        at = iso()
        with mock.patch("supervisor.reminders.in_car", side_effect=RuntimeError("test failure")):
            self.error(self.api(path, "POST", {"at": at}), 503, "unavailable")
        self.assertIsNone(location.car())
        with mock.patch("supervisor.reminders.in_car") as fire:
            result = self.api(path, "POST", {"at": at})
            repeated = self.api(path, "POST", {"at": at})
        self.assertEqual(result.status, 200, result.body)
        self.assertEqual(repeated.status, 200, repeated.body)
        fire.assert_called_once()
        self.assertEqual(fire.call_args.args[0], datetime.fromisoformat(at))
        state = self.get("/app/v1/location")
        self.assertEqual(json.loads(result.body), state)
        self.assertEqual(state["car"], {"at": at, "device": "iphone-app"})
        self.api(path, "POST", {"at": iso(-timedelta(minutes=1))})
        self.assertEqual(self.get("/app/v1/location"), state)

    def test_a_mac_report_is_the_macs_position_never_his(self):
        """2026-12-04: the Mac app shares its location too, and a Mac can sit at home while he is out. Review finding: a
        newer Mac fix was told as "he was near home … probably still there". The iPhone's last report leads; a newer
        Mac report follows as the Mac's; rows kept from before (no source) are the iPhone's."""
        location.record(report(at=iso(-timedelta(hours=1)), place={"name": "Ufficio", "locality": "Milano"}),
                        "iphone-app")
        mac, secret = self.pair_app("mac-app", platform="macos")
        r = self.api("/app/v1/location", "POST", report(kind="moved", place={"name": "Casa", "locality": "Milano"}),
                     bearer=f"Bearer {mac}.{secret}")
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual([row["source"] for row in location.reports()], ["iphone", "mac"])
        said = location.text()
        self.assertTrue(said.startswith("Last report: he arrived at Ufficio (Milano)"), said)
        self.assertIn(" Since then: his Mac was near Casa (Milano)", said)
        self.assertNotIn("he was near Casa", said)
        self.assertIn("probably still where it last said", said)   # the iPhone's sentence, about the office
        self.assertIn("not where he is", said)
        # Only the Mac reported: the text says where the Mac is, never that he is probably there.
        location.forget()
        location.record(report(kind="moved", at=iso(timedelta(seconds=1))), "mac-app", "macos")
        said = location.text()
        self.assertTrue(said.startswith("Last report: his Mac was near Casa"), said)
        self.assertNotIn("probably still", said)
        self.assertNotIn("He ", said.replace("His Mac", ""))
        # A row kept from before sources existed is the iPhone's.
        location.forget()
        location.record(report(at=iso(timedelta(seconds=1))), "iphone")
        with location._store(write=True) as kept:
            kept[-1].pop("source")
        said = location.text()
        self.assertTrue(said.startswith("Last report: he arrived at Casa"), said)
        self.assertNotIn("Mac", said)

    def test_app_access_switch_runs_the_verb(self):
        self.assertFalse(self.get(f"/app/v1/access/{INSTANCE}")["location"])
        with mock.patch("supervisor.actions.run_now", side_effect=lambda args, *a, **k: (
                core.set_location_enabled(args[1], args[2] == "on") or True, "ok")) as run:
            r = self.api(f"/app/v1/access/{INSTANCE}", "POST", {"grant": "location", "action": "grant"})
        self.assertEqual(r.status, 200, r.body)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["location", INSTANCE, "on"])
        self.assertTrue(json.loads(r.body)["location"])
        self.assertEqual(self.get("/app/v1/location")["instances"], [INSTANCE])
        self.error(self.api(f"/app/v1/access/{INSTANCE}", "POST", {"grant": "location", "action": "grant",
                                                                    "what": "x"}), 400, "bad_request")


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "template"))
from shaft import broker as agent_broker, prompts  # noqa: E402


class TemplateLocationTest(unittest.TestCase):
    def test_broker_location_text_absence_and_failure(self):
        self.assertIsNone(agent_broker.location())   # no supervisor
        with mock.patch.dict(os.environ, {"SHAFT_BROKER_URL": "http://fake.invalid"}):
            with mock.patch.object(agent_broker, "_request", return_value={"location": "Last report: he …"}) as req:
                self.assertEqual(agent_broker.location(), "Last report: he …")
                req.assert_called_once_with("/location", timeout=2)
            for answer in ({"location": None}, {"location": "  "}, {}):
                with mock.patch.object(agent_broker, "_request", return_value=answer):
                    self.assertIsNone(agent_broker.location())
            with mock.patch.object(agent_broker, "_request", side_effect=agent_broker.BrokerError("down")):
                self.assertIsNone(agent_broker.location())

    def test_now_section_line(self):
        with mock.patch.object(agent_broker, "location", return_value="Last report: he arrived at Casa."):
            self.assertEqual(prompts.location_line("Dana"), "Dana's location, as his iPhone and Mac share it: Last "
                                                            "report: he arrived at Casa.")
        with mock.patch.object(agent_broker, "location", return_value=None):
            self.assertEqual(prompts.location_line("Dana"), "")


    def test_location_key_drops_only_the_ages(self):
        line = ("Dana's location, as his iPhone and Mac share it: Last report: he arrived at Casa [1, 2 ±3 m] at 09:00 "
                "(8 min ago).")
        later = line.replace("(8 min ago)", "(1 h 02 min ago)")
        self.assertEqual(prompts.location_key(line), prompts.location_key(later))
        self.assertIn("Casa [1, 2 ±3 m] at 09:00.", prompts.location_key(line))
        self.assertEqual(prompts.location_key(""), "")

    def test_voice_session_never_keeps_it_in_the_prompt_and_says_it_once_per_report(self):
        """Review finding: a kept prompt held the location after he switched it off. Now: never in the kept prompt; a
        reply's context says it at the first reply, not again while only its age changed, again for a new report,
        and withdraws it when it is gone."""
        from supervisor.tests import test_voice_session_template as voice
        where = ["Last report: he arrived at CASA-MARK at 09:00 (8 min ago)."]

        def older(root, state):   # the same report, a minute older
            where[0] = "Last report: he arrived at CASA-MARK at 09:00 (9 min ago)."
        with mock.patch.object(agent_broker, "location", side_effect=lambda: where[0]):
            bodies, _ = voice.two_turns({}, older)
        self.assertNotIn("CASA-MARK", bodies[0]["messages"][0]["content"])   # the kept prompt
        self.assertIn("'s location, as his iPhone and Mac share it: Last report: he arrived at CASA-MARK",
                      bodies[0]["messages"][-1]["content"])
        self.assertNotIn("CASA-MARK", bodies[1]["messages"][-1]["content"])   # same report: not said again

        def moved(root, state):
            where[0] = "Last report: he arrived at UFFICIO-MARK at 10:00 (1 min ago)."
        where[0] = "Last report: he arrived at CASA-MARK at 09:00 (8 min ago)."
        with mock.patch.object(agent_broker, "location", side_effect=lambda: where[0]):
            bodies, _ = voice.two_turns({}, moved)
        self.assertEqual(bodies[0]["messages"][0]["content"], bodies[1]["messages"][0]["content"])   # kept prompt
        self.assertIn("UFFICIO-MARK", bodies[1]["messages"][-1]["content"])

        def revoked(root, state):
            where[0] = None
        where[0] = "Last report: he arrived at CASA-MARK at 09:00 (8 min ago)."
        with mock.patch.object(agent_broker, "location", side_effect=lambda: where[0]):
            bodies, _ = voice.two_turns({}, revoked)
        self.assertNotIn("CASA-MARK", bodies[1]["messages"][0]["content"])
        self.assertNotIn("CASA-MARK", bodies[1]["messages"][-1]["content"].split("[SHAFT")[-1].split("]")[0])
        self.assertIn("no longer shares his location", bodies[1]["messages"][-1]["content"])

    def test_a_one_reply_prompt_shows_it_in_now(self):
        with mock.patch.object(agent_broker, "location", return_value="Last report: he arrived at NOW-MARK."):
            cfg = mock.Mock(OPERATOR_NAME="Dana", CONTEXT_CHARS=0)
            with mock.patch.object(prompts, "_render", return_value={n: "" for n in prompts.SECTIONS}), \
                    mock.patch.object(prompts, "_raw", return_value={}), \
                    mock.patch.object(prompts.surprises, "block", return_value=""), \
                    mock.patch.object(prompts, "budgets", return_value={}):
                fresh = prompts.context_sections(mock.Mock(root=Path("/nonexistent")), cfg)["now"]
                kept = prompts.context_sections(mock.Mock(root=Path("/nonexistent")), cfg, datetime.now())["now"]
        self.assertIn("NOW-MARK", fresh)
        self.assertNotIn("NOW-MARK", kept)

if __name__ == "__main__":
    unittest.main()

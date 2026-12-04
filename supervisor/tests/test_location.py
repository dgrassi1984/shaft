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
               ({"accuracy_m": float("nan")}, "accuracy_m"), ({"at": "2026-12-04T09:00:00"}, "offset"),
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

    def test_forget_deletes_every_report(self):
        location.record(report(), "iphone")
        location.record(report(kind="moved"), "iphone")
        self.assertEqual(location.forget(), 2)
        self.assertEqual(location.reports(), [])
        self.assertIsNone(location.text())

    # -- what an instance is told -------------------------------------------------------------------------------------
    def test_text_says_the_last_place_its_age_what_came_before_and_that_it_is_private(self):
        location.record(report(kind="left", at=iso(-timedelta(hours=3)), arrived_at=iso(-timedelta(hours=5)),
                               place={"name": "Ufficio", "locality": "Milano"}), "iphone")
        location.record(report(), "iphone")
        said = location.text()
        self.assertTrue(said.startswith("Last report: he arrived at Casa (Via Torino 1, Milano, Italy) "
                                        "[45.4642, 9.1900 ±35 m] at "), said)
        self.assertIn("(8 min ago)", said)
        self.assertIn("Before that: left Ufficio (Milano)", said)
        self.assertIn("there since", said)
        self.assertIn("private", said)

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
        self.assertEqual(self.get("/app/v1/location"), {"last": None, "instances": [], "days": location.DAYS})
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
            self.assertEqual(prompts.location_line("Dana"), "Dana's location, from his iPhone: Last report: he "
                                                            "arrived at Casa.")
        with mock.patch.object(agent_broker, "location", return_value=None):
            self.assertEqual(prompts.location_line("Dana"), "")


    def test_voice_session_shows_it_in_the_kept_prompt_then_only_when_it_changed(self):
        """A conversation's kept prompt carries the location it was written with; a reply's context repeats it only
        once his iPhone reported a new place (never the same line at every turn, never a stale one)."""
        from supervisor.tests import test_voice_session_template as voice
        where = ["Last report: he arrived at CASA-MARK."]
        with mock.patch.object(agent_broker, "location", side_effect=lambda: where[0]):
            bodies, _ = voice.two_turns({}, lambda root, state: None)
        system = bodies[0]["messages"][0]["content"].split("## Now\n\n", 1)[1]
        self.assertIn("'s location, from his iPhone: Last report: he arrived at CASA-MARK.", system)
        self.assertNotIn("CASA-MARK", bodies[1]["messages"][-1]["content"])   # unchanged: not said again

        def moved(root, state):
            where[0] = "Last report: he arrived at UFFICIO-MARK."
        with mock.patch.object(agent_broker, "location", side_effect=lambda: where[0]):
            where[0] = "Last report: he arrived at CASA-MARK."
            bodies, _ = voice.two_turns({}, moved)
        self.assertEqual(bodies[0]["messages"][0]["content"], bodies[1]["messages"][0]["content"])   # kept prompt
        self.assertIn("UFFICIO-MARK", bodies[1]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()

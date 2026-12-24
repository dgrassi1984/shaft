"""Voice assignments and proposals through the store and broker entry points."""
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import broker, core, messages, voices


def voice(identifier, language="it-IT"):
    return {"identifier": identifier, "name": identifier.title(), "language": language, "quality": "premium"}


class VoicesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.sup = self.root / "state"
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(messages, "SUP_DIR", self.sup))
        self.enterContext(mock.patch.object(messages, "instance_root", return_value=self.root / "agent"))
        self.enterContext(mock.patch("supervisor.autonomy.event_wake"))
        voices.report("ios", [voice("first"), voice("second"), voice("english", "en-US")])

    def broker(self, replay=False):
        if replay:
            return broker.ReplayBroker("example", self.root, {}, self.sup / "broker.log",
                                       state_root=self.root / "agent", start_commit="test", as_of=datetime.now(),
                                       cache={}, cache_lock=threading.Lock(), billed="test",
                                       tools_log=self.sup / "tools.log")
        return broker.Broker("example", self.root, {}, self.sup / "broker.log", root=self.root / "agent")

    def test_assignment_exclusivity_is_per_language(self):
        """Guard against two instances sharing one voice in the same language."""
        voices.assign("example", "it", "first", "operator")
        for operation in (lambda: voices.assign("other", "it", "first", "operator"),
                          lambda: voices.propose("other", "it", "first", "reason")):
            with self.assertRaisesRegex(voices.Refused, "taken by instance example for language it"):
                operation()
        voices.clear("example", "it")
        self.assertEqual(voices.get("example"), {"en": None, "it": None})
        self.assertEqual(voices.assign("other", "it", "first", "operator")["by"], "operator")

    def test_voice_must_speak_the_language_it_is_assigned_to(self):
        """Bug (integration review 2026-11-09): an Italian voice could be assigned or proposed as the English one, so
        English replies would be read by an Italian speaker. A voice speaks only the language its device reported."""
        for operation in (lambda: voices.assign("example", "en", "first", "operator"),
                          lambda: voices.propose("example", "en", "first", "why"),
                          lambda: voices.assign("example", "it", "english", "operator")):
            with self.assertRaisesRegex(voices.Refused, "speaks .*, not "):
                operation()
        self.assertEqual(voices.get("example"), {"en": None, "it": None})
        self.assertEqual(voices.assign("example", "en", "english", "operator")["identifier"], "english")

    def test_unknown_inputs_and_replacement(self):
        """Guard against invented identifiers and duplicate open proposals for a language."""
        for operation in (lambda: voices.propose("example", "it", "missing", "why"),
                          lambda: voices.assign("example", "it", "missing", "operator")):
            with self.assertRaisesRegex(voices.Refused, "identifier 'missing'.*not in any reported"):
                operation()
        with self.assertRaisesRegex(voices.Refused, "unknown language 'fr'"):
            voices.propose("example", "fr", "first", "why")
        old = voices.propose("example", "it", "first", "why")
        english = voices.propose("example", "en", "english", "why")
        new = voices.propose("example", "it", "second", "clearer")
        self.assertEqual(voices.proposals("example"), [english, new])
        self.assertNotEqual(old["id"], new["id"])
        self.assertEqual(new["state"], "open")

    def test_decisions_deliver_inbox_and_preserve_rejected_assignment(self):
        """Guard against silent decisions, wrong authorship, and rejection changing the voice."""
        proposal = voices.propose("example", "it", "first", "why")
        self.assertEqual(voices.decide("example", proposal["id"], True)["state"], "accepted")
        assigned = voices.get("example")["it"]
        self.assertEqual((assigned["identifier"], assigned["by"]), ("first", "instance"))
        proposal = voices.propose("example", "it", "second", "why")
        self.assertEqual(voices.decide("example", proposal["id"], False, "too similar")["state"], "rejected")
        self.assertEqual(voices.get("example")["it"], assigned)
        inbox = sorted((self.root / "agent/inbox").glob("*.md"))
        self.assertEqual(len(inbox), 2)
        self.assertIn("accepted: First (first) for it", inbox[0].read_text())
        self.assertIn("rejected: Second (second) for it.\ntoo similar", inbox[1].read_text())
        with self.assertRaisesRegex(voices.Refused, "already rejected"):
            voices.decide("example", proposal["id"], True)

    def test_accept_rechecks_current_ownership(self):
        """Guard against a pending approval stealing a voice assigned since proposal creation."""
        proposal = voices.propose("example", "it", "first", "why")
        voices.assign("other", "it", "first", "operator")
        with self.assertRaisesRegex(voices.Refused, "taken by instance other for language it"):
            voices.decide("example", proposal["id"], True)
        self.assertIsNone(voices.get("example")["it"])
        self.assertEqual(voices.proposals("example")[0]["state"], "open")
        self.assertFalse((self.root / "agent/inbox").exists())

    def test_platform_replacement_and_language_prefix(self):
        """Guard against one device erasing another's report or excluding regional voices."""
        ios = voices.available()["ios"]
        voices.report("macos", [voice("old")])
        replacement = [voice("swiss", "it-CH"), voice("italian"), voice("british", "en-GB")]
        voices.report("macos", replacement)
        self.assertEqual(voices.available(), {"ios": ios, "macos": replacement})
        self.assertEqual(voices.available("it"), {"ios": ios[:2], "macos": replacement[:2]})
        stored = json.loads((self.sup / "voices.json").read_text())
        self.assertIsNotNone(datetime.fromisoformat(stored["platforms"]["macos"]["reported"]))
        for platform, rows, error in [("watch", [], "platform"), ("ios", [{}], "identifier"),
                                      ("ios", [dict(voice("bad"), quality="bad")], "quality")]:
            with self.assertRaisesRegex(voices.Refused, error):
                voices.report(platform, rows)
        self.assertEqual(voices.available()["ios"], ios)

    def test_concurrent_assignments_keep_both_updates(self):
        """Guard against whole-file writers losing another instance's assignment."""
        start = threading.Barrier(2)
        save = voices._save

        def slow_save(data):
            time.sleep(0.02)  # expose a read/write race if the transaction lock is removed
            save(data)

        def assign(pair):
            start.wait(timeout=2)
            return voices.assign(pair[0], "it", pair[1], "operator")

        with mock.patch.object(voices, "_save", side_effect=slow_save), ThreadPoolExecutor(2) as pool:
            list(pool.map(assign, [("example", "first"), ("other", "second")]))
        self.assertEqual(voices.get("example")["it"]["identifier"], "first")
        self.assertEqual(voices.get("other")["it"]["identifier"], "second")

    def test_broker_dispatch_counts_and_marks_ownership(self):
        """Guard against unregistered tools, missing call stats, and offering taken voices as free."""
        voices.assign("other", "it", "first", "operator")
        voices.assign("example", "it", "second", "operator")
        b = self.broker()
        result = b.call("list_voices", {"language": "it"})
        self.assertTrue(result["ok"], result)
        rows = json.loads(result["result"])["ios"]
        self.assertEqual([(r["current"], r["taken_by"]) for r in rows], [(False, "other"), (True, None)])
        result = b.call("propose_voice", {"language": "en", "identifier": "english", "why": "clear"})
        self.assertTrue(result["ok"], result)
        answer = json.loads(result["result"])
        self.assertIn("Settings", answer["message"])
        self.assertEqual(voices.proposals("example"), [answer["proposal"]])
        self.assertEqual(b.counts, {"list_voices": 1, "propose_voice": 1})
        self.assertEqual(b.calls, 2)
        with mock.patch("supervisor.telegram.reachable", return_value=""), \
                mock.patch.object(b, "_orders_line", return_value=""):
            offered = {s["function"]["name"] for s in b.tool_specs()}
        self.assertTrue({"list_voices", "propose_voice"} <= offered)

    def test_cli_switches_refuse_and_hide_tools(self):
        """Guard against voice tools bypassing the operator's shaft tools off switches."""
        from supervisor import __main__ as cli
        with mock.patch.object(cli, "instance_root", return_value=self.root / "agent"), \
                mock.patch.object(cli, "log"), redirect_stdout(io.StringIO()) as output:
            for tool in ("list_voices", "propose_voice", "my_settings", "set_my_setting"):
                self.assertEqual(cli.cmd_tools("example", "off", tool), 0)
        self.assertIn("list_voices", output.getvalue())
        self.assertIn("propose_voice", output.getvalue())
        b = self.broker()
        b.run_kind = "talk"
        for tool, args in [("list_voices", {}),
                           ("propose_voice", {"language": "it", "identifier": "first", "why": "clear"}),
                           ("my_settings", {}),
                           ("set_my_setting", {"setting": "voice_speed", "value": 1.25})]:
            result = b.call(tool, args)
            self.assertFalse(result["ok"])
            self.assertIn("switched it off", result["error"])
        self.assertEqual(voices.proposals("example"), [])
        with mock.patch("supervisor.telegram.reachable", return_value=""), \
                mock.patch.object(b, "_orders_line", return_value=""):
            offered = {s["function"]["name"] for s in b.tool_specs()}
        self.assertFalse({"list_voices", "propose_voice", "my_settings", "set_my_setting"} & offered)

    def test_self_settings_are_offered_dispatched_and_counted(self):
        """Guard against missing self-setting tools, uncounted calls, or unaudited speed changes."""
        b = self.broker()
        b.run_kind = "api"
        with mock.patch("supervisor.telegram.reachable", return_value=""), \
                mock.patch.object(b, "_orders_line", return_value=""):
            offered = {s["function"]["name"] for s in b.tool_specs()}
        self.assertTrue({"my_settings", "set_my_setting"} <= offered)
        result = b.call("my_settings", {})
        self.assertTrue(result["ok"], result)
        settings = json.loads(result["result"])
        self.assertEqual({key: row["value"] for key, row in settings.items()},
                         {"voice_speed": 1.0, "voice_en": None, "voice_it": None, "voice_emotion": "on"})
        self.assertTrue(all(row["allowed"] for row in settings.values()))
        result = b.call("set_my_setting", {"setting": "voice_speed", "value": "1.256"})
        self.assertTrue(result["ok"], result)
        answer = json.loads(result["result"])
        self.assertEqual((answer["setting"], answer["before"], answer["after"]), ("voice_speed", 1.0, 1.26))
        self.assertIn("one short sentence", answer["message"])
        self.assertEqual(voices.speed("example"), 1.26)
        self.assertIn("example: voice_speed 1.0 -> 1.26", (self.sup / "supervisor.log").read_text())
        self.assertEqual(b.counts, {"my_settings": 1, "set_my_setting": 1})
        b.max_calls = 2
        self.assertIn("call budget", b.call("my_settings", {})["error"])

    def test_self_setting_refuses_autonomous_calls(self):
        """Guard against autonomous runs changing the voice store."""
        b = self.broker()
        b.run_kind = "cycle"
        path = self.sup / "voices.json"
        before = path.read_bytes()
        result = b.call("set_my_setting", {"setting": "voice_speed", "value": 1.25})
        self.assertFalse(result["ok"], result)
        self.assertIn("operator asks in a conversation", result["error"])
        self.assertEqual(path.read_bytes(), before)

    def test_self_setting_refuses_invalid_speed_and_unlisted_settings(self):
        """Guard against out-of-range speeds, booleans, and writes outside the allowlist."""
        b = self.broker()
        b.talk_id = "test"
        voices.set_speed("example", 1.25)
        for value in (0.25, "2.1", "nan", True):
            with self.subTest(value=value):
                result = b.call("set_my_setting", {"setting": "voice_speed", "value": value})
                self.assertFalse(result["ok"], result)
                self.assertIn("0.5..2.0. Current value: 1.25", result["error"])
        result = b.call("set_my_setting", {"setting": "budget", "value": 2})
        self.assertFalse(result["ok"], result)
        self.assertEqual(voices.speed("example"), 1.25)

    def test_self_setting_assigns_voice_as_instance(self):
        """Guard against proposing instead of assigning, misattribution, and bypassed voice validation."""
        voices.assign("other", "it", "second", "operator")
        b = self.broker()
        b.run_kind = "talk"
        for value, error in (("missing", "not in any reported"), ("second", "taken by"),
                             ("english", "speaks en-US")):
            result = b.call("set_my_setting", {"setting": "voice_it", "value": value})
            self.assertFalse(result["ok"], result)
            self.assertIn(error, result["error"])
        result = b.call("set_my_setting", {"setting": "voice_it", "value": "first"})
        self.assertTrue(result["ok"], result)
        assigned = {"identifier": "first", "name": "First"}
        self.assertEqual(json.loads(result["result"])["after"], assigned)
        self.assertEqual(voices.get("example")["it"]["by"], "instance")
        self.assertEqual(voices.proposals("example"), [])
        self.assertEqual(json.loads(b.call("my_settings", {})["result"])["voice_it"]["value"], assigned)

    def test_replay_self_settings_simulate_without_writing(self):
        """Guard against trial writes and differences between simulated and live validation or answers."""
        replay, live = self.broker(replay=True), self.broker()
        replay.run_kind = live.run_kind = "talk"
        path = self.sup / "voices.json"
        self.assertEqual(replay.call("my_settings", {}), live.call("my_settings", {}))
        for setting, value in (("voice_speed", 1.25), ("voice_it", "first"), ("voice_en", "missing")):
            before = path.read_bytes()
            args = {"setting": setting, "value": value}
            result = replay.call("set_my_setting", args)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(replay.trace[-1]["tags"], ["simulated: not changed"] if result["ok"] else [])
            self.assertEqual(result, live.call("set_my_setting", args))

    def test_replay_records_simulation_without_writing_proposal(self):
        """Guard against a trial replay creating a real voice proposal."""
        b = self.broker(replay=True)
        before = (self.sup / "voices.json").read_bytes()
        result = b.call("propose_voice", {"language": "it", "identifier": "first", "why": "clear"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(json.loads(result["result"])["proposal"]["state"], "open")
        self.assertEqual((self.sup / "voices.json").read_bytes(), before)
        self.assertIn("simulated: not proposed", b.trace[-1]["tags"])
        refused = b.call("propose_voice", {"language": "it", "identifier": "missing", "why": "clear"})
        self.assertFalse(refused["ok"])
        self.assertIn("missing", refused["error"])

    def test_speed_defaults_persists_clears_and_refuses_bad_values(self):
        """Guard against missing defaults, unrounded or stale speed entries, bad values, and legacy files."""
        self.assertEqual(voices.speed("example"), 1.0)
        self.assertEqual(voices.set_speed("example", 1.5), 1.5)
        self.assertEqual(voices.speed("example"), 1.5)
        stored = json.loads((self.sup / "voices.json").read_text())
        self.assertEqual(stored["speeds"], {"example": 1.5})
        self.assertEqual(voices.set_speed("example", 1.256), 1.26)
        self.assertEqual(voices.speed("example"), 1.26)
        self.assertEqual(voices.set_speed("example", 1.0), 1.0)
        self.assertEqual(voices.speed("example"), 1.0)
        stored = json.loads((self.sup / "voices.json").read_text())
        self.assertNotIn("example", stored["speeds"])
        for bad in (0.4, 2.1, True, False, "1.5", float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad), self.assertRaisesRegex(voices.Refused, r"0\.5.*2\.0"):
                voices.set_speed("example", bad)
        # Old voices.json without a "speeds" key still reads and updates cleanly.
        legacy = {k: v for k, v in stored.items() if k != "speeds"}
        (self.sup / "voices.json").write_text(json.dumps(legacy))
        self.assertEqual(voices.speed("example"), 1.0)
        self.assertEqual(voices.set_speed("example", 1.25), 1.25)
        self.assertEqual(voices.speed("example"), 1.25)

    def test_hears_manner_defaults_persists_refuses_bad_values_and_is_operator_only(self):
        """hears_manner defaults on, persists in voices.json like emotion, and is never a self-setting."""
        self.assertTrue(voices.hears_manner("example"))
        self.assertNotIn("hears_manner", voices.SELF_SETTINGS)
        self.assertNotIn("voice_hears_manner", voices.SELF_SETTINGS)
        voices.set_hears_manner("example", False)
        self.assertFalse(voices.hears_manner("example"))
        self.assertTrue(voices.hears_manner("other"))
        stored = json.loads((self.sup / "voices.json").read_text())
        self.assertEqual(stored["hears_manner"], {"example": False})
        voices.set_hears_manner("example", True)
        self.assertTrue(voices.hears_manner("example"))
        stored = json.loads((self.sup / "voices.json").read_text())
        self.assertNotIn("example", stored["hears_manner"])
        for bad in (1, 0, "on", "off", None):
            with self.subTest(bad=bad), self.assertRaisesRegex(voices.Refused, "hears_manner"):
                voices.set_hears_manner("example", bad)
        # Legacy voices.json without hears_manner key still defaults on and updates cleanly.
        legacy = {k: v for k, v in stored.items() if k != "hears_manner"}
        (self.sup / "voices.json").write_text(json.dumps(legacy))
        self.assertTrue(voices.hears_manner("example"))
        voices.set_hears_manner("example", False)
        self.assertFalse(voices.hears_manner("example"))
        # Operator-only: instances cannot read or change it via self-setting tools.
        b = self.broker()
        b.run_kind = "talk"
        self.assertNotIn("hears_manner", json.loads(b.call("my_settings", {})["result"]))
        self.assertFalse(b.call("set_my_setting", {"setting": "hears_manner", "value": "on"})["ok"])
        self.assertFalse(voices.hears_manner("example"))


if __name__ == "__main__":
    unittest.main()

"""`shaft tailnet` (tailnet.py): one instance's tailnet grants changed through the settings file, compare-and-set on
what it read; another instance's grants kept; the key names that go to each host; what a running service still holds."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import core, settings, tailnet

KEY = tailnet.KEY


class TailnetTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="shaft-tailnet-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.file = self.dir / "settings.env"
        self.inst = self.dir / "instances"
        for n in ("wisp", "other"):
            (self.inst / n / "shaft").mkdir(parents=True)
            (self.inst / n / ".git").mkdir()
        for p in (mock.patch.object(core, "SETTINGS_FILE", self.file), mock.patch.object(core, "SUP_DIR", self.dir),
                  mock.patch.object(core, "INSTANCES", self.inst), mock.patch.object(settings, "log"),
                  mock.patch("supervisor.version.SERVICES", self.dir / "services"),
                  mock.patch.dict(core._file_cache, {"stamp": None, "values": {}}),
                  mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(KEY, None)

    def run_verb(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tailnet.command(*args)
        return code, out.getvalue().strip()

    def saved(self) -> dict:
        return json.loads(settings.file_values()[KEY]) if KEY in settings.file_values() else {}

    def test_grant_adds_to_the_instance_and_keeps_the_others(self):
        self.file.write_text(f'{KEY}={{"other": ["x.ts.net:443"], "wisp": ["box.ts.net:443"]}}\nSHAFT_OTHER_X=1\n')
        code, said = self.run_verb("wisp", "grant", "BOX.ts.net.:8443")
        self.assertEqual(code, 0, said)
        self.assertIn("wisp may call box.ts.net:8443", said)
        self.assertEqual(self.saved(), {"other": ["x.ts.net:443"], "wisp": ["box.ts.net:443", "box.ts.net:8443"]})
        self.assertIn("SHAFT_OTHER_X=1", self.file.read_text(), "the file's other settings are kept")

    def test_granting_what_is_granted_changes_nothing(self):
        self.file.write_text(f'{KEY}={{"wisp": ["box.ts.net:443"]}}\n')
        before = self.file.read_text()
        self.assertEqual(self.run_verb("wisp", "grant", "box.ts.net:443"), (0, "wisp: nothing to change"))
        self.assertEqual(self.file.read_text(), before)

    def test_revoking_the_last_host_removes_the_setting(self):
        """No empty {"wisp": []} left behind: the last grant gone, the key is gone from the file."""
        self.file.write_text(f'{KEY}={{"wisp": ["box.ts.net:443"]}}\n')
        self.assertEqual(self.run_verb("wisp", "revoke", "box.ts.net:443")[0], 0)
        self.assertNotIn(KEY, settings.file_values())
        self.file.write_text(f'{KEY}={{"other": ["x.ts.net:443"], "wisp": ["a.ts.net:1", "b.ts.net:2"]}}\n')
        self.assertEqual(self.run_verb("wisp", "off")[0], 0)
        self.assertEqual(self.saved(), {"other": ["x.ts.net:443"]})

    def test_refusals_leave_the_file_alone(self):
        self.file.write_text(f'{KEY}=not json\n')
        code, said = self.run_verb("wisp", "grant", "box.ts.net:443")
        self.assertEqual(code, 1)
        self.assertIn("is invalid", said)
        self.assertEqual(self.file.read_text(), f'{KEY}=not json\n')
        self.file.write_text("")
        for bad in ("box.ts.net", "box.ts.net:0", "http://box.ts.net:80"):
            self.assertEqual(self.run_verb("wisp", "grant", bad)[0], 1, bad)
        with self.assertRaises(SystemExit):      # the CLI's unknown-instance exit (core.instance_root)
            tailnet.change("nobody", "grant", "box.ts.net:443")
        with mock.patch.dict(os.environ, {KEY: "{}"}):
            code, said = self.run_verb("wisp", "grant", "box.ts.net:443")
            self.assertEqual(code, 1)
            self.assertIn("environment", said)
            self.assertFalse(tailnet.access("wisp")["editable"])
        self.assertEqual(self.file.read_text(), "")

    def test_a_change_meanwhile_is_refused_not_overwritten(self):
        """Compare-and-set: the file changed between the verb's read and its write (another editor) → refused."""
        self.file.write_text(f'{KEY}={{"wisp": ["box.ts.net:443"]}}\n')
        real = settings.set_values

        def interleaved(changes, expect=None, **kw):
            self.file.write_text(f'{KEY}={{"other": ["y.ts.net:443"]}}\n')
            core._file_cache.update(stamp=None, values={})
            return real(changes, expect, **kw)

        with mock.patch.object(settings, "set_values", side_effect=interleaved):
            code, said = self.run_verb("wisp", "grant", "box.ts.net:8443")
        self.assertEqual(code, 1)
        self.assertIn("changed since you looked", said)
        self.assertEqual(self.saved(), {"other": ["y.ts.net:443"]})

    def test_access_names_the_keys_never_their_values(self):
        core.store_secret(self.inst / "wisp", "box-ro", "secret-value-3e9d", ["box.ts.net"])
        core.store_secret(self.inst / "wisp", "github", "secret-value-77aa", ["api.github.com"])
        self.file.write_text(f'{KEY}={{"wisp": ["box.ts.net:443", "lab.ts.net:80"]}}\n')
        a = tailnet.access("wisp")
        self.assertEqual(a["hosts"], [{"host": "box.ts.net", "port": 443, "keys": ["box-ro"]},
                                      {"host": "lab.ts.net", "port": 80, "keys": []}])
        self.assertNotIn("secret-value", json.dumps(a))
        code, said = self.run_verb("wisp")
        self.assertIn("lab.ts.net:80 · keys: none", said)
        self.assertNotIn("secret-value", said)

    def test_not_live_names_a_running_service_holding_other_grants(self):
        services = self.dir / "services"
        services.mkdir()
        record = {"pid": os.getpid(), "knobs": {KEY: {"raw": '{"wisp": ["box.ts.net:443"]}', "source": "file"}}}
        (services / "api.json").write_text(json.dumps(record))
        (services / "web.json").write_text(json.dumps({"pid": os.getpid(), "knobs": {}}))   # never read it yet
        self.file.write_text(f'{KEY}={{"wisp": ["box.ts.net:443"]}}\n')
        self.assertEqual(tailnet.not_live(), [])
        code, said = self.run_verb("wisp", "grant", "box.ts.net:8443")
        self.assertEqual(code, 0)
        self.assertIn("not live yet in api", said)
        self.assertEqual(tailnet.access("wisp")["not_live"], ["api"])


    def test_the_web_access_page_runs_the_verb(self):
        from supervisor import web_config
        from supervisor.web_actions import Refused
        with mock.patch.object(web_config, "_ran", return_value=(200, "ok")) as ran:
            web_config.run("tailnet", "wisp", {"op": "grant", "what": " box.ts.net:443 "})
            web_config.run("tailnet", "wisp", {"op": "revoke", "what": "box.ts.net:443"})
            web_config.run("tailnet", "wisp", {"op": "off"})
        self.assertEqual([c.args[0] for c in ran.call_args_list],
                         [["tailnet", "wisp", "grant", "box.ts.net:443"], ["tailnet", "wisp", "revoke", "box.ts.net:443"],
                          ["tailnet", "wisp", "off"]])
        for form in ({"op": "grant"}, {"op": "maybe", "what": "a:1"}, {"op": "grant", "what": "--all"}):
            with self.assertRaises(Refused):
                web_config.run("tailnet", "wisp", form)


    def test_review_findings_stay_fixed(self):
        """2026-12-07 review: (1) a U+2028 in a value split it into several settings-file records; (2) an invalid
        environment value hid the file's grants the broker still honours; (3) " box:443 " was a grant here but not in
        the broker's parser before the move; (5) a newline in the web form's host reached the action log."""
        with self.assertRaises(settings.Refused):
            settings.check(KEY, '{"wisp": ["box.ts.net:443"]}\u2028SHAFT_OTHER=1')
        with self.assertRaises(settings.Refused):
            settings.check(KEY, '{"wisp": []}\n')
        self.file.write_text(f'{KEY}={{"wisp": ["box.ts.net:443"]}}\n')
        with mock.patch.dict(os.environ, {KEY: "oops"}):
            grants, source, problem = tailnet.now()
            self.assertEqual((grants, source), ({"wisp": frozenset({("box.ts.net", 443)})}, "file"))
            self.assertIn("environment is invalid", problem)
            self.assertEqual([h["port"] for h in tailnet.access("wisp")["hosts"]], [443])
        with self.assertRaises(ValueError):
            tailnet.parse('{"wisp": [" box.ts.net:443 "]}')
        from supervisor import web_config
        from supervisor.web_actions import Refused
        with mock.patch.object(web_config, "_ran") as ran, self.assertRaises(Refused):
            web_config.run("tailnet", "wisp", {"op": "grant", "what": "box.ts.net\nx:443"})
        ran.assert_not_called()


if __name__ == "__main__":
    unittest.main()

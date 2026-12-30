"""The operator's spending limits for an instance (`shaft limits`), kept in supervisor/tools/<name>.json."""
from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest import mock

from supervisor import autonomy, cloudllm, core


class LimitsTest(unittest.TestCase):
    def setUp(self):
        self.sup = Path(tempfile.mkdtemp(prefix="shaft-limits-"))
        self.addCleanup(shutil.rmtree, self.sup, True)
        p = mock.patch.object(core, "SUP_DIR", self.sup)
        p.start()
        self.addCleanup(p.stop)

    def cli(self, *argv) -> tuple[int, str]:
        from supervisor import __main__ as cli
        out = io.StringIO()
        with mock.patch.object(cli, "instance_root", lambda n: self.sup), \
                mock.patch.object(cli, "instance_names", lambda: ["wisp"]), \
                mock.patch.object(autonomy, "instance_config", lambda n: {"WAKE_INTERVAL_MINUTES": "5"}), \
                mock.patch.object(cli, "log", lambda m: None), redirect_stdout(out), redirect_stderr(out):
            try:
                code = cli.main(["limits", *argv])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_tool_setting_cas_and_atomic_replace_preserve_other_keys(self):
        core._update_tool_settings("wisp", channel="web", cloud_daily_usd=5)
        with self.assertRaises(core.StaleSetting):
            core._update_tool_settings("wisp", expect={"channel": "auto"}, channel="telegram")
        real = core.os.replace
        def replace(source, destination):
            self.assertEqual(json.loads(destination.read_text())["channel"], "web")
            self.assertEqual(json.loads(Path(source).read_text()), {"channel": "telegram", "cloud_daily_usd": 5})
            real(source, destination)
        with mock.patch.object(core.os, "replace", side_effect=replace) as replaced:
            core._update_tool_settings("wisp", expect={"channel": "web"}, channel="telegram")
        replaced.assert_called_once()
        self.assertEqual(core._tool_settings("wisp"), {"channel": "telegram", "cloud_daily_usd": 5})

    def test_tool_writers_serialize_read_modify_write(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        real = core._read_tool_settings
        def read(name):
            result = real(name)
            if threading.current_thread().name == "first-writer":
                entered.set()
                self.assertTrue(release.wait(3))
            return result
        answers = []
        def write(value):
            try:
                core._update_tool_settings("wisp", expect={"channel": None}, channel=value)
                answers.append("saved")
            except core.StaleSetting:
                answers.append("stale")
        with mock.patch.object(core, "_read_tool_settings", side_effect=read):
            first = threading.Thread(target=write, args=("web",), name="first-writer")
            second = threading.Thread(target=write, args=("telegram",))
            first.start()
            try:
                self.assertTrue(entered.wait(3))
                second.start()
            finally:
                release.set()
                first.join(4)
                if second.ident is not None: second.join(4)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertCountEqual(answers, ["saved", "stale"])

    def test_shared_limit_validation_keeps_cli_refusal_wording_and_exit_code(self):
        for limit in ("cloud-cap", "consult-cap"):
            value = "-1"
            message = f"{limit} must be a positive amount (or off), not {value!r}"
            with self.assertRaisesRegex(ValueError, "must be a positive") as raised:
                core.limit_value(limit, value)
            self.assertEqual(str(raised.exception), message)
            self.assertEqual(self.cli("wisp", limit, value), (2, message + "\n"))

    def test_wake_floor_removed_legacy_setting_is_ignored(self):
        core._update_tool_settings("wisp", wake_floor_minutes=5)
        with mock.patch.object(autonomy, "instance_config", return_value={"WAKE_INTERVAL_MINUTES": "3"}):
            self.assertEqual(autonomy.wake_interval("wisp"), timedelta(minutes=3))
        self.assertIsNone(autonomy.wake_interval("wisp", {"WAKE_INTERVAL_MINUTES": "0"}))

    def test_wake_floor_removed_cli_rejects_it_without_writing(self):
        code, out = self.cli("wisp", "wake-floor", "5")
        self.assertFalse((self.sup / "tools").exists())
        self.assertEqual(code, 2)
        self.assertIn("invalid choice: 'wake-floor'", out)

    def test_the_operator_s_cap_is_the_one_enforced(self):
        body = {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "hi"}]}
        with mock.patch.object(cloudllm, "spent_today", lambda i: 9.0):
            with self.assertRaisesRegex(cloudllm.CloudError, r"spent \$9.00 .* \(cap \$8.00\)"):
                cloudllm.complete("wisp", dict(body), {"ANTHROPIC_API_KEY": "k"}, {})
            core._update_tool_settings("wisp", cloud_daily_usd=15)
            self.assertEqual(cloudllm.daily_cap("wisp"), 15.0)
            with mock.patch.object(cloudllm, "_send", return_value=(None, "stopped here")), \
                    self.assertRaisesRegex(cloudllm.CloudError, "cloud model call failed"):   # past the cap check
                cloudllm.complete("wisp", dict(body), {"ANTHROPIC_API_KEY": "k"}, {})
        self.assertEqual(cloudllm.daily_cap("wisp@trial:t-1"), cloudllm.DAILY_USD)        # trials keep the default
        self.assertEqual(cloudllm.daily_cap("kiln"), cloudllm.DAILY_USD)

    def test_cli_sets_shows_and_resets_and_keeps_other_settings(self):
        core._update_tool_settings("wisp", off=["delegate_coding"], mail=[{"account": "a", "label": "L"}])
        self.assertEqual(self.cli("wisp", "cloud-cap", "15")[0], 0)
        self.assertEqual(self.cli("wisp", "consult-cap", "6")[0], 0)
        code, out = self.cli("wisp")
        self.assertEqual(code, 0)
        self.assertIn("wakes every 5 min · cloud cap $15.00 (yours)", out)
        self.assertIn("consult cap $6.00 (yours)", out)
        saved = json.loads((self.sup / "tools" / "wisp.json").read_text())
        self.assertEqual((saved["cloud_daily_usd"], saved["consult_daily_usd"]), (15.0, 6.0))
        self.assertEqual(saved["off"], ["delegate_coding"])                                # other settings kept
        self.assertEqual(self.cli("wisp", "cloud-cap", "lots")[0], 2)
        self.assertEqual(self.cli("wisp", "cloud-cap", "off")[0], 0)
        self.assertEqual(self.cli("wisp", "consult-cap", "off")[0], 0)
        saved = json.loads((self.sup / "tools" / "wisp.json").read_text())
        self.assertEqual(saved, {"off": ["delegate_coding"], "mail": [{"account": "a", "label": "L"}]})


if __name__ == "__main__":
    unittest.main()

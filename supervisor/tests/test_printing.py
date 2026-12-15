"""Printing on the server Mac's CUPS printers (supervisor/printing.py, broker printer_list / print_file, CLI, app API,
web config, and ReplayBroker). Subprocess calls to lpstat/lp are monkeypatched so nothing is ever printed."""
from __future__ import annotations

import io
import json
import os
import subprocess
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import actions, app_api, broker, core, printing, setup, web_actions, web_config
from supervisor.__main__ import main
from supervisor.tests import test_app_api

INSTANCE = "wisp"

SAMPLE_LPSTAT_P = """\
printer Brother_HL is idle.  enabled since Mon Jan 01 12:00:00 2026
\tForm mounted:
\tContent types: any
\tDescription: Brother HL-L2350DW
\tLocation: Study
printer Office_Color now printing Office_Color-19.  enabled since Mon Jan 01 12:05:00 2026
\tDescription: Office Color Laser
printer Old_Inkjet disabled since Mon Jan 01 11:00:00 2026 -
\tPaused
"""

SAMPLE_PRINTERS = [
    {"name": "Brother_HL", "default": True, "state": "idle", "description": "Brother HL-L2350DW"},
    {"name": "Office_Color", "default": False, "state": "printing", "description": "Office Color Laser"},
]


def _completed(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


class PrintingModuleTest(unittest.TestCase):
    def test_parse_printers_and_default(self):
        default = printing.parse_default("system default destination: Brother_HL\n")
        self.assertEqual(default, "Brother_HL")
        rows = printing.parse_printers(SAMPLE_LPSTAT_P, default=default)
        self.assertEqual(rows, [
            {"name": "Brother_HL", "default": True, "state": "idle", "description": "Brother HL-L2350DW"},
            {"name": "Office_Color", "default": False, "state": "printing", "description": "Office Color Laser"},
            {"name": "Old_Inkjet", "default": False, "state": "disabled"},
        ])

    def test_parse_no_default_and_no_printers(self):
        self.assertIsNone(printing.parse_default("no system default destination\n"))
        self.assertIsNone(printing.parse_default(""))
        self.assertEqual(printing.parse_printers("", default=None), [])
        plain = "printer Solo is idle.  enabled since Mon Jan 01 12:00:00 2026\n"
        self.assertEqual(printing.parse_printers(plain, default=None),
                         [{"name": "Solo", "default": False, "state": "idle"}])

    def test_printers_handles_no_destinations_added_and_no_default(self):
        with mock.patch.object(printing, "present", return_value=True):
            with mock.patch.object(subprocess, "run",
                                   return_value=_completed([printing.LPSTAT, "-l", "-p"], 1,
                                                           stderr="lpstat: No destinations added.\n")):
                self.assertEqual(printing.printers(), [])

            calls = []
            def fake_run(args, **kwargs):
                calls.append((args, kwargs))
                if "-p" in args:
                    return _completed(args, 0, stdout=SAMPLE_LPSTAT_P)
                return _completed(args, 0, stdout="no system default destination\n")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                rows = printing.printers()
            self.assertEqual([r["name"] for r in rows], ["Brother_HL", "Office_Color", "Old_Inkjet"])
            self.assertTrue(all(not r["default"] for r in rows))
            self.assertEqual(calls[0][1]["env"]["LC_MESSAGES"], "C")

    def test_print_file_argument_list_and_job_id(self):
        seen = []
        def fake_run(args, **kwargs):
            seen.append((args, kwargs))
            return _completed(args, 0, stdout="request id is Brother_HL-42 (1 file(s))\n")

        with mock.patch.object(printing, "present", return_value=True), \
                mock.patch.object(subprocess, "run", side_effect=fake_run):
            job = printing.print_file(Path("/tmp/report.pdf"), printer="Brother_HL", copies=2,
                                      pages="1-3,5", two_sided=True, title="Quarterly Report")
            self.assertEqual(job, "Brother_HL-42")
            self.assertEqual(seen[0][0], [
                printing.LP, "-d", "Brother_HL", "-n", "2", "-P", "1-3,5",
                "-o", "sides=two-sided-long-edge", "-t", "Quarterly Report", "--", "/tmp/report.pdf",
            ])
            self.assertFalse(seen[0][1].get("shell", False))

            # Text and Markdown files are sent as plain text
            job2 = printing.print_file(Path("/tmp/notes.md"), printer=None, copies=1,
                                       pages=None, two_sided=False, title="notes.md")
            self.assertEqual(job2, "Brother_HL-42")
            self.assertEqual(seen[1][0], [
                printing.LP, "-n", "1", "-o", "document-format=text/plain", "-t", "notes.md", "--", "/tmp/notes.md",
            ])

    def test_print_file_failure_and_timeout(self):
        with mock.patch.object(printing, "present", return_value=True):
            with mock.patch.object(subprocess, "run",
                                   return_value=_completed([printing.LP], 1, stderr="lp: The printer or class does not exist.\n")):
                with self.assertRaises(printing.PrintError) as ctx:
                    printing.print_file(Path("/tmp/a.pdf"), printer="Ghost", copies=1, pages=None, two_sided=False, title="a.pdf")
                self.assertIn("does not exist", str(ctx.exception))
            with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired([printing.LP], 30)):
                with self.assertRaises(printing.PrintError) as ctx:
                    printing.print_file(Path("/tmp/a.pdf"), printer=None, copies=1, pages=None, two_sided=False, title="a.pdf")
                self.assertIn("more than", str(ctx.exception))

    def test_file_type_refusal(self):
        with mock.patch.object(printing, "present", return_value=True), \
                mock.patch.object(subprocess, "run") as run:
            for bad in ("doc.docx", "page.html", "script.py", "archive.zip", "README"):
                with self.subTest(bad=bad), self.assertRaises(printing.PrintError) as ctx:
                    printing.print_file(Path(bad), printer=None, copies=1, pages=None, two_sided=False, title=bad)
                self.assertIn("PDF", str(ctx.exception))
            run.assert_not_called()

    def test_pages_validation(self):
        for ok in ("1", "1-3", "1-3,5", "2-2,10-12", " 1-2 "):
            self.assertEqual(printing.validate_pages(ok), ok.strip())
        self.assertIsNone(printing.validate_pages(None))
        self.assertIsNone(printing.validate_pages("   "))
        for bad in ("0", "0-3", "5-2", "1-", "-3", "1,,3", "1-3;id", "1-2-3", "abc", 123):
            with self.subTest(bad=bad), self.assertRaises(printing.PrintError):
                printing.validate_pages(bad)

    def test_copies_bounds(self):
        for ok in (1, 5, 10):
            self.assertEqual(printing.validate_copies(ok), ok)
        for bad in (0, -1, 11, 100, True, False, "2", 1.5):
            with self.subTest(bad=bad), self.assertRaises(printing.PrintError):
                printing.validate_copies(bad)


class PrintingBrokerAndApiTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.enterContext(mock.patch.object(printing, "printers", return_value=list(SAMPLE_PRINTERS)))
        self.lp_calls: list[tuple] = []
        def fake_print_file(path, printer=None, copies=1, pages=None, two_sided=False, title=""):
            self.lp_calls.append((Path(path).read_bytes(), Path(path).suffix, printer, copies, pages, two_sided, title))
            return f"{printer or 'Brother_HL'}-{len(self.lp_calls)}"
        self.enterContext(mock.patch.object(printing, "print_file", side_effect=fake_print_file))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log",
                                    root=self.inst / INSTANCE, share=True)
        (self.inst / INSTANCE / "report.pdf").write_bytes(b"%PDF-1.4\nhello secret body\n")
        (self.inst / INSTANCE / "note.md").write_text("# Heading\nbody text\n")

    def offered(self, brk=None) -> set[str]:
        return {s["function"]["name"] for s in (brk or self.broker).tool_specs()}

    def cli(self, *args) -> str:
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["printing", *args]), 0)
        return out.getvalue()

    def test_off_by_default_hides_tools_and_refuses_calls(self):
        self.assertFalse(core.printing_enabled(INSTANCE))
        self.assertFalse(self.offered() & set(broker.PRINT_TOOLS))
        for tool, args in (("printer_list", {}), ("print_file", {"path": "report.pdf"})):
            r = self.broker.call(tool, args)
            self.assertEqual(r, {"ok": False, "error": "printing is not switched on for you"})
        self.assertEqual(self.lp_calls, [])

    def test_cli_switch_lists_printers_and_logs(self):
        out = self.cli()
        self.assertIn(f"{INSTANCE}: printing off", out)
        self.assertIn("Brother_HL (default, idle)", out)
        self.assertIn(f"{INSTANCE}: printing on", self.cli(INSTANCE, "on"))
        self.assertTrue(core.printing_enabled(INSTANCE))
        self.assertIn(f"{INSTANCE}: printing on", self.cli(INSTANCE))
        self.assertIn(f"{INSTANCE}: printing off", self.cli(INSTANCE, "off"))
        self.assertFalse(core.printing_enabled(INSTANCE))
        with mock.patch.object(printing, "printers", side_effect=printing.PrintError("CUPS down")):
            self.assertIn("printers: CUPS down", self.cli())

    def test_on_offers_tools_lists_printers_and_prints_without_logging_contents(self):
        core.set_printing_enabled(INSTANCE, True)
        self.assertTrue(set(broker.PRINT_TOOLS) <= self.offered())
        # Battery exam (share=False -> grants_allowed=False) still hides printing
        exam = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log",
                             root=self.inst / INSTANCE, share=False)
        self.assertFalse(self.offered(exam) & set(broker.PRINT_TOOLS))

        listed = self.broker.call("printer_list", {})
        self.assertTrue(listed["ok"], listed)
        self.assertIn("Brother_HL (default, idle)", listed["result"])
        self.assertIn("Office_Color (printing)", listed["result"])

        r = self.broker.call("print_file", {"path": "report.pdf", "copies": 2, "pages": "1-2", "two_sided": True})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["result"], "Sent report.pdf to Brother_HL (job Brother_HL-1), 2 copies.")
        self.assertEqual(len(self.lp_calls), 1)
        data, suffix, printer, copies, pages, two_sided, title = self.lp_calls[0]
        self.assertEqual(data, b"%PDF-1.4\nhello secret body\n")
        self.assertEqual((suffix, printer, copies, pages, two_sided, title),
                         (".pdf", "Brother_HL", 2, "1-2", True, "report.pdf"))
        log = (self.sup / "broker.log").read_text()
        self.assertIn('"path": "report.pdf"', log)
        self.assertNotIn("hello secret body", log)

    def test_unknown_printer_and_no_default_are_refused(self):
        core.set_printing_enabled(INSTANCE, True)
        r = self.broker.call("print_file", {"path": "report.pdf", "printer": "NoSuchPrinter"})
        self.assertFalse(r["ok"])
        self.assertIn("is not on the operator's Mac", r["error"])
        with mock.patch.object(printing, "printers",
                               return_value=[{"name": "Office_Color", "default": False, "state": "idle"}]):
            r2 = self.broker.call("print_file", {"path": "report.pdf"})
            self.assertFalse(r2["ok"])
            self.assertIn("no default printer", r2["error"])
        self.assertEqual(self.lp_calls, [])

    def test_path_escapes_reserved_dirs_and_symlinks_are_refused(self):
        core.set_printing_enabled(INSTANCE, True)
        root = self.inst / INSTANCE
        for folder in ("secrets", ".git", "logs"):
            (root / folder).mkdir(exist_ok=True)
            (root / folder / "file.txt").write_text("private")
        outside = self.sup / "outside.txt"
        outside.write_text("outside secret")
        (root / "escape.txt").symlink_to(outside)

        for bad in ("/etc/passwd.txt", "../outside.txt", "sub/../../outside.txt",
                    "secrets/file.txt", ".git/file.txt", "logs/file.txt", "escape.txt"):
            with self.subTest(bad=bad):
                r = self.broker.call("print_file", {"path": bad})
                self.assertFalse(r["ok"], f"{bad} should have been refused")
        self.assertEqual(self.lp_calls, [])

    def test_per_run_cap(self):
        core.set_printing_enabled(INSTANCE, True)
        for i in range(broker.PRINT_JOBS_PER_RUN):
            r = self.broker.call("print_file", {"path": "report.pdf"})
            self.assertTrue(r["ok"], f"call {i + 1} failed: {r}")
        r = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertFalse(r["ok"])
        self.assertIn(f"at most {broker.PRINT_JOBS_PER_RUN} print jobs per run", r["error"])
        self.assertEqual(len(self.lp_calls), broker.PRINT_JOBS_PER_RUN)

    def test_conservative_action_route_refuses_print_file(self):
        core.set_printing_enabled(INSTANCE, True)
        with mock.patch.object(actions, "ACTION_INSTANCES", (INSTANCE,)):
            r = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertFalse(r["ok"])
        self.assertIn("conservative actions", r["error"])
        self.assertEqual(self.lp_calls, [])

    def test_replay_broker_reads_printers_but_never_prints(self):
        core.set_printing_enabled(INSTANCE, True)
        cache: dict = {}
        replay = broker.ReplayBroker(
            INSTANCE, self.sup, {}, self.sup / "replay-broker.log",
            state_root=self.inst / INSTANCE, start_commit="HEAD",
            as_of=datetime(2026, 12, 1, 10, 0), cache=cache, cache_lock=threading.Lock(),
            billed="trial", tools_log=self.sup / "tools.log",
        )
        self.assertTrue(set(broker.PRINT_TOOLS) <= self.offered(replay))
        listed = replay.call("printer_list", {})
        self.assertTrue(listed["ok"], listed)
        self.assertIn("Brother_HL", listed["result"])

        # Real printing.print_file must never be invoked in a replay
        with mock.patch.object(printing, "print_file", side_effect=AssertionError("lp called in replay!")):
            r = replay.call("print_file", {"path": "report.pdf", "copies": 2})
        self.assertTrue(r["ok"], r)
        self.assertRegex(r["result"], r"^Sent report\.pdf to Brother_HL \(job Brother_HL-sim\d+\), 2 copies\.$")
        self.assertEqual(replay.trace[-1]["tool"], "print_file")
        self.assertIn("simulated: not printed", replay.trace[-1]["tags"])
        self.assertEqual(self.lp_calls, [])

        # Validation still runs in a replay
        bad = replay.call("print_file", {"path": "../outside.pdf"})
        self.assertFalse(bad["ok"])

    def test_app_api_grant_setup_access_and_web_config(self):
        self.assertEqual(app_api._access_args(INSTANCE, {"grant": "printing", "action": "grant"}),
                         [["printing", INSTANCE, "on"]])
        self.assertEqual(app_api._access_args(INSTANCE, {"grant": "printing", "action": "revoke"}),
                         [["printing", INSTANCE, "off"]])
        with self.assertRaises(app_api.Refusal):
            app_api._access_args(INSTANCE, {"grant": "printing", "action": "grant", "what": "Brother_HL"})

        with mock.patch("supervisor.browser.version", return_value=None):
            acc = setup.access(INSTANCE)
            self.assertFalse(acc["printing"])
            self.assertNotIn("print_file", "\n".join(setup._granted(acc)))
            core.set_printing_enabled(INSTANCE, True)
            acc_on = setup.access(INSTANCE)
            self.assertTrue(acc_on["printing"])
            self.assertIn("print_file", "\n".join(setup._granted(acc_on)))

        self.assertIn("printing", web_config.VERBS)
        self.assertEqual(web_actions.CHECK["printing"], "Access")
        page = str(web_config.access_page(INSTANCE, web_config.access(INSTANCE)))
        self.assertIn("Your printers", page)
        with mock.patch.object(web_config, "_ran", return_value=(200, "ok")) as ran:
            self.assertEqual(web_config.run("printing", INSTANCE, {"op": "off"}), (200, "ok"))
            ran.assert_called_once_with(["printing", INSTANCE, "off"])


if __name__ == "__main__":
    unittest.main()

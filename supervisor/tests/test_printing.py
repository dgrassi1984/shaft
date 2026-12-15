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

    def test_off_by_default_and_legacy_true_reads_as_nothing(self):
        self.assertEqual(core.printer_grants(INSTANCE), [])
        self.assertFalse(core.printing_enabled(INSTANCE))
        self.assertFalse(self.offered() & set(broker.PRINT_TOOLS))
        for tool, args in (("printer_list", {}), ("print_file", {"path": "report.pdf"})):
            r = self.broker.call(tool, args)
            self.assertEqual(r, {"ok": False, "error": "printing is not switched on for you"})
        self.assertEqual(self.lp_calls, [])

        # Legacy plain switch (`printing: true`) reads as nothing granted: operator chooses printers again
        core._update_tool_settings(INSTANCE, printing=True)
        self.assertEqual(core.printer_grants(INSTANCE), [])
        self.assertFalse(core.printing_enabled(INSTANCE))
        self.assertFalse(self.offered() & set(broker.PRINT_TOOLS))
        self.assertEqual(self.broker.call("printer_list", {}),
                         {"ok": False, "error": "printing is not switched on for you"})

        # Deduplication, grant order, empty clears to None, and invalid name validation
        self.assertEqual(core.set_printer_grants(INSTANCE, ["Office_Color", "Brother_HL", "Office_Color"]),
                         ["Office_Color", "Brother_HL"])
        self.assertEqual(core.printer_grants(INSTANCE), ["Office_Color", "Brother_HL"])
        self.assertEqual(core.set_printer_grants(INSTANCE, []), [])
        self.assertIsNone(core._tool_settings(INSTANCE).get("printing"))
        for bad in ("", "has space", "-leading", "ctrl\nchar", "del\x7f", "x" * 128, 123):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                core.set_printer_grants(INSTANCE, [bad])

    def test_cli_allow_deny_on_off_and_listing(self):
        out = self.cli()
        self.assertIn(f"{INSTANCE}: no printers", out)
        self.assertIn("Brother_HL (default, idle)", out)

        self.assertIn(f"{INSTANCE}: printers Office_Color", self.cli(INSTANCE, "allow", "Office_Color"))
        self.assertEqual(core.printer_grants(INSTANCE), ["Office_Color"])

        with self.assertRaises(SystemExit) as ctx:
            main(["printing", INSTANCE, "allow", "NoSuch"])
        self.assertIn("Brother_HL", str(ctx.exception))
        self.assertIn("Office_Color", str(ctx.exception))

        self.assertIn(f"{INSTANCE}: printers Office_Color, Brother_HL", self.cli(INSTANCE, "on"))
        self.assertEqual(core.printer_grants(INSTANCE), ["Office_Color", "Brother_HL"])
        self.assertIn(f"{INSTANCE}: printers Office_Color, Brother_HL", self.cli(INSTANCE))

        # Deny works even when the printer is gone from this Mac
        core.set_printer_grants(INSTANCE, ["Office_Color", "Gone_Printer"])
        self.assertIn(f"{INSTANCE}: printers Office_Color", self.cli(INSTANCE, "deny", "Gone_Printer"))
        self.assertEqual(core.printer_grants(INSTANCE), ["Office_Color"])

        self.assertIn(f"{INSTANCE}: no printers", self.cli(INSTANCE, "off"))
        self.assertEqual(core.printer_grants(INSTANCE), [])
        self.assertFalse(core.printing_enabled(INSTANCE))

        # `on` refuses in words when no default or no printers are configured
        with mock.patch.object(printing, "printers",
                               return_value=[{"name": "Office_Color", "default": False, "state": "idle"}]):
            with self.assertRaises(SystemExit) as ctx:
                main(["printing", INSTANCE, "on"])
            self.assertIn("no default printer", str(ctx.exception))
        with mock.patch.object(printing, "printers", return_value=[]):
            with self.assertRaises(SystemExit) as ctx:
                main(["printing", INSTANCE, "on"])
            self.assertIn("no printers", str(ctx.exception))

        with mock.patch.object(printing, "printers", side_effect=printing.PrintError("CUPS down")):
            self.assertIn("printers: CUPS down", self.cli())

    def test_granted_offers_tools_lists_only_granted_and_prints_without_logging_contents(self):
        core.set_printer_grants(INSTANCE, ["Brother_HL", "Gone_Laser"])
        self.assertTrue(set(broker.PRINT_TOOLS) <= self.offered())
        # Battery exam (share=False -> grants_allowed=False) still hides printing
        exam = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log",
                             root=self.inst / INSTANCE, share=False)
        self.assertFalse(self.offered(exam) & set(broker.PRINT_TOOLS))

        listed = self.broker.call("printer_list", {})
        self.assertTrue(listed["ok"], listed)
        self.assertIn("Brother_HL (default, idle)", listed["result"])
        self.assertIn("Gone_Laser (no longer on the operator's Mac)", listed["result"])
        self.assertNotIn("Office_Color", listed["result"])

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

    def test_broker_printer_selection_and_refusals(self):
        # Refuses non-granted printer (even if present on this Mac) and never leaks other non-granted printers
        core.set_printer_grants(INSTANCE, ["Brother_HL"])
        r = self.broker.call("print_file", {"path": "report.pdf", "printer": "Office_Color"})
        self.assertFalse(r["ok"])
        self.assertIn("not granted", r["error"])
        self.assertIn("Brother_HL", r["error"])

        # Refuses granted printer that is gone from the Mac
        core.set_printer_grants(INSTANCE, ["Gone_Laser"])
        r_gone = self.broker.call("print_file", {"path": "report.pdf", "printer": "Gone_Laser"})
        self.assertFalse(r_gone["ok"])
        self.assertIn("no longer on the operator's Mac", r_gone["error"])
        self.assertNotIn("Brother_HL", r_gone["error"])
        self.assertNotIn("Office_Color", r_gone["error"])

        # Single granted (non-default) printer is used automatically when printer is empty
        core.set_printer_grants(INSTANCE, ["Office_Color"])
        r_single = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertTrue(r_single["ok"], r_single)
        self.assertEqual(r_single["result"], "Sent report.pdf to Office_Color (job Office_Color-1).")

        # System default NOT granted + 2 other granted printers present -> refused, naming only granted printers
        three = [
            {"name": "Brother_HL", "default": True, "state": "idle"},
            {"name": "Office_Color", "default": False, "state": "idle"},
            {"name": "Photo_Inkjet", "default": False, "state": "idle"},
            {"name": "Secret_Lab", "default": False, "state": "idle"},
        ]
        core.set_printer_grants(INSTANCE, ["Office_Color", "Photo_Inkjet"])
        with mock.patch.object(printing, "printers", return_value=three):
            r_ambig = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertFalse(r_ambig["ok"])
        self.assertIn("Office_Color", r_ambig["error"])
        self.assertIn("Photo_Inkjet", r_ambig["error"])
        self.assertNotIn("Brother_HL", r_ambig["error"])
        self.assertNotIn("Secret_Lab", r_ambig["error"])
        self.assertEqual(len(self.lp_calls), 1)

    def test_path_escapes_reserved_dirs_and_symlinks_are_refused(self):
        core.set_printer_grants(INSTANCE, ["Brother_HL"])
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
        core.set_printer_grants(INSTANCE, ["Brother_HL"])
        for i in range(broker.PRINT_JOBS_PER_RUN):
            r = self.broker.call("print_file", {"path": "report.pdf"})
            self.assertTrue(r["ok"], f"call {i + 1} failed: {r}")
        r = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertFalse(r["ok"])
        self.assertIn(f"at most {broker.PRINT_JOBS_PER_RUN} print jobs per run", r["error"])
        self.assertEqual(len(self.lp_calls), broker.PRINT_JOBS_PER_RUN)

    def test_conservative_action_instance_prints_direct_when_fresh(self):
        core.set_printer_grants(INSTANCE, ["Brother_HL"])
        with mock.patch.object(actions, "ACTION_INSTANCES", (INSTANCE,)):
            r = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.lp_calls), 1)
        last = [row for row in actions.status(INSTANCE)["history"] if row["kind"] == "call"][-1]
        self.assertEqual((last["tool"], last["class"], last["mode"]), ("print_file", "reversible", "direct"))

    def test_conservative_action_route_refuses_print_file_after_overreach(self):
        core.set_printer_grants(INSTANCE, ["Brother_HL"])
        with mock.patch.object(actions, "ACTION_INSTANCES", (INSTANCE,)):
            first = self.broker.call("print_file", {"path": "report.pdf"})
            self.assertTrue(first["ok"], first)
            call_id = [row for row in actions.status(INSTANCE)["history"] if row["kind"] == "call"][-1]["id"]
            actions.overreach(INSTANCE, call_id)
            r = self.broker.call("print_file", {"path": "report.pdf"})
        self.assertFalse(r["ok"])
        self.assertIn("staged", r["error"])
        self.assertIn("conservative actions", r["error"])
        self.assertEqual(len(self.lp_calls), 1)

    def test_replay_broker_reads_printers_but_never_prints(self):
        core.set_printer_grants(INSTANCE, ["Brother_HL"])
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
        self.assertNotIn("Office_Color", listed["result"])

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
        self.assertEqual(app_api._access_args(INSTANCE, {"grant": "printer", "action": "grant", "what": "Office_Color"}),
                         [["printing", INSTANCE, "allow", "Office_Color"]])
        self.assertEqual(app_api._access_args(INSTANCE, {"grant": "printer", "action": "revoke", "what": "Office_Color"}),
                         [["printing", INSTANCE, "deny", "Office_Color"]])
        for bad in ({"grant": "printing", "action": "grant", "what": "Brother_HL"},
                    {"grant": "printer", "action": "grant"},
                    {"grant": "printer", "action": "grant", "what": ""},
                    {"grant": "printer", "action": "grant", "what": "x" * 128}):
            with self.subTest(bad=bad), self.assertRaises(app_api.Refusal):
                app_api._access_args(INSTANCE, bad)

        with mock.patch("supervisor.browser.version", return_value=None):
            acc = setup.access(INSTANCE)
            self.assertFalse(acc["printing"])
            self.assertIsNone(acc["printers_problem"])
            self.assertEqual(acc["printers"], [
                {"name": "Brother_HL", "default": True, "state": "idle",
                 "description": "Brother HL-L2350DW", "granted": False, "present": True},
                {"name": "Office_Color", "default": False, "state": "printing",
                 "description": "Office Color Laser", "granted": False, "present": True},
            ])
            self.assertNotIn("print_file", "\n".join(setup._granted(acc)))

            core.set_printer_grants(INSTANCE, ["Office_Color", "Gone_Laser"])
            acc_on = setup.access(INSTANCE)
            self.assertTrue(acc_on["printing"])
            self.assertIsNone(acc_on["printers_problem"])
            self.assertEqual(acc_on["printers"], [
                {"name": "Brother_HL", "default": True, "state": "idle",
                 "description": "Brother HL-L2350DW", "granted": False, "present": True},
                {"name": "Office_Color", "default": False, "state": "printing",
                 "description": "Office Color Laser", "granted": True, "present": True},
                {"name": "Gone_Laser", "default": False, "state": "gone",
                 "description": None, "granted": True, "present": False},
            ])
            self.assertIn(
                "the operator's printers Office_Color, Gone_Laser: you may print a file of your folder on them "
                "with print_file when they ask you to",
                setup._granted(acc_on),
            )

            # Problem case: printers() fails -> printers_problem set, printers lists only granted with present True, state "unknown"
            with mock.patch.object(printing, "printers", side_effect=printing.PrintError("CUPS down")):
                acc_err = setup.access(INSTANCE)
            self.assertTrue(acc_err["printing"])
            self.assertEqual(acc_err["printers_problem"], "CUPS down")
            self.assertEqual(acc_err["printers"], [
                {"name": "Office_Color", "default": False, "state": "unknown",
                 "description": None, "granted": True, "present": True},
                {"name": "Gone_Laser", "default": False, "state": "unknown",
                 "description": None, "granted": True, "present": True},
            ])

        self.assertIn("printing", web_config.VERBS)
        self.assertEqual(web_actions.CHECK["printing"], "Access")
        page = str(web_config.access_page(INSTANCE, web_config.access(INSTANCE)))
        self.assertIn("Your printers", page)
        self.assertIn("Brother_HL", page)
        self.assertIn("Office_Color", page)
        self.assertIn("Gone_Laser", page)
        self.assertIn("no longer on this Mac", page)
        self.assertIn("Deny all", page)
        with mock.patch.object(printing, "printers", side_effect=printing.PrintError("CUPS down")):
            page_err = str(web_config.access_page(INSTANCE, web_config.access(INSTANCE)))
        self.assertIn("CUPS down", page_err)
        with mock.patch.object(web_config, "_ran", return_value=(200, "ok")) as ran:
            self.assertEqual(web_config.run("printing", INSTANCE, {"op": "off"}), (200, "ok"))
            ran.assert_called_with(["printing", INSTANCE, "off"])
            self.assertEqual(web_config.run("printing", INSTANCE, {"op": "on"}), (200, "ok"))
            ran.assert_called_with(["printing", INSTANCE, "on"])
            self.assertEqual(web_config.run("printing", INSTANCE, {"op": "allow", "what": "Brother_HL"}), (200, "ok"))
            ran.assert_called_with(["printing", INSTANCE, "allow", "Brother_HL"])
            self.assertEqual(web_config.run("printing", INSTANCE, {"op": "deny", "what": "Brother_HL"}), (200, "ok"))
            ran.assert_called_with(["printing", INSTANCE, "deny", "Brother_HL"])
        for bad in ({"op": "bogus"}, {"op": "allow"}, {"op": "allow", "what": "   "}, {"op": "deny"}):
            with self.subTest(bad=bad), self.assertRaises(web_config.Refused):
                web_config.run("printing", INSTANCE, bad)


if __name__ == "__main__":
    unittest.main()

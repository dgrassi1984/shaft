"""Paired app interaction batches, daily storage and the operator's report."""
import io
import json
import stat
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from unittest import mock

from supervisor import __main__ as cli, app_api, core, ux_log, ux_report, web
from supervisor.tests.test_app_api import AppTest

PATH = "/app/v1/ux"
SESSION = "0123456789abcdef"
APP = {"platform": "ios", "version": "1.4.0", "build": "3162"}


def event(q=0, kind="control", name="button", **fields):
    return {"s": SESSION, "q": q, "t": q * 100, "k": kind, "n": name, "srf": "iphone", **fields}


def batch(*rows, key="batch-1"):
    return {"batch": key, "app": APP, "events": list(rows)}


class UXLogTest(AppTest):
    def setUp(self):
        super().setUp()
        self.folder = self.sup / "ux"
        self.today = date(2026, 12, 24)
        clock = self.enterContext(mock.patch.object(ux_log, "date", wraps=date))
        clock.today.side_effect = lambda: self.today

    def day_file(self, age=0):
        return self.folder / f"{self.today - timedelta(days=age)}.jsonl"

    def post(self, payload):
        response = self.api(PATH, "POST", payload)
        self.assertEqual(response.status, 200, response.body)
        return json.loads(response.body)

    def test_requires_paired_bearer_and_reports_server_default(self):
        for method in ("GET", "POST"):
            self.error(self.api(PATH, method, bearer=False), 401, "unpaired")
        self.error(self.api(PATH, "DELETE"), 405, "method")
        setting = core.KNOBS["SHAFT_UX_LOG"]
        self.assertEqual(setting.default, "0")
        self.assertEqual(setting.services, ("web",))
        self.assertTrue(setting.web)
        with mock.patch.object(ux_log, "DEFAULT", setting.parse(setting.default)):
            self.assertEqual(self.get(PATH), {"default": False})
            self.assertEqual(self.post(batch(event())), {"kept": 1, "dropped": 0})
        with mock.patch.object(ux_log, "DEFAULT", setting.parse("1")):
            self.assertEqual(self.get(PATH), {"default": True})

    def test_invalid_rows_are_dropped_and_counted(self):
        good = event(title="Delete %@?", at="WorkScreen.swift:212 body", f={"pressed": True, "x": 17.2, "via": "pointer"})
        bad = [
            event(text="some free text"), event(name="email@example.com"), event(f={"text": "some free text"}),
            event(scr="S" * 81), event(name="a" * 81), event(title="T" * 121), event(title="line\nline"),
            event(at="folder/WorkScreen.swift:212"), event(f={"word": "x" * 41}),
            event(f={"number": float("nan")}), event(f={"number": float("inf")}), event(q=True), event(t=False),
            event(ms=True), event(ms=86_400_001), event(f={"nested": {"x": 1}}), event(f={"nested": [1]}),
            event(f={f"f{i}": i for i in range(13)}), event(p="ios"), event(srf="watch"), event(kind="message"), [],
        ]
        app_api.log.reset_mock()
        self.assertEqual(self.post(batch(good, *bad)), {"kept": 1, "dropped": len(bad)})
        stored = list(ux_log.read())
        self.assertEqual(stored, [{**good, "p": "ios", "v": "1.4.0", "b": "3162"}])
        app_api.log.assert_not_called()

    def test_late_reply_wait_flag_is_optional_and_only_valid_on_reply_timings(self):
        good = [event(0, "wait", "first_text", ms=500, f={"late": True}), event(1, "wait", "reply", ms=700)]
        bad = [event(2, "wait", "reply", ms=700, f={"late": 1}),
               event(3, "wait", "offline", ms=700, f={"late": True}),
               event(4, "request", "GET /other", ms=700, f={"late": True})]
        self.assertEqual(self.post(batch(*good, *bad)), {"kept": len(good), "dropped": len(bad)})
        self.assertEqual([row.get("f") for row in ux_log.read()], [{"late": True}, None])

    def test_bad_envelope_and_size(self):
        for data in ({}, {**batch(), "batch": "invalid!"}, {**batch(), "extra": 1},
                     {**batch(), "app": {**APP, "device": "example"}}, {**batch(), "app": {**APP, "build": 3162}},
                     {**batch(), "app": {**APP, "version": "free text"}}, {**batch(), "events": {}},
                     batch(*([event()] * 501))):
            self.error(self.api(PATH, "POST", data), 400, "bad_request")
        self.error(self.api(PATH, "POST", body=b" " * (web.DEFAULT_BODY_LIMIT + 1)), 413, "too_large")
        self.error(self.api(PATH, "POST", body=b'{"batch":"'), 400, "bad_request")
        self.assertFalse(self.folder.exists())

    def test_resends_writes_and_modes(self):
        data = batch(event(), event(q=True))
        with ThreadPoolExecutor(max_workers=4) as threads:
            results = list(threads.map(lambda _: ux_log.append(data), range(8)))
        self.assertEqual(results, [(1, 1)] * 8)
        self.assertEqual(self.post(data), {"kept": 1, "dropped": 1})
        self.assertEqual(len(self.day_file().read_bytes().splitlines()), 1)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.day_file().stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.folder / ".lock").stat().st_mode), 0o600)

    def test_app_version_and_build_digit_limits(self):
        for field, value in (("version", "10000.1.1"), ("version", "1.10000.1"),
                             ("version", "1.1.10000"), ("build", "12345678901")):
            with self.subTest(field=field, value=value):
                data = {**batch(event()), "app": {**APP, field: value}}
                self.error(self.api(PATH, "POST", data), 400, "bad_request")
        app = {**APP, "version": "1234.5678.9012", "build": "1234567890"}
        self.assertEqual(self.post({**batch(event()), "app": app}), {"kept": 1, "dropped": 0})
        row, = ux_log.read()
        self.assertEqual((row["v"], row["b"]), (app["version"], app["build"]))

    def test_retention_and_reader_skip_torn_lines_and_deduplicate_across_days(self):
        self.folder.mkdir()
        self.day_file(2).write_bytes(b"old")
        with mock.patch.object(ux_log, "DAYS", 2):
            self.post(batch(event()))
            self.assertFalse(self.day_file(2).exists())
            with self.day_file().open("ab") as stream:
                stream.write(b'{"t":')
            self.assertEqual([row["q"] for row in ux_log.read()], [0])
            self.post(batch(event(1), key="batch-2"))
            self.assertEqual([row["q"] for row in ux_log.read()], [0, 1])
            self.today += timedelta(days=1)
            self.post(batch(event(), event(2), key="batch-3"))
            self.assertEqual([row["q"] for row in ux_log.read(2)], [0, 1, 2])
            self.assertEqual([row["q"] for row in ux_log.read(1)], [0, 2])
            self.today += timedelta(days=1)
            self.post(batch(event(3), key="batch-4"))
            self.assertFalse(self.day_file(2).exists())
            self.assertEqual([row["q"] for row in ux_log.read()], [0, 2, 3])

    def test_cli_summary_raw_and_clear(self):
        self.post(batch(event(title="Open"), event(1, srf="mac")))

        def run(*args):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                code = cli.main(["ux", *args])
            return code, out.getvalue()

        code, raw = run("raw", "--days", "1")
        self.assertEqual(code, 0)
        self.assertEqual([json.loads(line)["q"] for line in raw.splitlines()], [0, 1])
        code, result = run("--surface", "iphone", "--days", "1", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(result)["controls"], [{"label": "Open", "count": 1, "source": []}])
        self.assertIn("Most used controls", run()[1])
        with mock.patch.object(cli.sys.stdin, "isatty", return_value=False):
            self.assertEqual(run("clear")[0], 2)
        self.assertTrue(self.day_file().exists())
        self.assertEqual(run("clear", "--yes")[0], 0)
        self.assertEqual(list(ux_log.read()), [])


class UXReportTest(unittest.TestCase):
    def test_mac_mouse_down_of_a_gesture_is_not_a_tap(self):
        for kind in ("drag", "swipe", "press"):
            for surface, end, session, intervening, missed, repeated in (
                ("mac", (10, 20), SESSION, False, 2, {}),
                ("mac", (10, 21), SESSION, False, 3, {"List": 1}),
                ("mac", (10, 20), "fedcba9876543210", False, 3, {"List": 1}),
                ("mac", (10, 20), SESSION, True, 3, {"List": 1}),
                ("iphone", (10, 20), SESSION, False, 3, {"List": 1}),
            ):
                with self.subTest(kind=kind, surface=surface, end=end, session=session, intervening=intervening):
                    rows = [event(q, "pointer", "tap", srf=surface, scr="List", f={"x": 10, "y": 20})
                            for q in (1, 2, 3)]
                    rows.append(event(4, "notice", "widget"))
                    if intervening:
                        rows.append(event(5, "pointer", "scroll", srf=surface, f={"x": 10, "y": 20}))
                    rows.append(event(6, "pointer", kind, s=session, srf=surface, t=250, f={"x": end[0], "y": end[1]}))
                    report = ux_report.summarize(rows[::-1])
                    self.assertEqual(report["missed_taps"], {"List": missed})
                    self.assertEqual(report["repeated_taps"], repeated)

    def test_taps_that_follow_a_link_or_close_a_screen_have_an_effect(self):
        for effect in (("compose", "focus", {}), ("voice", "open", {}), ("notice", "window", {}),
                       ("notice", "link", {}),
                       ("screen", "Chat", {"phase": "in"}), ("screen", "List", {"phase": "out"})):
            with self.subTest(effect=effect):
                kind, name, fields = effect
                report = ux_report.summarize([event(0, "pointer", "tap", scr="List", t=100),
                                              event(1, kind, name, f=fields, t=600)])
                self.assertEqual(report["missed_taps"], {})

    def test_late_observations_do_not_inflate_reply_wait_statistics(self):
        report = ux_report.summarize([
            event(0, "wait", "first_text", ms=100), event(1, "wait", "reply", ms=200),
            event(2, "wait", "first_text", ms=900_000, f={"late": True}),
            event(3, "wait", "reply", ms=900_000, f={"late": True}),
        ])
        self.assertEqual(report["waits"], {
            "first_text": {"count": 1, "median_ms": 100, "p90_ms": 100, "max_ms": 100},
            "reply": {"count": 1, "median_ms": 200, "p90_ms": 200, "max_ms": 200},
        })
        self.assertEqual(report["late_waits"], 2)
        self.assertIn("2 late reply waits omitted", ux_report.format_report(report))

    def test_expected_409_responses_are_reported_apart_from_failures(self):
        names = ("GET /screen/work", "POST /chat/*/seen", "POST /chat/*/stop")
        rows = [event(q, "request", name, f={"status": 409, "failed": True}) for q, name in enumerate(names)]
        rows += [event(3, "request", names[0], f={"status": 503, "failed": True}),
                 event(4, "request", "POST /chat/*/send", f={"status": 409, "failed": True})]
        report = ux_report.summarize(rows)
        self.assertEqual(report["requests"]["failures"], {names[0]: 1, "POST /chat/*/send": 1})
        self.assertEqual(report["requests"]["expected_conflicts"], dict.fromkeys(names, 1))
        self.assertIn(", ".join(f"{name}: 1" for name in names), ux_report.format_report(report))

    def test_report_counts_and_timings(self):
        rows = [
            event(0, "session", "start"),
            event(1, "screen", "List", f={"phase": "in"}),
            event(2, "pointer", "tap", scr="List", t=200),
            event(3, title="Open", t=1200),  # Exactly one second after the tap.
            event(4, "pointer", "tap", scr="List", t=1300),  # A control in another session does not match.
            event(5, "pointer", "tap", scr="List", t=1400),
            event(6, "pointer", "tap", scr="List", t=2800),  # Exactly 1.5 s after the start of the burst.
            event(7, "pointer", "tap", scr="List", t=2850),  # An overlapping triple is part of that burst.
            event(8, "screen", "List", f={"phase": "out"}, ms=2900),
            event(9, "screen", "Chat", f={"phase": "in"}),
            event(10, "wait", "first_text", ms=100),
            event(11, "wait", "first_text", ms=300),
            event(12, "request", "GET /chat/*/feed", ms=200, f={"status": 503}),
            event(13, "request", "GET /other", ms=100, f={"failed": True}),
            event(14, "stall", "main", ms=44),
            event(15, "session", "background", ms=4000),
            event(0, s="fedcba9876543210", srf="mac", at="WorkScreen.swift:212 body", b="3162", t=1400),
        ]
        report = ux_report.summarize(rows[::-1], source_lines={("3162", "WorkScreen.swift:212 body"): "Button { "})
        self.assertEqual(report["sessions"], {"count": 2, "foreground_ms": 4000, "by_surface": {
            "iphone": {"count": 1, "foreground_ms": 4000}, "mac": {"count": 1, "foreground_ms": 0}}})
        self.assertEqual(report["screens"]["List"], {"visits": 1, "total_ms": 2900, "median_ms": 2900})
        self.assertEqual(report["screens"]["Chat"], {"visits": 1, "total_ms": 0, "median_ms": None})
        self.assertIn({"label": "WorkScreen.swift:212 body", "count": 1, "source": ["Button { "]}, report["controls"])
        self.assertEqual(report["waits"]["first_text"], {"count": 2, "median_ms": 200, "p90_ms": 300, "max_ms": 300})
        self.assertEqual(report["requests"], {"slowest": [{"name": "GET /chat/*/feed", "ms": 200},
                                                           {"name": "GET /other", "ms": 100}],
                                              "failures": {"GET /chat/*/feed": 1, "GET /other": 1},
                                              "expected_conflicts": {}})
        self.assertEqual(report["stalls"], {"count": 1, "median_ms": 44, "p90_ms": 44, "max_ms": 44})
        self.assertEqual(report["missed_taps"], {"List": 4})
        self.assertEqual(report["repeated_taps"], {"List": 1})
        self.assertEqual(report["steps"], [{"from": "List", "to": "Chat", "count": 1}])
        self.assertEqual(ux_report.summarize(rows, surface="mac")["sessions"]["count"], 1)

    def test_source_line_from_build_and_place(self):
        path = "apps/shaft/iOS/WorkScreen.swift"
        answers = {
            ("rev-list", "--first-parent", "--reverse", "HEAD"): "first\nmerge\n",
            ("rev-list", "--count", "first"): "1\n",
            ("rev-list", "--count", "merge"): "3\n",
            ("ls-tree", "-r", "--name-only", "-z", "merge", "--", "apps/shaft/"): path + "\0",
            ("show", "merge:" + path): "struct WorkScreen {\n    Button {   \n",
        }

        def git(*args, **kwargs):
            return subprocess.CompletedProcess(args, 0, stdout=answers[args])

        with mock.patch.object(cli, "git", side_effect=git):
            self.assertEqual(cli._ux_source_lines([
                event(at="WorkScreen.swift:2 body", b="103"), event(at="WorkScreen.swift:2 body", b="102"),
                event(at="Missing.swift:2 body", b="103"), event(at="WorkScreen.swift:20 body", b="103"),
            ]), {("103", "WorkScreen.swift:2 body"): "Button {"})

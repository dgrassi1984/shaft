"""The heartbeat ledger fold, episode stats, paired app route and web fragment."""
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import core, heartbeat, panel, planchannel, usage, web, web_pages
from supervisor.tests import test_app_api, test_web
from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node


NOW = datetime(2026, 12, 11, 14, 30)


class RollingUsageTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / usage.LEDGER
        self.addCleanup(usage._fold.clear)

    def line(self, ago, **fields):
        return json.dumps({"ts": (NOW - ago).isoformat(), "instance": "tundra", "model": "example",
                           "input_tokens": 10, "cached_input_tokens": 3, "output_tokens": 2, **fields})

    def rolling(self, now=NOW):
        return usage.rolling(["tundra"], now, self.path)["tundra"]

    def test_windows_and_hourly_with_both_cache_shapes(self):
        rows = [self.line(timedelta(minutes=59)), self.line(timedelta(minutes=61)),
                self.line(timedelta(hours=24)), self.line(timedelta(hours=24, minutes=1)),
                self.line(timedelta(days=7)), self.line(timedelta(days=7, minutes=1)),
                self.line(timedelta(), model="claude-example", input_tokens=2, cache_read_tokens=5,
                          cache_write_5m_tokens=3, cache_write_1h_tokens=1, output_tokens=4),
                self.line(timedelta(), instance="wisp")]
        self.path.write_text("\n".join(rows) + "\n")
        got = self.rolling()
        self.assertEqual(got["windows"], [
            {"hours": h, "input_tokens": i, "cached_tokens": c, "output_tokens": o,
             "sources": [{"source": "unattributed", "input_tokens": i, "cached_tokens": c, "output_tokens": o}]}
            for h, i, c, o in [(1, 21, 8, 6), (24, 41, 14, 10), (168, 61, 20, 14)]])
        self.assertEqual(len(got["hourly"]), 24)
        self.assertEqual(got["hourly"][0], {"hour": "2026-12-10T15", "input_tokens": 0, "output_tokens": 0})
        self.assertEqual(got["hourly"][-2:], [
            {"hour": "2026-12-11T13", "input_tokens": 20, "output_tokens": 4},
            {"hour": "2026-12-11T14", "input_tokens": 11, "output_tokens": 4}])

    def test_one_incremental_fold_partial_line_replacement_shrink_and_prune(self):
        old = self.line(timedelta(days=7, hours=12))
        current = self.line(timedelta(minutes=1))
        self.path.write_text(old + "\n" + current)

        class Clock(datetime):
            @classmethod
            def now(cls):
                return NOW

        with mock.patch.object(usage, "datetime", Clock), mock.patch.object(usage, "_book", wraps=usage._book) as book:
            folded, bad = usage.buckets(self.path)
            self.assertEqual((len(folded), bad, book.call_count), (2, 0, 2))
            self.assertEqual(self.rolling()["windows"][0]["input_tokens"], 10)
            self.assertEqual(book.call_count, 3)  # Only the trailing line was replayed.
            with self.path.open("a") as f:
                f.write("\n" + self.line(timedelta(), input_tokens=100) + "\n")
            self.assertEqual(self.rolling()["windows"][0]["input_tokens"], 110)
            self.assertEqual(book.call_count, 5)
        self.rolling(NOW + timedelta(days=1))
        self.assertEqual(len(usage._fold[str(self.path)]["minutes"]), 2)
        replacement = self.path.with_suffix(".new")
        replacement.write_text(self.line(timedelta(), input_tokens=1) + "\n")
        replacement.replace(self.path)
        self.assertEqual(self.rolling()["windows"][0]["input_tokens"], 1)
        self.path.write_text("")
        self.assertEqual(self.rolling()["windows"][0]["input_tokens"], 0)


class CycleHeartbeatTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tundra"
        (root / "shaft").mkdir(parents=True)
        (root / ".git").touch()
        self.episodes = root / "memory" / "episodes"
        self.episodes.mkdir(parents=True)
        self.enterContext(mock.patch.object(panel, "instance_root", return_value=root))

    def log(self, day, *rows):
        (self.episodes / f"{day}.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n")

    def test_median_missing_start_and_cached_rows_with_a_moving_window(self):
        self.log("2026-12-10", {"kind": "live", "ts": "2026-12-10T14:31:00", "run_started": None})
        self.log("2026-12-11", {"kind": "live", "ts": "2026-12-11T14:23:00", "run_started": "bad"},
                 {"kind": "live", "ts": "2026-12-11T14:22:00", "run_started": "2026-12-11T14:20:00"},
                 {"kind": "live", "ts": "2026-12-11T14:28:00", "run_started": "2026-12-11T14:25:00"},
                 {"kind": "live", "ts": None}, {"kind": "live", "ts": "bad"},
                 {"kind": "sleep", "ts": "2026-12-11T14:29:00"}, {"kind": "talk", "ts": "2026-12-11T14:30:00"})
        with mock.patch.object(heartbeat, "_read_cycles", wraps=heartbeat._read_cycles) as read:
            stats = heartbeat.recent_cycles("tundra", NOW)
            self.assertEqual(stats, {"last_cycle": datetime(2026, 12, 11, 14, 28).astimezone().isoformat(),
                                     "cycles_24h": 4, "interval_s": 180})
            later = heartbeat.recent_cycles("tundra", NOW + timedelta(minutes=2))
            self.assertEqual((later["cycles_24h"], later["interval_s"], read.call_count), (3, 150, 2))

    def test_single_cycle_then_older_cycle_with_newer_non_live_file(self):
        self.log("2026-12-10", {"kind": "live", "ts": "2026-12-10T14:31:00"})
        self.log("2026-12-11", {"kind": "talk", "ts": "2026-12-11T14:30:00"})
        one = heartbeat.recent_cycles("tundra", NOW)
        self.assertEqual(one, {"last_cycle": datetime(2026, 12, 10, 14, 31).astimezone().isoformat(),
                               "cycles_24h": 1, "interval_s": None})
        older = heartbeat.recent_cycles("tundra", NOW + timedelta(days=4))
        self.assertEqual(older, {**one, "cycles_24h": 0})

    def test_unreadable_episode_log(self):
        self.log("2026-12-11", {"kind": "live", "ts": NOW.isoformat()})
        with mock.patch.object(core, "FILE_READ_MAX_MB", 0), \
                mock.patch.object(core, "log") as log:
            self.assertEqual(heartbeat.recent_cycles("tundra", NOW),
                             {"last_cycle": None, "cycles_24h": 0, "interval_s": None})
        log.assert_called_once()
        self.assertIn("heartbeat tundra: TooBig:", log.call_args.args[0])


class AppHeartbeatTest(test_app_api.AppTest):
    def test_summary_reads_saved_plan_once_per_prefix(self):
        reset = NOW.timestamp() + 3600
        rate = self.sup / "codex_rate.json"
        rate.write_text(json.dumps({"windows": [{"window_mins": 10080, "used_percent": 20.0},
                                                {"window_mins": 300, "used_percent": 38.0, "resets_at": reset}]}))
        models = {"wisp": "codex/example", "tundra": "codex/example", "other": "openrouter/example"}
        with mock.patch.object(core, "instance_config", side_effect=lambda n: {"LLM_MODEL": models[n]}), \
                mock.patch.object(heartbeat, "recent_cycles", return_value={}), \
                mock.patch.object(planchannel, "rate_limit", return_value=None), \
                mock.patch.object(usage, "plan_allowance", wraps=usage.plan_allowance) as allowance, \
                mock.patch.object(usage, "openrouter_allowance") as openrouter:
            wisp, tundra, other = heartbeat.summary(list(models), NOW)["instances"]
            allowance.assert_called_once_with("codex")
            openrouter.assert_not_called()
            self.assertEqual(wisp["plan"], {"provider": "Codex", "windows": [
                {"name": "5 hours", "window_mins": 300, "used_percent": 38.0, "resets_at": reset},
                {"name": "week", "window_mins": 10080, "used_percent": 20.0, "resets_at": None}]})
            self.assertEqual(tundra["plan"], wisp["plan"])
            self.assertIsNone(other["plan"])
            rate.unlink()
            self.assertIsNone(heartbeat.summary(["wisp"], NOW)["instances"][0]["plan"])

    def test_plan_clock_fields_do_not_churn_heartbeat_etag(self):
        reset = NOW.timestamp()
        rate = {"window_mins": 300, "used_percent": 38.0, "resets_at": reset}
        with mock.patch.object(core, "instance_config", return_value={"LLM_MODEL": "codex/example"}), \
                mock.patch.object(heartbeat, "recent_cycles", return_value={}), \
                mock.patch.object(planchannel, "rate_limit", return_value=rate), \
                mock.patch.object(usage.time, "time", return_value=reset - 2) as clock:
            before = heartbeat.summary(["wisp"], NOW - timedelta(seconds=2))
            self.assertIsNotNone(before["instances"][0]["plan"])
            clock.return_value = reset - 1
            self.assertEqual(heartbeat.summary(["wisp"], NOW - timedelta(seconds=1)), before)
            clock.return_value = reset
            self.assertEqual(heartbeat.summary(["wisp"], NOW), before)

    def test_plan_read_exception_is_logged_and_cached(self):
        with mock.patch.object(core, "instance_config", return_value={"LLM_MODEL": "codex/example"}), \
                mock.patch.object(heartbeat, "recent_cycles", return_value={}), \
                mock.patch.object(usage, "plan_allowance", side_effect=OSError("unreadable")) as allowance, \
                mock.patch.object(core, "log") as log:
            self.assertEqual([r["plan"] for r in heartbeat.summary(["wisp", "tundra"], NOW)["instances"]],
                             [None, None])
        allowance.assert_called_once_with("codex")
        log.assert_called_once_with("heartbeat wisp: OSError: unreadable")

    def test_paired_heartbeat_order_pause_zeroes_and_not_modified(self):
        root = self.inst / "tundra"
        (root / "shaft").mkdir(parents=True)
        (root / ".git").touch()
        route = "/app/v1/heartbeat"
        summarize = heartbeat.summary
        self.assertEqual(self.api(route, bearer=False).status, 401)
        with mock.patch.object(web, "_names", return_value=["wisp", "tundra"]):
            names = [r["name"] for r in self.get("/app/v1/instances")["instances"]]
            self.assertEqual([r["name"] for r in self.get(route)["instances"]], names)
            (self.sup / "paused-wisp").touch()
            with mock.patch.object(heartbeat, "summary", side_effect=lambda n: summarize(n, NOW)):
                response = self.api(route)
                self.assertEqual(response.status, 200)
                data = json.loads(response.body)
                row, = data["instances"]
                self.assertEqual(row["name"], "tundra")
                self.assertEqual((row["last_cycle"], row["cycles_24h"], row["interval_s"]), (None, 0, None))
                self.assertEqual(row["windows"], [{"hours": h, **dict.fromkeys(usage.TOKEN_COUNTS, 0), "sources": []}
                                                  for h in (1, 24, 168)])
                self.assertEqual(len(row["hourly"]), 24)
                self.assertEqual(set(data), {"instances"})
                unchanged = self.api(route, headers={"If-None-Match": response.headers["ETag"]})
                self.assertEqual((unchanged.status, unchanged.body), (304, b""))


class WebHeartbeatTest(test_web.WebTest):
    def test_plan_window_rendering_and_accessible_label(self):
        name = "wisp"
        now = NOW.timestamp()
        future, past = now + 130 * 60, now - 60
        row = {"name": name, "last_cycle": None, "cycles_24h": 0, "interval_s": None,
               **usage.rolling([name], NOW, self.sup / usage.LEDGER)[name],
               "plan": {"provider": "Codex", "windows": [
                   {"name": "5 hours", "window_mins": 300, "used_percent": 38.0, "resets_at": future},
                   {"name": "week", "window_mins": 10080, "used_percent": 95.0, "resets_at": past}]}}
        with mock.patch.object(web_pages.time, "time", return_value=now):
            body = web_pages.heartbeat_rows([row])
        for value in ("Plan · Codex", "5 hours</span><span>62% left", "Week</span><span>95% used at last report",
                      f"resets in 2 h 10 min · {datetime.fromtimestamp(future):%a %H:%M}",
                      f"reset {datetime.fromtimestamp(past):%a %H:%M}, no report since",
                      "Codex plan: 62% left of 5 hours, 95% used at last report for week",
                      'class="usage-accent" width="38.0%"', 'class="usage-danger" width="95.0%"'):
            self.assertIn(value, body)
        self.assertNotIn("5% left", body)
        self.assertEqual(web_pages.heartbeat_rows([{**row, "plan": None}]),
                         web_pages.heartbeat_rows([{k: v for k, v in row.items() if k != "plan"}]))
        self.assertNotIn("Plan ·", web_pages.heartbeat_rows([{**row, "plan": None}]))

    def test_paired_tailnet_fragment_renders_details_and_escapes_names(self):
        route = "/fragment/heartbeat"
        name = 'tundra"><script>'
        display = {"name": name, "last_cycle": NOW.isoformat(), "cycles_24h": 1, "interval_s": 1098,
                   **usage.rolling([name], NOW, self.sup / usage.LEDGER)[name]}
        display["windows"][1].update(input_tokens=999_950, cached_tokens=900_000, output_tokens=6_300)
        display["hourly"][0]["input_tokens"] = 12_500_000
        with mock.patch.object(web, "_names", return_value=[name, "wisp"]), \
                mock.patch.object(heartbeat, "summary", return_value={"instances": [display]}) as summary:
            (self.sup / "paused-wisp").touch()
            self.assertEqual(self.req(route).status, 403)
            self.assertEqual(self.req(route, login=None, cookie=self.paired()).status, 403)
            response = self.req(route, cookie=self.paired())
        summary.assert_called_once_with([name])
        self.assertEqual(response.status, 200)
        body = response.body.decode()
        for value in ("tundra&quot;&gt;&lt;script&gt;", "a cycle every ~18 minutes", "1M tokens read and 6.3k written",
                      "1 cycle in 24 h", "Tokens read / h", "peak 12.5M", "7 days", "(90% in 24 h)."):
            self.assertIn(value, body)
        self.assertNotIn("<script>", body)
        self.assertEqual(body.count("<rect "), 48)
        self.assertIn('aria-hidden="true"', body)

    def test_zero_data_and_token_formatting(self):
        name = "wisp"
        row = {"name": name, "last_cycle": None, "cycles_24h": 0, "interval_s": None,
               **usage.rolling([name], NOW, self.sup / usage.LEDGER)[name]}
        body = web_pages.heartbeat_rows([row])
        self.assertIn("wisp, idle, 0 tokens read and 0 written in 24 hours", body)
        self.assertNotIn("Read includes cached", body)
        self.assertEqual(body.count('height="1.50"'), 48)
        for n, label in ((0, "0"), (999, "999"), (6_300, "6.3k"), (9_950, "10k"), (12_600, "13k"),
                         (276_000, "276k"), (999_950, "1M"), (2_000_000, "2M"), (1_500_000_000, "1.5B")):
            self.assertEqual(heartbeat.tokens(n), label)


class HeartbeatClientTest(unittest.TestCase):
    @requires_node
    def test_ring_cycle_exit_popover_and_focus(self):
        source = Path(web_pages.__file__).parent / "web_static" / "web.js"
        script = r"""
const fs = require('node:fs'), assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const bind = new Function(source.slice(source.indexOf('  function bindHeartbeat('),
  source.indexOf('  // data-timeout is seconds')) + '\nreturn bindHeartbeat;')();
const handlers = () => ({ addEventListener(event, fn) { this[event] = fn; } });
let opened = false, focus = 0, polls = 0, cycling = false, arc, expanded, timer;
Date.now = () => Date.parse('2026-12-11T14:05:00Z');
const button = { dataset: { heartbeatName: 'wisp', lastCycle: '2026-12-11T14:00:00Z', interval: '600' },
  classList: { toggle: (_, value) => assert.equal(value, cycling) },
  querySelector: () => ({ setAttribute: (_, value) => { arc = value; } }),
  nextElementSibling: { content: { cloneNode: () => 'details' } },
  getClientRects: () => [1], getBoundingClientRect: () => ({ left: 10, top: 550 }),
  setAttribute: (_, value) => { expanded = value; }, focus: () => { focus++; },
};
const detail = { ...handlers(), style: {}, offsetWidth: 300, offsetHeight: 230, matches: () => opened,
  replaceChildren: text => assert.equal(text, 'details'), setAttribute() {}, focus() {},
  showPopover() { opened = true; this.toggle(); }, hidePopover() { opened = false; this.toggle(); },
};
const rail = { ...handlers(), querySelectorAll: () => cycling ? [{ dataset: { name: 'wisp' } }] : [] };
const nav = { ...handlers(), querySelector: q => q === '.rail' ? rail : detail };
const panel = { ...handlers(), closest: () => nav, querySelectorAll: () => [button],
  getClientRects: () => [1], _tick: () => { polls++; } };
global.document = { ...handlers(), visibilityState: 'visible' };
global.window = { ...handlers(), innerWidth: 700, innerHeight: 660 };
global.ResizeObserver = class { observe() {} };
global.setInterval = fn => { timer = fn; };
bind(panel);
timer();
assert.equal(arc, '0.5 1');
cycling = true;
rail['shaft:swapped']({ target: rail });
assert.equal(arc, '1 1');
assert.equal(polls, 0);
cycling = false;
rail['shaft:swapped']({ target: rail });
assert.equal(arc, '0.5 1');
assert.equal(polls, 1);
const click = () => panel.click({ target: { closest: () => button }, preventDefault() {} });
click();
assert.equal(expanded, 'true');
assert.equal(detail.style.bottom, '116px');
document.keydown({ key: 'Escape', preventDefault() {}, stopImmediatePropagation() {} });
assert.equal(opened, false);
assert.equal(expanded, 'false');
assert.equal(focus, 1);
click();
detail.hidePopover();  // native outside dismissal
assert.equal(focus, 2);
"""
        result = subprocess.run([NODE, "-e", script, str(source)], capture_output=True, text=True,
                                timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class SourceLineTest(unittest.TestCase):
    """The popover's split of a rolling window between conversations and autonomous runs."""

    def test_words_and_empty(self):
        w = {"hours": 24, "input_tokens": 0, "output_tokens": 0, "sources": [
            {"source": "conversation", "input_tokens": 10_900_000, "cached_tokens": 0, "output_tokens": 100_000},
            {"source": "autonomous", "input_tokens": 114_000_000, "cached_tokens": 0, "output_tokens": 800_000},
            {"source": "unattributed", "input_tokens": 9_000_000, "cached_tokens": 0, "output_tokens": 0}]}
        self.assertEqual(heartbeat.source_line(w), "24 h: 11M in conversations · 115M autonomous · 9M not attributed")
        self.assertEqual(heartbeat.source_line({"hours": 24, "sources": []}), "")
        self.assertEqual(heartbeat.source_line({"hours": 24}), "")      # an older ledger fold: no split

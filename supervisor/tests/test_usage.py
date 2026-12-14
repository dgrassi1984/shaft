"""What an instance's model consumed and what its provider says is left (usage.py, GET /app/v1/usage/<n>)."""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.response
from datetime import date, datetime, timedelta
from email.message import Message
from pathlib import Path
from unittest import mock

from supervisor import planchannel, usage

TODAY = date(2026, 12, 3)


def row(ts, model="codex/gpt-6.2-sol", instance="ada", **kw):
    return {"ts": ts, "instance": instance, "model": model, "input_tokens": 1000, "output_tokens": 10,
            "cached_input_tokens": 800, "usd": None, "unpriced": True, "seconds": 1.0, "stop_reason": "stop",
            "error": None, **kw}


class UsageTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="shaft-usage-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "cloud_usage.jsonl"
        usage._fold.clear()
        usage._key_cache.clear()

    def write(self, *rows, mode="a"):
        with self.path.open(mode) as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def period(self, label, instance="ada"):
        rows, _ = usage.periods(instance, TODAY, self.path)
        return next(p for p in rows if p["label"] == label)

    def summary(self, now=datetime(2026, 12, 3, 0, 30)):
        with mock.patch.object(usage.core, "SUP_DIR", self.dir), \
                mock.patch("supervisor.cloudllm.daily_cap", return_value=8), \
                mock.patch("supervisor.cloudllm.spent_today", return_value=0):
            return usage.summary("ada", {}, today=TODAY, now=now)

    def test_summary_buckets_and_periods_agree(self):
        self.write(row("2026-12-02T23:59:00", seconds=2.3458, usd=0.25),
                   row("2026-12-03T00:01:00", seconds=0.1258, usd=0.5),
                   row("2026-12-03T00:05:00", seconds=None),
                   row("2026-12-03T00:06:00", seconds=True),
                   row("2026-12-03T00:10:00", model="example", input_tokens=5000, seconds="3"),
                   row("2026-12-03T00:11:00", model="example", stop_reason="late_usage", seconds=100),
                   row("2026-11-04T10:00:00", seconds=1, api_equivalent_usd=0.125))
        u = self.summary()
        daily, hourly = u["daily"], u["hourly"]
        self.assertEqual([d["date"] for d in daily],
                         [(TODAY - timedelta(days=i)).isoformat() for i in range(29, -1, -1)])
        self.assertEqual([h["hour"] for h in hourly], ["2026-12-02T%02d" % i for i in range(1, 24)] + ["2026-12-03T00"])
        for empty in (daily[1], hourly[0]):
            self.assertEqual({k: empty[k] for k in usage.COUNTS}, dict.fromkeys(usage.COUNTS, 0))
            self.assertEqual(empty["models"], [])
        for buckets in (daily, hourly):
            previous, current = buckets[-2:]
            self.assertEqual((previous["calls"], previous["seconds"], previous["timed_calls"]), (1, 2.346, 1))
            self.assertEqual((current["calls"], current["seconds"], current["timed_calls"]), (4, 0.126, 1))
            self.assertIsInstance(current["seconds"], float)
            self.assertEqual([(m["model"], m["timed_calls"], m["seconds"]) for m in current["models"]],
                             [("example", 0, 0.0), ("codex/gpt-6.2-sol", 1, 0.126)])
            self.assertEqual([m["model"] for m in previous["models"]], ["codex/gpt-6.2-sol"])
        for p in u["periods"]:
            for key in usage.COUNTS:
                with self.subTest(period=p["label"], count=key):
                    total = sum(d[key] for d in daily[-p["days"]:])
                    places = 3 if key == "seconds" else 6
                    self.assertAlmostEqual(p[key], total, places=places)

    def test_parallel_tool_rows_and_late_usage_are_not_calls(self):
        # Codex books a turn's parallel tool calls as zero-token rows and Antigravity books late usage as its own
        # row: counting rows as calls inflated calls (11,298 rows were 7,758 model calls on a real week).
        self.write(row("2026-12-03T10:00:00"),
                   row("2026-12-03T10:00:01", input_tokens=0, output_tokens=0, cached_input_tokens=0),
                   row("2026-12-03T10:00:02", model="antigravity/gemini-4-argon", stop_reason="late_usage"))
        today = self.period("today")
        self.assertEqual(today["calls"], 1)
        self.assertEqual(today["input_tokens"], 2000)
        self.assertEqual(today["cached_tokens"], 1600)
        self.assertEqual((today["seconds"], today["timed_calls"]), (1.0, 1))

    def test_claude_api_prompt_adds_the_cache_back(self):
        # A Claude API row's input_tokens is only the uncached rest (cloudllm.billed): the prompt is the sum.
        self.write({"ts": "2026-12-03T09:00:00", "instance": "ada", "model": "claude-haiku-5-5", "input_tokens": 4,
                    "output_tokens": 39, "cache_read_tokens": 12291, "cache_write_5m_tokens": 0,
                    "cache_write_1h_tokens": 51, "usd": 0.003662, "seconds": 1.7, "stop_reason": "end_turn",
                    "error": None},
                   {"ts": "2026-12-03T09:01:00", "instance": "ada", "model": "openrouter/deepseek/deepseek-v4.1-flash",
                    "input_tokens": 32755, "output_tokens": 859, "cache_read_tokens": 31488, "cache_write_tokens": 0,
                    "usd": 0.00104, "unpriced": False, "seconds": 8.1, "stop_reason": "tool_calls", "error": None})
        today = self.period("today")
        self.assertEqual(today["input_tokens"], 4 + 12291 + 51 + 32755)
        self.assertEqual(today["cached_tokens"], 12291 + 31488)
        self.assertEqual(today["priced_calls"], 2)
        self.assertAlmostEqual(today["usd"], 0.004702)
        self.assertEqual([m["model"] for m in today["models"]],
                         ["openrouter/deepseek/deepseek-v4.1-flash", "claude-haiku-5-5"])

    def test_only_model_calls_are_counted_by_price(self):
        # Late usage and zero-token parallel rows inflated price-category counts.
        ts = "2026-12-03T10:00:00"
        model = "claudecode/claude-opus-5-5"
        self.write(row(ts, model=model, api_equivalent_usd=0.25),
                   row(ts, model=model, input_tokens=0, output_tokens=0, cached_input_tokens=0, api_equivalent_usd=0),
                   row(ts, model=model, stop_reason="late_usage", api_equivalent_usd=0.125))
        today = self.period("today")
        self.assertEqual((today["calls"], today["plan_calls"], today["api_equivalent_calls"]), (1, 1, 1))
        self.assertEqual(today["api_equivalent_usd"], 0.375)
        self.write(row(ts, model="self-hosted", stop_reason="late_usage"),
                   row(ts, usd=0.5, stop_reason="late_usage"))
        today = self.period("today")
        self.assertEqual((today["unpriced_calls"], today["priced_calls"], today["usd"]), (0, 0, 0.5))

    def test_periods_other_instances_and_plan_equivalents(self):
        self.write(row("2026-12-03T08:00:00"), row("2026-11-28T08:00:00"), row("2026-11-04T08:00:00"),
                   row("2026-11-03T23:59:59"),                                    # 31 days back: out
                   row("2026-12-03T08:00:00", instance="ada@trial:replay"),      # billed under another name
                   row("2026-12-03T08:00:00", instance="other"),
                   row("2026-12-02T08:00:00", model="claudecode/claude-opus-5-5", api_equivalent_usd=0.5),
                   row("2026-12-02T08:01:00", error="Codex error: x", input_tokens=0, output_tokens=0),
                   row("2026-12-02T09:00:00", model="racer/bonsai2"))                 # self-hosted: no price at all
        rows, bad = usage.periods("ada", TODAY, self.path)
        self.assertEqual(bad, 0)
        self.assertEqual([(p["label"], p["calls"]) for p in rows], [("today", 1), ("7 days", 4), ("30 days", 5)])
        week = rows[1]
        self.assertEqual(week["errors"], 1)
        self.assertEqual((week["plan_calls"], week["unpriced_calls"]), (3, 1))
        self.assertEqual((week["api_equivalent_calls"], week["api_equivalent_usd"]), (1, 0.5))
        self.assertEqual(usage.cost(week), "3 plan calls, not billed ($0.50 at API prices) · 1 call with no price")
        self.assertEqual(rows[0]["models"], [])                  # one model: no breakdown

    def test_reads_only_what_was_appended_and_rereads_a_rewritten_file(self):
        self.write(row("2026-12-03T08:00:00"))
        self.assertEqual(self.period("today")["calls"], 1)
        with self.path.open("a") as f:                           # a line still being written counts, and is kept nowhere
            f.write(json.dumps(row("2026-12-03T08:01:00")))
        self.assertEqual(self.period("today")["calls"], 2)
        with self.path.open("a") as f:
            f.write("\n")
        self.write(row("2026-12-03T08:02:00"))
        self.assertEqual(self.period("today")["calls"], 3)
        tmp = self.dir / "new"                                   # `shaft delete` replaces the file: a new inode
        tmp.write_text(json.dumps(row("2026-12-03T08:00:00")) + "\n")
        os.replace(tmp, self.path)
        self.assertEqual(self.period("today")["calls"], 1)

    def test_unreadable_lines_are_counted_not_hidden(self):
        with self.path.open("w") as f:
            f.write("{not json\n" + json.dumps({"ts": 1}) + "\n" + json.dumps(row("2026-12-03T08:00:00")) + "\n")
        rows, bad = usage.periods("ada", TODAY, self.path)
        self.assertEqual((bad, rows[0]["calls"]), (2, 1))

    def test_plan_windows_saved_and_legacy(self):
        future, past = time.time() + 3600, time.time() - 60
        (self.dir / "codex_rate.json").write_text(json.dumps({
            "used_percent": 12, "window_mins": 10080, "resets_at": future,
            "windows": [{"used_percent": 40, "window_mins": 300, "resets_at": past},
                        {"used_percent": 12, "window_mins": 10080, "resets_at": future}]}))
        (self.dir / "claudecode_rate.json").write_text(json.dumps({"used_percent": 11, "window_mins": 10080,
                                                                   "resets_at": future}))
        with mock.patch.object(usage.core, "SUP_DIR", self.dir), mock.patch.object(planchannel, "rate_limit",
                                                                              return_value=None):
            codex = usage.allowance("codex/gpt-6.2-sol")
            claude = usage.allowance("claudecode/claude-opus-5-5")
            grok = usage.allowance("grok/grok-4.7")
        self.assertEqual([(w["name"], w["used_percent"], w["expired"]) for w in codex["windows"]],
                         [("5 hours", 40, True), ("week", 12, False)])
        self.assertIn("no report since", usage.window_text(codex["windows"][0]))
        self.assertEqual([(w["name"], w["used_percent"]) for w in claude["windows"]], [("week", 11)])
        self.assertEqual(grok["windows"], [])
        self.assertIn("reports no allowance", grok["note"])
        self.assertIsNone(usage.allowance("claude-haiku-5-5"))
        self.assertIsNone(usage.allowance("racer/bonsai2"))

    def test_allowances_add_the_other_offered_plans(self):
        # Backend choice (Codex or Claude Code): the Model pane showed only the instance's own plan, so the Claude plan
        # stayed invisible to an instance on Codex.
        future = time.time() + 3600
        (self.dir / "codex_rate.json").write_text(json.dumps({"used_percent": 6, "window_mins": 10080,
                                                              "resets_at": future}))
        (self.dir / "claudecode_rate.json").write_text(json.dumps({"used_percent": 11, "window_mins": 10080,
                                                                   "resets_at": future}))
        offered = ["codex/gpt-6.2-sol", "claudecode/claude-opus-5-5", "grok/grok-4.7"]
        with mock.patch.object(usage.core, "SUP_DIR", self.dir), \
                mock.patch.object(planchannel, "rate_limit", return_value=None), \
                mock.patch.object(planchannel, "models", return_value=offered):
            on_codex = usage.allowances("codex/gpt-6.2-sol", usage.allowance("codex/gpt-6.2-sol"))
            on_claude = usage.allowances("claudecode/claude-opus-5-5", usage.allowance("claudecode/claude-opus-5-5"))
            on_cloud = usage.allowances("claude-haiku-5-5", None)
        self.assertEqual([(a["backend"], a["provider"], a["in_use"]) for a in on_codex],
                         [("codex", "Codex", True), ("claudecode", "Claude", False)])
        self.assertEqual(on_codex[1]["windows"][0]["used_percent"], 11)
        self.assertEqual([(a["backend"], a["in_use"]) for a in on_claude], [("claudecode", True), ("codex", False)])
        self.assertEqual([(a["backend"], a["in_use"]) for a in on_cloud], [("codex", False), ("claudecode", False)])
        with mock.patch.object(usage.core, "SUP_DIR", self.dir), \
                mock.patch.object(planchannel, "rate_limit", return_value=None), \
                mock.patch.object(planchannel, "models", return_value=["codex/gpt-6.2-sol"]):
            self.assertEqual([a["backend"] for a in usage.allowances("codex/gpt-6.2-sol", None)], [])  # not offered

    def test_window_elapsed_percent_uses_reset_and_duration(self):
        def elapsed(**window):
            rate = {"used_percent": 40, "window_mins": 300, "resets_at": 100_000, **window}
            return usage._windows(rate, now=91_000)[0]["elapsed_percent"]

        self.assertEqual(elapsed(), 50.0)
        self.assertEqual(elapsed(resets_at=120_000), 0.0)
        self.assertIsNone(elapsed(resets_at=None))
        self.assertIsNone(elapsed(window_mins=None))
        self.assertIsNone(elapsed(resets_at=91_000))
        self.assertIsNone(elapsed(resets_at=90_000))

    def test_no_plan_report_yet_and_unreadable_report(self):
        with mock.patch.object(usage.core, "SUP_DIR", self.dir), mock.patch.object(planchannel, "rate_limit",
                                                                              return_value=None):
            self.assertIn("No Codex plan report yet", usage.allowance("codex/gpt-6.2-sol")["note"])
            (self.dir / "codex_rate.json").write_text("{torn")
            self.assertIn("could not be read", usage.allowance("codex/gpt-6.2-sol")["error"])

    def test_openrouter_key_answer_cached_and_failure_said(self):
        class Reply:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(self.body).encode()

        body = {"data": {"limit": 50, "limit_remaining": 12.5, "usage": 37.5, "usage_daily": 1.25,
                         "usage_weekly": 6, "usage_monthly": 20, "limit_reset": "monthly"}}
        with mock.patch("supervisor.core.secrets_env", return_value={"OPENROUTER_API_KEY": "k"}), \
                mock.patch("urllib.request.build_opener") as build_opener:
            opened = build_opener.return_value.open
            opened.return_value = Reply(body)
            a = usage.openrouter_allowance(now=1000)
            usage.openrouter_allowance(now=1000 + usage.KEY_TTL_S - 1)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual((a["limit_usd"], a["remaining_usd"], a["used_today_usd"]), (50, 12.5, 1.25))
        self.assertEqual(opened.call_args[0][0].get_header("Authorization"), "Bearer k")
        with mock.patch("supervisor.core.secrets_env", return_value={"OPENROUTER_API_KEY": "k"}), \
                mock.patch("urllib.request.HTTPSHandler.https_open", side_effect=OSError("down")):
            failed = usage.openrouter_allowance(now=1000 + usage.KEY_TTL_S + 1)
        self.assertIn("OpenRouter did not say", failed["error"])
        usage._key_cache.clear()
        with mock.patch("supervisor.core.secrets_env", return_value={}):
            self.assertIn("no OPENROUTER_API_KEY", usage.openrouter_allowance(now=0)["error"])

    def test_openrouter_invalid_data_returns_an_error(self):
        # Non-object data raised AttributeError instead of returning an allowance error.
        reply = urllib.response.addinfourl(io.BytesIO(b'{"data":[1]}'), Message(), usage.KEY_API, 200)
        reply.msg = "OK"
        with mock.patch("supervisor.core.secrets_env", return_value={"OPENROUTER_API_KEY": "test-key"}), \
                mock.patch("urllib.request.HTTPSHandler.https_open", return_value=reply):
            self.assertIn("ValueError", usage.openrouter_allowance(now=0)["error"])

    def test_openrouter_incomplete_read_returns_an_error(self):
        # IncompleteRead escaped the allowance error handler.
        with mock.patch("supervisor.core.secrets_env", return_value={"OPENROUTER_API_KEY": "test-key"}), \
                mock.patch("urllib.request.HTTPSHandler.https_open", side_effect=http.client.IncompleteRead(b"")):
            self.assertIn("IncompleteRead", usage.openrouter_allowance(now=0)["error"])

    def test_openrouter_errors_redact_the_key(self):
        # Transport error text could expose the key in the allowance response.
        key = "test-key"
        with mock.patch("supervisor.core.secrets_env", return_value={"OPENROUTER_API_KEY": key}), \
                mock.patch("urllib.request.HTTPSHandler.https_open", side_effect=OSError(f"failed for {key}")):
            error = usage.openrouter_allowance(now=0)["error"]
        self.assertIn("failed for …", error)
        self.assertNotIn(key, error)

    def test_openrouter_refuses_redirects(self):
        # Following a redirect could forward the Authorization header.
        headers = Message()
        headers["Location"] = "https://example.invalid/redirect"
        redirect = urllib.response.addinfourl(io.BytesIO(), headers, usage.KEY_API, 302)
        redirect.msg = "Found"
        with mock.patch("supervisor.core.secrets_env", return_value={"OPENROUTER_API_KEY": "test-key"}), \
                mock.patch("urllib.request.HTTPSHandler.https_open",
                           side_effect=[redirect, OSError("followed redirect")]) as opened:
            error = usage.openrouter_allowance(now=0)["error"]
        self.assertEqual(opened.call_count, 1)
        self.assertIn("HTTPError: HTTP Error 302", error)

    def test_token_words(self):
        self.assertEqual([usage.tokens(n) for n in (999, 1000, 253944, 104760522, 1_500_000_000)],
                         ["999", "1k", "253.9k", "104.8M", "1.5B"])

    def test_web_panel_renders_periods_metrics_and_plan_pace(self):
        from supervisor import web_config

        self.write(row("2026-12-03T00:01:00", input_tokens=2_000_000, cached_input_tokens=1_500_000),
                   row("2026-12-01T08:00:00", model="openrouter/example", usd=0.75))
        u = self.summary()
        reset = datetime.fromisoformat(u["generated_at"]).timestamp() + 14_400
        plan = {"kind": "plan", "provider": "Codex", "windows": [{
            "name": "5 hours", "window_mins": 300, "used_percent": 40, "resets_at": reset,
            "expired": False, "elapsed_percent": 20}]}
        u["allowance"], u["allowances"] = plan, None          # a server before `allowances`: the own one alone
        body = str(web_config.usage_panel(u))
        for want in ("Codex plan", "5 hours", "40%", "Ahead of pace", 'class="usage-pace" x1="20%"', "Resets in 4 h",
                     "2M", "75%", "$0.75", "openrouter/example"):
            self.assertIn(want, body)
        self.assertEqual(body.count('class="usage-charts '), 3)
        self.assertEqual(body.count('class="usage-plot"'), 12)
        for label in ("Tokens", "Calls", "Cache hit", "Failures"):
            self.assertIn(f'>{label}</label>', body)
        self.assertEqual(body.count('type="radio"'), 7)
        self.assertNotIn("<script", body)

        credit = {"kind": "credit", "provider": "OpenRouter", "limit_usd": 50.0, "remaining_usd": 12.5,
                  "used_today_usd": 1.25, "used_month_usd": 20.0, "limit_reset": "monthly", "in_use": False}
        u["allowances"] = [{**plan, "in_use": True}, credit]
        body = str(web_config.usage_panel(u))
        for want in ("In use", "Not in use", "$12.50 left of $50.00", "(resets monthly)", "$1.25 today"):
            self.assertIn(want, body)
        failed = {**u, "allowances": [{**credit, "error": "OpenRouter did not say: x"}]}
        self.assertIn("OpenRouter did not say", str(web_config.usage_panel(failed)))
        self.assertIn("reports no allowance", str(web_config.usage_panel({**u, "allowance": None, "allowances": []})))
        both = {**u, "allowances": [{**plan, "backend": "codex", "in_use": True},
                                    {"kind": "plan", "provider": "Claude", "backend": "claudecode", "in_use": False,
                                     "windows": [{"name": "week", "window_mins": 10080, "used_percent": 11,
                                                  "resets_at": None, "expired": False, "elapsed_percent": None}]}]}
        body = str(web_config.usage_panel(both))
        self.assertIn("Codex plan", body)
        self.assertIn("Claude plan", body)
        self.assertEqual(body.count("Not in use"), 1)
        # An allowance that failed keeps its "not in use" marker: the error must not hide which plan it is.
        broken = {**u, "allowances": [{"kind": "plan", "provider": "Claude", "backend": "claudecode", "in_use": False,
                                       "windows": [], "error": "claudecode_rate.json could not be read"}]}
        body = str(web_config.usage_panel(broken))
        self.assertIn("Not in use", body)
        self.assertIn("could not be read", body)


class SourceSplitTest(unittest.TestCase):
    """Usage split between replies to the operator and the instance's own runs (Broker.usage_source)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="shaft-usage-src-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "cloud_usage.jsonl"
        usage._fold.clear()
        self.addCleanup(usage._fold.clear)

    def write(self, *rows):
        with self.path.open("a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def runs(self, *spans, name="ada"):
        folder = self.dir / "served"
        folder.mkdir(exist_ok=True)
        with (folder / f"{name}.runs.jsonl").open("a") as f:
            for start, end, kind in spans:
                f.write(json.dumps({"run": start, "kind": kind, "event": "start", "ts": start}) + "\n")
                if end:
                    f.write(json.dumps({"run": start, "kind": kind, "event": "end", "ts": end}) + "\n")

    def sources(self, label="today"):
        rows, _ = usage.periods("ada", TODAY, self.path)
        p = next(p for p in rows if p["label"] == label)
        return {s["source"]: (s["calls"], s["input_tokens"]) for s in p["sources"]}

    def test_rows_that_say_their_source_are_split_by_it(self):
        self.write(row("2026-12-03T09:00:00", source="conversation"),
                   row("2026-12-03T09:01:00", source="autonomous", input_tokens=3000),
                   row("2026-12-03T09:02:00", source="autonomous"))
        self.assertEqual(self.sources(), {"conversation": (1, 1000), "autonomous": (2, 4000)})

    def test_rows_without_a_source_take_the_run_going_on_and_overlaps_are_not_guessed(self):
        self.runs(("2026-12-03T08:00:00", "2026-12-03T08:10:00", "live"),
                  ("2026-12-03T08:20:00", "2026-12-03T08:25:00", "api"),
                  ("2026-12-03T08:24:00", "2026-12-03T08:30:00", "recover"),
                  ("2026-12-03T10:00:00", None, "live"))           # still going: until now
        self.write(row("2026-12-03T08:10:00"),                     # the end second is the run's
                   row("2026-12-03T08:10:01"),                     # no run: unattributed
                   row("2026-12-03T08:22:00"),                     # a reply to the operator
                   row("2026-12-03T08:24:30"),                     # reply and write-up at once: unattributed
                   row("2026-12-03T08:29:00"),
                   row("2026-12-03T11:00:00"),
                   row("2026-12-03T11:00:01", source="conversation"))   # what a row says wins
        self.assertEqual(self.sources(), {"conversation": (2, 2000), "autonomous": (3, 3000),
                                          "unattributed": (2, 2000)})

    def test_run_record_damage_is_bounded_and_repaired(self):
        """Review findings: a crashed broker's start with no end must not cover everything after it; an end whose
        start was never written still knows its start (the run id); offsets are read as local wall time."""
        folder = self.dir / "served"
        folder.mkdir()
        lines = [{"run": "2026-12-03T08:00:00", "kind": "api", "event": "start", "ts": "2026-12-03T08:00:00"},  # crashed
                 {"run": "2026-12-03T09:00:00", "kind": "api", "event": "start", "ts": "2026-12-03T09:00:00"},
                 {"run": "2026-12-03T09:00:00", "kind": "api", "event": "end", "ts": "2026-12-03T09:05:00"},
                 {"run": "2026-12-03T10:00:00", "kind": "live", "event": "end", "ts": "2026-12-03T10:30:00"}]
        offset = datetime(2026, 12, 3, 12, 0).astimezone()
        lines += [{"run": offset.isoformat(), "kind": "live", "event": "start", "ts": offset.isoformat()},
                  {"run": offset.isoformat(), "kind": "live", "event": "end",
                   "ts": (offset + timedelta(seconds=2)).isoformat()}]
        (folder / "ada.runs.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        self.write(row("2026-12-03T08:30:00"),        # inside the crashed run, before the next api start
                   row("2026-12-03T09:30:00"),        # after both api runs: no run
                   row("2026-12-03T10:10:00"),        # inside the run known only by its end
                   row("2026-12-03T12:00:00"),        # the offset run's first second
                   row("2026-12-03T12:00:03"))        # past its end
        self.assertEqual(self.sources(), {"conversation": (1, 1000), "autonomous": (2, 2000),
                                          "unattributed": (2, 2000)})

    def test_a_scheduled_job_broker_is_the_instances_own_work(self):
        from supervisor.broker import Broker
        b = Broker.__new__(Broker)
        b.talk_id, b.run_kind, b.model_allowed = None, None, False
        self.assertEqual(b.usage_source(), "autonomous")

    def test_an_instance_without_a_run_record_is_unattributed(self):
        self.write(row("2026-12-03T09:00:00"))
        self.assertEqual(self.sources(), {"unattributed": (1, 1000)})

    def test_summary_buckets_and_rolling_windows_carry_the_split(self):
        self.write(row("2026-12-03T00:01:00", source="conversation", usd=0.5),
                   row("2026-12-03T00:02:00", source="autonomous", model="example"))
        with mock.patch.object(usage.core, "SUP_DIR", self.dir), \
                mock.patch("supervisor.cloudllm.daily_cap", return_value=8), \
                mock.patch("supervisor.cloudllm.spent_today", return_value=0):
            u = usage.summary("ada", {}, today=TODAY, now=datetime(2026, 12, 3, 0, 30))
        for bucket in (u["daily"][-1], u["hourly"][-1], u["periods"][0]):
            self.assertEqual([(s["source"], s["calls"], s["usd"]) for s in bucket["sources"]],
                             [("conversation", 1, 0.5), ("autonomous", 1, 0.0)])
            self.assertEqual(sum(s["input_tokens"] for s in bucket["sources"]), bucket["input_tokens"])
        usage._fold.clear()      # the summary folded minutes from the real clock's cutoff
        windows = usage.rolling(["ada"], datetime(2026, 12, 3, 0, 30), self.path)["ada"]["windows"]
        self.assertEqual([(s["source"], s["input_tokens"]) for s in windows[0]["sources"]],
                         [("conversation", 1000), ("autonomous", 1000)])

    def test_record_writes_the_source_the_broker_set_or_the_channel_passed(self):
        from supervisor import cloudllm
        ledger = self.dir / "written.jsonl"
        with mock.patch.object(cloudllm, "USAGE", ledger), mock.patch.object(cloudllm.ledger, "record_charge"):
            cloudllm._record("ada", "example", 1, 1, 0.1, time.monotonic(), "stop", None)
            token = cloudllm.usage_source.set("conversation")
            try:
                cloudllm._record("ada", "example", 1, 1, 0.1, time.monotonic(), "stop", None)
            finally:
                cloudllm.usage_source.reset(token)
            cloudllm._record("ada", "example", 1, 1, 0.1, time.monotonic(), "stop", None, source="autonomous")
        got = [json.loads(l).get("source") for l in ledger.read_text().splitlines()]
        self.assertEqual(got, [None, "conversation", "autonomous"])


class BrokerSourceTest(unittest.TestCase):
    def test_usage_source_follows_the_run(self):
        from supervisor.broker import Broker
        b = Broker.__new__(Broker)
        b.model_allowed = True
        for talk_id, kind, expected in ((None, "talk", "conversation"), (None, "api", "conversation"),
                                        ("web-1", "live", "conversation"), (None, "live", "autonomous"),
                                        (None, "sleep", "autonomous"), (None, "recover", "autonomous"),
                                        (None, None, None)):
            b.talk_id, b.run_kind = talk_id, kind
            self.assertEqual(b.usage_source(), expected, (talk_id, kind))


class SourcePanelTest(unittest.TestCase):
    def test_web_panel_draws_the_split_and_explains_unattributed(self):
        from supervisor import web_config
        p = {**usage._blank(), "input_tokens": 300, "output_tokens": 0, "calls": 3, "plan_calls": 3, "sources": [
            {**usage._blank(), "source": "conversation", "input_tokens": 100, "calls": 1, "plan_calls": 1},
            {**usage._blank(), "source": "autonomous", "input_tokens": 200, "calls": 2, "plan_calls": 2}]}
        html = str(web_config._usage_sources(p))
        self.assertIn("Conversations", html)
        self.assertIn("Autonomous runs", html)
        self.assertIn("usage-src-conversation", html)
        self.assertNotIn("Not attributed", html)
        p["sources"].append({**usage._blank(), "source": "unattributed", "input_tokens": 5, "calls": 1})
        self.assertIn("Not attributed: calls from before", str(web_config._usage_sources(p)))
        self.assertIn("No model usage", str(web_config._usage_sources({**usage._blank(), "sources": []})))

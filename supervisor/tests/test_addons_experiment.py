"""Saved add-ons experiments with synthetic episodes, arms and usage."""
import contextlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import __main__ as cli
from supervisor import experiments, trial, web_experiments


NAME = "example"
DATES = [f"2026-10-{day:02d}T12:00:00" for day in range(1, 13)]
CONFIG = b"""FIELDS = {
    "OUTCOME_CARDS": (str, "on"),
    "WORKSPACE": (str, "relevance"),
    "FORECAST": (str, "on"),
    "DOUBTS": (str, "off"),
    "OTHER": (str, "on"),
}
"""


class AddonsTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.project = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.sup = self.project / "state"
        for module in (experiments, trial, web_experiments):
            stack.enter_context(mock.patch.object(module, "SUP_DIR", self.sup))
        stack.enter_context(mock.patch.object(experiments, "PROJECT", self.project))
        stack.enter_context(mock.patch.object(trial, "LEDGER", self.sup / "trial_usage.jsonl"))
        self.code = {"shaft/config.py": CONFIG, "config.env": b"LLM_BASE_URL=broker\nLLM_MODEL=own\n"}
        stack.enter_context(mock.patch.object(trial, "committed_code", return_value=self.code))
        stack.enter_context(mock.patch.object(trial, "log"))
        ledger = self.project / "instances" / NAME / "memory" / "episodes" / "synthetic.jsonl"
        self.write_rows(ledger, [{"ts": ts, "kind": "live"} for ts in DATES])
        self.unreplayable = {DATES[4]}
        stack.enter_context(mock.patch.object(trial, "state_of", side_effect=self.state_of))

    def state_of(self, project, name, ep, starts=None):
        self.assertEqual((project, name), (self.project, NAME))
        return {"ts": ep["ts"]} if ep["ts"] not in self.unreplayable else None

    def write_rows(self, path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_bundle_is_one_file_edit(self):
        change, flipped, skipped = experiments.knobs_change(self.project, NAME, experiments.ADDONS)
        self.assertEqual(change, {"shaft/config.py": CONFIG.replace(b'"OUTCOME_CARDS": (str, "on")',
                                                                   b'"OUTCOME_CARDS": (str, "off")')
                                                         .replace(b'"relevance"', b'"off"')
                                                         .replace(b'"FORECAST": (str, "on")',
                                                                  b'"FORECAST": (str, "off")')})
        self.assertEqual(flipped, [("OUTCOME_CARDS", "off"), ("WORKSPACE", "off"), ("FORECAST", "off")])
        self.assertIn("CONFIDENCE_MODE: not in this code's config.py", skipped)
        self.assertIn("DOUBTS: default already off", skipped)

    def test_config_env_skips_control_and_pins_other_values(self):
        self.code["config.env"] += b'OUTCOME_CARDS="off"\nWORKSPACE=relevance\n'
        change, flipped, skipped = experiments.knobs_change(self.project, NAME, experiments.ADDONS)
        self.assertEqual(flipped, [("FORECAST", "off")])
        self.assertEqual(change["shaft/config.py"], CONFIG.replace(b'"FORECAST": (str, "on")',
                                                                  b'"FORECAST": (str, "off")'))
        self.assertIn("OUTCOME_CARDS: already off in config.env (off live, same in both arms)", skipped)
        self.assertIn("WORKSPACE: pinned to relevance in config.env (a trial cannot change config.env)", skipped)
        self.assertIn("DOUBTS: default already off", skipped)

    def test_nothing_to_flip_names_the_skips(self):
        with self.assertRaisesRegex(experiments.ExperimentError, "DOUBTS: default already off"):
            experiments.knobs_change(self.project, NAME, [("DOUBTS", "off")])

    def test_create_fixed_and_default_use_different_selection(self):
        wanted = [DATES[i] for i in (3, 0, 4, 2)]
        change = {"shaft/config.py": b"FIELDS = {}\n"}
        t = trial.create(NAME, change, "fixed", episodes=wanted, n=2, project=self.project, fixed=True)
        self.assertEqual([s["ts"] for s in t["states"]], [wanted[i] for i in (0, 1, 3)])
        self.assertEqual({s["chosen_by"] for s in t["states"]}, {"you"})
        t = trial.create(NAME, change, "sampled", episodes=wanted, n=4, project=self.project)
        self.assertEqual([s["ts"] for s in t["states"][:2]], wanted[:2])
        self.assertEqual([s["chosen_by"] for s in t["states"]], ["you", "you", "random", "random"])
        self.assertTrue(all(s["ts"] not in wanted for s in t["states"][2:]))
        with mock.patch.object(trial, "N_MAX", 5):
            with self.assertRaisesRegex(trial.TrialError, "4 fixed states"):
                trial.create(NAME, change, "fixed", episodes=wanted, project=self.project, fixed=True, cycles=2)

    def test_draw_cycles_is_seeded_and_filters_by_date_and_replayability(self):
        since = "2026-10-04"
        eligible = [ts for ts in DATES[3:] if ts not in self.unreplayable]
        expected = sorted(random.Random("seed").sample(eligible, 4))
        for _ in range(2):
            self.assertEqual(experiments.draw_cycles(NAME, 4, since, "seed", self.project), expected)
        self.assertEqual(experiments.draw_cycles(NAME, 30, since, "seed", self.project), eligible)
        with self.assertRaisesRegex(experiments.ExperimentError, "need at least"):
            experiments.draw_cycles(NAME, 30, "2026-10-12", "seed", self.project)

    def test_queued_chunks_fit_and_manifest_records_only_kept_cycles(self):
        with mock.patch.object(trial, "N_MAX", 5):
            lines = experiments.queue_addons(NAME, since="2026-10-01", project=self.project)
        self.assertIn("dropped 1 cycle(s)", "\n".join(lines))
        row, = experiments._rows(NAME)
        trials = [trial.load(NAME, tid) for tid in row["trials"]]
        self.assertEqual([len(t["states"]) for t in trials], [5, 5])
        self.assertEqual([s["ts"] for t in trials for s in t["states"]], row["episodes"])
        for t in trials:
            self.assertEqual(t["by"], "operator")
            self.assertIn(row["run"], t["hypothesis"])
            self.assertEqual([f["path"] for f in t["files"]], ["shaft/config.py"])
            self.assertEqual(trial._files(NAME, t["id"], "base"), self.code)
            self.assertEqual(trial._files(NAME, t["id"], "candidate")["config.env"], self.code["config.env"])

    def test_dry_run_writes_nothing_and_estimates_from_own_model(self):
        self.assertEqual(experiments._addons_cost(NAME, 2, self.project),
                         "about 4 replays (no replay on record to estimate tokens) + 4 judge calls (unpriced)")
        self.write_rows(trial.LEDGER, [
            {"instance": NAME, "model": model, "usd": usd, "tokens_in": tokens} for model, usd, tokens in
            [("own", .1, 100000), ("own", .3, 300000), ("other", 100, 10000000)]])
        self.write_rows(self.sup / "judge_usage.jsonl", [
            {"purpose": purpose, "usd": usd} for purpose, usd in
            [("trial first", .02), ("trial second", .04), ("other", 10)]])
        with mock.patch.object(trial, "create") as create:
            lines = experiments.queue_addons(NAME, n=2, since="2026-10-01", model="cloud",
                                             dry_run=True, project=self.project)
        create.assert_not_called()
        self.assertFalse(experiments._path(NAME).exists())
        self.assertFalse((self.sup / "trials").exists())
        cost = "about 4 replays (~0.80 M input tokens, $0.80 on the model) + 4 judge calls (~$0.12)"
        self.assertIn(cost, "\n".join(lines))
        self.assertEqual(experiments._addons_cost(NAME, 2, self.project), cost)

    def test_cost_never_prices_own_model_with_other_models_dollars(self):
        # Regression: with no replay on the instance's own model the estimate fell back to every row and quoted
        # bake-off dollars (OpenRouter models) for a plan model that bills nothing.
        self.write_rows(trial.LEDGER, [{"instance": NAME, "model": "other", "usd": 5.0, "tokens_in": 200000}])
        cost = experiments._addons_cost(NAME, 2, self.project)
        self.assertIn("~0.80 M input tokens from other models' replays", cost)
        self.assertNotIn("$20", cost)
        self.assertIn("to price", cost)

    def save_run(self, outcomes, *, pending=0, tid="t-latest", run="addons-20261015-120000"):
        episodes = DATES[:len(outcomes) + pending]
        row = {"item": "addons", "run": run, "queued": "2026-10-15T12:00:00", "trials": [tid],
               "episodes": episodes, "flipped": [["FORECAST", "off"]], "skipped": ["DOUBTS: default already off"]}
        experiments._append(NAME, row)
        a_vote = {"anticipated": False, "criterion_met": "partial"}
        b_vote = {"anticipated": True, "criterion_met": "yes"}
        states = []
        for i, outcome in enumerate(outcomes):
            # A's second-order anticipation alone must never score. B is first in that order.
            judgments = [{"first": a_vote, "second": b_vote},
                         {"first": b_vote, "second": {**a_vote, "anticipated": True}}] if i == 0 else []
            states.append({"ts": episodes[i], "outcome": outcome, "judgments": judgments,
                           "status": "unjudged" if outcome == "unjudged" else "done"})
            trace = [{"tags": ["simulated: not sent"]}, {"tags": ["same answer as the other run"]}]
            a = {"completed": True, "ended": "ok", "episode": {"finish": {"criterion_met": "yes"}},
                 "trace": trace, "diff": trial.file_diff({}, {"work.txt": b"a\n"})}
            b = {**a, "trace": trace * 2, "cycles": [a, a],
                 "diff": trial.file_diff({}, {"work.txt": b"a\n", "binary": b"\xff"})}
            if i == 0:
                a["episode"] = {**a["episode"], "wrapped_up": "deadline"}
            for arm, rec in (("A", a), ("B", b)):
                path = self.sup / "trials" / NAME / tid / "arms" / f"{i:02d}{arm}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(rec))
        states.extend({"ts": ts, "status": "pending"} for ts in episodes[len(outcomes):])
        trial.save({"id": tid, "instance": NAME, "states": states, "status": "queued" if pending else "done"})
        return row

    def test_report_counts_saved_pairs_and_maps_both_judgment_orders(self):
        self.save_run(["win", "loss", "tie", "split", "unjudged"], pending=1)
        report = experiments.addons_report(NAME)
        for expected in (
            "5 of 6 pairs done", "FORECAST=off", "DOUBTS: default already off",
            "without the add-ons no clear difference (W1 L1 T1 S1 unjudged 1, p=0.7500)",
            "simulated outward actions: mean A 1.00, B 2.00; B did more 4, fewer 0, same 0",
            "files changed: mean A 1.00, B 2.00; B did more 4, fewer 0, same 0",
            # Regression: the unjudged pair (a provider death) is left out of every endpoint.
            "deadlines met: A only 0, B only 1 (4 pairs), one-sided p=0.5000 toward B",
            "anticipated: A only 0, B only 1 (1 pairs), one-sided p=0.5000 toward B",
            "criterion met: A only 0, B only 1",
            "a replay never reaches the operator: this is the judge's estimate, not use",
            "too noisy to read: 2 decisive pairs, 1 splits of 5; cannot reach p<=0.1 with 2 decisive pairs",
        ):
            self.assertIn(expected, report)

    def test_report_names_readable_result_and_lists_earlier_run(self):
        self.save_run(["win", "loss", "win", "loss"], tid="t-old", run="addons-20261014-120000")
        self.assertIn("needs at least 4 of 4 decisive pairs one way", experiments.addons_report(NAME))
        self.save_run(["win"] * 4)
        report = experiments.addons_report(NAME)
        self.assertIn("without the add-ons better (W4 L0 T0 S0 unjudged 0, p=0.0625)", report)
        self.assertIn("readable: pairwise verdict (better)", report)
        self.assertIn("earlier: addons-20261014-120000", report)
        self.assertNotIn("too noisy", report)

    def test_web_card_shows_latest_links_and_cumulative_operator_spend(self):
        self.assertEqual(web_experiments._card(NAME, "addons")["status"], "not run")
        self.save_run(["tie"], tid="t-old", run="addons-20261014-120000")
        row = self.save_run(["split"], pending=1)
        self.write_rows(trial.LEDGER, [
            {"instance": NAME, "by": "operator", "trial": tid, "usd": usd}
            for tid, usd in [("t-old", .25), ("t-latest", .50), ("t-unrelated", 100)]])
        card = web_experiments._card(NAME, "addons")
        self.assertEqual(card["status"], "1 of 2 pairs done")
        self.assertEqual(card["last"], row["queued"])
        self.assertEqual(card["links"], [("t-latest", "t-latest")])
        self.assertEqual(card["spend"], "$0.7500 (operator ledger, all runs)")
        self.assertEqual(card["report"], experiments.addons_report(NAME))

    def test_cli_defaults_and_since_scope(self):
        with mock.patch.object(cli, "instance_root"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(experiments, "queue_addons", return_value=[]) as addons, \
                mock.patch.object(experiments, "addons_report", return_value="saved report") as report, \
                mock.patch.object(experiments, "queue", return_value=[]) as single:
            self.assertEqual(cli.main(["experiment", "addons", NAME, "--since", "2026-10-01", "--dry-run"]), 0)
            addons.assert_called_once_with(NAME, 30, since="2026-10-01", model="auto", dry_run=True)
            self.assertEqual(cli.main(["experiment", "addons", NAME, "--report"]), 0)
            report.assert_called_once_with(NAME)
            self.assertEqual(cli.main(["experiment", "forecast", NAME, "--dry-run"]), 0)
            single.assert_called_once_with(NAME, "forecast", 6, model="auto", dry_run=True)
            self.assertEqual(cli.main(["experiment", "forecast", NAME, "--since", "2026-10-01"]), 1)
            self.assertIn("--since is only for addons", err.getvalue())

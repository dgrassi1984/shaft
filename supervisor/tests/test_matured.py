"""What became of a cycle's work 7 and 30 days on (supervisor/matured.py): slow work is followed, never punished."""
import json
from datetime import datetime, timedelta
from unittest import mock

from supervisor import delete, matured, metrics, use_regrade
from supervisor.tests.test_idle_exit import IsolatedCase
from supervisor.tests.test_use_regrade import call

DONE = datetime(2026, 10, 1, 10, 0)
LATER = DONE + timedelta(days=31)
FILE = "notes/orchard/plan.md"


class MaturedTest(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.days, self.judged, self.sent = {}, [], []

    def cycle(self, at, *tools, kind="live"):
        self.days.setdefault(f"{at:%Y-%m-%d}", []).append(
            {"ts": at.isoformat(timespec="seconds"), "kind": kind, "tools": list(tools)})
        for day, eps in self.days.items():
            self.write(self.root / f"memory/episodes/{day}.jsonl", eps)

    def worked(self, at=DONE, value=1, value_for="operator", path=FILE, **more):
        self.cycle(at, call("write_file", "wrote", path=path, content="x"))
        self.judged.append({"episode_ts": at.isoformat(timespec="seconds"), "judged_at": at.isoformat(),
                            "criterion_met": "yes", "value": value, "value_for": value_for, **more})
        self.write(self.sup / "judgments/ember.jsonl", self.judged)

    def look(self, now=LATER, answered=()):
        rows = [{"ts": sent.isoformat(), "at": at.isoformat(), "text": text, "outcome": "followed_up"}
                for sent, at, text in answered]
        with mock.patch.object(matured.outcomes, "records", return_value=rows):
            n = matured.run("ember", now)
        return n, metrics.judgments("ember")[0]

    def states(self, j):
        return {d: r["state"] for d, r in j["matured"]["rows"].items()}

    def test_work_resumed_after_two_weeks_is_idle_at_seven_days_and_resumed_at_thirty(self):
        self.worked()
        self.cycle(DONE + timedelta(days=14), call("read_file", path=FILE))
        n, j = self.look()
        self.assertEqual((n, self.states(j)), (2, {7: "idle", 30: "resumed"}))
        self.assertEqual((j["value"], j["value_provisional"]), (2, 1))
        self.assertEqual(json.loads((self.sup / "judgments/ember.jsonl").read_text())["value"], 1)

    def test_idle_work_keeps_its_grade(self):
        """The whole point: a cycle that delivered nothing and was never resumed is not graded down."""
        self.worked(value=3)
        _, j = self.look()
        self.assertEqual((j["value"], self.states(j)), (3, {7: "idle", 30: "idle"}))
        self.assertNotIn("value_provisional", j)

    def test_a_conversation_that_opens_the_file_is_help(self):
        self.worked(value=2)
        self.cycle(DONE + timedelta(days=20), call("run", command=f"cat './{FILE}' | head"), kind="talk")
        self.assertEqual(self.look()[1]["value"], 3)

    def test_a_message_counts_as_help_only_when_answered(self):
        self.worked(value=2)
        at = DONE + timedelta(days=3)
        self.cycle(at, call("send_message", to="operator", text=f"See [the plan]({FILE})"))
        minute, plain = timedelta(minutes=1), matured.outcomes._plain(f"See [the plan]({FILE})")
        for answer, state in ((None, "delivered"), ((at - minute, at + minute, plain), "helped"),
                              ((at, at + minute, "Another message of the same cycle"), "delivered"),
                              ((at, DONE + timedelta(days=8), plain), "delivered")):   # after the checkpoint
            with self.subTest(answer=answer):
                self.assertEqual(self.states(self.look(answered=[answer] if answer else ())[1])[7], state)
                matured.path("ember").unlink(), matured.path("ember").with_suffix(".day").unlink()

    def test_own_capability_used_late_gets_its_real_grade_back(self):
        """use_regrade gave it 1 at seven days for not being used: on day 20 it was."""
        self.worked(value=3, value_for="own_capability", value_uncapped=4)
        (self.root / "notes/orchard").mkdir(parents=True)
        (self.root / FILE).write_text("x")
        self.cycle(DONE + timedelta(days=20), call("read_file", path=FILE), kind="talk")
        self.assertEqual(use_regrade.run("ember", LATER), 1)
        self.assertEqual(metrics.judgments("ember")[0]["value"], 1)
        _, j = self.look()
        self.assertEqual((j["value"], j["value_provisional"], j["use"]["basis"]), (4, 3, "kept, not used within 7 days"))

    def test_the_grade_on_use_never_starts_from_a_raised_one(self):
        """A re-grade that came late (its first try failed) read the raised grade as the judge's own."""
        self.worked(value=1, value_for="own_capability", value_uncapped=1)
        (self.root / "notes/orchard").mkdir(parents=True)
        (self.root / FILE).write_text("x")
        self.cycle(DONE + timedelta(days=2), call("read_file", path=FILE), kind="talk")
        self.assertEqual(self.look()[1]["value"], 3)
        self.assertEqual(use_regrade.run("ember", LATER), 1)
        self.assertEqual([r["value"] for r in use_regrade.rows("ember").values()], [1])
        self.assertIn("1.0 provisional → 1.0 on use", metrics.use_regrade_line(metrics.judgments("ember")))

    def test_a_missing_episode_is_looked_for_again_for_a_week(self):
        self.worked()
        log = self.root / f"memory/episodes/{DONE:%Y-%m-%d}.jsonl"
        kept = log.read_text()
        log.unlink()
        self.assertEqual(self.look(DONE + timedelta(days=8))[0], 0)
        log.write_text(kept)
        self.assertEqual(self.look(DONE + timedelta(days=9))[0], 1)

    def test_a_harmful_cycle_is_never_raised(self):
        self.worked(value=0)
        self.cycle(DONE + timedelta(days=2), call("read_file", path=FILE), kind="talk")
        self.assertEqual(self.look()[1]["value"], 0)

    def test_a_failed_read_and_a_similar_name_are_no_use(self):
        self.worked()
        self.cycle(DONE + timedelta(days=2), call("read_file", "ERROR: no", path=FILE),
                   call("read_file", path=FILE + ".bak"), call("read_file", path="old/" + FILE))
        self.assertEqual(self.states(self.look()[1])[30], "idle")

    def test_each_checkpoint_is_looked_at_once_and_a_pass_runs_once_a_day(self):
        self.worked()
        self.assertEqual(self.look(DONE + timedelta(days=8))[0], 1)
        with mock.patch.object(metrics, "judgments", side_effect=AssertionError("read twice in a day")):
            self.assertEqual(matured.run("ember", DONE + timedelta(days=8, hours=2)), 0)
        self.assertEqual(self.look(DONE + timedelta(days=9))[0], 0)
        self.assertEqual(self.look()[0], 1)

    def test_a_cycle_without_files_is_recorded_once_and_never_shown(self):
        self.cycle(DONE, call("read_file", path=FILE))
        self.judged.append({"episode_ts": DONE.isoformat(), "judged_at": DONE.isoformat(), "value": 1})
        self.write(self.sup / "judgments/ember.jsonl", self.judged)
        n, j = self.look()
        self.assertEqual(n, 2)
        self.assertNotIn("matured", j)
        self.assertEqual(self.look(LATER + timedelta(days=1))[0], 0)

    def test_a_replay_of_a_past_moment_does_not_see_it(self):
        self.worked()
        self.cycle(DONE + timedelta(days=14), call("read_file", path=FILE))
        self.look(DONE + timedelta(days=8))
        _, j = self.look()
        matured.apply(j, {d: r for d, r in matured.undo(j).items() if r["looked_at"] < "2026-10-15"})
        self.assertEqual((j["value"], self.states(j)), (1, {7: "idle"}))
        self.assertNotIn("value_provisional", j)

    def test_the_stats_say_what_became_of_saved_work(self):
        self.worked()
        self.cycle(DONE + timedelta(days=5), call("read_file", path=FILE))
        self.look()
        self.assertIn("after 7 days, of 1: helped 0, delivered 0, resumed 1, idle 0; after 30 days, of 1",
                      matured.line(metrics.judgments("ember"), LATER))

    def test_its_files_go_with_the_instance(self):
        self.worked()
        self.look()
        with mock.patch.object(delete, "SUP_DIR", self.sup):
            self.assertLessEqual({matured.path("ember"), matured.path("ember").with_suffix(".day")},
                                 set(delete.own_files("ember")))

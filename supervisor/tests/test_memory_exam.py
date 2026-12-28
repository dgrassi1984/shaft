import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from supervisor import autonomy, battery, core, memory_exam, runner

NAME = "example"
ROW = {
    "id": "pickup", "question": "When is pickup?", "kind": "current",
    "expected": ["(?i)thursday"], "stale": ["(?i)tuesday"],
    "said_at": "2026-01-15T10:00:00+00:00", "approved": True,
}


class MemoryExamTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup = self.base / "state"
        self.path = self.sup / "memory-exam" / NAME / "questions.jsonl"
        self.path.parent.mkdir(parents=True)
        for module in (battery, core, memory_exam, runner):
            self.enterContext(mock.patch.object(module, "SUP_DIR", self.sup))
        self.real = self.base / NAME
        (self.real / "memory").mkdir(parents=True)
        (self.real / "memory" / "facts.md").write_text("Pickup is Thursday.")
        self.enterContext(mock.patch.object(memory_exam, "instance_root", return_value=self.real))
        self.enterContext(mock.patch.object(memory_exam, "git_wt", return_value=SimpleNamespace(stdout="abc123\n")))
        self.enterContext(mock.patch.object(runner, "replying", return_value=[]))
        self.enterContext(mock.patch.object(memory_exam.kill, "end_left_in"))

    def write(self, *rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_strict_validation_identifies_bad_rows(self):
        for changes in ({"approved": 1}, {"said_at": "2026-02-30"}, {"extra": "value"},
                        {"stale": []}, {"expected": ["["]}, {"question": ""}, {"kind": "myth"},
                        {"id": ROW["id"]}, {"kind": "fact"}):
            with self.subTest(changes=changes):
                self.write(ROW, {**ROW, "id": "another", **changes})
                with self.assertRaisesRegex(memory_exam.Invalid, r"questions.jsonl, row 2"):
                    memory_exam.load_questions(NAME)
        self.path.write_text(json.dumps(ROW).replace('"approved": true', '"approved": true, "approved": false'))
        with self.assertRaisesRegex(memory_exam.Invalid, r"row 1.*duplicate JSON field"):
            memory_exam.load_questions(NAME)

    def test_first_rank_current_value_and_always_loaded_context(self):
        hits = [["journal", "Tuesday"], ["facts", "Thursday"]]
        stale = memory_exam.score(ROW, "Thursday, formerly Tuesday", hits, ("", "Thursday"))
        self.assertEqual(stale, {"id": "pickup", "first_rank": 2, "stale_rank": 1, "stale_first": True,
                                 "auto_recall": True, "hit_at_5": False, "hit_at_20": False, "in_context": True})
        tied = memory_exam.score(ROW, "Tuesday, now Thursday", [["facts", "Thursday and Tuesday"]], ("", ""))
        self.assertFalse(tied["stale_first"])   # one passage names both: its reader sees which value is current
        self.assertTrue(tied["auto_recall"])
        self.assertTrue(tied["hit_at_20"])
        split = memory_exam.score(ROW, "- [a] Tuesday\n- [b] Thursday", [], ("", ""))
        self.assertFalse(split["auto_recall"])   # the outdated value alone comes first
        header = "\n\n---\n(Recalled for this, not on Tuesday:)\n- [Tuesday, notes] Thursday"
        self.assertTrue(memory_exam.score(ROW, header, [], ("", ""))["auto_recall"])   # only what was recalled counts
        apart = memory_exam.score({**ROW, "expected": ["pickup.*thursday"]}, "", [], ("- pickup\n- see you Thursday", ""))
        self.assertFalse(apart["in_context"])   # two unrelated lines are not one fact
        wrapped = memory_exam.score({**ROW, "expected": ["pickup on thursday"], "stale": ["pickup on tuesday"]}, "",
                                    [["notes", "The PICKUP\n  on Thursday"]], ("", ""))
        self.assertEqual(wrapped["first_rank"], 1)   # neither case nor a line break hides an answer
        later = memory_exam.score(ROW, "", [["notes", "blank"]] * 5 + hits[::-1], ("", ""))
        self.assertEqual(later["first_rank"], 6)
        self.assertFalse(later["hit_at_5"])
        self.assertTrue(later["hit_at_20"])
        fact = {**ROW, "kind": "fact", "expected": ["Wednesday", "Thursday"]}
        del fact["stale"]
        self.assertTrue(memory_exam.score(fact, "Thursday", hits, ("", ""))["hit_at_5"])

    def test_launch_receives_only_selected_questions_and_results_keep_no_memory_text(self):
        draft = {**ROW, "id": "draft", "question": "Is this a rehearsal?", "approved": False}
        self.write(ROW, draft)
        seen = []

        def start(cmd, *, cwd, stdin, stdout, env, **_kw):
            seen.append(json.load(stdin))
            self.assertNotEqual(cwd, self.real)
            profile = Path(cmd[2]).read_text()
            self.assertIn(f'localhost:{memory_exam.EMBED_PORT}', profile)
            self.assertEqual(profile.count("allow network-outbound"), 1)
            self.assertIn(f'(deny file-read* file-write* (subpath "{(self.sup / "memory-exam").resolve()}"))',
                          profile)
            self.assertNotIn("SHAFT_BROKER_URL", env)
            self.assertEqual(env["SHAFT_EMBED_URL"].split(":")[-1], f"{memory_exam.EMBED_PORT}/v1/embeddings")
            self.assertNotIn(ROW["expected"][0], " ".join(cmd))
            self.assertNotIn(ROW["stale"][0], " ".join(cmd))
            stdout.write(json.dumps({"status": "ok", "rows": [
                ["Thursday", [["facts", "Thursday"]]] for _ in seen[-1]
            ]}).encode())
            return mock.Mock(returncode=0, **{"poll.return_value": 0})

        with (mock.patch.object(memory_exam.subprocess, "Popen", side_effect=start),
              mock.patch.object(memory_exam.os, "killpg"),
              mock.patch.object(memory_exam.sandbox, "user_folder", return_value=self.base)):
            first = memory_exam.run(NAME, label="example")
            second = memory_exam.run(NAME, drafts=True)
        self.assertEqual(seen, [[ROW["question"]], [ROW["question"], draft["question"]]])
        self.assertEqual(first["question_hash"], memory_exam.question_hash([ROW]))
        self.assertNotEqual(first["question_hash"], second["question_hash"])
        ledger = (self.path.parent / "results.jsonl").read_text()
        self.assertNotIn("Thursday", ledger)
        self.assertNotIn(ROW["question"], ledger)
        self.assertIn("Wilson 95% intervals", memory_exam.report(NAME))
        self.assertEqual(list(battery.exam_dir(NAME).glob("item-*")), [])

    def test_failed_launch_removes_current_copy_and_leftover(self):
        self.write(ROW)
        left = battery.exam_dir(NAME) / "item-dead" / NAME
        left.mkdir(parents=True)

        def fail(root, *_args):
            self.assertFalse(left.exists())
            self.assertTrue((root / "memory" / "facts.md").exists())
            (root / "memory").chmod(0o500)
            raise OSError("launch failed")

        with mock.patch.object(memory_exam, "_launch", side_effect=fail):
            result = memory_exam.run(NAME)
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(list(battery.exam_dir(NAME).glob("item-*")), [])
        self.assertTrue((self.real / "memory" / "facts.md").exists())

    def test_semantic_failure_during_recall_invalidates_even_if_search_recovers(self):
        self.write(ROW)
        memory = SimpleNamespace(mode="", semantic_error="")

        def recall(*_args):
            memory.mode, memory.semantic_error = "words only", "offline"
            return "Thursday"

        def search(*_args, k):
            self.assertEqual(k, 20)
            memory.mode, memory.semantic_error = "words + meaning", ""
            return [SimpleNamespace(source="facts", text="Thursday")]

        memory.recall, memory.search = recall, search
        out = io.StringIO()
        with (mock.patch.dict(sys.modules, {"shaft": SimpleNamespace(memory=memory)}),
              mock.patch.object(sys, "stdin", io.StringIO(json.dumps([ROW["question"]]))),
              contextlib.redirect_stdout(out)):
            exec(memory_exam.DRIVER, {})
        with mock.patch.object(memory_exam, "_launch", return_value=json.loads(out.getvalue())):
            result = memory_exam.run(NAME)
        self.assertEqual(result["status"], "invalid")
        self.assertIn("semantic search unavailable", result["error"])
        self.assertEqual(result["outcomes"], [])
        self.assertNotIn("Thursday", (self.path.parent / "results.jsonl").read_text())

    def test_empty_corpus_scores_misses_only_when_embeddings_work(self):
        memory = SimpleNamespace(mode="", semantic_error="", recall=lambda *_a: "", search=lambda *_a, **_kw: [])
        for vector, status in (([[1.0]], "ok"), ([], "semantic_unavailable")):
            with self.subTest(status=status):
                memory._embed = mock.Mock(return_value=vector)
                out = io.StringIO()
                with (mock.patch.dict(sys.modules, {"shaft": SimpleNamespace(memory=memory)}),
                      mock.patch.object(sys, "stdin", io.StringIO(json.dumps([ROW["question"]]))),
                      contextlib.redirect_stdout(out)):
                    exec(memory_exam.DRIVER, {})
                self.assertEqual(json.loads(out.getvalue())["status"], status)
                memory._embed.assert_called_once_with([ROW["question"]], query=True)

    def test_comparison_uses_previous_scored_run_on_same_hash(self):
        def result(at, digest, passed):
            return {"status": "scored", "at": at, "question_hash": digest,
                    "outcomes": [{"id": str(i), "hit_at_20": i in passed} for i in range(5)]}
        old = result("old", "a", {4})
        other = result("other", "b", {0, 1, 2, 3})
        new = result("new", "a", {0, 1, 2, 3})
        invalid = {**new, "status": "invalid"}
        self.assertIsNone(memory_exam.compare(new, [other, invalid]))
        self.assertEqual(memory_exam.compare(new, [old, other, invalid]),
                         {"previous_at": "old", "gained": ["0", "1", "2", "3"], "lost": ["4"], "p": .375})
        self.assertAlmostEqual(memory_exam._interval(0, 5)[1], .4344824648)

    def test_scheduler_uses_approved_questions_cadence_window_and_idle_instance(self):
        now = datetime(2026, 1, 15, 2)
        self.enterContext(mock.patch.object(autonomy, "SLEEP_AT", (4, 0)))
        with mock.patch.object(memory_exam, "EVERY_DAYS", 7):
            self.write({**ROW, "approved": False})
            self.assertFalse(memory_exam.due(NAME, now))
            self.write(ROW)
            self.assertTrue(memory_exam.due(NAME, now))
            args = now, False, [NAME], memory_exam.due
            self.assertEqual(autonomy.memory_exam_jobs({}, *args, lambda _n: ""), ([], [NAME]))
            self.assertEqual(autonomy.memory_exam_jobs({}, *args, lambda _n: "busy"), ([], []))
            self.assertEqual(autonomy.memory_exam_jobs({f"battery {NAME}": None}, *args, lambda _n: ""), ([], []))
            active = {f"memory-exam {NAME}": None}
            self.assertEqual(autonomy.memory_exam_jobs(active, now, True, [NAME], memory_exam.due, lambda _n: ""),
                             (list(active), []))
            self.assertFalse(memory_exam.due(NAME, now.replace(hour=12)))
            (self.path.parent / "results.jsonl").write_text('{"at":"2026-01-09T02:00:00","status":"scored"}\n')
            self.assertFalse(memory_exam.due(NAME, now))
            self.assertTrue(memory_exam.due(NAME, now.replace(day=16)))
            (self.path.parent / "results.jsonl").write_text('{"at":"2026-01-15T01:00:00","status":"invalid"}\n')
            self.assertFalse(memory_exam.due(NAME, now))   # once a night
            with (self.path.parent / "results.jsonl").open("a") as out:
                out.write('{}\n{"status":"scored","at":null}\n')
            self.assertFalse(memory_exam.due(NAME, now))   # a damaged row is passed over
            self.assertTrue(memory_exam.due(NAME, now.replace(day=16)))   # not a week without a score
        with mock.patch.object(memory_exam, "EVERY_DAYS", 0):
            self.assertFalse(memory_exam.due(NAME, now))

"""Document versions (doc_history) and the suggestions the operator accepts or rejects (doc_comments)."""
from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from supervisor import core, doc_comments as comments, doc_history as history, docs


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="shaft-doc-history-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.base / "instances" / "wisp"
        (self.root / "notes/docs").mkdir(parents=True)
        for p in (mock.patch.object(docs, "instance_root", lambda n: self.root),
                  mock.patch.object(core, "instance_root", lambda n: self.root),
                  mock.patch.object(core, "SUP_DIR", self.base / "sup"), mock.patch.object(docs, "log")):
            p.start()
            self.addCleanup(p.stop)

    def doc(self, text, rel="plan.md"):
        (self.root / "notes/docs" / rel).write_bytes(text.encode())

    def text(self, rel="plan.md"):
        return (self.root / "notes/docs" / rel).read_bytes().decode()


class VersionsTest(Base):
    def save(self, text, rel="plan.md"):
        return docs.write("wisp", rel, text, docs.read("wisp", rel)[1])

    def test_both_sides_are_kept_with_who_wrote_them(self):
        self.doc("one\ntwo\n")
        self.save("one\ntwo\nthree\n")                     # the instance's text was never seen: kept as it is replaced
        self.doc("one\nthree\n")
        rows = history.versions("wisp", "plan.md")
        self.assertEqual([(r["by"], r["added"], r["removed"]) for r in rows],
                         [("wisp", 0, 1), ("operator", 1, 0), ("wisp", 2, 0)])
        one = history.version("wisp", "plan.md", rows[1]["id"])
        self.assertEqual(one["text"], "one\ntwo\nthree\n")
        self.assertIn("+three", one["changes"])
        self.assertTrue(history.version("wisp", "plan.md", rows[2]["id"])["first"])

    def test_nothing_new_makes_no_version_and_line_ends_survive(self):
        self.doc("a\r\nb\r\n")
        for _ in range(3):
            history.observe("wisp", docs.snapshot("wisp"))
        [row] = history.versions("wisp", "plan.md")
        self.assertEqual(history.version("wisp", "plan.md", row["id"])["text"], "a\r\nb\r\n")

    def test_going_back_to_an_earlier_text_is_a_version_too(self):
        for text in ("a", "b", "a"):
            self.save(text)
        self.assertEqual(len(history.versions("wisp", "plan.md")), 3)

    def test_the_bound_drops_the_oldest_and_their_text(self):
        with mock.patch.object(history, "MAX_VERSIONS", 3):
            for i in range(6):
                self.save(f"text {i}")
        rows = history.versions("wisp", "plan.md")
        self.assertEqual([r["id"] for r in rows], [6, 5, 4])
        self.assertEqual(len(list((self.base / "sup/web/doc-history/wisp").glob("*/blobs/*"))), 3)
        with self.assertRaisesRegex(docs.Refused, "no longer kept"):
            history.version("wisp", "plan.md", 1)

    def test_history_that_cannot_be_written_never_fails_the_save(self):
        with mock.patch.object(history, "_write", side_effect=OSError("disk full")), mock.patch.object(core, "log"):
            self.save("kept anyway")
        self.assertEqual(self.text(), "kept anyway")

    def test_a_cycle_is_told_of_the_operators_edits_once(self):
        self.doc("draft\n")
        self.save("draft\nmine\n")
        self.save("draft\nmine again\n")                   # two saves in a row: one diff
        self.doc("draft\nmine again\nits own\n")
        history.observe("wisp", docs.snapshot("wisp"))
        history.deliver_cycle("wisp", self.root)
        [note] = (self.root / "inbox").glob("*-from-supervisor-documents.md")
        said = note.read_text()
        self.assertEqual(said.count("```diff"), 1)
        self.assertIn("+mine again", said)
        self.assertNotIn("its own", said)
        self.assertNotIn("+mine\n", said)
        history.deliver_cycle("wisp", self.root)
        self.assertEqual(len(list((self.root / "inbox").iterdir())), 1)

    def test_a_cycle_hears_of_an_edit_too_long_to_show_by_name(self):
        self.save("x" * 9000)
        history.deliver_cycle("wisp", self.root)
        [note] = (self.root / "inbox").iterdir()
        self.assertIn("notes/docs/plan.md", note.read_text())
        self.assertLess(len(note.read_text()), 1000)

    def test_edits_too_long_to_show_are_named_one_on_each_line(self):
        """A name may have a comma: in one line, two names and one cannot be told apart."""
        for rel in ("Costi, gennaio.md", "plan.md"):
            self.save("x" * 9000, rel)
        history.deliver_cycle("wisp", self.root)
        [note] = (self.root / "inbox").iterdir()
        self.assertEqual({line for line in note.read_text().splitlines() if "notes/docs/" in line},
                         {"notes/docs/Costi, gennaio.md", "notes/docs/plan.md"})

    def test_a_note_that_could_not_be_written_is_told_next_time(self):
        self.save("mine")
        with mock.patch.object(core, "safe_write_bytes", side_effect=OSError("full")), mock.patch.object(core, "log"):
            history.deliver_cycle("wisp", self.root)
        history.deliver_cycle("wisp", self.root)
        self.assertEqual(len(list((self.root / "inbox").iterdir())), 1)

    def test_a_deleted_document_keeps_its_versions_for_a_while(self):
        self.save("here")
        self.save("other", "other.md")
        docs.remove("wisp", "plan.md", docs.read("wisp", "plan.md")[1])
        history._prune("wisp")
        [row] = history.versions("wisp", "plan.md")
        self.assertEqual(history.version("wisp", "plan.md", row["id"])["text"], "here")
        with mock.patch.object(history, "GONE_DAYS", -1):
            history._prune("wisp")
        self.assertEqual(history.versions("wisp", "plan.md"), [])
        self.assertEqual(len(history.versions("wisp", "other.md")), 1)


FENCE = "```suggestion\n<<<<<<<\n{}\n=======\n{}\n>>>>>>>\n```"


class SuggestionsTest(Base):
    def answer(self, body, turn="web-x#1"):
        return comments.parse_answer("wisp", f'### comment on notes/docs/plan.md: "Alpha"\n{body}', [], None, turn)

    def post(self):
        return comments.threads("wisp", "plan.md")[0]["posts"][-1]

    def accept(self, *ns):
        items = [{"pid": self.post()["pid"], "n": n} for n in ns]
        new = comments.accepted_text("wisp", "plan.md", items, self.text())
        self.doc(new)
        comments.decide("wisp", "plan.md", items, "accepted")

    def test_an_answer_carries_suggestions_and_its_words_stay(self):
        self.doc("Alpha beta.\n\n- one\n- two\n")
        self.answer("Shorter.\n\n" + FENCE.format("Alpha beta.", "Alpha.") + "\n\nAnd:\n" + FENCE.format("- two", ""))
        post = self.post()
        self.assertEqual(post["text"], "Shorter.\n\n\nAnd:")
        self.assertEqual([s["new"] for s in post["suggestions"]], ["Alpha.", ""])
        self.assertEqual(comments.take_notices("wisp"), [])
        shown = comments.shown_suggestions(post, self.text())
        self.assertEqual([s["applies"] for s in shown], [True, True])
        self.assertEqual(shown[0]["diff"], (("=", "Alpha"), ("-", " beta"), ("=", ".")))
        self.accept(0)
        self.assertEqual(comments.threads("wisp")[0]["state"], "open")
        self.accept(1)
        self.assertEqual(self.text(), "Alpha.\n\n- one\n")       # a removed line takes its line break
        self.assertEqual(comments.threads("wisp")[0]["state"], "resolved")
        self.assertEqual(len(comments.take_notices("wisp")), 2)
        self.assertIn("Suggestion, accepted", comments.copy_text("wisp", "plan.md"))

    def test_an_answer_to_the_operators_comment_can_suggest(self):
        self.doc("Alpha beta.")
        tid = comments.add_thread("wisp", "p-" + "0" * 16, "plan.md", None, "sha", "Tighten")
        self.assertIn("```suggestion", comments.block("wisp", tid, "p-" + "0" * 16))
        comments.parse_answer("wisp", f"### {tid}\n" + FENCE.format("Alpha beta.", "Alpha."), [tid], None, "web-x#1")
        self.assertEqual(len(self.post()["suggestions"]), 1)

    def test_what_cannot_be_accepted_is_told_to_the_instance(self):
        self.doc("same same")
        self.answer(FENCE.format("gone", "x") + "\n" + FENCE.format("same", "x"))
        [said] = comments.take_notices("wisp")
        self.assertIn("not in the file word for word", said)
        self.assertIn("2 times", said)
        with self.assertRaisesRegex(comments.Refused, "has changed"):
            self.accept(0)

    def test_malformed_fences_are_told_never_dropped(self):
        for body, why in (("```suggestion\n<<<<<<<\na\n>>>>>>>\n```", "in this order"),
                          (FENCE.format("", "new"), "quote the line beside it"),
                          (FENCE.format("a", "a"), "is the same"),
                          ("```suggestion\nnote\n<<<<<<<\na\n=======\nb\n>>>>>>>\n```", "outside its marks"),
                          ("```suggestion\n<<<<<<<\na\n=======\nb", "not closed")):
            text, found, wrong = comments.take_suggestions("Before.\n" + body)
            self.assertEqual((found, text), ([], "Before.\n" + body))       # its words are never lost
            self.assertIn(why, wrong[0])

    def test_a_longer_fence_holds_code_and_an_example_is_not_a_suggestion(self):
        old, new = "```py\na\n```", "```py\nb\n```"
        _, [one], wrong = comments.take_suggestions(f"````suggestion\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n````")
        self.assertEqual((one["old"], one["new"], wrong), (old, new, []))
        text, found, wrong = comments.take_suggestions("````\n" + FENCE.format("a", "b") + "\n````")
        self.assertEqual((found, wrong), ([], []))
        self.assertIn("<<<<<<<", text)

    def test_several_are_accepted_together_or_not_at_all(self):
        self.doc("Alpha beta.")
        self.answer(FENCE.format("Alpha", "Omega") + "\n" + FENCE.format("Alpha beta", "Gone"))
        with self.assertRaises(comments.Refused):
            self.accept(0, 1)
        self.assertEqual((self.text(), [s["state"] for s in self.post()["suggestions"]]), ("Alpha beta.", ["open", "open"]))

    def test_one_that_only_fits_after_another_is_not_accepted_with_it(self):
        self.doc("A")
        self.answer(FENCE.format("A", "B") + "\n" + FENCE.format("B", "C"))
        with self.assertRaisesRegex(comments.Refused, "has changed"):
            self.accept(0, 1)

    def test_one_whose_save_went_through_is_not_put_in_twice(self):
        self.doc("A")
        self.answer(FENCE.format("A", "A extra"))
        item = [{"pid": self.post()["pid"], "n": 0}]
        once = comments.accepted_text("wisp", "plan.md", item, "A")
        self.assertEqual(comments.accepted_text("wisp", "plan.md", item, once), "A extra")

    def test_a_suggestion_belongs_to_the_thread_it_is_under(self):
        self.doc("Alpha")
        (self.root / "notes/docs/other.md").write_text("Alpha")
        tid = comments.add_thread("wisp", "p-" + "0" * 16, "other.md", None, "sha", "Look")
        comments.parse_answer("wisp", 'Seen.\n\n### comment on notes/docs/plan.md: "Alpha"\n'
                              + FENCE.format("Alpha", "Omega"), [tid], tid, "web-x#1")
        self.assertEqual(comments.threads("wisp", "other.md")[0]["posts"][-1]["text"], "Seen.")
        self.assertNotIn("suggestions", comments.threads("wisp", "other.md")[0]["posts"][-1])
        self.assertEqual(len(self.post()["suggestions"]), 1)
        with mock.patch("builtins.print") as out:                 # a thread with no words of its own
            self.assertEqual(docs.command("wisp", "comments", "plan.md", None, None), 0)
        self.assertIn("1 suggestion", out.call_args[0][0])

    def test_a_suggestion_is_drawn_by_the_cases_the_editor_and_the_apps_are_held_to(self):
        cases = json.loads((Path(__file__).parents[2] / "apps/shaft/Editor/cases/word-diff.json").read_text())
        self.assertGreater(len(cases), 30)
        for case in cases:
            with self.subTest(case["name"]):
                diff = comments.word_diff(case["old"], case["new"])
                self.assertEqual([list(part) for part in diff], case["shown"])
                self.assertEqual("".join(t for op, t in diff if op != "+"), case["old"])
                self.assertEqual("".join(t for op, t in diff if op != "-"), case["new"])

    def test_a_rewritten_sentence_is_one_suggestion_and_accepts_to_its_exact_text(self):
        old = "The bakery sells rye bread and oat cakes to the village."
        new = "The bakery now offers fresh loaves with seeds for every guest."
        self.doc(f"Alpha. {old} Omega.")
        self.answer(FENCE.format(old, new))
        post = self.post()
        self.assertEqual(len(post["suggestions"]), 1)
        self.assertEqual(comments.shown_suggestions(post, f"Alpha. {old} Omega.")[0]["diff"], (("-", old), ("+", new)))
        text = comments.accepted_text("wisp", "plan.md", [{"pid": post["pid"], "n": 0}], f"Alpha. {old} Omega.")
        self.assertEqual(text, f"Alpha. {new} Omega.")

    def test_bug_words_changed_in_a_row_were_drawn_in_turns_and_accept_to_the_exact_text(self):
        cases = json.loads((Path(__file__).parents[2] / "apps/shaft/Editor/cases/word-diff.json").read_text())
        case = next(c for c in cases if c["name"].startswith("three long sentences in Italian"))
        self.doc(case["old"])
        self.answer(FENCE.format(case["old"], case["new"]))
        post = self.post()
        self.assertEqual(len(post["suggestions"]), 1)
        diff = comments.shown_suggestions(post, case["old"])[0]["diff"]
        self.assertEqual([op for op, _ in diff], ["-", "+", "=", "-", "+", "=", "-", "+"])
        self.assertEqual(comments.accepted_text("wisp", "plan.md", [{"pid": post["pid"], "n": 0}], case["old"]), case["new"])

    def test_a_long_diff_is_quick(self):
        started = time.monotonic()
        diff = comments.word_diff("x " * 9000 + "end", "y " + "x y " * 4500 + "new")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual("".join(t for op, t in diff if op != "+"), "x " * 9000 + "end")

    def test_a_decided_one_is_not_decided_again(self):
        self.doc("Alpha")
        self.answer(FENCE.format("Alpha", "Omega"))
        item = [{"pid": self.post()["pid"], "n": 0}]
        comments.decide("wisp", "plan.md", item, "rejected")
        comments.decide("wisp", "plan.md", item, "rejected")     # a retry says nothing twice
        self.assertEqual(len(comments.take_notices("wisp")), 1)
        with self.assertRaisesRegex(comments.Refused, "already decided"):
            comments.decide("wisp", "plan.md", item, "accepted")
        with self.assertRaisesRegex(comments.Refused, "was rejected"):
            comments.accepted_text("wisp", "plan.md", item, "Alpha")
        with self.assertRaisesRegex(comments.Refused, "no such suggestion"):
            comments.decide("wisp", "other.md", item, "rejected")


if __name__ == "__main__":
    unittest.main()

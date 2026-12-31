"""What memory gives back for one message: short excerpts around its words, a place for the operator's own, nothing twice."""
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def setUpModule():
    # Another test of an instance may leave a stand-in for the package in sys.modules.
    global memory
    modules = patch.dict(sys.modules)
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    for name in list(sys.modules):
        if name == "shaft" or name.startswith("shaft."):
            del sys.modules[name]
    memory = importlib.import_module("shaft.memory")


class MessageRecallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "memory" / "episodes").mkdir(parents=True)
        (self.root / "notes").mkdir()
        patcher = patch.object(memory, "_semantic", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def said(self, *rows):
        (self.root / "memory/episodes/2026-01-02.jsonl").write_text("".join(json.dumps(
            {"kind": "talk", "ts": f"2026-01-02T10:{n:02}:00", "role": role, "content": text}, ensure_ascii=False) + "\n"
            for n, (role, text) in enumerate(rows)))

    def lines(self, query, shown=""):
        return [line for line in memory.recall(self.root, query, shown=shown).splitlines() if line.startswith("- [")]

    def test_the_end_of_a_long_message_is_found_and_shown(self):
        """Only its first 1,800 characters were indexed, and only the first 400 of a passage were shown."""
        self.said(("user", "Orchard talk. " * 400 + "The kiln fires at cone six."))
        line, = self.lines("When does the kiln fire?")
        self.assertIn("cone six", line)
        self.assertLess(len(line), 520)

    def test_every_piece_of_what_a_page_wrote_says_so(self):
        """Only the first piece held the line that says it: the others read as the operator's own words."""
        said = (memory.PAGE_WROTE + "notes/artifacts/kettles/, read the message it proposed and sent it to you.]\n"
                + "\n".join(["> Orchard talk. " * 5] * 60 + ["> The kiln fires at cone six."]))
        self.said(("user", said), ("user", "The kiln is mine."))
        labels = [label for label, _ in memory.corpus(self.root) if label.startswith("conversation")]
        self.assertGreater(len(labels), 3)
        self.assertEqual([("a page of mine" in label) for label in labels], [True] * (len(labels) - 1) + [False])

    def test_pieces_lose_nothing_and_a_short_message_is_one(self):
        self.assertEqual(memory._pieces("short\n\nmessage"), ["short\n\nmessage"])
        for text in ("word " * 3000, "x" * 5000, "First.\n\n" + "a b " * 900 + "\n\nLast."):
            pieces = memory._pieces(text)
            self.assertTrue(all(0 < len(p) <= memory.HIT_CHARS for p in pieces))
            self.assertEqual("".join("".join(pieces).split()), "".join(text.split()))

    def test_what_the_operator_said_has_a_place(self):
        hits = [memory.Hit(f"notes/{n}.md", f"kiln note {n}", 40 - n) for n in range(20)]
        hits += [memory.Hit("conversation 2026-01-02T10:00:00 (the operator)", "my kiln is blue", 5),
                 memory.Hit("fact, src operator, 3 days old", "the kiln is his", 4),
                 memory.Hit("conversation 2026-01-02T10:00:00 (a guest)", "I like the kiln", 3)]
        with patch.object(memory, "search", return_value=hits):
            lines = self.lines("kiln")
        self.assertEqual(len(lines), 10)
        self.assertEqual([line.split("]")[0] for line in lines[-2:]],
                         ["- [conversation 2026-01-02T10:00:00 (the operator)", "- [fact, src operator, 3 days old"])
        self.assertIn("notes/7.md", lines[7])   # the best eight of the others, in their order

    def test_copies_and_backups_come_back_once_and_what_i_see_not_at_all(self):
        for name in ("a.md", "copy.md", "old-Backup-1/a.md", "backup-plan.md"):
            path = self.root / "notes" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("The kiln fires twice." if name != "backup-plan.md" else "Kiln backup plan")
        found = [hit.source for hit in memory.search(self.root, "kiln", 10)]
        self.assertEqual(len(found), 2)
        self.assertIn("notes/backup-plan.md", found)
        self.assertFalse(any("Backup-1" in s for s, _ in memory.corpus(self.root)))
        self.assertEqual(len(self.lines("kiln")), 2)
        self.assertEqual(len(self.lines("kiln", shown="I read: The kiln fires twice.")), 1)

    def test_the_excerpt_holds_the_word_wherever_it_is(self):
        """The first version looked only between spaces of the first 1,800 characters."""
        for text in ("See https://example.com/" + "a" * 700 + " the kiln fires.", "intro " * 400 + "the kiln fires.",
                     "The kiln fires. " + "intro " * 400, "b" * 600 + "\nkiln"):
            with self.subTest(text=text[:20]):
                shown = memory._excerpt(text, {"kiln"})
                self.assertIn("kiln", shown)
                self.assertLessEqual(len(shown), 402)
        (self.root / "notes/kiln.md").write_text("intro " * 400 + "the kiln fires at cone six")
        self.assertIn("cone six", self.lines("kiln")[0])

    def test_a_copy_of_what_the_operator_said_stays_his(self):
        self.said(("user", "The kiln fires at cone six."), ("assistant", "The kiln fires at cone six."))
        line, = self.lines("kiln")
        self.assertIn("(the operator)", line)

    def test_many_copies_leave_room_for_other_texts(self):
        for i in range(60):
            (self.root / f"notes/copy{i}.md").write_text("The kiln fires at cone six.")
        (self.root / "notes/other.md").write_text("Parts for the kiln come from another town, by train, every second week.")
        self.assertEqual(len(self.lines("kiln")), 2)

    def test_two_texts_with_the_same_beginning_are_two(self):
        for name in ("a", "b"):
            (self.root / f"notes/{name}.md").write_text("The kiln " + "log " * 40 + name * 9)
        self.assertEqual(len(self.lines("kiln")), 2)

    def test_a_message_with_an_unusual_line_separator_is_found(self):
        """splitlines cut the record at U+2028, and both halves were skipped as broken lines."""
        self.said(("user", "First line\u2028the kiln fires at cone six\x85and stays hot."), ("assistant", "Noted."))
        self.assertIn("cone six", self.lines("kiln")[0])

    def test_words_added_to_a_file_rank_as_if_it_were_read_whole(self):
        docs = [("a", "kiln kiln glaze"), ("b", "glaze"), ("c", "kiln clay"), ("d", "clay clay clay kiln")]
        grown = memory._more_words(memory._word_index(docs[:2]), docs[2:], 2)
        self.assertEqual(grown, memory._word_index(docs))
        self.assertEqual(memory._posted(grown[1]["kiln"]), [(0, 2), (2, 1), (3, 1)])

    def test_a_cache_from_before_is_made_again(self):
        self.said(("user", "Orchard talk. " * 400 + "The kiln fires at cone six."))
        memory.corpus(self.root)
        shard, = [p for p in (self.root / memory.CORPUS_CACHE).glob("*.json") if "Orchard" in p.read_text()]
        saved = json.loads(shard.read_text())
        del saved["format"]
        shard.write_text(json.dumps({**saved, "docs": saved["docs"][:1], "words": memory._word_index(saved["docs"][:1])}))
        memory._files.clear()
        memory._snapshot = ()
        self.assertGreater(len(memory.corpus(self.root)), 1)

    def test_meaning_weighs_double_for_a_message_only(self):
        docs = [("words", "kiln"), ("both", "kiln oven"), ("meaning", "furnace")]
        with patch.object(memory, "corpus", return_value=docs), \
                patch.object(memory, "_rankings", return_value=([0], [2])):
            self.assertEqual(memory.search(self.root, "kiln", 1)[0].source, "words")
            self.assertIn("[meaning]", self.lines("kiln")[0])


if __name__ == "__main__":
    unittest.main()

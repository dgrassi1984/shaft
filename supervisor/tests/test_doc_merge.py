import unittest

from supervisor.docs import merge3


class DocMergeTest(unittest.TestCase):
    def test_non_overlapping_line_edits(self):
        self.assertEqual(merge3("one\ntwo\nthree\n", "ONE\ntwo\nthree\n", "one\nTWO\nthree\n"),
                         ("ONE\nTWO\nthree\n", []))

    def test_instance_inserts_a_paragraph(self):
        base = "First.\n\nLast.\n"
        self.assertEqual(merge3(base, "Intro.\n\n" + base, "First.\n\nNew end.\n"),
                         ("Intro.\n\nFirst.\n\nNew end.\n", []))

    def test_different_words_on_the_same_line(self):
        self.assertEqual(merge3("red one cat\n", "blue one cat\n", "red one dog\n"),
                         ("blue one dog\n", []))

    def test_conflict_drops_only_the_conflicting_word(self):
        self.assertEqual(merge3("red one cat\n", "blue two cat\n", "green one dog\n"),
                         ("green two dog\n", ["blue"]))

    def test_insertions_touching_either_end_of_a_change_join_the_conflict(self):
        self.assertEqual(merge3("cat\n", "new cat\n", "dog\n"), ("dog\n", ["new cat"]))
        self.assertEqual(merge3("cat\n", "cat!\n", "dog\n"), ("dog\n", ["cat!"]))

    def test_identical_edits(self):
        self.assertEqual(merge3("one\ntwo", "one\nnew", "one\nnew"), ("one\nnew", []))

    def test_deletion_versus_edit(self):
        self.assertEqual(merge3("old\n", "new\n", ""), ("", ["new\n"]))
        self.assertEqual(merge3("old\n", "", "new\n"), ("new\n", [""]))

    def test_empty_base(self):
        self.assertEqual(merge3("", "their text", "my text"), ("my text", ["their text"]))
        self.assertEqual(merge3("", "", "my text"), ("my text", []))

    def test_trailing_newline(self):
        self.assertEqual(merge3("one\n", "ONE\n", "one"), ("ONE", []))
        self.assertEqual(merge3("one", "one", "one\n"), ("one\n", []))
        self.assertEqual(merge3("one\n", "one", "one\n"), ("one", []))

    def test_concurrent_new_notes_are_kept_after_existing_definitions(self):
        base = "First[^0].\n\n[^0]: Old.\n\nLast.\n"
        theirs = base.replace("First", "First[^a]") + "\n[^a]: Theirs.\n"
        mine = base.replace("Last", "Last[^b]") + "\n[^b]: Mine.\n"
        self.assertEqual(merge3(base, theirs, mine),
                         ("First[^a][^0].\n\n[^0]: Old.\n\n[^a]: Theirs.\n\n[^b]: Mine.\n\nLast[^b].\n", []))

    def test_concurrent_label_collision_renames_only_mines_live_references(self):
        ticks = chr(96) * 3
        base = f"First[^1].\n\nLast: {chr(96)}[^Same]{chr(96)} and \\[^Same].\n\n{ticks}\n[^Same]\n{ticks}\n"
        theirs = base.replace("First", "First[^same]") + "\n[^same]: Theirs.\n"
        mine = base.replace("Last:", "Last[^Same]:") + "\n[^Same]: Mine[^same].\n"
        self.assertEqual(merge3(base, theirs, mine),
                         (base.replace("First", "First[^same]").replace("Last:", "Last[^2]:") +
                          "\n[^same]: Theirs.\n\n[^2]: Mine[^2].\n", []))

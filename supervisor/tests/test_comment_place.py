"""A comment stays at its place when the words it was made on are rewritten, moved or removed (comment_place)."""
from __future__ import annotations

import re
import threading
import time
from unittest import mock

from supervisor import app_api, comment_place as place, doc_comments as comments, doc_history as history, docs
from supervisor.tests.test_doc_history import Base

INTRO = "# Orchard notes\n\nThe trees were planted in rows along the north wall last spring.\n\n"
WATER = "Water the young trees twice a week. Check the soil before each round. Never water at noon."
TAIL = "\n\nThe harvest starts in September and lasts for about three weeks.\n"
DOC = INTRO + WATER + TAIL


def anchor(text, exact, nth=0):
    rendered = place.page(text).text
    at = -1
    for _ in range(nth + 1):
        at = rendered.index(exact, at + 1)
    return {"exact": exact, "prefix": rendered[max(0, at - 32):at],
            "suffix": rendered[at + len(exact):at + len(exact) + 32], "start": at}


def follow(exact, *versions, nth=0):
    """The place shown in the last version, None when it is not known."""
    pages = [place.page(v) for v in versions]
    a = anchor(versions[0], exact, nth)
    at = place.follow(place.find(pages[0], a), pages, a)
    return at and place.shown(pages[-1], at)


class FollowTest(Base):
    def test_a_rewritten_sentence_is_found_by_what_stayed_around_it(self):
        got = follow("Check the soil before each round.", DOC,
                     DOC.replace("Check the soil before each round.", "Feel the earth with a finger first."))
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "Feel the earth with a finger first."))

    def test_a_paragraph_rewritten_whole(self):
        got = follow(WATER, DOC, DOC.replace(WATER, "Irrigation follows the weather station."))
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "Irrigation follows the weather station."))
        # Two paragraphs for one: the second can be new text that has nothing to do with it
        got = follow(WATER, DOC, DOC.replace(WATER, "Irrigation follows the weather station.\n\nSee the table."))
        self.assertEqual((got["how"], got["exact"]), ("near", "Irrigation follows the weather station."))

    def test_removed_leaves_the_point_between_its_neighbours(self):
        got = follow("Check the soil before each round.", DOC, DOC.replace("Check the soil before each round. ", ""))
        self.assertEqual(got["how"], "removed")
        self.assertEqual((got["before"], got["after"]), ("Water the young trees twice a week.", "Never water at noon."))
        self.assertIn("Never water at noon.", got["exact"])

    def test_moved_whole_is_still_the_same_passage(self):
        got = follow(WATER, DOC, INTRO + TAIL.strip() + "\n\nSomething new.\n\n" + WATER + "\n")
        self.assertEqual((got["how"], got["exact"]), ("near", WATER))      # what was around it says no more whose it is

    def test_moved_and_edited_is_only_near(self):
        edited = WATER.replace("twice", "three times").replace("noon", "midday")
        got = follow(WATER, DOC, INTRO + TAIL.strip() + "\n\n" + edited + "\n")
        self.assertEqual((got["how"], got["exact"]), ("near", edited))

    def test_a_removed_word_never_jumps_to_an_equal_one(self):
        """The bug behind a comment shown with certainty on the wrong passage: "water" is still elsewhere."""
        text = "Bring the ladder.\n\nLift the ladder with two people.\n\nStore everything dry.\n"
        got = follow("the ladder", text, text.replace("Lift the ladder with", "Work with"), nth=1)
        self.assertNotEqual(got["how"], "same")
        self.assertIn("Work", got["prefix"] + got["exact"])
        kept = follow("the ladder", text, "One line more.\n\n" + text, nth=1)
        self.assertEqual((kept["how"], kept["prefix"][-5:]), ("same", "Lift "))

    def test_a_passage_rewritten_with_its_surroundings_is_only_near(self):
        got = follow("Check the soil before each round.", DOC,
                     DOC.replace(WATER, "Irrigation follows the weather station and nothing else."))
        self.assertEqual(got["how"], "near")

    def test_nothing_left_of_the_document_is_not_a_place(self):
        self.assertIsNone(follow(WATER, DOC, "Entirely other words about a different subject.\n"))

    def test_its_words_in_a_document_written_anew_are_only_near(self):
        got = follow("the soil", DOC, "Entirely other words, once about the soil.\n")
        self.assertEqual((got["how"], got["exact"]), ("near", "the soil"))

    def test_rewritten_again_and_again_then_restored(self):
        one = DOC.replace("Check the soil before each round.", "Feel the earth first.")
        two = one.replace("Feel the earth first.", "Use the probe in bed four.")
        self.assertEqual(follow("Check the soil before each round.", DOC, one, two)["exact"],
                         "Use the probe in bed four.")
        self.assertEqual(follow("Check the soil before each round.", DOC, one, two, DOC)["how"], "same")

    def test_written_where_a_passage_was_removed_is_only_near(self):
        gone = DOC.replace("Check the soil before each round. ", "")
        new = DOC.replace("Check the soil before each round.", "Feel the earth with a finger first.")
        got = follow("Check the soil before each round.", DOC, gone, new)
        self.assertEqual((got["how"], got["exact"]), ("near", "Feel the earth with a finger first."))

    def test_lists_tables_and_offsets_in_utf16(self):
        text = "Intro 🌳 line stays.\n\n- prune the pears\n- mulch the beds\n\n| Bed | Crop |\n|---|---|\n| 1 | leeks |\n| 2 | beans |\n"
        got = follow("mulch the beds", text, text.replace("mulch the beds", "cover the soil with straw"))
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "cover the soil with straw"))
        self.assertEqual(got["start"], len("\nIntro 🌳 line stays.\nprune the pears\n") + 1)
        got = follow("beans", text, text.replace("beans", "peas"))
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "peas"))

    def test_the_other_copy_of_a_long_passage_is_never_taken_for_it(self):
        """Bug found in review: once the commented copy was gone the other one, now the only one, was called the same."""
        line = "The north wall keeps the young pears warm through May."
        text = f"Intro paragraph stays put.\n\n{line}\n\nMiddle paragraph stays here always.\n\n{line}\n\nThe end stays put.\n"
        head, tail = text[:text.rindex(line)], text[text.rindex(line) + len(line):]
        got = follow(line, text, head + tail.lstrip(), nth=1)
        self.assertEqual((got["how"], got["before"]), ("removed", "Middle paragraph stays here always."))
        got = follow(line, text, head + tail.lstrip(), "New first line.\n\n" + head + tail.lstrip(), nth=1)
        self.assertEqual(got["how"], "removed")
        got = follow(line, text, head + "Another sentence about irrigation." + tail, nth=1)
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "Another sentence about irrigation."))
        titled = "---\ntitle: The soil is dry today\n---\n\nThe soil is dry today in the north bed.\n\nThe end stays put.\n"
        got = follow("The soil is dry today", titled, titled.replace("The soil is dry today in", "The ground is soaked in"))
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "The ground is soaked"))     # front matter is not shown

    def test_an_approximate_place_stays_so_after_an_unrelated_edit(self):
        """Its words found again by chance are only near, and the next edit must not make them the same."""
        anew = "Entirely other words about a different subject."
        again = "Entirely new page.\n\n" + WATER + "\n"
        a, pages = anchor(DOC, WATER), [place.page(v) for v in (DOC, anew, again, again + "\nMore.\n")]
        for first, how in ((place.Span("near", *place.find(pages[2], a)[1:]), "near"), (place.find(pages[2], a), "same")):
            self.assertEqual(place.follow(first, pages[2:], a).how, how)

    def test_marks_changed_for_other_marks_are_not_removed(self):
        text = "Water 🌳 the trees twice weekly now."
        got = follow("🌳", text, text.replace("🌳", "🌲"))
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "🌲"))

    def test_a_short_item_or_row_put_elsewhere_is_followed(self):
        """Bug found in review: too short to be known by its words, it was called removed while it was still there."""
        got = follow("green pear", "- red apple\n- green pear\n- blue plum\n", "- green pear\n- red apple\n- blue plum\n")
        self.assertEqual((got["how"], got["exact"], got["start"]), ("near", "green pear", 1))
        table = "| Bed | Crop |\n|---|---|\n| 1 | leeks |\n| 2 | beans |\n| 3 | peas |\n"
        got = follow("beans", table, "| Bed | Crop |\n|---|---|\n| 2 | beans |\n| 1 | leeks |\n| 3 | peas |\n")
        self.assertEqual((got["how"], got["exact"]), ("same", "beans"))
        got = follow("pear", "- apple\n- pear\n- plum\n", "- pear\n- apple\n- plum\n")
        self.assertNotEqual(got["how"], "removed")
        self.assertEqual(follow("green pear", "- red apple\n- green pear\n- blue plum\n", "- red apple\n- blue plum\n")["how"],
                         "removed")

    def test_a_part_of_a_word_is_not_taken_for_the_word(self):
        """Bug found in review: with nothing edited, "car" inside "carpet" went to the only whole "car"."""
        text = "The carpet is red. The car is blue.\n"
        p = place.page(text)
        inside, alone = place.find(p, anchor(text, "car")), place.find(p, anchor(text, "car", 1))
        self.assertEqual((inside.how, place.shown(p, inside)["exact"], place.shown(p, inside)["start"]), ("same", "carpet", 5))
        self.assertEqual((alone.how, place.shown(p, alone)["start"]), ("same", text.index("car is") + 1))
        got = follow("car", text, "Before.\n\n" + text)
        self.assertEqual((got["how"], got["exact"]), ("same", "carpet"))

    def test_one_of_two_equal_paragraphs_deleted_is_never_the_other_with_certainty(self):
        """Bug found in review: the one left was paired with the deleted one, all around it being reworded too."""
        text = "# North\n\nApproved\n\n# South\n\nApproved\n\n# End\n"
        new = "# North\n\n# Southern wing\n\nApproved\n\n# Closing\n"
        self.assertEqual(follow("Approved", text, new)["how"], "near")
        self.assertEqual(follow("Approved", text, text + "\nMore.\n")["how"], "same")
        self.assertEqual(follow("Approved", text, text + "\nMore.\n", nth=1)["start"], text.replace("# ", "").replace("\n\n", "\n").rindex("Approved") + 1)

    def test_the_old_words_written_elsewhere_do_not_take_a_rewritten_place(self):
        """Bug found in review."""
        old, new = "Check the soil before each round.", "Feel the earth with a finger first."
        edited = DOC.replace(old, new)
        got = follow(old, DOC, edited, edited + "\nFrom the old guide: Check the soil before each round. No longer.\n")
        self.assertEqual((got["how"], got["exact"]), ("rewritten", new))
        self.assertEqual(follow(old, DOC, edited, DOC)["how"], "same")
        self.assertEqual(follow("soil", DOC, DOC.replace("soil", "earth"), DOC)["how"], "same")

    def test_an_emptied_document_has_no_place(self):
        """Bug found in review: an IndexError at every read."""
        gone = DOC.replace("Check the soil before each round. ", "")
        self.assertIsNone(follow("Check the soil before each round.", DOC, gone, ""))
        self.assertIsNone(follow("Check the soil before each round.", DOC, gone, "\n\n"))
        self.assertEqual(follow("Check the soil before each round.", DOC, gone, "", DOC)["how"], "near")

    def test_text_that_repeats_itself_does_not_hold_a_save_up(self):
        """Bug found in review: 48 s and 16 s with the document locked. The ceilings are wide, for a busy machine."""
        started = time.monotonic()
        text = "Gardens, bridges and rivers cross the valley again.\n\n" * 4500
        p = place.page(text)
        self.assertIsNotNone(place.find(p, {**anchor(text, "v"), "prefix": "", "suffix": ""}))
        words = " ".join(["one two one three"] * 4000)
        swapped = " ".join(["two one three one"] * 4000)
        for a, b in ((words, swapped), (words, "Zero. " + words + " End."), ("- same\n" * 5000 + "- z\n", "- z\n" + "- same\n" * 4900)):
            old, new = place.page(a), place.page(b)
            place.step(old, new, place.compare(old, new), place.Span("same", 5, 9))
        many = "a " * 60000
        whole = "a " * 999 + "a"
        self.assertEqual(place.find(place.page(many), {"exact": whole, "prefix": "", "suffix": "", "start": 0}).how, "near")
        for a, b, exact in (("b " + many, "c " + many, whole), ("a " * 20000, "b\n\n" * 1500, "a"),
                            ("a," * 499, "b," * 499, "a"),
                            ("- old " + " ".join(map(str, range(500))) + "\n", "- new " + " ".join(map(str, range(500))) + "\n", "old"),
                            ("".join(f"{i} a " for i in range(6000)), "".join(f"{i} b " for i in range(6000)), "0")):
            many = 63 if a.startswith("- old") else 1
            follow(exact, a * many, b * many)
        self.assertLess(time.monotonic() - started, 15)

    def test_never_certain_among_equal_ones(self):
        """Bugs found in review: the one left of two, the one that took a swapped one's place, the paragraph added."""
        for before, after, how in (
                ("- a\n- x\n- x\n", "- a\n- x\n", "near"), ("a\n\nx\n\nx\n", "a\n\nx\n", "near"),
                ("- x\n- a\n- b\n- y\n", "- y\n- a\n- b\n- x\n", "near"),
                ("a x b c y d", "a y b c x d", "near"), ("a x", "a y\n\nz", "rewritten"), ("a x", "a y", "rewritten"),
                ("- a\n- x\n- x\n", "- new\n- a\n- x\n- x\n", "same")):
            with self.subTest(before=before, after=after):
                got = follow("x", before, after)
                self.assertEqual(got["how"], how)
        self.assertEqual(follow("x", "a x", "a y\n\nz")["exact"], "y")
        self.assertEqual(follow("x", "- x\n- a\n- b\n- y\n", "- y\n- a\n- b\n- x\n")["exact"], "x")

    def test_a_named_thing_keeps_its_comment(self):
        """Bugs found in review: what was said of one was given to another, moved, edited or put beside it."""
        for exact, nth, before, after, wrong in (
                ("x", 1, "- A x\n- B x\n- C y\n", "- B x\n- A x\n- C x\n", ("A", "C")),
                ("x", 1, "A x B x", "B x A x", ("A",)),
                ("open", 1, "North is open, South is open.", "South is open, North is open.", ("North",)),
                ("open", 0, "North 5 open, South 7 open.", "North 7 open, South 5 open.", ("South 5",)),
                ("x", 0, "A x, B y, C x", "B y, C z, A x", ("B", "C")),
                ("x", 0, "A x", "B x\n\nA y", ("B",))):
            with self.subTest(before=before, after=after):
                got = follow(exact, before, after, nth=nth)
                if got["how"] != "near":
                    self.assertEqual(got["how"], "same")
                    self.assertFalse(got["prefix"].rstrip().removesuffix(" is").endswith(wrong), got)
        got = follow("x", "- A x\n- B y\n", "- B y\n- A z\n")
        self.assertEqual((got["how"], got["exact"]), ("rewritten", "z"))
        self.assertEqual(follow("x", "A x", "A y", "B y\n\nA z")["how"], "near")
        self.assertNotEqual(follow("yes", "Paid yes", "Paid ✓")["how"], "removed")
        self.assertEqual(follow("open", "North is open.\n\nSouth is shut.\n", "South is shut.\n\nNorth is open.\n")["how"], "same")

    def test_what_was_added_beside_a_passage_is_not_what_it_became(self):
        """Bugs found in review: an item put beside a changed one took its comment, a sentence added was a part of the
        new text, and a sentence moved into another paragraph was removed."""
        for exact, before, after in (
                ("x", "A: x. B: y.", "A: z. C: x. B: y."),
                ("open", "Oslo is open. Rome is closed.", "Oslo is closed. Lima is open. Rome is closed."),
                ("x", "A: x.", "A: y. B: z."),
                ("closed", "Oslo: open. Rome: closed.", "Oslo: open. Rome: ready. Lima: pending."),
                ("Move all crates by Monday.", "Move all crates by Monday.\n\nUpdate:\n", "Update: Move all crates by Tuesday.\n"),
                ("Bring spare tools to Rome by Monday.",
                 "Bring spare tools to Rome by Monday.\n\nBring spare tools to Oslo by Monday.\n",
                 "Bring spare tools to Oslo by Monday. Bring spare tools to Rome by Friday.\n")):
            with self.subTest(before=before, after=after):
                got = follow(exact, before, after)
                self.assertIn(got and got["how"], (None, "near"))
        self.assertEqual(follow("closed", "Oslo: open. Rome: closed.", "Oslo: open. Rome: ready.")["exact"], "ready")
        got = follow("x", "A x\n\nNext one.\n", "A x\n\nChanged one.\n")
        self.assertEqual(got["how"], "same")

    def test_columns_sections_and_deadlines(self):
        """Bugs found in review: a new column's value was a part of the new cost, a value written under another heading
        took the comment, and a sentence moved with another deadline was removed."""
        table = "| City | Cost |\n|---|---|\n| Oslo | 10 |\n"
        wide = "| City | Cost | Tax |\n|---|---|---|\n| Oslo | 12 | 2 |\n"
        rent = "The rent for one day here is 10"
        for exact, before, after in (
                ("10", table, wide),
                ("10", "# Oslo\n\nCost 10\n\n# Rome\n\nCost 20\n", "# Oslo\n\nCost 12\n\n# Rome\n\nCost 10\n"),
                (rent, f"# Oslo\n\n{rent}\n\n# Rome\n\n{rent}0\n", f"# Oslo\n\n{rent}2\n\n# Rome\n\n{rent}\n"),
                ("Ship by Monday.", "Pack. Ship by Monday.\n\nShip by rail.\n", "Pack.\n\nShip by Tuesday. Ship by rail.\n")):
            with self.subTest(before=before, after=after):
                got = follow(exact, before, after)
                self.assertIn(got and got["how"], (None, "near"))
        self.assertEqual(follow("10", table, table.replace("10", "12"))["how"], "rewritten")

    def test_cells_wrapped_lines_and_two_changes_at_once(self):
        """Bugs found in review: a word put on the next line was removed, a cell filled in was the one emptied, columns
        changed places under a comment, and a rate followed its words to another town."""
        head = "|City|Rent|Tax|\n|---|---|---|\n"
        for exact, before, after in (
                ("Monday.", "Ship Monday.\n", "Ship\n\nTuesday.\n"),
                ("10", head + "|Oslo|10||\n", head + "|Oslo||2|\n"),
                ("10", head + "|Oslo|10|10|\n|Rome|20|3|\n", "|City|Tax|Rent|\n|---|---|---|\n|Oslo|10|10|\n|Rome|3|20|\n"),
                ("The rent is now 10", "Oslo: The rent is now 10\n\nRome: The rent is now 8\n",
                 "Oslo — The rent is now 12\n\nRome — The rent is now 10\n")):
            with self.subTest(before=before, after=after):
                got = follow(exact, before, after)
                self.assertIn(got and got["how"], (None, "near"))
        rows = head + "|Oslo|10|1|\n|Rome|20|3|\n"
        self.assertEqual(follow("10", rows, rows.replace("|Oslo", "|Bari|5|5|\n|Oslo"))["how"], "same")
        self.assertEqual(follow("10", rows, rows.replace("10", "12"))["how"], "rewritten")

    def test_a_second_table_has_its_own_header(self):
        """Bug found in review: it was under the header of the table before it, so its own could change."""
        first, row = "|Crop|Beds|\n|---|---|\n|leeks|3|\n\n", "|---|---|\n|Oslo|10|\n"
        got = follow("10", first + "|City|Rent|\n" + row, first + "|City|Tax|\n" + row)
        self.assertEqual(got["how"], "near")
        self.assertEqual(follow("10", first + "|City|Rent|\n" + row, first.replace("3", "4") + "|City|Rent|\n" + row)["how"], "same")
        self.assertEqual(follow("10", first + "| | |\n" + row, first + "|Crop|Beds|\n" + row)["how"], "near")     # none

    def test_words_that_come_back_are_approximate(self):
        """Bug found in review: they were certain wherever they came back, under another heading or in another row."""
        words = "Pay the rent before the fifth day."
        doc = "# Oslo\n\nOne line here.\n\n{}# Rome\n\nOther line there.\n\n{}"
        full, gone, other = doc.format(words + "\n\n", ""), doc.format("", ""), doc.format("", words + "\n")
        self.assertEqual(follow(words, full, gone)["how"], "removed")
        self.assertEqual(follow(words, full, gone, other)["how"], "near")
        rows = "|City|Note|\n|---|---|\n|Oslo|{0} {2}{1}|\n|Rome|{0} {3}{1}|\n"
        rows = [rows.format("a" * 32, "b" * 32, *cells) for cells in ((words + " ", ""), ("", ""), ("", words + " "))]
        self.assertEqual(follow(words, *rows[:2])["how"], "removed")
        self.assertEqual(follow(words, *rows)["how"], "near")
        text = f"# Oslo\n\nOne line here. {words} And one more.\n\n# Rome\n\nOther line there.\n"
        gone = text.replace(words + " ", "")
        self.assertEqual(follow(words, text, gone)["how"], "removed")
        back = follow(words, text, gone, text + "\nMore.\n")
        self.assertEqual((back["how"], back["exact"]), ("near", words))

    def test_away_from_its_own_version_a_part_of_a_word_is_nothing(self):
        """Bug found in review: "x" became "tax" with certainty."""
        a = anchor("a x", "x")
        self.assertIsNone(place.find(place.page("tax"), a, own=False))
        self.assertEqual(place.find(place.page("so x"), a, own=False).how, "near")
        self.assertEqual(place.find(place.page("b. a x"), a, own=False).how, "same")

    def test_one_save_at_a_time_is_the_same_as_all(self):
        """Bugs found in review: a comparison made only at the end of each walk made the two differ."""
        for versions in (["x", "", "x a", "b a"], ["x a", "a", "b a", "b"], ["x a", "a", "b a", "x a", "x b"]):
            with self.subTest(versions=versions):
                pages, a = [place.page(v) for v in versions], anchor(versions[0], "x")
                at = place.find(pages[0], a)
                every = place.follow(at, pages, a)
                for pair in zip(pages, pages[1:]):
                    at = place.follow(at, list(pair), a)
                self.assertEqual(at, every)
                self.assertNotIn(at and at.how, ("rewritten",))


class StoredTest(Base):
    EXACT = "Check the soil before each round."
    NEW = "Feel the earth with a finger first."

    def save(self, text):
        docs.write("wisp", "plan.md", text, docs.read("wisp", "plan.md")[1])

    def comment(self, text=DOC, exact=EXACT, n=1):
        self.doc(text)
        history.observe("wisp", docs.snapshot("wisp"))
        return comments.add_thread("wisp", f"p-{n:016x}", "plan.md", anchor(text, exact),
                                   docs.read("wisp", "plan.md")[1], "Clearer?")

    def shown(self):
        sha = docs.read("wisp", "plan.md")[1]
        return comments.shown_threads("wisp", "plan.md", sha)[0]

    def test_an_edit_by_the_instance_keeps_the_place_for_every_client(self):
        self.comment()
        self.doc(DOC.replace(self.EXACT, self.NEW))
        thread = self.shown()
        self.assertEqual((thread["place"]["how"], thread["place"]["exact"]), ("rewritten", self.NEW))
        self.assertEqual(set(thread["place"]), {"how", "exact", "prefix", "suffix", "start"})
        self.assertEqual(thread["anchor"]["exact"], self.EXACT)
        sha = docs.read("wisp", "plan.md")[1]
        self.assertEqual(app_api._thread(comments.threads("wisp", "plan.md")[0], sha)["place"], thread["place"])
        self.assertNotIn("place", app_api._thread(comments.threads("wisp", "plan.md")[0], "another version"))

    def test_a_comment_made_before_places_were_kept(self):
        self.comment()
        with mock.patch.object(comments, "follow"):        # the release before this one
            self.save(DOC.replace(self.EXACT, self.NEW))
            self.save(DOC.replace(self.EXACT, self.NEW) + "\nMore.\n")
        self.assertNotIn("place", comments.threads("wisp", "plan.md")[0])
        self.assertEqual(self.shown()["place"]["exact"], self.NEW)

    def test_its_version_no_longer_kept(self):
        self.comment()
        with mock.patch.object(comments, "follow"), mock.patch.object(history, "MAX_VERSIONS", 1):
            self.save(DOC + "\nMore.\n")
            self.save(DOC.replace(self.EXACT, self.NEW) + "\nMore.\n")
        self.assertEqual(self.shown()["place"]["exact"], self.NEW)
        with mock.patch.object(comments, "follow"), mock.patch.object(history, "MAX_VERSIONS", 1):
            self.comment(exact="Never water at noon.", n=2)
            self.save(DOC.replace("Never water at noon.", "Mornings only."))
            history.trim("wisp", "plan.md", history.rows("wisp", "plan.md")[-1]["id"])
        # In no version kept: the clients search for the words themselves, as before
        self.assertNotIn("place", comments.shown_threads("wisp", "plan.md", docs.read("wisp", "plan.md")[1])[1])

    def test_a_document_written_anew_has_no_place(self):
        tid = self.comment()
        self.save("Entirely other words about a different subject.\n")
        self.assertIsNone(self.shown()["place"])
        self.assertIn("do not tell where it was", comments.block("wisp", tid, "p-" + "1".zfill(16)))
        self.save(DOC)
        self.assertNotIn("place", self.shown())      # as it was: the comment's own search knows best

    def test_places_outlive_the_versions_that_made_them(self):
        self.comment()
        with mock.patch.object(history, "MAX_VERSIONS", 2):
            for n in range(5):
                self.save(DOC.replace(self.EXACT, self.NEW) + f"\nLine {n}.\n")
        self.assertEqual(self.shown()["place"]["exact"], self.NEW)

    def test_the_instance_is_told_the_place(self):
        tid = self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        copy = (self.root / "notes/comments/plan.md").read_text()
        self.assertIn(f'In its place there is now "{self.NEW}"', copy)
        block = comments.block("wisp", tid, "p-" + "1".zfill(16))
        self.assertIn(self.EXACT, block)
        self.assertIn(f'In its place there is now "{self.NEW}"', block)
        comments.reply("wisp", "p-" + "2".zfill(16), tid, "And now?", "operator")
        self.assertIn(self.NEW, comments.block("wisp", tid, "p-" + "2".zfill(16)))
        self.save(DOC.replace(self.EXACT + " ", ""))
        said = comments.block("wisp", tid, "p-" + "2".zfill(16))
        self.assertIn('It was after "Water the young trees twice a week." and before "Never water at noon."', said)
        self.save(DOC.replace(WATER, "Irrigation follows the weather station and nothing else."))
        self.assertIn("only approximate", comments.block("wisp", tid, "p-" + "2".zfill(16)))

    def test_words_still_there_say_nothing(self):
        tid = self.comment()
        self.save("New first line.\n\n" + DOC)
        self.assertEqual(self.shown()["place"]["how"], "same")
        self.assertNotIn("since", comments.block("wisp", tid, "p-" + "1".zfill(16)))

    def test_a_failure_to_follow_never_costs_the_save_or_the_page(self):
        self.comment()
        with mock.patch.object(comments.comment_place, "page", side_effect=ValueError("no")):
            self.save(DOC + "\nMore.\n")
            self.assertNotIn("place", self.shown())
        self.assertEqual(len(history.versions("wisp", "plan.md")), 2)
        self.assertEqual(self.shown()["place"]["how"], "same")

    def test_one_thread_stored_wrong_never_costs_the_others(self):
        tid = self.comment()
        self.comment(exact="Never water at noon.", n=2)
        with comments._store("wisp", True) as store:
            del store["threads"][tid]["sha"]
        self.save(DOC.replace("Never water at noon.", "Mornings only."))
        places = {t["id"]: t.get("place") for t in comments.threads("wisp", "plan.md")}
        self.assertIsNone(places.pop(tid))
        self.assertEqual([p["exact"] for p in places.values()], ["Mornings only."])

    def test_a_deleted_document_is_not_told_as_its_last_version(self):
        tid = self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        (self.root / "notes/docs/plan.md").unlink()
        self.assertNotIn("there is now", comments.block("wisp", tid, "p-" + "1".zfill(16)))

    def test_the_copy_after_an_accepted_suggestion_tells_the_new_place(self):
        from supervisor import broker
        self.comment()
        sha = docs.read("wisp", "plan.md")[1]
        [tid] = comments.add_suggestions("wisp", "plan.md", sha, [{"old": self.EXACT, "new": self.NEW}])
        b = broker.Broker("wisp", self.base, {}, self.base / "broker.log", root=self.root)
        self.assertTrue(b.call("doc_suggestion", {"doc": "plan.md", "thread": tid, "n": 0, "decision": "accept"})["ok"])
        self.assertIn(f'In its place there is now "{self.NEW}"', (self.root / "notes/comments/plan.md").read_text())

    def test_saves_one_at_a_time_end_as_all_of_them_at_once(self):
        """The state kept after each save must not know less than the whole history tells."""
        gone = DOC.replace(self.EXACT + " ", "")
        self.comment()
        for text in (gone, DOC.replace(self.EXACT, self.NEW)):
            self.save(text)
            shown = self.shown()["place"]
        with comments._store("wisp", True) as store:
            next(iter(store["threads"].values())).pop("place")
        self.assertEqual(self.shown()["place"], shown)
        self.assertEqual((shown["how"], shown["exact"]), ("near", self.NEW))

    def test_the_copy_follows_a_resolved_thread_too(self):
        """Bug found in review: the copy went on telling the place of an earlier version."""
        self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        comments.close_threads("wisp", "plan.md")
        comments.sync_copy("wisp", "plan.md")
        self.save(DOC.replace(self.EXACT, "Use the probe in bed four."))
        root = self.root / "notes/comments/plan.md"
        with comments._store("wisp") as store:
            items = [{"id": tid, **t} for tid, t in store["threads"].items()]
        self.assertEqual(root.read_text(), comments._copy(items, "plan.md"))

    def test_a_copy_that_could_not_be_written_is_written_later(self):
        self.comment()
        copy = self.root / "notes/comments/plan.md"
        comments.sync_copy("wisp", "plan.md")
        with mock.patch.object(comments, "sync_copy", side_effect=comments.Refused("full")):
            self.save(DOC.replace(self.EXACT, self.NEW))
        self.assertNotIn(self.NEW, copy.read_text())
        self.shown()
        self.assertIn(self.NEW, copy.read_text())
        with mock.patch.object(comments, "sync_copy") as again:
            self.shown()
        again.assert_not_called()

    def test_a_save_beside_a_reader_that_was_behind(self):
        """The reader writes an older place while the save follows: the save follows again."""
        self.comment()
        real, first = comments._followed, []
        def slow(thread, *rest):
            got = real(thread, *rest)
            if not first:
                first.append(1)
                with comments._store("wisp", True) as store:
                    store["threads"][thread_id]["place"] = {"sha": "older", "page": "", "how": None}
            return got
        thread_id = comments.threads("wisp", "plan.md")[0]["id"]
        with mock.patch.object(comments, "_followed", slow):
            self.save(DOC.replace(self.EXACT, self.NEW))
        self.assertEqual(comments.threads("wisp", "plan.md")[0]["place"]["exact"], self.NEW)

    def test_a_text_that_comes_back_is_followed_through_what_was_between(self):
        """Bug found in review: the place was known by the text alone, so the versions in between were passed over."""
        self.comment()
        self.save(DOC.replace(self.EXACT + " ", ""))
        self.save(DOC)
        self.save(DOC.replace(self.EXACT, self.NEW))
        shown = self.shown()["place"]
        with comments._store("wisp", True) as store:
            next(iter(store["threads"].values())).pop("place")
        self.assertEqual(self.shown()["place"], shown)
        rows = [{"id": i, "sha": sha, "at": "2030-01-01T00:00:00+00:00"} for i, sha in enumerate("aba")]
        pages = {"a": place.page("so x"), "b": place.page("so y z")}
        thread = {"anchor": anchor("so x", "x"), "sha": "a", "created": "2029-01-01T00:00:00+00:00"}
        def at(known, upto):
            return comments._followed({**thread, "place": known}, rows[:upto], pages.get, place.compare)
        step = at(at(at(None, 1), 2), 3)
        self.assertEqual(at(at(None, 1), 3), step)

    def test_the_text_around_a_part_of_a_word_is_the_one_now(self):
        """Bug found in review: the instance was told the words that were around it before."""
        a = {"exact": "car", "prefix": "car red ", "suffix": "pet"}
        p = place.page("car blue carpet end")
        now = comments._around_now(a, place.shown(p, place.Span("same", 2, 3), a))
        self.assertEqual((now["prefix"], now["suffix"]), ("\ncar blue ", "pet end"))

    def test_a_version_back_in_the_same_second_and_one_not_kept(self):
        """Bugs found in review: all the versions at once ended otherwise than one at a time."""
        now = "2030-01-01T00:00:00+00:00"
        for texts, own, exact in ((["so x", "so y", "so x"], 0, "x"), (["so x", "", "so x"], 0, "x"),
                                  (["A x", "A y", "A x. B z."], None, "x"),
                                  (["Cost 10.", "Cost 10", "Cost 12"], 1, "10"), (["Rent 10.", "Rent 10"], -1, "10")):
            with self.subTest(texts=texts):
                rows = [{"id": i, "sha": text, "at": now} for i, text in enumerate(texts)]
                thread = {"anchor": anchor(texts[own or 0], exact), "sha": "gone" if own is None else texts[own],
                          "created": "2029-01-01T00:00:00+00:00" if own == 1 else now}
                known = None
                for upto in range(1, len(rows) + 1):
                    known = comments._followed({**thread, "place": known}, rows[:upto], place.page, place.compare)
                    self.assertEqual(comments._followed(thread, rows[:upto], place.page, place.compare), known)

    def test_the_copy_of_a_deleted_document_tells_no_place(self):
        """Bug found in review: it still said what was in the place of the text."""
        self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        copy = self.root / "notes/comments/plan.md"
        self.assertIn(self.NEW, copy.read_text())
        docs.remove("wisp", "plan.md", docs.read("wisp", "plan.md")[1])
        self.assertNotIn(self.NEW, copy.read_text())

    def test_the_text_around_a_passage_drawn_with_other_spaces(self):
        """Bug found in review: the instance was told the surroundings of before."""
        a = {"exact": "x y", "prefix": "A ", "suffix": ""}
        now = {"exact": "x  y", "prefix": "A ", "suffix": "\nB x y"}
        self.assertEqual(comments._around_now(a, now), now)

    def test_a_removed_passage_put_back_is_told_as_it_was(self):
        """Bug found in review: it stayed removed, beside the very text."""
        tid = self.comment()
        self.save(DOC.replace(self.EXACT + " ", ""))
        self.assertEqual(self.shown()["place"]["how"], "removed")
        self.save(DOC)
        self.assertNotIn("place", self.shown())
        said = comments.block("wisp", tid, "p-" + "1".zfill(16))
        self.assertNotIn("removed since", said)

    def test_a_comment_whose_version_is_gone_is_approximate_among_equals(self):
        """Bug found in review: with one version kept nothing was said, and the page showed its own guess as certain."""
        self.doc("Rows: ok, ok, ok.\n")
        history.observe("wisp", docs.snapshot("wisp"))
        comments.add_thread("wisp", "p-" + "1".zfill(16), "plan.md",
                            {"exact": "ok", "prefix": "Lines: ", "suffix": ", ok", "start": 8}, "gone", "Why?")
        self.assertEqual(self.shown()["place"]["how"], "near")

    def test_versions_stay_until_the_comments_are_followed_through_them(self):
        """Bug found in review: a reader between the drop and the following found no words, and what replaced them was
        lost for good."""
        self.comment()
        with mock.patch.object(history, "MAX_VERSIONS", 1):
            with mock.patch.object(comments, "follow_soon"):       # the process ended before it was done
                self.save(DOC.replace(self.EXACT, self.NEW))
            self.assertEqual(len(history.rows("wisp", "plan.md")), 2)
            shown = self.shown()["place"]
            self.assertEqual(len(history.rows("wisp", "plan.md")), 1)
        self.assertEqual((shown["how"], shown["exact"]), ("rewritten", self.NEW))
        with mock.patch.object(history, "MAX_VERSIONS", 2), mock.patch.object(comments, "follow_soon"):
            for n in range(9):
                self.save(f"Line {n}.\n")
            self.assertEqual(len(history.rows("wisp", "plan.md")), 4)       # never followed: bounded all the same

    def test_versions_stay_while_a_comment_is_behind(self):
        """Bugs found in review: a version that could not be read once, or a comment made while the others were followed,
        and the version it needed was dropped."""
        self.comment()
        with mock.patch.object(history, "MAX_VERSIONS", 1):
            with mock.patch.object(comments, "follow_soon"):
                self.save(DOC.replace(self.EXACT, self.NEW))
            with mock.patch.object(history, "text", side_effect=OSError("not now")):
                comments.follow("wisp", "plan.md")
            self.assertEqual(len(history.rows("wisp", "plan.md")), 2)
            self.assertEqual(self.shown()["place"]["exact"], self.NEW)
            self.assertEqual(len(history.rows("wisp", "plan.md")), 1)

    def test_a_late_follower_does_not_take_a_place_back(self):
        """Bug found in review: one that had read the versions before a save wrote the place for the older of them, and
        the newer place, whose versions were gone, was lost."""
        self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        self.shown()
        real, once = comments._store, []

        def store(name, write=False):
            if not once:                                            # a whole save between this follower's two reads
                once.append(1)
                self.save(DOC.replace(self.EXACT, "Water it in the evening."))
                self.shown()
            return real(name, write)
        with mock.patch.object(history, "MAX_VERSIONS", 1), mock.patch.object(comments, "_store", store):
            comments._follow("wisp", "plan.md")
        self.assertEqual(self.shown()["place"]["exact"], "Water it in the evening.")

    def test_a_save_does_not_wait_for_the_comments_file(self):
        """Bug found in review: another process that held it held every save of the instance too."""
        self.comment()
        done = threading.Event()

        def save():
            with mock.patch.object(comments, "FOLLOW_SAVE_S", 0.05):
                self.save(DOC.replace(self.EXACT, self.NEW))
            done.set()
        with comments._store("wisp"):
            saver = threading.Thread(target=save)
            saver.start()
            self.assertTrue(done.wait(10))
        saver.join(5)
        self.assertEqual(self.shown()["place"]["exact"], self.NEW)

    def test_who_records_a_version_does_not_wait_for_the_comments(self):
        """Bug found in review: the reader that recorded the new version, and every other, waited for the comparison."""
        self.comment()
        go, real, waited = threading.Event(), comments.comment_place.compare, []

        def slow(*args):
            go.wait(20)
            return real(*args)
        with mock.patch.object(comments, "FOLLOW_WAIT_S", 0.3), mock.patch.object(comments, "FOLLOW_SAVE_S", 0.05), \
                mock.patch.object(comments.comment_place, "compare", slow):
            self.doc(DOC.replace(self.EXACT, self.NEW))             # the instance's own write: a reader records it

            def read():
                start = time.monotonic()
                history.observe("wisp", docs.snapshot("wisp"))
                waited.append((self.shown(), time.monotonic() - start))
            readers = [threading.Thread(target=read) for _ in range(6)]
            for t in readers:
                t.start()
            for t in readers:
                t.join(15)
            start = time.monotonic()
            self.save(DOC.replace(self.EXACT, self.NEW) + "\nMore.\n")
            waited.append(({}, time.monotonic() - start))
            running = list(comments._following.values())
            go.set()
            for t in running:
                t.join(10)
        self.assertEqual(len(waited), 7)
        self.assertLess(max(seconds for _, seconds in waited), 5)
        self.assertFalse(any("place" in thread for thread, _ in waited))
        self.assertEqual(self.shown()["place"]["exact"], self.NEW)

    def test_a_following_that_cannot_start_is_tried_again(self):
        """Bug found in review: the document's comments waited for it until a restart."""
        self.comment()
        with mock.patch.object(comments.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.save(DOC.replace(self.EXACT, self.NEW))
            self.assertNotIn("place", self.shown())
        self.assertEqual(comments._following, {})
        self.assertEqual(self.shown()["place"]["exact"], self.NEW)

    def test_a_damaged_place_is_worked_out_again(self):
        """Bug found in review: the page of a document with one failed."""
        self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        good = self.shown()["place"]
        for damage in ("text", {}, {"how": "same"}, {"sha": docs.read("wisp", "plan.md")[1], "how": "same"},
                       {**comments.threads("wisp", "plan.md")[0]["place"], "exact": None}):
            with self.subTest(damage=damage):
                with comments._store("wisp", True) as store:
                    thread = next(iter(store["threads"].values()))
                    thread["place"] = damage
                    self.assertEqual(comments.shown_place(thread, docs.read("wisp", "plan.md")[1]), {})
                    self.assertEqual(comments._place_said(thread), "")
                self.assertEqual(self.shown()["place"], good)
        for a, b in ((1, 100), (-1, 0), (3, 2)):                    # places in no text, or in another
            with self.subTest(a=a, b=b), comments._store("wisp", True) as store:
                next(iter(store["threads"].values()))["place"].update(a=a, b=b)
            self.save(docs.read("wisp", "plan.md")[0] + "\nMore.\n")
            self.assertEqual(self.shown()["place"]["exact"], self.NEW)

    def test_a_page_does_not_wait_for_a_long_history(self):
        """Bug found in review: old comments went through every version while their document opened."""
        self.comment()
        self.save(DOC.replace(self.EXACT, self.NEW))
        with comments._store("wisp", True) as store:
            next(iter(store["threads"].values())).pop("place")
        go, real = threading.Event(), comments.follow

        def slow(*args):
            go.wait(10)
            real(*args)
        with mock.patch.object(comments, "FOLLOW_WAIT_S", 0.05), mock.patch.object(comments, "follow", slow):
            self.assertNotIn("place", self.shown())
            running = list(comments._following.values())
            go.set()
            for thread in running:
                thread.join(10)
        self.assertEqual(self.shown()["place"]["how"], "rewritten")


class UnchangedTest(Base):
    TEXTS = ("| A | B | C |\n|---|---|---|\n" + "| ok | ok | ok |\n" * 12,
             "> one done\n\n> two done\n\n> three done\n\n" + "- done\n" * 20,
             "Alice red\napple here.\n\nBob red\n\napple there.\n",
             "# Bed 1\n\n| Bed | Crop | |\n|---|---|---|\n| 1 | | leeks |\n| 2 | leeks | |\n\n🌳 leeks 1 [^n] and 1[^n].\n\n[^n]: leeks\n")

    def test_every_repeated_word_of_an_unchanged_document_is_found_where_it_is(self):
        """Bug found in review: the server read other text than the page, so an equal word somewhere else was marked."""
        for text in self.TEXTS:
            p = place.page(text)
            # Unchanged, and with a line added at the end, which moves nothing
            for new in (p, place.page(text + "\nAppendix.\n")):
                for m in re.finditer(r"\w+", p.text):
                    a = {"exact": m[0], "prefix": p.text[max(0, m.start() - 32):m.start()],
                         "suffix": p.text[m.end():m.end() + 32], "start": len(p.text[:m.start()].encode("utf-16-le")) // 2}
                    at = place.find(p, a)
                    self.assertEqual(p.tokens[at.a], m.span())
                    now = place.follow(at, [p, new], a)
                    if now.how == "same":
                        self.assertEqual(place.shown(new, now, a)["start"], a["start"], (text, m))

    def test_a_reviews_wrong_certainties(self):
        """Bugs found in review: each of these was certain on a passage that is about something else."""
        for exact, before, after in (
                ("ten dollars by Friday.", "Alice owes ten dollars by Friday.\n\nBob owes five dollars by Friday.\n",
                 "Alice owes six euros next Monday.\n\nBob owes ten dollars by Friday.\n"),
                ("boxes", "Rent open.\n\n- crew boxes\n\n# crew boxes\n", "Rent open.\n\n# crew boxes\n\n- crew boxes\n"),
                ("red boxes", "Rent open.\n\n- red boxes\n- red boxes\n\nCost.\n", "- red boxes\n\nRent open.\n\n- red boxes\n\nCost.\n"),
                ("10", "# Oslo\n\n- Cost 10\n\n# Rome\n\n- Tax 10\n", "# Rome\n\n- Cost 10\n\n# Oslo\n\n- Tax 10\n"),
                ("10", "- Oslo\n  - Cost 10\n- Rome\n  - Tax 10\n", "- Rome\n  - Cost 10\n- Oslo\n  - Tax 10\n"),
                ("10", "Oslo:\n\nCost 10\n\nRome:\n\nTax 10\n", "Rome:\n\nCost 10\n\nOslo:\n\nTax 10\n")):
            with self.subTest(before=before):
                a, pages = anchor(before, exact), [place.page(before), place.page(after)]
                at = place.follow(place.find(pages[0], a), pages, a)
                self.assertIn(at and at.how, (None, "near"))
        pages = [place.page(t) for t in ("Alice owes ten dollars by Friday.\n", "", "Bob owes ten dollars by Friday.\n")]
        a = anchor("Alice owes ten dollars by Friday.\n", "ten dollars by Friday.")
        self.assertIn((place.follow(place.find(pages[0], a), pages, a) or place.Span("near", 0, 0)).how, ("near",))
        text = "| City | Cost | Tax |\n|---|---|---|\n| Oslo | 10 | 99 |\n| Rome | 20 | 21 |\n"
        a, pages = anchor(text, "10"), [place.page(text), place.page(text.replace("20", "10"))]
        got = place.shown(pages[1], place.follow(place.find(pages[0], a), pages, a), a)
        self.assertEqual((got["how"], got["start"]), ("same", a["start"]))

    def test_the_start_of_a_comment_counts_as_the_page_does(self):
        """Bug found in review: an emoji before it counted for one, so a copy of the text could be taken."""
        self.assertEqual(comments._start_in("🌳🌳 a\n\nword word\n", "word", ""), len("\n....  a\n") - 1)

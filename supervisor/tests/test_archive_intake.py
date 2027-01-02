"""Documents enter the archive by themselves (archive_intake.py): all of them, a few at a time, and seen by nobody new."""
from __future__ import annotations

import shutil
import sqlite3
import threading
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from unittest import mock

from supervisor import archive, archive_access as aa, archive_intake as intake, core, doc_history as history
from supervisor.tests import test_archive

LOW_SPACE = archive.low_space                                       # the tests' base has always enough


class Base(test_archive.Base):
    def setUp(self):
        super().setUp()
        intake._last = ""
        archive._told.clear()
        self.enterContext(mock.patch.object(intake, "BUDGET_S", 30))           # however loaded this Mac is

    def fill(self, budget=None):
        intake._next.clear()
        intake.fill(budget)

    def state(self, name="wisp"):
        return next(one for one in intake.state()["instances"] if one["instance"] == name)

    def why(self, name="wisp"):
        return {d["path"]: d["why"] for d in self.state(name)["out"]}

    def of(self, name):
        return {d["path"]: d for d in archive.listing()["documents"] if d["instance"] == name and not d["trashed"]}


class FillTest(Base):
    def test_everything_enters_with_its_versions_and_the_files_stay_as_they_are(self):
        self.instance("moth")
        self.save("one\n")
        self.save("two\n")
        self.doc("deep\n", "a/b/c.md")
        self.doc("other\n", "theirs.md", "moth")
        self.doc("two\n")                                          # left alone for a while
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in core.INSTANCES.rglob("*.md")}
        archive.tick({}, mock.Mock())
        self.assertEqual((set(self.of("wisp")), set(self.of("moth"))), ({"plan.md", "a/b/c.md"}, {"theirs.md"}))
        self.assertEqual(self.texts(self.of("wisp")["plan.md"]["id"]), ["one\n", "two\n"])
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in core.INSTANCES.rglob("*.md")}, before)
        self.assertEqual({k: self.state()[k] for k in ("documents", "archived", "waiting", "out")},
                         {"documents": 2, "archived": 2, "waiting": 0, "out": []})

    def test_nothing_begins_without_a_document(self):
        archive.tick({}, mock.Mock())
        self.assertFalse(archive._root().exists())

    def test_a_document_still_being_written_waits(self):
        self.doc("a\n", age=0)
        self.fill()
        self.assertFalse(archive._root().exists())
        self.assertEqual(self.state()["waiting"], 1)

    def test_a_few_at_a_time_the_last_changed_first_each_instance_in_turn_and_a_stop_costs_nothing(self):
        self.instance("moth")
        for i in range(3):
            self.doc(f"{i}\n", f"{i}.md", age=1000 + i)
            self.doc(f"m{i}\n", f"{i}.md", "moth", age=1000 + i)
        seen = []
        for _ in range(6):
            archive._taken.clear()
            intake.fill(0)
            seen.append((sorted(self.of("moth")), sorted(self.of("wisp"))))
        self.assertEqual(seen, [(["0.md"], []), (["0.md"], ["0.md"]), (["0.md", "1.md"], ["0.md"]), (["0.md", "1.md"],) * 2,
                                (["0.md", "1.md", "2.md"], ["0.md", "1.md"]), (["0.md", "1.md", "2.md"],) * 2])
        self.assertEqual(archive.verify(archive._path())["documents"], 6)

    def test_another_process_goes_on_where_the_last_one_stopped(self):
        for i in range(3):
            self.doc(f"{i}\n", f"{i}.md", age=1000 + i)
        for n in (1, 2, 3):
            for kept in (intake._next, archive._taken, archive._comments, archive._refused, archive._told):
                kept.clear()
            intake._last = ""
            intake.fill(0)
            self.assertEqual(sorted(self.of("wisp")), [f"{i}.md" for i in range(n)])

    def test_one_that_keeps_failing_does_not_hold_up_the_others(self):
        self.doc("bad\n", "bad.md", age=1000)
        self.doc("good\n", "good.md", age=2000)
        real, tried = archive.add, []

        def add(name, rel, **kw):
            tried.append(rel)
            if rel == "bad.md":
                raise OSError("passing")
            return real(name, rel, **kw)
        with mock.patch.object(archive, "add", add):
            for _ in range(3):
                intake._next.clear()
                intake.fill(0)
        self.assertEqual(tried, ["bad.md", "good.md", "bad.md"])     # one each time, however it ends

    def test_a_new_document_that_begins_as_a_deleted_one_ended_is_not_taken_for_it(self):
        self.doc("# Title\n", "a.md")
        self.fill()
        old = self.of("wisp")["a.md"]["id"]
        self.file("a.md").unlink()
        self.doc("# Title\n", "b.md", age=-1000)                    # written after: no rename leaves it so
        self.fill()
        found = {d["path"]: d["id"] for d in archive.listing()["documents"]}
        self.assertEqual(found["a.md"], old)
        self.assertNotEqual(found["b.md"], old)

    def test_an_instance_with_nothing_new_is_not_looked_at_every_time(self):
        self.doc("a\n")
        self.fill()
        with mock.patch.object(intake, "_fill") as fill:
            intake.fill()
            fill.assert_not_called()

    def test_a_name_that_makes_it_no_document_is_told(self):
        """133 of 1,000 invented ones were missing and nothing said so."""
        self.doc("fine\n")
        base = self.file("plan.md").parent
        for rel in ("c&a è.md", "a/b/c/d/e/f/g/h/deep.md", ".hidden/x.md"):
            (base / rel).parent.mkdir(parents=True, exist_ok=True)
            (base / rel).write_text("text\n")
        (base / "un#altro.md").mkdir()
        (base / "link.md").symlink_to(base / "c&a è.md")
        self.fill()
        self.assertEqual({unicodedata.normalize("NFC", p): w for p, w in self.why().items()}, {"c&a è.md": "name", "a/b/c/d/e/f/g/h/deep.md": "name"})
        self.assertEqual((self.state()["documents"], self.state()["archived"], self.state()["waiting"]), (3, 1, 0))

    def test_what_cannot_enter_is_told_with_why_and_enters_once_it_can(self):
        self.doc("x" * 300_000, "big.md")
        self.doc(b"\xff\xfe", "bytes.md")
        self.doc("fine\n")
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"plan.md"})
        self.assertEqual(self.why(), {"big.md": "big", "bytes.md": "failed"})
        self.assertIn("UTF-8", next(d["text"] for d in self.state()["out"] if d["path"] == "bytes.md"))
        self.doc("small\n", "big.md")
        self.doc("text\n", "bytes.md")
        self.fill()
        self.assertEqual((set(self.of("wisp")), self.why()), ({"plan.md", "big.md", "bytes.md"}, {}))

    def test_what_was_deleted_for_good_or_put_in_the_trash_does_not_come_back(self):
        self.doc("a\n", "a.md")
        self.doc("b\n", "b.md")
        self.fill()
        a, b = (self.of("wisp")[p]["id"] for p in ("a.md", "b.md"))
        archive.trash(a)
        archive.purge(a)
        archive.trash(b)
        self.file("b.md").rename(self.file("moved.md"))
        self.fill()
        self.assertEqual(self.of("wisp"), {})
        self.assertEqual(self.why(), {"a.md": "deleted", "moved.md": "trash"})
        archive.retire("wisp", archive.token(archive.unsaved("wisp")))       # nor as its instance goes
        self.assertEqual(self.of("wisp"), {})

    def test_one_in_the_trash_is_not_counted_as_archived(self):
        self.doc("a\n")
        self.fill()
        archive.trash(self.of("wisp")["plan.md"]["id"])
        self.assertEqual((self.state()["archived"], self.why()), (0, {"plan.md": "trash"}))

    def test_a_document_whose_file_moved_goes_on_with_it(self):
        self.doc("a\n", "a.md")
        self.fill()
        doc = self.of("wisp")["a.md"]["id"]
        self.file("new").mkdir()
        self.file("a.md").rename(self.file("new/b.md"))
        self.fill()
        self.assertEqual({p: d["id"] for p, d in self.of("wisp").items()}, {"new/b.md": doc})

    def shared(self, text, rel="a.md"):
        """A document the operator put where another instance reads, and its file is then gone."""
        self.instance("moth")
        self.doc(text, rel)
        self.fill()
        doc, sec = self.of("wisp")[rel]["id"], aa.create_section("Together")
        aa.move(doc, sec, aa.move_preview(doc, sec)["token"])
        aa.change_access("moth", sec, "read")
        return doc, sec

    def section_of(self, rel):
        return self.of("wisp")[rel]["section"]

    def test_another_file_with_the_same_few_words_is_not_taken_for_one_that_others_read(self):
        """It was taken for the shared one, moved: whoever read that read all that came after in the other."""
        doc, sec = self.shared("# Notes\n")
        self.file("a.md").unlink()
        self.doc("# Notes\n", "diary.md", age=90_000)
        self.fill()
        self.fill()
        self.assertEqual([(d["path"], d["why"], d["of"]) for d in self.state()["out"]], [("diary.md", "doubt", "moved")])
        self.assertEqual(set(self.of("wisp")), {"a.md"})
        self.doc("# Notes\nprivate\n", "diary.md")
        self.fill()
        self.assertEqual(self.texts(doc), ["# Notes\n"])
        self.assertEqual(self.why(), {"diary.md": "doubt"})
        intake.leave_out("wisp", "document", "diary.md", False)          # one of its own
        self.fill()
        self.assertNotEqual(self.section_of("diary.md"), sec)
        self.assertEqual(self.texts(doc), ["# Notes\n"])

    def test_it_is_still_told_as_one_only_the_archive_has_while_the_operator_is_asked(self):
        doc, _ = self.shared("# Notes\n")
        self.file("a.md").rename(self.file("b.md"))
        self.fill()
        self.assertEqual([d["id"] for d in archive.lost()], [doc])

    def test_what_was_certain_of_one_text_is_not_done_with_another(self):
        doc, sec = self.shared("# Notes\n")
        self.file("a.md").rename(self.file("b.md"))
        with self.assertRaises(archive.Busy):
            archive.moved(doc, "b.md", ("0" * 64, sec))
        with self.assertRaises(archive.Busy):
            archive.moved(doc, "b.md", (archive.docs.digest("wisp", "b.md"), "sec-other"))
        self.assertEqual(set(self.of("wisp")), {"a.md"})

    def test_a_document_put_where_others_read_while_it_is_followed_is_not(self):
        self.instance("moth")
        self.doc("# Notes\n", "a.md")
        self.fill()
        doc, sec, versions = self.of("wisp")["a.md"]["id"], aa.create_section("Together"), archive._versions
        self.file("a.md").rename(self.file("b.md"))

        def meanwhile(*args):
            archive._versions = versions
            aa.move(doc, sec, aa.move_preview(doc, sec)["token"])
            return versions(*args)
        self.addCleanup(setattr, archive, "_versions", versions)
        archive._versions = meanwhile
        intake._follow("wisp", archive.generation("wisp"), time.monotonic() + 30)
        self.assertEqual((set(self.of("wisp")), self.section_of("a.md")), ({"a.md"}, sec))

    def test_a_copy_of_what_goes_out_while_it_enters_is_told_and_does_not_enter(self):
        """Compared once, at the start of the scan: the copy of one deleted after that entered, and stayed."""
        ways = {"deleted": lambda doc, rel: (archive.trash(doc), archive.purge(doc)),
                "trash": lambda doc, rel: archive.trash(doc),
                "left_out": lambda doc, rel: intake.leave_out("wisp", "document", rel, True, trash=True)}
        for how, act in ways.items():
            for file in ("there", "gone"):
                with self.subTest(how, file=file):
                    old, copy = f"{how} {file}.md", f"{how} {file} copy.md"
                    text = " ".join(f"{how}{file}{n}" for n in range(40)) + "\n"           # each round's own words
                    self.doc(text, old)
                    self.fill()
                    doc, fitting, done = self.of("wisp")[old]["id"], archive._fitting, []
                    self.doc(text, copy)
                    other = f"{how} {file} other.md"
                    self.doc(f"else{how}{file}\n", other)

                    def meanwhile(name, rel):
                        if rel == copy and not done:
                            done.append(1)
                            act(doc, old)
                            if file == "gone":
                                self.file(old).unlink()
                        return fitting(name, rel)
                    with mock.patch.object(archive, "_fitting", meanwhile):
                        self.fill()
                    self.assertEqual(done, [1])
                    self.fill()
                    self.assertNotIn(copy, self.of("wisp"))
                    self.assertIn(copy, self.why())
                    self.assertIn(other, self.of("wisp"))                # the others go on

    def entering(self, rel, act):
        """One scan, in which the operator does `act` right before `rel` enters."""
        fitting, done = archive._fitting, []

        def meanwhile(name, path):
            if path == rel and not done:
                done.append(1)
                act()
            return fitting(name, path)
        with mock.patch.object(archive, "_fitting", meanwhile):
            self.fill()
        self.assertEqual(done, [1])
        self.fill()

    def test_the_operator_never_waits_for_what_is_out_to_be_read(self):
        """One read of the archive was kept open around another: a trash in between failed as "database is locked"."""
        text = " ".join(f"word{n}" for n in range(40)) + "\n"
        self.doc(text, "a.md")
        self.fill()
        doc, real, said, threads = self.of("wisp")["a.md"]["id"], intake.outside, [], []

        def trash():
            try:
                archive.trash(doc)
                said.append("done")
            except Exception as e:                               # noqa: BLE001: told by the assertion
                said.append(str(e))

        def outside(*args):
            if not threads:
                threads.append(threading.Thread(target=trash))
                threads[0].start()
                threads[0].join(3)
                said.append("waiting" if threads[0].is_alive() else "free")
            return real(*args)
        self.doc(text, "b.md")
        with mock.patch.object(intake, "outside", outside):
            self.fill()
        threads[0].join()
        self.assertEqual(said, ["done", "free"])
        self.fill()
        self.assertEqual((self.of("wisp"), self.why()["b.md"]), ({}, "doubt"))

    def test_a_copy_stays_out_when_a_folder_kept_in_one_that_is_out_is_taken_back(self):
        text = " ".join(f"word{n}" for n in range(40)) + "\n"
        intake.leave_out("wisp", "folder", "f", True)
        intake.leave_out("wisp", "folder", "f/sub", False)
        self.doc(text, "f/sub/a.md", age=0)                                              # still being written: it waits
        self.doc(text, "copy.md")
        self.entering("copy.md", lambda: intake.leave_out("wisp", "folder", "f", True))
        self.assertEqual((self.of("wisp"), self.why()["copy.md"]), ({}, "doubt"))

    def test_a_copy_stays_out_when_the_one_let_in_is_taken_back_as_it_enters(self):
        """f/a.md did not enter, yet it was counted as in: g.md, its copy, entered."""
        text = " ".join(f"word{n}" for n in range(40)) + "\n"
        intake.leave_out("wisp", "folder", "f", True)
        self.doc(text, "f/a.md")
        intake.leave_out("wisp", "document", "f/a.md", False)
        self.doc(text, "g.md")
        real = archive._new
        with mock.patch.object(archive, "_new", lambda *args: sorted(real(*args), key=lambda d: d["path"])):
            self.entering("f/a.md", lambda: intake.leave_out("wisp", "folder", "f", True))
        self.assertEqual((self.of("wisp"), self.why()["g.md"]), ({}, "doubt"))

    def test_what_the_scan_writes_of_a_file_hides_nothing_the_operator_says_of_it(self):
        """a.md was held in doubt by the scan, then left out by the operator: its copy entered."""
        old, text = (" ".join(f"{w}{n}" for n in range(40)) + "\n" for w in ("old", "new"))
        self.save(old, "x.md")
        self.save(" ".join(f"last{n}" for n in range(40)) + "\n", "x.md")
        intake.leave_out("wisp", "document", "x.md", True)
        self.file("x.md").unlink()
        self.save(old, "a.md")
        self.save(text, "a.md")
        self.doc(text, "a.md", age=2000)
        self.doc(text, "b.md")
        order = lambda listing: sorted(listing, key=lambda d: d["path"])      # noqa: E731
        real = archive._new
        with mock.patch.object(archive, "_new", lambda *args: order(real(*args))):
            self.entering("b.md", lambda: intake.leave_out("wisp", "document", "a.md", True))
        self.assertEqual(self.of("wisp"), {})
        self.assertEqual(set(self.why()), {"a.md", "b.md"})

    def deciding(self, on, when, scan):
        """`scan` runs, and the operator says it of b.md right before it writes, as `when` is reached."""
        decide = lambda: intake.leave_out("wisp", "document", "b.md", on)      # noqa: E731
        real, done = getattr(*when), []

        def meanwhile(*args, **kw):
            if not done:
                done.append(1)
                decide()
            return real(*args, **kw)
        with mock.patch.object(*when, meanwhile):
            scan()
        self.assertEqual(done, [1])

    def followed_while(self, on):
        self.doc("# Notes\n", "a.md")
        self.fill()
        doc = self.of("wisp")["a.md"]["id"]
        self.file("a.md").rename(self.file("b.md"))
        self.deciding(on, (archive, "_versions"), lambda: intake._follow("wisp", archive.generation("wisp"), time.monotonic() + 30))
        self.assertEqual({p: d["id"] for p, d in self.of("wisp").items()}, {"a.md": doc})
        self.fill()

    def test_a_file_left_out_while_it_is_followed_stays_out(self):
        self.followed_while(True)
        self.assertEqual((set(self.of("wisp")), self.why()), ({"a.md"}, {"b.md": "left_out"}))

    def test_a_file_let_in_while_it_is_followed_enters_as_its_own(self):
        self.followed_while(False)
        self.assertEqual((set(self.of("wisp")), self.why()), ({"a.md", "b.md"}, {}))

    def test_what_the_operator_says_while_a_doubt_is_written_wins(self):
        """Of a moved file, and of one that may be a document that is out."""
        self.shared("# Notes\n")
        self.file("a.md").rename(self.file("b.md"))
        self.deciding(False, (intake, "known"), lambda: intake._follow("wisp", archive.generation("wisp"), time.monotonic() + 30))
        self.assertEqual(self.why(), {})
        self.fill()
        self.assertIn("b.md", self.of("wisp"))

    def test_what_the_operator_lets_in_while_it_is_compared_enters(self):
        self.doc("# Notes\n", "a.md")
        self.fill()
        intake.leave_out("wisp", "document", "a.md", True, trash=True)
        self.doc("# Notes\n", "b.md")
        gen, new = archive.generation("wisp"), next(d for d in archive.docs.listing("wisp") if d["path"] == "b.md")
        out = intake.outside("wisp", gen)
        self.deciding(False, (intake.doc_history, "rows"), lambda: self.assertFalse(intake.known("wisp", gen, new, out)))
        self.assertIsNone(self.why().get("b.md"))
        self.fill()
        self.assertIn("b.md", self.of("wisp"))

    def test_what_the_operator_adds_while_it_is_compared_is_not_written_down_as_out(self):
        self.doc("# Notes\n", "a.md")
        self.fill()
        intake.leave_out("wisp", "document", "a.md", True, trash=True)
        self.doc("# Notes\n", "b.md")
        gen, new = archive.generation("wisp"), next(d for d in archive.docs.listing("wisp") if d["path"] == "b.md")
        out, real = intake.outside("wisp", gen), intake.doc_history.rows

        def meanwhile(*args):
            with mock.patch.object(intake.doc_history, "rows", real):
                archive.add("wisp", "b.md")
            return real(*args)
        with mock.patch.object(intake.doc_history, "rows", meanwhile):
            self.assertTrue(intake.known("wisp", gen, new, out))
        self.assertIn("b.md", self.of("wisp"))
        with archive._db() as db:
            self.assertEqual(db.execute("SELECT kind FROM left_out WHERE path='b.md'").fetchall(), [])

    def test_one_let_in_of_a_folder_that_is_out_enters_until_the_folder_is_left_out_again(self):
        for folder in ("sub", ""):
            with self.subTest(folder=folder):
                intake.leave_out("wisp", "folder", folder, True)
                for name in ("in", "late", "other"):
                    self.doc(f"{folder} {name}\n", f"sub/{name}{len(folder)}.md")
                mine = [f"sub/{name}{len(folder)}.md" for name in ("in", "late", "other")]
                intake.leave_out("wisp", "document", mine[0], False)
                self.fill()
                self.assertEqual([p in self.of("wisp") for p in mine], [True, False, False])
                intake.leave_out("wisp", "document", mine[1], False)
                intake.leave_out("wisp", "folder", folder, True)
                self.fill()
                self.assertEqual([p in self.of("wisp") for p in mine], [True, False, False])

    def test_one_let_in_and_then_deleted_for_good_never_enters_again(self):
        self.doc("# Notes\n", "a.md")
        self.fill()
        doc = self.of("wisp")["a.md"]["id"]
        intake.leave_out("wisp", "document", "a.md", True, trash=True)
        intake.leave_out("wisp", "document", "a.md", False)
        archive.purge(doc)
        self.fill()
        self.assertEqual((self.of("wisp"), self.why()), ({}, {"a.md": "deleted"}))
        intake.leave_out("wisp", "document", "a.md", False)          # but when they say so
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"a.md"})

    def test_a_backup_does_not_let_in_what_was_left_out_since(self):
        self.doc("a\n", "sub/a.md")
        intake.leave_out("wisp", "folder", "sub", True)
        intake.leave_out("wisp", "document", "sub/a.md", False)
        kept = archive.backup()
        intake.leave_out("wisp", "folder", "sub", True)
        archive.restore(kept)
        self.fill()
        self.assertEqual(self.of("wisp"), {})

    def test_an_archive_from_before_asks_too_when_nothing_else_is_to_enter(self):
        self.instance("moth")
        self.doc("# Notes\n", "a.md")
        archive.add("wisp", "a.md")
        doc = self.of("wisp")["a.md"]["id"]
        sec = aa.create_section("Together")
        aa.move(doc, sec, aa.move_preview(doc, sec)["token"])
        with archive._db() as db:
            self.assertFalse(archive.Rules(db, "").auto)
        self.file("a.md").rename(self.file("b.md"))
        self.fill()
        self.assertEqual(self.why(), {"b.md": "doubt"})

    def test_the_operator_may_say_that_it_was_moved_after_all(self):
        doc, sec = self.shared("# Notes\n")
        self.file("a.md").rename(self.file("b.md"))
        self.fill()
        self.assertEqual(self.why(), {"b.md": "doubt"})
        archive.moved(doc, "b.md")
        self.fill()
        self.assertEqual((self.why(), self.section_of("b.md"), self.of("wisp")["b.md"]["id"]), ({}, sec, doc))

    def test_one_let_in_before_anything_else_changed_is_one_of_its_own(self):
        doc, sec = self.shared("# Notes\n")
        self.file("a.md").rename(self.file("b.md"))
        self.fill()
        intake.leave_out("wisp", "document", "b.md", False)
        self.fill()
        self.fill()
        self.assertEqual(self.why(), {})
        self.assertNotEqual((self.of("wisp")["b.md"]["id"], self.section_of("b.md")), (doc, sec))

    def test_a_long_text_of_one_file_only_goes_on_where_others_read_it_and_of_two_does_not(self):
        text = " ".join(f"word{i}" for i in range(40)) + "\n"
        doc, sec = self.shared(text)
        self.file("a.md").rename(self.file("b.md"))
        self.fill()
        self.assertEqual((self.of("wisp")["b.md"]["id"], self.section_of("b.md")), (doc, sec))
        self.file("b.md").rename(self.file("c.md"))
        self.doc(text, "d.md", age=90_000)
        self.fill()
        self.fill()
        self.assertEqual(self.of("wisp")["b.md"]["id"], doc)             # its file is gone, and it stays as it was
        self.assertEqual([d["of"] for d in self.state()["out"]], ["moved"])

    def test_an_instance_being_deleted_is_left_alone(self):
        self.doc("a\n")
        self.fill()
        gen = archive.generation("wisp")
        archive._write_generation("wisp", archive.DETACHED + gen)
        self.doc("b\n", "b.md")
        self.fill()
        self.assertTrue(archive._generation_file("wisp").startswith(archive.DETACHED))
        self.assertEqual(len(self.of("wisp")), 1)

    def test_a_deleted_instance_leaves_all_its_documents_also_those_still_to_enter(self):
        self.instance("moth")
        self.doc("m\n", "m.md", "moth")
        self.fill()
        self.doc("a\n")
        self.doc("x" * 300_000, "big.md")
        left = archive.unsaved("wisp")
        self.assertEqual([d["path"] for d in left], ["big.md"])
        with self.assertRaises(archive.Unsaved):
            archive.retire("wisp")
        archive.retire("wisp", archive.token(archive.unsaved("wisp")))
        self.assertEqual(set(self.of("wisp")), {"plan.md"})
        self.assertEqual(self.of("wisp")["plan.md"]["file"], "deleted")


    def test_an_instance_deleted_before_anything_entered_leaves_its_documents_too(self):
        self.doc("a\n")
        self.doc("b\n", "later.md", age=-90_000)                    # a date in the future
        archive.retire("wisp")
        self.assertEqual(set(self.of("wisp")), {"plan.md", "later.md"})

    def test_one_left_out_leaves_nothing_as_it_goes(self):
        self.doc("a\n")
        intake.leave_out("wisp", "folder", "", True)
        self.assertEqual(archive.unsaved("wisp"), [])
        archive.retire("wisp")
        self.assertEqual(self.of("wisp"), {})


class LeaveOutTest(Base):
    def test_an_instance_a_folder_or_a_document_stays_out_and_enters_again_when_let_in(self):
        for rel in ("plan.md", "drafts/a.md", "drafts/good/b.md", "one.md"):
            self.doc(rel, rel)
        intake.leave_out("wisp", "folder", "drafts", True)
        intake.leave_out("wisp", "document", "one.md", True)
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"plan.md"})
        self.assertEqual(set(self.why().values()), {"left_out"})
        intake.leave_out("wisp", "folder", "drafts/good", False)   # the nearest rule holds
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"plan.md", "drafts/good/b.md"})
        intake.leave_out("wisp", "folder", "drafts", False)
        intake.leave_out("wisp", "document", "one.md", False)
        self.fill()
        self.assertEqual(len(self.of("wisp")), 4)
        self.assertEqual(self.state()["left_out"], [])

    def test_what_is_in_stays_or_goes_to_the_trash_as_asked(self):
        self.doc("a\n", "x/a.md")
        self.doc("b\n", "b.md")
        self.fill()
        self.assertEqual(intake.leave_out("wisp", "folder", "x", True), 0)
        self.assertEqual(len(self.of("wisp")), 2)
        self.assertEqual(intake.leave_out("wisp", "folder", "", True, trash=True), 2)
        self.assertEqual(self.of("wisp"), {})
        self.doc("c\n", "c.md")
        self.fill()
        self.assertEqual((self.of("wisp"), self.state()["enters"]), ({}, False))

    def test_adding_one_by_hand_ends_its_own_exclusion(self):
        self.doc("a\n")
        intake.leave_out("wisp", "document", "plan.md", True)
        archive.add("wisp", "plan.md")
        self.assertEqual((set(self.of("wisp")), self.state()["left_out"]), ({"plan.md"}, []))
        intake.leave_out("wisp", "document", "plan.md", True, trash=True)        # also of one that was in already
        archive.add("wisp", "plan.md")
        self.assertEqual((set(self.of("wisp")), self.state()["left_out"]), ({"plan.md"}, []))

    def test_the_earlier_switch_of_a_folder_leaves_it_out_and_lets_it_in(self):
        self.doc("a\n", "x/a.md")
        self.doc("b\n")
        self.fill()
        self.assertEqual(archive.folders("wisp"), [""])
        archive.keep_folder("wisp", "", False)
        self.doc("c\n", "c.md")
        self.fill()
        self.assertEqual((len(self.of("wisp")), archive.folders("wisp")), (2, []))
        archive.keep_folder("wisp", "", True)
        self.fill()
        self.assertEqual(len(self.of("wisp")), 3)


class NewNameTest(Base):
    """What is out stays out when its file has another name or has changed too."""
    TEXT = "The boiler was checked in March and the filter is to be changed every spring by the same firm.\n"

    def rename(self, old, new):
        self.file(new).parent.mkdir(parents=True, exist_ok=True)
        self.file(old).rename(self.file(new))

    def seen(self, rel="a.md"):
        history.observe("wisp", {rel: archive.docs.digest("wisp", rel)})

    def doubts(self):
        return {d["path"]: d["of"] for d in self.state()["out"] if d["why"] == "doubt"}

    def out(self, how):
        """a.md is out, in that way, and something else is in."""
        self.doc(self.TEXT, "a.md")
        self.doc("else\n", "else.md")
        if how == "left_out":
            intake.leave_out("wisp", "document", "a.md", True)
        self.fill()
        if how != "left_out":
            archive.trash(self.of("wisp")["a.md"]["id"])
        if how == "deleted":
            archive.purge(next(d["id"] for d in archive.listing()["documents"] if d["trashed"]))

    def test_a_new_name_lets_nothing_in_and_neither_does_a_change_after_it(self):
        for how in ("left_out", "deleted", "trash"):
            with self.subTest(how):
                self.tearDown()
                self.setUp()
                self.out(how)
                self.rename("a.md", "x/b.md")
                self.fill()
                self.assertEqual((set(self.of("wisp")), self.why()), ({"else.md"}, {"x/b.md": how}))
                self.doc("All of it is new by now.\n", "x/b.md")
                self.fill()
                self.rename("x/b.md", "c.md")                        # and once more
                self.fill()
                self.assertEqual((set(self.of("wisp")), self.why()), ({"else.md"}, {"c.md": how}))

    def test_one_rewritten_where_it_was_and_then_renamed_is_known(self):
        for how in ("left_out", "deleted", "trash"):
            with self.subTest(how):
                self.tearDown()
                self.setUp()
                self.out(how)
                self.doc("Not a word of before.\n", "a.md")
                self.fill()
                self.rename("a.md", "b.md")
                self.fill()
                self.assertEqual((set(self.of("wisp")), self.why()), ({"else.md"}, {"b.md": how}))

    def test_one_changed_and_then_renamed_waits_for_the_operator(self):
        for how in ("left_out", "deleted", "trash"):
            with self.subTest(how):
                self.tearDown()
                self.setUp()
                self.out(how)
                self.doc(self.TEXT + "The next visit is in April.\n", "a.md")
                self.rename("a.md", "b.md")
                self.doc("Nothing like it, a list of plants for the terrace.\n", "new.md")
                self.fill()
                self.assertEqual((set(self.of("wisp")), self.doubts()), ({"else.md", "new.md"}, {"b.md": how}))
                self.fill()
                self.assertEqual(self.doubts(), {"b.md": how})
                intake.leave_out("wisp", "document", "b.md", False)  # the operator lets it in, and it is not asked again
                self.fill()
                self.assertEqual((set(self.of("wisp")), self.doubts()), ({"else.md", "new.md", "b.md"}, {}))

    def test_a_copy_and_one_moved_out_of_a_folder_left_out_wait_too(self):
        self.out("left_out")
        self.doc(self.TEXT, "copy.md")
        self.doc("kept apart\n", "drafts/d.md")
        self.seen("drafts/d.md")
        intake.leave_out("wisp", "folder", "drafts", True)
        self.rename("drafts/d.md", "d.md")
        self.fill()
        self.assertEqual((set(self.of("wisp")), self.doubts()), ({"else.md"}, {"copy.md": "left_out", "d.md": "left_out"}))
        shutil.rmtree(history._root("wisp"))                         # letting one in settles nothing of another
        intake.leave_out("wisp", "document", "d.md", False)
        self.fill()
        self.assertEqual((set(self.of("wisp")), self.doubts()), ({"else.md", "d.md"}, {"copy.md": "left_out"}))

    def test_a_short_one_with_a_word_changed_waits_too(self):
        self.doc("Invoice total 100\n", "a.md")
        intake.leave_out("wisp", "document", "a.md", True)
        self.doc("Invoice total 101\n", "a.md")
        self.rename("a.md", "b.md")
        self.doc("Plants for the terrace\n", "c.md")
        self.fill()
        self.assertEqual((set(self.of("wisp")), self.doubts()), ({"c.md"}, {"b.md": "left_out"}))

    def test_of_two_with_its_last_text_one_is_it_and_the_other_waits(self):
        self.out("deleted")
        self.file("a.md").unlink()
        for rel in ("b.md", "c.md"):
            self.doc(self.TEXT, rel)
        self.fill()
        self.assertEqual(sorted(self.why().values()), ["deleted", "doubt"])
        for rel in ("b.md", "c.md"):
            intake.leave_out("wisp", "document", rel, False)
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"else.md", "b.md", "c.md"})

    def test_one_that_is_out_is_not_taken_for_a_document_that_says_the_same(self):
        self.doc("same text in both of them\n", "in.md")
        self.doc("same text in both of them\n", "out.md")
        intake.leave_out("wisp", "document", "out.md", True)
        doc = archive.add("wisp", "in.md")
        self.file("in.md").unlink()
        self.rename("out.md", "new.md")
        self.fill()
        self.assertEqual(archive.place(doc)[2], "in.md")
        self.assertEqual(self.why(), {"new.md": "left_out"})

    def test_one_replaced_while_it_enters_waits_for_the_next_turn(self):
        self.doc("new\n", "new.md")
        was = intake.known
        def late(name, gen, d, out):
            answer = was(name, gen, d, out)
            self.doc("other\n", "new.md")
            return answer
        with mock.patch.object(intake, "known", late):
            self.fill()
        self.assertEqual(self.of("wisp"), {})
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"new.md"})

    def test_a_damaged_history_stops_nothing(self):
        self.out("left_out")
        self.file("a.md").unlink()
        (history._folder("wisp", "a.md") / "index.jsonl").write_text("{}\n")
        self.doc("new\n", "new.md")
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"else.md", "new.md"})

    def test_an_empty_file_is_like_no_other(self):
        self.doc("", "a.md")
        self.seen()
        intake.leave_out("wisp", "document", "a.md", True)
        self.file("a.md").unlink()
        self.doc("", "b.md")
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"b.md"})

    def test_one_back_from_the_trash_goes_on_with_its_file(self):
        self.out("trash")
        doc = next(d["id"] for d in archive.listing()["documents"] if d["trashed"])
        self.rename("a.md", "b.md")
        self.fill()
        self.assertEqual(self.why(), {"b.md": "trash"})
        archive.trash(doc, False)
        self.fill()
        self.assertEqual(self.of("wisp")["b.md"]["id"], doc)

    def test_one_deleted_for_good_after_its_file_moved_stays_out_also_once_the_archive_is_lost(self):
        self.out("trash")
        copy = archive.backup()
        self.rename("a.md", "b.md")
        self.fill()
        archive.purge(next(d["id"] for d in archive.listing()["documents"] if d["trashed"]))
        self.assertEqual(self.why(), {"b.md": "deleted"})
        archive._path().unlink()
        archive.restore(copy)
        self.fill()
        self.assertEqual((set(self.of("wisp")), self.why()), ({"else.md"}, {"b.md": "deleted"}))

    def test_what_was_found_stays_known_in_a_backup_and_in_the_exported_folder(self):
        self.out("left_out")
        copy = archive.backup()
        self.doc(self.TEXT + "The next visit is in April.\n", "a.md")
        self.rename("a.md", "b.md")
        self.fill()
        out = Path(self.base) / "out"
        archive.export(out)
        shutil.rmtree(history._folder("wisp", "a.md"))
        for source in (copy, out):
            with self.subTest(source.name):
                if source == out:
                    archive.trash(self.of("wisp")["else.md"]["id"])
                    archive.purge(next(d["id"] for d in archive.listing()["documents"] if d["trashed"]))
                archive.restore(source)
                self.fill()
                self.assertEqual(self.doubts(), {"b.md": "left_out"})


class RoomTest(Base):
    def test_nothing_enters_by_itself_with_too_little_room_and_it_goes_on_once_there_is(self):
        self.doc("a\n", "a.md")
        self.fill()
        self.doc("b\n", "b.md")
        self.doc("a changed\n", "a.md")
        with mock.patch.object(archive, "low_space", return_value=True):
            archive.sync("wisp")
            self.fill()
            state = intake.state()
        self.assertEqual((set(self.of("wisp")), state["low_space"], state["instances"][0]["waiting"]), ({"a.md"}, True, 1))
        self.assertEqual(archive.read(self.of("wisp")["a.md"]["id"])["text"], "a changed\n")
        self.fill()
        self.assertEqual((set(self.of("wisp")), intake.state()["low_space"]), ({"a.md", "b.md"}, False))

    def test_it_stops_in_the_middle_too(self):
        for rel in ("a.md", "b.md", "c.md"):
            self.doc(rel, rel)
        with mock.patch.object(archive, "low_space", side_effect=[False, False, True, True]):
            self.fill()
        self.assertEqual(len(self.of("wisp")), 1)

    def test_it_looks_at_the_disk(self):
        for free, low in ((9 * 10 ** 9, True), (11 * 10 ** 9, False)):
            with mock.patch.object(archive.shutil, "disk_usage", return_value=mock.Mock(free=free)):
                self.assertEqual(LOW_SPACE(), low)


class WhoSeesTest(Base):
    def sees(self, name):
        with mock.patch.object(core, "log"):
            try:
                return aa.find(name)
            except aa.NotVisible:
                return None

    def setUp(self):
        super().setUp()
        self.instance("moth")
        self.doc("before\n", "before.md")
        self.before = archive.add("wisp", "before.md")
        [self.section] = [s["id"] for s in aa.sections()]

    def old_grant(self):
        """As an earlier SHAFT stored the whole archive."""
        aa.change_access("moth", aa.BEFORE, "read")
        rows = [{**g, "section": "*"} for g in core.archive_grants("moth")]
        core.set_archive_grants("moth", rows)

    def test_entering_by_itself_shows_a_document_to_nobody_not_even_who_had_its_section_or_the_whole_archive(self):
        self.old_grant()
        aa.change_access("moth", self.section, "write")
        self.doc("secret\n", "new.md")
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"before.md", "new.md"})
        new = self.of("wisp")["new.md"]
        self.assertTrue(new["private"])
        self.assertNotEqual(new["section"], self.section)
        found = self.sees("moth")
        self.assertIn(self.before, found)
        self.assertNotIn(new["id"], found)
        with self.assertRaises(aa.NotVisible):
            aa.read("moth", new["id"])
        self.assertEqual(aa.readers(aa.everyone(), new["section"], True), [])
        self.assertEqual(aa.sees_new("wisp"), [])
        now = aa.access("moth")
        self.assertEqual((now["all"], now["everything"]), ("read", False))
        later = aa.create_section("Later")                         # of what the operator makes, it still has all
        self.assertEqual([r["instance"] for r in aa.readers(aa.everyone(), later, False)], ["moth"])

    def test_an_earlier_shaft_takes_the_unconfirmed_grant_for_none(self):
        self.old_grant()
        self.doc("secret\n", "new.md")
        self.fill()
        self.assertEqual([g["section"] for g in core.archive_grants("moth")], [aa.BEFORE])
        self.assertNotIn("*", {g["section"] for g in core.archive_grants("moth")})

    def test_once_confirmed_it_has_everything_of_instances_made_later_too(self):
        self.old_grant()
        aa.change_access("moth", aa.ALL, "read")
        self.doc("secret\n", "new.md")
        self.instance("newt")
        self.doc("newt's\n", "n.md", "newt")
        self.fill()
        found = self.sees("moth")
        for name, rel in (("wisp", "new.md"), ("newt", "n.md"), ("wisp", "before.md")):
            self.assertIn(self.of(name)[rel]["id"], found)
        now = aa.access("moth")
        self.assertEqual((now["everything"], now["covers"]), (True, [{"instance": "moth", "documents": 0}, {"instance": "newt", "documents": 1},
                                                                     {"instance": "wisp", "documents": 2}]))
        aa.change_access("moth", aa.BEFORE, None)                  # off takes either away
        self.assertEqual(core.archive_grants("moth"), [])

    def test_a_second_beginning_does_not_undo_a_confirmation(self):
        """Two processes found that nothing had entered yet: the slower one turned the fresh confirmation back."""
        real = intake.core.config_lock

        def first(path):
            with mock.patch.object(intake.core, "config_lock", real):
                aa.change_access("moth", aa.ALL, "read")           # the other one begins, and the operator confirms
            return real(path)
        with mock.patch.object(intake.core, "config_lock", first):
            intake.start()
        self.assertTrue(aa.access("moth")["everything"])

    def test_confirming_before_anything_entered_is_kept(self):
        aa.change_access("moth", aa.ALL, "read")
        self.doc("x\n", "new.md")
        self.fill()
        self.assertTrue(aa.access("moth")["everything"])

    def test_moving_one_out_says_who_gains_it(self):
        aa.change_access("moth", aa.BEFORE, "read")
        self.doc("x\n", "new.md")
        self.fill()
        doc = self.of("wisp")["new.md"]["id"]
        there = aa.create_section("House")
        self.assertEqual(aa.move_preview(doc, there)["gains"], [{"instance": "moth", "level": "read"}])

    def test_a_folder_kept_before_shows_its_new_ones_to_nobody_either(self):
        """The bug: they went on into the section of before, seen by who had it, while the access card named the private one."""
        archive.keep_folder("wisp", "reports", True)
        aa.change_access("moth", self.section, "read")
        self.assertEqual([r["instance"] for r in aa.sees_new("wisp")], ["moth"])
        self.doc("x\n", "other.md")
        self.fill()
        self.doc("secret\n", "reports/new.md")
        self.doc("by hand\n", "hand.md")
        by_hand = archive.add("wisp", "hand.md")
        self.fill()
        new = self.of("wisp")["reports/new.md"]
        self.assertEqual((new["private"], self.of("wisp")["hand.md"]["private"]), (True, True))
        self.assertFalse({new["id"], by_hand} & set(self.sees("moth")))
        self.assertEqual(aa.sees_new("wisp"), [])
        self.assertEqual({s["id"]: s["keeps"] for s in aa.access("moth")["sections"]}[self.section], [])

    def test_the_first_turn_after_an_update_shows_nothing_new(self):
        """The bug: sync took a new file of a folder kept before into the old section, ahead of the first document that
        entered by itself."""
        for restored in (False, True):
            with self.subTest(restored=restored):
                archive.keep_folder("wisp", "reports", True)
                if restored:
                    copy = archive.backup()
                    archive.restore(copy)
                self.old_grant()
                self.doc("secret\n", "reports/new.md")
                archive.tick({}, mock.Mock())
                new = self.of("wisp")["reports/new.md"]
                self.assertTrue(new["private"])
                self.assertNotIn(new["id"], self.sees("moth") or [])
                self.tearDown()
                self.setUp()

    def test_one_section_given_by_name_says_that_new_ones_enter_it(self):
        self.doc("x\n", "new.md")
        self.fill()
        private = self.of("wisp")["new.md"]["section"]
        aa.change_access("moth", private, "read")
        self.assertEqual(aa.sees_new("wisp"), [{"instance": "moth", "level": "read", "via": "section"}])
        self.assertEqual({s["id"]: s["keeps"] for s in aa.access("moth")["sections"]}[private], [""])


class KeptTest(Base):
    def test_an_archive_of_an_earlier_version_goes_on(self):
        self.doc("a\n")
        doc = archive.add("wisp", "plan.md")
        with closing(sqlite3.connect(archive._path())) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        self.doc("b\n", "b.md")
        self.fill()
        self.assertEqual(self.of("wisp")["plan.md"]["id"], doc)
        self.assertEqual(archive.verify(archive._path())["documents"], 2)

    def test_the_exported_folder_brings_back_what_is_private_and_what_is_left_out(self):
        self.doc("a\n")
        self.doc("b\n", "x/b.md")
        intake.leave_out("wisp", "folder", "x", True)
        self.fill()
        doc = self.of("wisp")["plan.md"]
        out = Path(self.base) / "out"
        archive.export(out)
        # A new Mac has begun to fill its own archive: that alone never stands in the way
        archive.restore(out)
        again = self.of("wisp")["plan.md"]
        self.assertEqual((again["id"], again["private"]), (doc["id"], True))
        self.assertEqual(self.state()["left_out"], [{"kind": "folder", "path": "x"}])
        archive.trash(doc["id"])
        with self.assertRaisesRegex(archive.Refused, "already has 1"):
            archive.restore(out)

    def test_the_exported_folder_keeps_what_is_left_out_also_with_nothing_in(self):
        intake.leave_out("wisp", "folder", "", True)
        archive.export(Path(self.base) / "out")
        archive._path().unlink()
        archive.restore(Path(self.base) / "out")
        self.assertFalse(self.state()["enters"])

    def test_an_archive_that_has_more_than_the_files_is_not_replaced(self):
        self.doc("a\n")
        self.fill()
        out = Path(self.base) / "out"
        archive.export(out)
        for lost in ("history", "left out"):
            with self.subTest(lost):
                if lost == "history":
                    shutil.rmtree(history._folder("wisp", "plan.md"))
                else:
                    history.observe("wisp", {"plan.md": self.of("wisp") and archive.docs.digest("wisp", "plan.md")})
                    intake.leave_out("wisp", "document", "plan.md", True)
                with self.assertRaisesRegex(archive.Refused, "already has 1"):
                    archive.restore(out)

    def test_a_backup_put_back_keeps_what_was_left_out_since(self):
        self.doc("a\n")
        self.fill()
        copy = archive.backup()
        intake.leave_out("wisp", "folder", "x", True)
        archive.restore(copy)
        self.doc("b\n", "x/b.md")
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"plan.md"})

    def test_a_backup_put_back_keeps_a_folder_out_with_all_that_was_kept_in_it(self):
        self.doc("a\n")
        archive.keep_folder("wisp", "reports", True)
        self.fill()
        copy = archive.backup()
        intake.leave_out("wisp", "folder", "", True)
        intake.leave_out("wisp", "folder", "open", False)            # let in since: that holds too
        archive.restore(copy)
        for rel in ("reports/b.md", "open/c.md"):
            self.doc(rel, rel)
        archive.sync("wisp")
        self.fill()
        self.assertEqual(set(self.of("wisp")), {"plan.md", "open/c.md"})

    def test_an_emptied_section_stays_the_same_one(self):
        self.doc("a\n")
        self.fill()
        doc = self.of("wisp")["plan.md"]
        archive.trash(doc["id"])
        archive.purge(doc["id"])
        self.doc("b\n", "b.md")
        self.fill()
        self.assertEqual(self.of("wisp")["b.md"]["section"], doc["section"])

    def test_history_keeps_what_the_archive_has_not_got_yet_only_as_before(self):
        self.doc("a\n")
        self.assertTrue(archive.may_drop("wisp", "plan.md"))
        self.assertEqual(history.rows("wisp", "plan.md"), [])


class CostTest(Base):
    def test_a_turn_with_everything_in_is_short(self):
        """It runs in the scheduler's own loop, every 30 s."""
        for i in range(300):
            self.doc(f"{i}\n", f"{i % 20}/{i}.md")
        with mock.patch.object(archive.os, "fsync"):
            self.fill(600)
        self.assertEqual(self.state()["archived"], 300)
        archive.tick({}, mock.Mock())
        began = time.process_time()
        intake._next.clear()
        archive.tick({}, mock.Mock())
        self.assertLess(time.process_time() - began, 1.0)


if __name__ == "__main__":
    import unittest
    unittest.main()

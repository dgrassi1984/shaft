"""The document archive (archive.py): what the operator keeps outlives its file, its history's bounds and its instance."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import archive, archive_intake, core, delete, doc_comments as comments, doc_history as history, doc_search, docs


class Base(unittest.TestCase):
    def setUp(self):
        archive_intake._next.clear()
        self.base = Path(tempfile.mkdtemp(prefix="shaft-archive-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        for patch in (mock.patch.object(core, "INSTANCES", self.base / "instances"), mock.patch.object(delete, "SUP_DIR", self.base / "sup"),
                      mock.patch.object(core, "SUP_DIR", self.base / "sup"), mock.patch.object(docs, "log"),
                      mock.patch.object(core, "log"), mock.patch.object(archive, "low_space", return_value=False)):
            patch.start()
            self.addCleanup(patch.stop)
        root = lambda n: core.INSTANCES / n
        for where in (core, docs):
            patch = mock.patch.object(where, "instance_root", root)
            patch.start()
            self.addCleanup(patch.stop)
        archive._taken.clear()
        archive._refused.clear()
        archive._retry.update(sync=0.0, backup=0.0)
        self.instance("wisp")

    def instance(self, name):
        (core.INSTANCES / name / "shaft").mkdir(parents=True)
        (core.INSTANCES / name / "notes/docs").mkdir(parents=True)

    def file(self, rel="plan.md", name="wisp"):
        return core.INSTANCES / name / "notes/docs" / rel

    def doc(self, text, rel="plan.md", name="wisp", age=1000):
        path = self.file(rel, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        then = path.stat().st_mtime - age
        os.utime(path, (then, then))

    def save(self, text, rel="plan.md"):
        docs.write("wisp", rel, text, docs.read("wisp", rel)[1])

    def texts(self, doc):
        return [archive.version(doc, v["id"])["text"] for v in reversed(archive.versions(doc))]

    def one(self, doc):
        [found] = [d for d in archive.listing()["documents"] if d["id"] == doc]
        return found


class SearchTest(Base):
    def find(self, q, **kw):
        return doc_search.search(q, 50, archived=True, **kw)

    def test_search_finds_what_only_the_archive_has_once_and_opens_it_by_id(self):
        self.doc("the lighthouse plan\n")
        doc = archive.add("wisp", "plan.md")
        [live] = self.find("lighthouse")["results"]
        self.assertNotIn("archive", live)
        self.file().unlink()
        for kw in ({}, {"instance": "wisp"}):
            [hit] = self.find("lighthouse", **kw)["results"]
            self.assertEqual((hit["archive"], hit["instance"], hit["path"], hit["passages"][0]["match"]),
                             (doc, "wisp", "plan.md", "lighthouse"))
        self.assertEqual(doc_search.search("lighthouse", 50)["results"], [])        # an app that cannot open one
        self.doc("another lighthouse\n")
        [live] = self.find("lighthouse")["results"]
        self.assertNotIn("archive", live)

    def test_search_keeps_a_deleted_instance_apart_from_a_new_one_of_its_name(self):
        self.doc("the lighthouse plan\n")
        doc = archive.add("wisp", "plan.md")
        archive.retire("wisp")
        shutil.rmtree(core.INSTANCES / "wisp")
        archive.forget_generation("wisp")
        self.instance("wisp")
        self.doc("a new lighthouse\n")
        self.assertEqual({hit.get("archive") for hit in self.find("lighthouse")["results"]}, {doc, None})
        self.assertEqual([hit.get("archive") for hit in self.find("lighthouse", instance="wisp")["results"]], [None])

    def test_trash_and_deletion_for_good_take_it_out_of_search(self):
        self.doc("the lighthouse plan\n")
        doc = archive.add("wisp", "plan.md")
        self.file().unlink()
        self.assertEqual(self.find("lighthouse")["total"], 1)
        archive.trash(doc)
        self.assertTrue(doc_search._path().exists())
        archive.purge(doc)
        self.assertFalse(doc_search._path().exists())
        self.assertEqual(self.find("lighthouse")["total"], 0)

    def test_a_trashed_document_is_not_found_and_comes_back(self):
        self.doc("the lighthouse plan\n")
        doc = archive.add("wisp", "plan.md")
        self.file().unlink()
        archive.trash(doc)
        self.assertEqual(self.find("lighthouse")["total"], 0)
        archive.trash(doc, False)
        self.assertEqual(self.find("lighthouse")["total"], 1)

    def test_an_archive_that_cannot_be_read_is_told_and_keeps_the_rest(self):
        self.doc("the lighthouse plan\n")
        self.doc("lighthouse keeper\n", "other.md")
        archive.add("wisp", "plan.md")
        self.file().unlink()
        self.assertEqual(self.find("lighthouse")["total"], 2)
        with mock.patch.object(archive, "lost", side_effect=archive.Unavailable("no")):
            answer = self.find("lighthouse")
            self.assertEqual((answer["total"], answer["skipped"]), (1, 1))
            self.assertEqual(doc_search.search("lighthouse", 50)["skipped"], 0)
        self.assertEqual(self.find("lighthouse")["total"], 2)


    def test_a_moved_document_is_found_once_and_a_last_edit_at_once(self):
        self.save("the lighthouse plan\n")
        archive.add("wisp", "plan.md")
        self.file().rename(self.file("new.md"))
        [hit] = self.find("lighthouse")["results"]
        self.assertEqual(hit["path"], "new.md")
        self.file("new.md").rename(self.file())
        self.save("the harbour plan\n")
        self.file().unlink()
        self.assertEqual((self.find("lighthouse")["total"], self.find("harbour")["total"]), (0, 1))


class FollowTest(Base):
    def test_versions_comments_and_name_enter_and_follow(self):
        self.doc("one\n")
        self.save("one\ntwo\n")
        sha = docs.read("wisp", "plan.md")[1]
        tid = comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, sha, "Is this right?")
        docs.rename("wisp", "plan.md", "The plan")
        doc = archive.add("wisp", "notes/docs/plan.md")
        self.assertEqual(archive.add("wisp", "plan.md"), doc)
        self.assertEqual(self.texts(doc), ["one\n", "one\ntwo\n"])
        self.assertEqual([v["by"] for v in archive.versions(doc)], ["operator", "wisp"])
        shown = archive.read(doc)
        self.assertEqual((shown["title"], shown["text"], shown["file"], shown["open_comments"]),
                         ("The plan", "one\ntwo\n", "there", 1))
        self.assertEqual((shown["threads"][0]["id"], shown["threads"][0]["posts"][0]["text"]), (tid, "Is this right?"))
        self.save("three\n")
        comments.add_thread("wisp", "p-1234567890abcdee", "plan.md", None, sha, "And this?")
        archive.sync("wisp")
        self.assertEqual(self.texts(doc), ["one\n", "one\ntwo\n", "three\n"])
        self.assertEqual(self.one(doc)["open_comments"], 2)
        self.assertIn("+three", archive.version(doc, 3)["changes"])

    def test_it_keeps_what_history_drops(self):
        self.save("0\n")
        doc = archive.add("wisp", "plan.md")
        with mock.patch.object(history, "MAX_VERSIONS", 3):
            for i in range(1, 9):
                self.save(f"{i}\n")
        self.assertEqual(len(history.versions("wisp", "plan.md")), 3)
        self.assertEqual(self.texts(doc), [f"{i}\n" for i in range(9)])

    def test_history_waits_while_the_archive_cannot_be_written(self):
        self.save("0\n")
        doc = archive.add("wisp", "plan.md")
        with mock.patch.object(history, "MAX_VERSIONS", 3):
            with mock.patch.object(archive, "_take", side_effect=archive.Unavailable("full")):
                for i in range(1, 9):
                    self.save(f"{i}\n")
            self.assertEqual(len(history.rows("wisp", "plan.md")), 9)
            self.save("9\n")
        self.assertEqual(self.texts(doc), [f"{i}\n" for i in range(10)])

    def test_a_history_that_began_again_goes_on_after_the_old_one(self):
        self.save("a\n")
        self.save("b\n")
        doc = archive.add("wisp", "plan.md")
        shutil.rmtree(history._folder("wisp", "plan.md"))
        for text in ("c\n", "d\n", "e\n"):
            self.save(text)
        self.assertEqual(self.texts(doc), ["a\n", "b\n", "b\n", "c\n", "d\n", "e\n"])

    def test_a_deleted_file_leaves_its_document_and_comments(self):
        self.save("text\n")
        comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, docs.read("wisp", "plan.md")[1], "Kept?")
        doc = archive.add("wisp", "plan.md")
        docs.remove("wisp", "plan.md", docs.read("wisp", "plan.md")[1])
        with comments._store("wisp", True) as store:
            store["threads"].clear()
        archive.sync("wisp")
        shown = archive.read(doc)
        self.assertEqual((shown["text"], shown["file"], len(shown["threads"])), ("text\n", "gone", 1))

    def test_a_comment_the_operator_deletes_goes(self):
        self.save("text\n")
        comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, docs.read("wisp", "plan.md")[1], "Gone?")
        doc = archive.add("wisp", "plan.md")
        comments.delete("wisp", "p-1234567890abcdef")
        archive.sync("wisp")
        self.assertEqual(archive.read(doc)["threads"], [])

    def test_what_cannot_enter_says_so(self):
        self.doc(b"caf\xe9\n")
        with self.assertRaisesRegex(archive.Refused, "UTF-8"):
            archive.add("wisp", "plan.md")
        self.doc("x" * (docs.MAX_BYTES + 1), "big.md")
        with self.assertRaisesRegex(archive.Refused, "256 KB"):
            archive.add("wisp", "big.md")
        with self.assertRaises(archive.Missing):
            archive.add("wisp", "none.md")
        self.assertEqual(archive.listing()["documents"], [])

    def test_bytes_that_are_not_text_are_kept_exactly_once_it_is_in(self):
        self.doc("fine\n")
        doc = archive.add("wisp", "plan.md")
        self.doc(b"caf\xe9\n")
        history.observe("wisp", docs.snapshot("wisp"))
        archive.sync("wisp")
        self.assertEqual(self.one(doc)["sha"], docs.sha(b"caf\xe9\n"))
        self.assertIsNone(self.one(doc)["problem"])

    def test_a_crash_while_taking_versions_in_leaves_all_or_nothing(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.save("b\n")
        self.save("c\n")
        for broken in ("_put", "_put_comments"):
            real = getattr(archive, broken)
            with mock.patch.object(archive, broken, side_effect=lambda *a: (real(*a), 1 / 0)):
                archive.sync("wisp")
            with archive._db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM revision").fetchone()[0], 1)
            self.assertIn("could not be copied", self.one(doc)["problem"])
        archive.sync("wisp")
        self.assertEqual(self.texts(doc), ["a\n", "b\n", "c\n"])
        self.assertIsNone(self.one(doc)["problem"])

    def test_killed_in_the_middle_of_a_write(self):
        """A process killed between its writes and the commit: the next one finds the archive as it was."""
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        code = (f"import os, sys; sys.path.insert(0, {str(core.PROJECT)!r})\n"
                "from pathlib import Path\nfrom supervisor import archive, core\n"
                f"core.SUP_DIR = Path({str(core.SUP_DIR)!r})\n"
                "with archive._db(write=True) as db:\n"
                "    db.execute('PRAGMA cache_size=1')\n"
                "    for i in range(300): db.execute('INSERT INTO blob VALUES (?, 1, ?)', (str(i), os.urandom(9000)))\n"
                "    db.execute('DELETE FROM revision')\n"
                "    os._exit(9)\n")
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 9)
        self.assertTrue((archive._root() / "archive.db-journal").exists())
        self.assertEqual(self.texts(doc), ["a\n"])
        archive.verify(archive._path())


    def test_history_drops_nothing_while_another_process_takes_it_in(self):
        self.save("0\n")
        doc = archive.add("wisp", "plan.md")
        with archive._intake(), mock.patch.object(history, "MAX_VERSIONS", 2):
            for i in range(1, 5):
                self.save(f"{i}\n")
            self.assertEqual(len(history.rows("wisp", "plan.md")), 5)
        self.assertEqual(self.texts(doc), [f"{i}\n" for i in range(5)])

    def comment(self, pid, text="Is this right?"):
        return comments.add_thread("wisp", pid, "plan.md", None, docs.read("wisp", "plan.md")[1], text)

    def threads(self, doc):
        with archive._db() as db:
            return [t for t, in db.execute("SELECT tid FROM comment WHERE doc=? ORDER BY tid", (doc,))]

    def test_a_comment_made_while_others_are_read_is_not_lost(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        real, added = archive._threads, []

        def threads(*args):
            found = real(*args)
            if not added:
                added.append(self.comment("p-1234567890abcdef"))
                with self.assertRaises(archive.Busy):        # another process cannot land its newer ones under these
                    archive._take("wisp", archive.generation("wisp"), doc, "plan.md", wait=0)
            return found
        with mock.patch.object(archive, "_threads", threads):
            archive.sync("wisp")
        archive.sync("wisp")
        self.assertEqual(self.threads(doc), added)

    def test_a_lost_comments_file_is_not_a_deletion_of_the_comments(self):
        self.save("a\n")
        tid = self.comment("p-1234567890abcdef")
        doc = archive.add("wisp", "plan.md")
        comments._path("wisp").unlink()
        self.save("b\n")
        archive.sync("wisp")
        self.assertEqual(self.threads(doc), [tid])

    def test_a_version_history_cannot_give_as_written_is_kept_not_skipped(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.save("b\n")
        blob = history._folder("wisp", "plan.md") / "blobs" / docs.sha(b"b\n")
        blob.write_bytes(b"b?\n")
        self.save("c\n")
        archive.sync("wisp")
        self.assertIn("as its history had it", self.one(doc)["problem"])
        self.save("d\n")
        self.assertEqual(self.texts(doc), ["a\n", "b?\n", "c\n", "d\n"])

    def test_a_file_grown_too_big_says_so_until_it_is_not(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.doc("x" * (docs.MAX_BYTES + 1))
        self.assertIn("over 256 KB", archive.read(doc)["problem"])
        self.doc("b\n")
        self.assertIsNone(archive.read(doc)["problem"])
        self.assertEqual(self.texts(doc), ["a\n", "b\n"])

    def test_one_documents_comment_writes_no_other_document(self):
        self.save("a\n")
        self.save("b\n", "other.md")
        doc = archive.add("wisp", "plan.md")
        archive.add("wisp", "other.md")
        archive.sync("wisp")
        self.comment("p-1234567890abcdef")
        with mock.patch.object(archive, "_put_comments", wraps=archive._put_comments) as put:
            archive.sync("wisp")
        self.assertEqual([c.args[1] for c in put.call_args_list], [doc])

    def test_a_first_write_stopped_half_way_leaves_an_archive_still_to_begin(self):
        self.save("a\n")
        archive._root().mkdir()
        for left in (b"", None):
            if left is None:
                with sqlite3.connect(archive._path()) as db:
                    db.execute("CREATE TABLE x (y)")
                    db.execute("DROP TABLE x")
            else:
                archive._path().write_bytes(left)
            self.assertEqual(archive.listing()["documents"], [])
        doc = archive.add("wisp", "plan.md")
        archive._mark().unlink()                           # stopped after the commit, before the mark
        self.assertEqual(self.texts(doc), ["a\n"])
        self.assertTrue(archive._mark().exists())

    def test_bytes_that_are_not_text_survive_a_later_version(self):
        self.doc("fine\n")
        doc = archive.add("wisp", "plan.md")
        self.doc(b"caf\xe9\n")
        history.observe("wisp", docs.snapshot("wisp"))
        self.save("fine again\n")
        archive.sync("wisp")
        self.assertEqual([v["sha"] for v in archive.versions(doc)],
                         [docs.sha(b"fine again\n"), docs.sha(b"caf\xe9\n"), docs.sha(b"fine\n")])

    def test_a_file_too_big_to_read_at_all_is_refused_not_a_crash(self):
        self.doc("x")
        with mock.patch.object(docs, "raw", side_effect=core.TooBig("big")), self.assertRaisesRegex(archive.Refused, "256 KB"):
            archive.add("wisp", "plan.md")


class FolderTest(Base):
    def test_everything_in_it_enters_then_each_new_one_left_alone(self):
        self.doc("a\n", "work/a.md", age=0)
        self.doc("b\n", "b.md")
        self.assertEqual(archive.keep_folder("wisp", "work", True), 1)
        self.doc("c\n", "work/c.md", age=0)
        archive.sync("wisp")
        self.assertEqual(set(archive.ids("wisp")), {"work/a.md"})
        self.doc("c\n", "work/c.md")
        archive.sync("wisp")
        self.assertEqual(set(archive.ids("wisp")), {"work/a.md", "work/c.md"})
        self.assertEqual(archive.listing()["folders"], {"wisp": ["", "work"]})   # with the first one, everything does
        archive.keep_folder("wisp", "work", False)
        self.doc("d\n", "work/d.md")
        archive.sync("wisp")
        self.assertEqual(len(archive.ids("wisp")), 2)

    def test_a_document_taken_out_does_not_come_back_by_itself(self):
        self.doc("a\n")
        archive.keep_folder("wisp", "", True)
        doc = archive.ids("wisp")["plan.md"]
        archive.trash(doc)
        archive.sync("wisp")
        self.assertEqual(archive.ids("wisp"), {})
        archive.purge(doc)
        archive.sync("wisp")
        self.assertEqual(archive.listing()["documents"], [])
        self.assertNotEqual(archive.add("wisp", "plan.md"), doc)

    def test_a_comments_file_that_began_again_takes_none_away(self):
        """c1 of the new file replaced c1 of the lost one, and the others counted as deleted."""
        self.save("a\n")
        doc, sha = archive.add("wisp", "plan.md"), docs.read("wisp", "plan.md")[1]
        say = lambda n, text: comments.add_thread("wisp", f"p-{n:016x}", "plan.md", None, sha, text)
        said = lambda: sorted(t["posts"][0]["text"] for t in archive.read(doc)["threads"])
        say(1, "one"), say(2, "two")
        archive.sync("wisp")
        comments._path("wisp").unlink()
        say(3, "three")
        archive.sync("wisp")
        self.assertEqual(said(), ["one", "three", "two"])
        say(4, "four"), say(5, "five")                               # past the old numbers
        archive.sync("wisp")
        self.assertEqual(said(), ["five", "four", "one", "three", "two"])
        self.assertEqual(len({t["id"] for t in archive.read(doc)["threads"]}), 5)
        comments.delete("wisp", f"p-{5:016x}")
        archive.sync("wisp")
        self.assertEqual(said(), ["four", "one", "three", "two"])    # the operator's own deletion still counts

    def test_a_comment_deleted_from_a_new_file_takes_no_older_one_away(self):
        self.save("a\n")
        doc, sha = archive.add("wisp", "plan.md"), docs.read("wisp", "plan.md")[1]
        comments.add_thread("wisp", f"p-{1:016x}", "plan.md", None, sha, "one")
        archive.sync("wisp")
        comments._path("wisp").unlink()
        comments.add_thread("wisp", f"p-{2:016x}", "plan.md", None, sha, "two")
        comments.delete("wisp", f"p-{2:016x}")
        archive.sync("wisp")
        self.assertEqual([t["posts"][0]["text"] for t in archive.read(doc)["threads"]], ["one"])

    def test_a_moved_file_is_offered_not_taken_for_another(self):
        self.doc("a\n")
        archive.keep_folder("wisp", "", True)
        doc = archive.ids("wisp")["plan.md"]
        self.file("old").mkdir()
        self.file().rename(self.file("old/plan.md"))
        archive.sync("wisp")
        self.assertEqual(self.one(doc)["moved_to"], "old/plan.md")
        self.assertEqual(len(archive.listing()["documents"]), 1)
        archive.moved(doc, "old/plan.md")
        self.save("b\n", "old/plan.md")
        self.assertEqual(self.texts(doc), ["a\n", "a\n", "b\n"])
        self.assertEqual((self.one(doc)["file"], self.one(doc)["moved_to"]), ("there", None))

    def test_a_move_takes_the_last_versions_of_the_old_place_first(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.save("b\n")
        self.save("c\n")
        self.file().rename(self.file("new.md"))
        archive.moved(doc, "new.md")
        self.assertEqual(self.texts(doc), ["a\n", "b\n", "c\n", "c\n"])

    def test_a_move_leaves_what_had_that_path_before(self):
        self.save("someone else's\n", "new.md")
        self.file("new.md").unlink()
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.file().rename(self.file("new.md"))
        archive.moved(doc, "new.md")
        self.save("b\n", "new.md")
        self.assertEqual(self.texts(doc), ["a\n", "a\n", "b\n"])

    def test_a_file_that_never_had_its_text_is_not_where_it_moved(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.file().unlink()
        self.save("another\n", "new.md")
        with self.assertRaisesRegex(archive.Refused, "never had"):
            archive.moved(doc, "new.md")
        self.assertEqual(self.texts(doc), ["a\n"])

    def test_entering_by_itself_never_undoes_a_deletion(self):
        self.doc("a\n")
        archive.keep_folder("wisp", "", True)
        doc, gen = archive.ids("wisp")["plan.md"], archive.generation("wisp")
        archive.trash(doc)
        archive.purge(doc)
        self.assertEqual(archive.add("wisp", "plan.md", _folder_of=gen), "")
        self.assertEqual(archive.listing()["documents"], [])

    def test_a_file_that_cannot_enter_is_said_once(self):
        self.doc(b"\xff\n")
        self.doc("fine\n", "fine.md")
        self.assertEqual(archive.keep_folder("wisp", "", True), 1)
        core.log.reset_mock()
        archive.sync("wisp")
        core.log.assert_not_called()


class TrashTest(Base):
    def test_it_stops_following_and_catches_up(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        archive.trash(doc)
        self.save("b\n")
        archive.sync("wisp")
        self.assertEqual(self.texts(doc), ["a\n"])
        archive.trash(doc, False)
        self.assertEqual(self.texts(doc), ["a\n", "b\n"])

    def test_what_came_before_the_trash_is_kept(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.save("b\n")
        self.doc("c\n")                                     # by the instance, seen by nobody yet
        comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, docs.read("wisp", "plan.md")[1], "And this?")
        archive.trash(doc)
        gen = archive.generation("wisp")
        self.save("d\n")
        self.assertFalse(archive._take("wisp", gen, doc, "plan.md"))
        self.assertEqual(self.texts(doc), ["a\n", "b\n", "c\n"])
        self.assertEqual(len(archive.read(doc)["threads"]), 1)

    def test_what_cannot_be_copied_first_is_not_trashed(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.save("b\n")
        comments._path("wisp").parent.mkdir(parents=True, exist_ok=True)
        comments._path("wisp").write_text("{")
        with self.assertRaisesRegex(archive.Refused, "could not be copied first"):
            archive.trash(doc)
        self.assertIsNone(self.one(doc)["trashed"])

    def test_deleting_for_good_leaves_no_text(self):
        self.save("a secret phrase nobody else has\n")
        self.save("shared\n", "other.md")
        self.save("shared\n")
        doc, other = archive.add("wisp", "plan.md"), archive.add("wisp", "other.md")
        with self.assertRaisesRegex(archive.Refused, "trash"):
            archive.purge(doc)
        archive.trash(doc)
        archive.purge(doc)
        with self.assertRaises(archive.Missing):
            archive.read(doc)
        self.assertEqual(self.texts(other), ["shared\n"])
        with archive._db() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM tombstone")], [doc])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM blob").fetchone()[0], 1)
        self.assertNotIn(b"plan.md", archive._path().read_bytes())


class InstanceTest(Base):
    def test_documents_outlive_the_instance_and_a_new_one_of_its_name_has_none(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        archive.keep_folder("wisp", "", True)
        self.doc("b\n")                                    # never seen by anyone before the delete
        self.doc("new\n", "new.md", age=0)
        archive.retire("wisp")
        self.assertIn(archive._generation_path("wisp"), delete.own_files("wisp"))
        for p in delete.own_files("wisp"):
            delete._remove(p)
        shutil.rmtree(core.INSTANCES / "wisp")
        self.assertEqual(self.texts(doc), ["a\n", "b\n"])
        self.assertEqual(self.one(doc)["file"], "deleted")
        self.assertEqual(len(archive.listing()["documents"]), 2)

        self.instance("wisp")
        archive.forget_generation("wisp")
        self.doc("another\n")
        for _ in range(2):
            archive.sync("wisp")
            self.assertEqual(self.texts(doc), ["a\n", "b\n"])
        self.assertEqual((archive.ids("wisp"), archive.folders("wisp")), ({}, [""]))      # by itself, and nothing has yet
        self.assertNotEqual(archive.add("wisp", "plan.md"), doc)
        self.assertEqual(self.texts(doc), ["a\n", "b\n"])

    def test_a_pass_begun_before_the_delete_never_takes_the_new_instances_text(self):
        self.save("a\n")
        doc, gen = archive.add("wisp", "plan.md"), archive.generation("wisp")
        for p in delete.own_files("wisp"):
            delete._remove(p)
        shutil.rmtree(core.INSTANCES / "wisp")
        self.instance("wisp")
        self.save("someone else's\n")
        self.assertFalse(archive._take("wisp", gen, doc, "plan.md", "plan.md"))
        archive.add("wisp", "plan.md")
        self.assertFalse(archive._take("wisp", gen, doc, "plan.md", "plan.md"))
        self.assertEqual(self.texts(doc), ["a\n"])

    def test_what_a_delete_removes_piece_by_piece_stays(self):
        self.save("a\n")
        doc, gen = archive.add("wisp", "plan.md"), archive.generation("wisp")
        comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, docs.read("wisp", "plan.md")[1], "Right?")
        (core.SUP_DIR / "paused-wisp").touch()               # as a delete does first
        archive.retire("wisp")
        store = comments._path("wisp")
        store.write_text('{"next": 2, "threads": {}, "notices": []}')
        archive.sync("wisp")
        self.assertFalse(archive._take("wisp", gen, doc, "plan.md"))
        self.assertEqual(len(archive.read(doc)["threads"]), 1)
        self.assertEqual(self.one(doc)["file"], "deleted")

    def test_a_delete_stopped_after_letting_go_begins_again_or_is_given_up(self):
        self.save("a\n")
        doc, gen = archive.add("wisp", "plan.md"), archive.generation("wisp")
        for resume in (archive._attach, archive.sync):
            archive.retire("wisp")
            self.save(f"{resume.__name__}\n")
            self.assertFalse(archive.may_drop("wisp", "plan.md"))
            with mock.patch.object(core, "paused_alone", return_value=True):
                archive.sync("wisp")
            self.assertEqual(archive.generation("wisp"), "")
            resume("wisp")
            self.assertEqual(archive.generation("wisp"), gen)
        self.assertEqual(self.texts(doc), ["a\n", "_attach\n", "sync\n"])

    def test_an_instance_whose_folder_is_gone_can_be_let_go(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        shutil.rmtree(core.INSTANCES / "wisp")
        archive.retire("wisp")
        self.assertEqual(self.texts(doc), ["a\n"])

    def test_the_scheduler_gives_no_generation_to_one_left_empty(self):
        archive.tick({}, mock.Mock())
        self.assertEqual(archive.generation("wisp"), "")
        self.assertFalse(archive._root().exists())

    def test_a_delete_is_refused_when_the_last_text_cannot_be_kept(self):
        self.save("a\n")
        archive.add("wisp", "plan.md")
        self.doc("x" * (docs.MAX_BYTES + 1))
        with self.assertRaises(archive.Unsaved) as refused:
            archive.settle("wisp")
        self.assertEqual([(d["path"], "over 256 KB" in d["why"]) for d in refused.exception.documents], [("plan.md", True)])
        self.assertEqual(archive.settle("wisp", refused.exception.token), {"plan.md"})

    def lost(self):
        return {d["path"]: d["why"] for d in archive.unsaved("wisp")}

    def test_what_a_delete_would_lose_is_told_with_why(self):
        self.doc("a\n")
        self.doc("b\n", "other.md")
        self.assertEqual(self.lost(), {})                            # the delete takes them in
        archive_intake.leave_out("wisp", "folder", "", True)
        self.assertEqual(self.lost(), {})                            # left out, and nothing of it is in: nothing to say
        archive.add("wisp", "plan.md")
        self.assertEqual(self.lost(), {"other.md": "is not in the archive"})
        old = archive.token(archive.unsaved("wisp"))
        self.doc("c\n", "third.md")
        with self.assertRaises(archive.Unsaved):                     # agreed to another list
            archive.retire("wisp", old)
        self.assertNotEqual(archive.generation("wisp"), "")
        archive.retire("wisp", archive.token(archive.unsaved("wisp")))
        self.assertEqual(archive.generation("wisp"), "")

    def test_the_trash_hides_nothing_from_the_list(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        archive.trash(doc)
        self.assertEqual(self.lost(), {})
        archive_intake.leave_out("wisp", "folder", "", True)
        self.save("b\n")
        self.doc("c\n", "other.md")
        self.assertEqual(self.lost(), {"plan.md": "is in the archive's trash, without its latest changes",
                                       "other.md": "is not in the archive"})
        self.assertTrue(archive.keeps("wisp"))

    def test_looking_at_the_list_changes_nothing(self):
        """It took a moved file in as another document, and the move could no longer be confirmed."""
        self.save("a\n")
        archive.keep_folder("wisp", "", True)
        doc = archive.ids("wisp")["plan.md"]
        self.file().rename(self.file("new.md"))
        self.doc("c\n", "other.md", age=0)
        before = archive._path().read_bytes()
        self.assertEqual(self.lost(), {})                            # the delete itself takes both in
        self.assertEqual(archive.settle("wisp"), set())
        self.assertEqual(archive._path().read_bytes(), before)
        archive.moved(doc, "new.md")
        archive.retire("wisp")
        self.assertEqual({d["path"] for d in archive.listing()["documents"]}, {"new.md", "other.md"})

    def test_a_document_moved_then_written_again_in_a_kept_folder_waits(self):
        self.save("a\n")
        archive.keep_folder("wisp", "", True)
        doc = archive.ids("wisp")["plan.md"]
        self.file().rename(self.file("new.md"))
        history.observe("wisp", {"new.md": docs.digest("wisp", "new.md")})
        self.doc("b\n", "new.md")
        archive.sync("wisp")
        self.assertEqual(self.one(doc)["moved_to"], "new.md")
        archive.moved(doc, "new.md")
        self.assertEqual(self.texts(doc)[-1], "b\n")

    def test_agreeing_to_lose_a_big_document_is_about_that_version(self):
        self.doc("a\n")
        archive.keep_folder("wisp", "", True)
        tokens = set()
        for text in "xy":
            self.doc(text * (docs.MAX_BYTES + 1), "big.md")
            tokens.add(archive.token(archive.unsaved("wisp")))
        with mock.patch.object(docs, "raw", side_effect=core.TooBig):
            for more in (2, 3):
                self.doc("x" * (docs.MAX_BYTES + more), "big.md")
                tokens.add(archive.token(archive.unsaved("wisp")))
        self.assertEqual(len(tokens), 4)

    def test_damaged_comments_can_be_given_up(self):
        self.save("a\n")
        archive.add("wisp", "plan.md")
        comments._path("wisp").parent.mkdir(parents=True, exist_ok=True)
        comments._path("wisp").write_text("{")
        left = archive.unsaved("wisp")
        self.assertIn("cannot read comments", left[0]["why"])
        with self.assertRaises(archive.Unsaved):
            archive.retire("wisp")
        archive.retire("wisp", archive.token(left))
        self.assertEqual(archive.generation("wisp"), "")

    def test_what_cannot_enter_a_kept_folder_is_told_too(self):
        self.doc("a\n")
        self.doc("x" * (docs.MAX_BYTES + 1), "big.md")
        self.doc(b"\xff\xfe", "bytes.md")
        archive.keep_folder("wisp", "", True)
        why = self.lost()
        self.assertEqual(set(why), {"big.md", "bytes.md"})
        self.assertIn("over 256 KB", why["big.md"])
        self.assertIn("not valid UTF-8", why["bytes.md"])

    def test_a_document_moved_then_written_again_is_offered_and_told(self):
        self.save("a\n")
        doc = archive.add("wisp", "plan.md")
        self.file().rename(self.file("new.md"))
        history.observe("wisp", {"new.md": docs.digest("wisp", "new.md")})
        self.save("b\n", "new.md")
        self.assertEqual(self.one(doc)["moved_to"], "new.md")
        archive_intake.leave_out("wisp", "folder", "", True)
        self.assertIn("moved from plan.md", self.lost()["new.md"])
        archive.moved(doc, "new.md")
        self.assertEqual(self.texts(doc)[-1], "b\n")
        self.assertEqual(self.lost(), {})

    def test_comments_made_where_a_kept_document_was_moved_stay(self):
        self.save("a\n")
        archive.keep_folder("wisp", "", True)
        self.file().rename(self.file("new.md"))
        comments.add_thread("wisp", "p-1234567890abcdef", "new.md", None, docs.read("wisp", "new.md")[1], "Here now")
        archive.retire("wisp")
        new = next(d["id"] for d in archive.listing()["documents"] if d["path"] == "new.md")
        self.assertEqual([t["posts"][0]["text"] for t in archive.read(new)["threads"]], ["Here now"])

    def test_two_documents_with_one_text(self):
        """The second never entered: it was taken for the first one, moved, and that was offered nowhere."""
        self.doc("a\n", "one.md")
        self.doc("a\n", "two.md")
        archive.keep_folder("wisp", "", True)
        self.file("one.md").unlink()
        self.doc("a\n", "three.md")
        archive.sync("wisp")
        self.assertIn("three.md", archive.ids("wisp"))
        self.file("two.md").unlink()
        self.file("three.md").unlink()
        self.doc("a\n", "four.md")
        archive.sync("wisp")
        self.assertNotIn("four.md", archive.ids("wisp"))             # offered as the new place of one of them
        self.assertEqual([d["moved_to"] for d in archive.listing()["documents"] if d["moved_to"]], ["four.md"])
        archive.retire("wisp")
        self.assertIn("four.md", [d["path"] for d in archive.listing()["documents"]])

    def test_an_older_text_never_enters_in_the_place_of_the_last(self):
        """With a full disk history kept nothing, and the version before was archived without a word."""
        self.save("a\n")
        self.doc("b\n", age=0)
        with mock.patch.object(history, "record", side_effect=OSError("no space")), \
                self.assertRaisesRegex(archive.Refused, "try again"):
            archive.add("wisp", "plan.md")
        self.assertEqual(archive.listing()["documents"], [])
        self.assertEqual(self.texts(archive.add("wisp", "plan.md")), ["a\n", "b\n"])

    def test_a_passing_error_is_tried_again(self):
        self.doc("a\n")
        archive.add("wisp", "plan.md")
        archive.keep_folder("wisp", "", True)
        self.doc("b\n", "other.md")
        with mock.patch.object(archive, "_versions", side_effect=OSError("for a moment")):
            archive._enrol("wisp", archive.generation("wisp"))
        self.assertNotIn("other.md", archive.ids("wisp"))
        archive.sync("wisp")
        self.assertIn("other.md", archive.ids("wisp"))

    def test_unreadable_comments_cost_no_other_instance(self):
        self.doc("a\n")
        archive.keep_folder("wisp", "", True)
        self.doc("b\n", "other.md")
        comments._path("wisp").parent.mkdir(parents=True, exist_ok=True)
        comments._path("wisp").write_text("{")
        archive.sync("wisp")
        comments._path("wisp").unlink()
        archive.sync("wisp")
        self.assertIn("other.md", archive.ids("wisp"))

    def test_an_instance_never_reads_what_is_archived(self):
        from supervisor import broker
        lines = []
        with mock.patch.object(core, "log", lines.append):
            self.doc("a\n")
            self.doc("x" * (docs.MAX_BYTES + 1), "big.md")
            archive.keep_folder("wisp", "", True)
            archive.trash(archive.ids("wisp")["plan.md"])
        self.assertTrue([l for l in lines if "plan.md" in l])
        (core.SUP_DIR / "supervisor.log").write_text(
            "".join(f"[2026-12-30 10:00:00] {l}\n" for l in [*lines, "wisp: cycle done"]))
        said = broker.Broker("wisp", self.base, {}, self.base / "broker.log")._record("runs", 50)
        self.assertIn("cycle done", said)
        self.assertNotIn("archive", said)

    def test_nothing_is_written_to_an_instance_being_deleted(self):
        self.save("a\n")
        sha = docs.read("wisp", "plan.md")[1]
        refused = []

        def operator():
            for write in (lambda: docs.write("wisp", "plan.md", "b\n", sha),
                          lambda: comments.add_thread("wisp", "p-1234567890abcdef", "plan.md", None, sha, "Late")):
                try:
                    write()
                except (docs.Refused, comments.Refused) as e:
                    refused.append(str(e))
        with docs.going("wisp"):
            thread = threading.Thread(target=operator)
            thread.start()
            thread.join()
            docs.write("wisp", "other.md", "the delete's own\n", "none")
        self.assertEqual(refused, ["wisp is being deleted"] * 2)
        operator()
        self.assertEqual(len(refused), 2)
        self.assertFalse(core.NAME_RE.match(docs._going_lock("wisp").relative_to(core.SUP_DIR / "locks").parts[0]))


class BackupTest(Base):
    def setUp(self):
        super().setUp()
        self.save("a\n")
        self.id = archive.add("wisp", "plan.md")

    def test_last_nights_backup_put_back_then_it_catches_up(self):
        kept = archive.backup()
        self.save("b\n")
        archive.sync("wisp")
        archive._path().write_bytes(b"not a database" * 1000)
        with self.assertRaises(archive.Unavailable):
            archive.listing()
        archive.restore(kept)
        with archive._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM revision").fetchone()[0], 1)
        archive.sync("wisp")
        self.assertEqual(self.texts(self.id), ["a\n", "b\n"])
        [aside] = (archive._root() / "before").iterdir()
        self.assertTrue((aside / "archive.db").read_bytes().startswith(b"not a database"))

    def test_deleted_for_good_stays_deleted_after_a_restore(self):
        for lost in (False, True):
            self.save(f"secret {lost}\n", f"{lost}.md")
            archive.keep_folder("wisp", "", True)
            doc = archive.ids("wisp")[f"{lost}.md"]
            kept = archive.backup(datetime(2026, 1, 1 + lost, 4))
            archive.trash(doc)
            archive.purge(doc)
            if lost:
                archive._path().write_bytes(b"not a database" * 1000)
            archive.restore(kept)
            self.assertEqual([d["path"] for d in archive.listing()["documents"]], ["plan.md"])
            self.assertNotIn(docs.sha(f"secret {lost}\n".encode()).encode(), archive._path().read_bytes())
            with mock.patch.object(archive, "CALM_S", 0):
                archive._enrol("wisp", archive.generation("wisp"), calm=-10)
            self.assertNotIn(f"{lost}.md", archive.ids("wisp"))      # its file is still in the kept folder
            self.assertEqual(self.texts(self.id), ["a\n"])

    def test_what_a_restore_replaced_goes_when_backups_do(self):
        archive.restore(archive.backup())
        [aside] = archive._before().iterdir()
        made = datetime.strptime(aside.name[8:23], "%Y%m%d-%H%M%S")
        archive.backup(made + timedelta(days=27))
        self.assertTrue(aside.exists())
        archive.backup(made + timedelta(days=28))
        self.assertFalse(aside.exists())

    def test_a_lost_file_is_never_replaced_by_an_empty_archive(self):
        for lose in (lambda: archive._path().write_bytes(b""), lambda: archive._path().unlink()):
            lose()
            for use in (archive.listing, lambda: archive.add("wisp", "plan.md")):
                with self.assertRaisesRegex(archive.Unavailable, "gone or empty"):
                    use()

    def test_a_restore_stopped_half_way_leaves_the_archive_or_plainly_none(self):
        kept = archive.backup()
        real = os.replace
        with mock.patch.object(os, "replace", side_effect=OSError("stopped")):
            with self.assertRaises(OSError):
                archive.restore(kept)
            self.assertEqual(self.texts(self.id), ["a\n"])
            # A file that cannot be opened keeps its journal, and neither is ever left beside the other's
            archive._path().with_name("archive.db-journal").write_bytes(b"its journal")
            opened = archive._open

            def unreadable(path):
                if path == archive._path():
                    raise archive.Unavailable("unreadable")
                return opened(path)

            with mock.patch.object(archive, "_open", unreadable), self.assertRaises(OSError):
                archive.restore(kept)
        with self.assertRaisesRegex(archive.Unavailable, "gone or empty"):
            archive.listing()
        self.assertIs(os.replace, real)
        archive.restore(kept)
        self.assertEqual(self.texts(self.id), ["a\n"])

    def test_nobody_waits_long_for_a_restore(self):
        with archive._held(archive.fcntl.LOCK_EX), self.assertRaises(archive.Busy):
            archive.listing()

    def test_an_archive_without_a_part_does_not_verify(self):
        thread = {"doc": "plan.md", "by": "operator", "state": "open", "sha": "x", "created": "2026-01-01T00:00:00+00:00",
                  "anchor": None, "posts": []}
        for broken in ("DROP TABLE binding", "DELETE FROM binding", "UPDATE comment SET body='{'", "UPDATE comment SET body='{}'",
                       "UPDATE comment SET body=json_remove(body, '$.anchor')"):
            copy = self.base / "copy.db"
            shutil.copyfile(archive._path(), copy)
            with sqlite3.connect(copy) as db:
                db.execute("INSERT INTO comment SELECT id, 'c1', 'plan.md', ? FROM document", (json.dumps(thread),))
                db.execute(broken)
            with self.assertRaises(archive.Refused, msg=broken):
                archive.verify(copy)

    def test_a_damaged_archive_makes_no_backup_and_costs_none(self):
        good = archive.backup(datetime(2026, 1, 1, 4))
        sha = docs.sha(b"a\n")
        with sqlite3.connect(archive._path()) as db:
            db.execute("UPDATE blob SET data=zeroblob(20)")
        with self.assertRaisesRegex(archive.Refused, "cannot be read|damaged"):
            archive.backup(datetime(2026, 1, 2, 4))
        with self.assertRaisesRegex(archive.Unavailable, "damaged"):
            archive.read(self.id)
        self.assertEqual(self.one(self.id)["sha"], sha)
        self.assertEqual(archive._kept(), [good])
        self.assertEqual([p.name for p in archive._backups().iterdir()], [good.name])

    def test_seven_days_and_four_weeks_are_kept(self):
        start = datetime(2026, 1, 1, 4)
        for day in range(60):
            archive.backup(start + timedelta(days=day))
        kept = [archive._when(p).date() for p in archive._kept()]
        self.assertEqual(kept[:7], [(start + timedelta(days=59 - i)).date() for i in range(7)])
        self.assertEqual(len({d.isocalendar()[:2] for d in kept}), 4)
        self.assertLessEqual(len(kept), 10)

    def test_one_a_night_by_the_scheduler_and_a_word_when_there_is_none(self):
        start, children = mock.Mock(), {}
        with mock.patch.object(archive, "_warn") as warn:
            archive.tick(children, start)
            archive.tick(children, start)
            start.assert_called_once_with(["archive", "backup"])
            warn.assert_not_called()
            now = datetime.now()
            archive.backup(now)
            self.assertFalse(archive.backup_due(now))
            archive.tick({}, start, now + timedelta(days=4))
            self.assertEqual(warn.call_args.args[0], "stale")

    def test_only_the_owner_can_read_it(self):
        kept = archive.backup()
        for path, mode in ((archive._root(), 0o700), (archive._backups(), 0o700), (archive._path(), 0o600), (kept, 0o600)):
            self.assertEqual(path.stat().st_mode & 0o777, mode, path)

    def test_an_archive_from_a_newer_shaft_is_only_read(self):
        with sqlite3.connect(archive._path()) as db:
            db.execute(f"PRAGMA user_version={archive.SCHEMA + 1}")
        self.assertEqual(archive.read(self.id)["text"], "a\n")
        with self.assertRaisesRegex(archive.Unavailable, "newer"):
            archive.trash(self.id)


if __name__ == "__main__":
    unittest.main()

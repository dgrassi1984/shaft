"""Documents whose version in the archive counts (doc_lead.py): whatever the instance and the operator write, and wherever
SHAFT is killed, no text is lost and the operator's is never undone."""
from __future__ import annotations

from unittest import mock

from supervisor import archive, doc_comments as comments, doc_history, doc_lead, docs
from supervisor.tests.test_archive import Base

TEXT = "one\n\ntwo\n\nthree\n"


class Killed(BaseException):
    pass


class LeadTest(Base):
    def setUp(self):
        super().setUp()
        self.doc(TEXT)
        self.id = archive.add("wisp", "plan.md")
        doc_lead.lead("wisp", "plan.md")

    def writer(self):
        w = doc_lead.Writer("wisp")
        w.begin()
        self.addCleanup(lambda: w._f and w._f.close())
        return w

    def now(self):
        """(what the operator sees, what the instance's file holds)"""
        return docs.read("wisp", "plan.md")[0], self.file().read_text() if self.file().exists() else None

    def waiting(self):
        return [(doc_lead.proposal_text("wisp", p["id"]).decode(), p["why"]) for p in doc_lead.proposals("wisp")]

    def test_the_instances_text_is_a_version_once_it_is_done_and_not_before(self):
        w = self.writer()
        self.doc("mine\n")
        self.assertEqual(self.now(), (TEXT, "mine\n"))
        self.assertEqual(docs.snapshot("wisp")["plan.md"], docs.sha(TEXT.encode()))
        stamp, text, sha = docs.sharing_source("wisp", "plan.md")
        self.assertEqual((text, sha), (TEXT, docs.sha(TEXT.encode())))
        self.assertEqual(docs.sharing_source("wisp", "plan.md", stamp), (stamp, None, None))
        doc_history.observe("wisp", {"plan.md": docs.sha(b"mine\n")})
        self.assertEqual(self.texts(self.id), [TEXT])
        w.end(True)
        self.assertEqual(self.now(), ("mine\n", "mine\n"))
        self.assertEqual(self.texts(self.id), [TEXT, "mine\n"])
        self.assertEqual(archive.versions(self.id)[0]["by"], "wisp")

    def test_both_wrote_different_places_and_both_stay(self):
        for late in (False, True):                # the instance read the file before the operator's save, or after it
            with self.subTest(late=late):
                self.save(TEXT)
                w = self.writer()
                self.save("ONE\n\ntwo\n\nthree\n")
                self.assertEqual(self.file().read_text(), "ONE\n\ntwo\n\nthree\n")
                self.doc(("ONE" if late else "one") + f"\n\ntwo\n\nTHREE {late}\n")
                w.end(True)
                self.assertEqual(self.now(), (f"ONE\n\ntwo\n\nTHREE {late}\n",) * 2)
                self.assertEqual(self.waiting(), [])

    def test_both_wrote_the_same_words_and_the_operators_stay(self):
        w = self.writer()
        self.doc("one\n\nhers\n\nthree\n")
        self.save("one\n\nhis\n\nthree\n")
        self.assertEqual(self.file().read_text(), "one\n\nhers\n\nthree\n")      # a changed copy is never written over
        w.end(True)
        self.assertEqual(self.now(), ("one\n\nhis\n\nthree\n",) * 2)
        self.assertEqual(self.waiting(), [("one\n\nhers\n\nthree\n", "it and the operator's edit change the same words")])

    def test_a_killed_writers_text_waits_and_so_does_one_that_failed(self):
        w = self.writer()
        self.doc("half")
        w._f.close()                              # the kernel lets go of a dead process's lock
        self.writer().end(True)
        self.assertEqual(self.now(), (TEXT, TEXT))
        w = self.writer()
        self.doc("half too")
        w.end(False)
        self.assertEqual(self.now(), (TEXT, TEXT))
        self.assertEqual([t for t, _ in self.waiting()], ["half", "half too"])
        self.assertEqual(list(doc_lead._folder("writers", archive.generation("wisp")).iterdir()), [])

    def test_beside_another_writer_a_text_is_seen_at_once_but_a_failed_ones_waits_for_it(self):
        cycle, reply = self.writer(), self.writer()
        self.doc("reply\n")
        reply.end(True)
        self.assertEqual(self.now(), ("reply\n", "reply\n"))
        reply = self.writer()
        self.doc("whose?\n")
        reply.end(False)
        self.assertEqual(self.now(), ("reply\n", "whose?\n"))
        cycle.end(True)
        self.assertEqual(self.now(), ("reply\n", "reply\n"))
        self.assertEqual([t for t, _ in self.waiting()], ["whose?\n"])

    def test_a_writer_that_read_before_the_operators_edit_does_not_undo_it(self):
        cycle, reply = self.writer(), self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        reply.end(True)
        self.doc("one\n\ntwo\n\nTHREE\n")
        cycle.end(True)
        self.assertEqual(self.now(), ("ONE\n\ntwo\n\nTHREE\n",) * 2)

    def test_what_can_be_no_version_waits_and_going_back_is_one_unless_it_undoes_the_operator(self):
        for bad in (b"", b"\xff\xfe", b"x" * (docs.MAX_BYTES + 1)):
            w = self.writer()
            self.doc(bad)
            w.end(True)
            self.assertEqual(self.now(), (TEXT, TEXT))
        self.assertEqual(len(doc_lead.proposals("wisp")), 3)
        for text in ("new\n", TEXT):
            w = self.writer()
            self.doc(text)
            w.end(True)
            self.assertEqual(self.now(), (text, text))
        self.save("the operator's\n")
        w = self.writer()
        self.doc(TEXT)
        w.end(True)
        self.assertEqual(self.now(), ("the operator's\n",) * 2)
        self.assertEqual(len(doc_lead.proposals("wisp")), 4)

    def test_a_deleted_copy_comes_back_and_an_unexplained_change_waits(self):
        w = self.writer()
        self.file().unlink()
        self.assertEqual(docs.snapshot("wisp"), {"plan.md": docs.sha(TEXT.encode())})
        w.end(True)
        self.assertEqual(self.now(), (TEXT, TEXT))
        self.doc("from outside\n", age=1)
        doc_lead.sweep("wisp")
        self.assertEqual(self.file().read_text(), "from outside\n")
        self.doc("from outside\n")
        doc_lead.sweep("wisp")
        self.assertEqual(self.now(), (TEXT, TEXT))
        self.assertEqual([t for t, _ in self.waiting()], ["from outside\n"])

    def test_the_way_back_keeps_the_last_text_and_every_version(self):
        self.save("his\n")
        w = self.writer()
        with self.assertRaises(doc_lead.Unsettled):
            doc_lead.release("wisp", "plan.md")
        self.doc("hers\n")
        w.end(True)
        doc_lead.release("wisp", "plan.md")
        self.assertEqual(doc_lead.leading("wisp"), {})
        self.assertEqual(self.now(), ("hers\n", "hers\n"))
        self.doc("as before\n")
        archive.sync("wisp")
        self.assertEqual(self.texts(self.id), [TEXT, "his\n", "hers\n", "as before\n"])
        self.assertEqual(self.now(), ("as before\n",) * 2)

    def test_killed_at_any_write_nothing_is_lost(self):
        """Every durable step in turn is the last one: whatever was written by either is still somewhere."""
        real_save, real_replace = doc_lead._save_json, doc_lead._replace

        def run(step, what):
            left = [step]

            def count(real):
                def go(*a, **k):
                    if left[0] == 0:
                        raise Killed
                    left[0] -= 1
                    return real(*a, **k)
                return go
            with mock.patch.object(doc_lead, "_save_json", count(real_save)), \
                    mock.patch.object(doc_lead, "_replace", count(real_replace)):
                try:
                    what()
                    return True
                except Killed:
                    return False

        for case, theirs in (("merges", "one\n\ntwo\n\nTHREE{}\n"), ("does not", "his{}\n\ntwo\n\nthree\n")):
            for step in range(12):
                with self.subTest(case=case, step=step):
                    self.save(TEXT)
                    w = self.writer()
                    hers, his = theirs.format(step), f"ONE{step}\n\ntwo\n\nthree\n"
                    self.doc(hers)
                    self.save(his)
                    done = run(step, lambda: w.end(True))
                    if w._f:
                        w._f.close()
                    self.writer().end(True)                       # the next run finds what the kill left
                    seen, copy = self.now()
                    self.assertEqual(seen, copy)
                    self.assertIn(f"ONE{step}", seen)
                    kept = [v["sha"] for v in doc_history.versions("wisp", "plan.md")] + [p["sha"] for p in doc_lead.proposals("wisp")]
                    self.assertIn(docs.sha(hers.encode()), kept)
                    if done:
                        break
            self.assertTrue(done)

    def test_the_operators_delete_ends_it_and_sets_aside_what_only_the_copy_had(self):
        self.writer()
        self.doc("hers\n")
        docs.remove("wisp", "plan.md", docs.sha(TEXT.encode()))
        self.assertEqual((self.now(), doc_lead.leading("wisp")), ((None, None), {}))
        self.assertEqual([t for t, _ in self.waiting()], ["hers\n"])
        self.assertEqual(self.texts(self.id), [TEXT])

    def test_without_an_archive_the_operators_save_fails_and_changes_nothing(self):
        with mock.patch.object(archive, "_take", side_effect=archive.Unavailable("no")):
            with self.assertRaisesRegex(docs.Refused, "was not saved"):
                self.save("his\n")
        self.assertEqual(self.now(), (TEXT, TEXT))

    def test_the_operator_takes_a_proposal_or_discards_it(self):
        for take in (True, False):
            self.save(TEXT)                       # the two then change the same word, and no other
            w = self.writer()
            self.doc(f"one\n\nhers{take}\n\nthree\n")
            self.save(f"one\n\nhis{take}\n\nthree\n")
            w.end(True)
            self.save(f"ONE\n\nhis{take}\n\nthree\n")
            [p] = doc_lead.proposals("wisp")
            if take:
                self.assertEqual(doc_lead.accept("wisp", p["id"]), 1)
            else:
                doc_lead.discard("wisp", p["id"])
            self.assertEqual(self.now(), (f"ONE\n\n{'hers' if take else 'his'}{take}\n\nthree\n",) * 2)
            self.assertEqual(doc_lead.proposals("wisp"), [])

    def test_trash_restore_and_deleting_the_instance_end_it_with_the_last_text_kept(self):
        backup = archive.backup()
        self.doc("hers\n")
        self.save("his\n")
        archive.restore(backup)                   # the file goes on from what the operator last saw, not from hers
        self.assertEqual((doc_lead.leading("wisp"), self.now()), ({}, ("his\n",) * 2))
        self.assertEqual([t for t, _ in self.waiting()], ["hers\n"])
        archive.sync("wisp")
        doc_lead.lead("wisp", "plan.md")
        self.assertEqual(self.texts(self.id), [TEXT, "his\n"])
        archive.trash(self.id)
        self.assertEqual(doc_lead.leading("wisp"), {})
        archive.trash(self.id, False)
        doc_lead.lead("wisp", "plan.md")
        self.doc("her last\n", age=0)
        with self.assertRaises(archive.Unsaved) as e:             # hers, from before, still waits for the operator
            archive.retire("wisp")
        self.assertIn("waits for your decision", str(e.exception.documents))
        self.assertEqual(list(doc_lead.leading("wisp")), ["plan.md"])
        doc_lead.discard("wisp", doc_lead.proposals("wisp")[0]["id"])
        archive.retire("wisp")
        self.assertEqual(archive.read(self.id)["text"], "her last\n")

    def test_an_instance_answering_a_suggestion_writes_its_own_copy(self):
        comments.add_suggestions("wisp", "plan.md", docs.sha(TEXT.encode()), [{"old": "two", "new": "TWO"}])
        [tid] = [t["id"] for t in comments.threads("wisp", "plan.md")]
        w = self.writer()
        self.doc("one\n\ntwo\n\nTHREE\n")
        comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "accept")
        w.end(True)
        self.assertEqual(self.now(), ("one\n\nTWO\n\nTHREE\n",) * 2)

    def test_what_goes_wrong_here_never_stops_a_run(self):
        with mock.patch.object(doc_lead, "_state", side_effect=OSError("full")):
            w = doc_lead.writer("wisp")
            w.end(True)
        with self.assertRaises(ValueError), doc_lead.writing("wisp"):
            self.doc("half")
            raise ValueError
        self.assertEqual(self.now(), (TEXT, TEXT))
        self.assertEqual([t for t, _ in self.waiting()], ["half"])

    def test_the_way_back_for_everything_from_the_command_line(self):
        self.save("his\n")
        with mock.patch("builtins.print"):
            self.assertEqual(archive.command("release", []), 1)
            self.assertEqual(archive.command("release", [], yes=True), 0)
        self.assertEqual((doc_lead.leading("wisp"), self.now()), ({}, ("his\n",) * 2))

    # -- what a review found: each of these lost a text, or undid an edit of the operator's --
    def test_a_merge_is_never_half_recorded(self):
        w = self.writer()
        self.doc("one\n\ntwo\n\nTHREE\n")
        self.save("ONE\n\ntwo\n\nthree\n")
        real, heads = doc_history._keep, []

        def keep(folder, rows):
            real(folder, rows)
            heads.append(docs.read("wisp", "plan.md")[0])
        with mock.patch.object(doc_history, "_keep", keep):
            w.end(True)
        self.assertEqual(set(heads), {"ONE\n\ntwo\n\nTHREE\n"})
        self.assertIn(docs.sha(b"one\n\ntwo\n\nTHREE\n"), [v["sha"] for v in doc_history.versions("wisp", "plan.md")])

    def test_what_is_written_just_as_the_copy_is_replaced_is_kept(self):
        for how in ("before the swap", "renamed over it", "through a file still open"):
            with self.subTest(how=how):
                self.save(TEXT)
                w, real, late = self.writer(), doc_lead._renamed, f"late, {how}\n"
                held = self.file().open("r+")
                self.addCleanup(held.close)

                def renamed(source, fd, base, kind):
                    if kind == doc_lead._SWAP and how == "before the swap":
                        self.file().write_text(late)
                    elif kind == doc_lead._SWAP and how == "renamed over it":
                        (other := self.file().with_name("other.tmp")).write_text(late)
                        other.replace(self.file())
                    return real(source, fd, base, kind)
                with mock.patch.object(doc_lead, "_renamed", renamed):
                    self.save(f"his, {how}\n")
                if how == "through a file still open":
                    held.truncate(0)
                    held.write(late)
                    held.flush()
                self.assertEqual(self.now(), (f"his, {how}\n",) * 2)
                w.end(True)
                self.assertEqual(self.now(), (f"his, {how}\n",) * 2)
                self.assertIn(late, [t for t, _ in self.waiting()])
        self.assertEqual([p.name for p in self.file().parent.iterdir()], ["plan.md"])

    def test_a_text_not_settled_yet_keeps_what_its_writer_began_from(self):
        first = self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        second = self.writer()
        self.doc("one\n\ntwo\n\nTHREE\n", age=0)
        with mock.patch.object(doc_lead.time, "sleep"):
            first.end(True)                       # too fresh to settle beside the second
        self.doc("one\n\ntwo\n\nTHREE\n")
        second.end(True)
        self.assertEqual(self.now(), ("ONE\n\ntwo\n\nTHREE\n",) * 2)

    def test_a_writer_leaves_alone_what_another_at_work_wrote_before_it_began(self):
        cycle = self.writer()
        self.doc("a draft\n")
        reply = self.writer()
        self.assertEqual(self.now(), (TEXT, "a draft\n"))
        reply.end(True)
        self.assertEqual((self.now(), self.waiting()), ((TEXT, "a draft\n"), []))
        cycle.end(False)
        self.assertEqual(self.now(), (TEXT, TEXT))
        self.assertEqual([t for t, _ in self.waiting()], ["a draft\n"])

    def test_taking_a_proposal_undoes_nothing_its_writer_never_touched(self):
        for killed in (False, True):
            with self.subTest(killed=killed):
                self.save(TEXT)
                w = self.writer()
                self.save("ONE\n\ntwo\n\nTHREE\n")
                self.doc(f"other {killed}\n\ntwo\n\nthree\n")
                if killed:
                    w._f.close()
                    w = self.writer()
                w.end(True)
                [p] = doc_lead.proposals("wisp")
                doc_lead.accept("wisp", p["id"])
                self.assertEqual(self.now(), (f"other {killed}\n\ntwo\n\nTHREE\n",) * 2)

    def test_a_job_writing_from_its_own_last_text_does_not_undo_the_operator(self):
        made = docs.sha(TEXT.encode())
        for source, seen, waiting in ((made, "ONE\n\ntwo\n\nTHREE 1\n", 0), ("", "ONE\n\ntwo\n\nthree\n", 1)):
            with self.subTest(source=source):
                self.save("ONE\n\ntwo\n\nthree\n")
                w = self.writer()                 # it begins after the edit, and knows nothing of it
                self.doc(f"one\n\ntwo\n\nTHREE {1 if source else 2}\n")
                w.sources = {"plan.md": source}
                w.end(True)
                self.assertEqual(self.now(), (seen,) * 2)
                self.assertEqual(len(self.waiting()), waiting)

    def test_deleting_the_instance_takes_no_killed_writers_text_for_a_version(self):
        w = self.writer()
        self.doc("half")
        w._f.close()
        gen = archive.generation("wisp")
        with self.assertRaises(archive.Unsaved) as e:
            archive.retire("wisp")
        self.assertEqual(list(doc_lead.leading("wisp")), ["plan.md"])
        archive.retire("wisp", archive.token(e.exception.documents))
        self.assertEqual(archive.read(self.id)["text"], TEXT)
        self.assertEqual([p["path"] for p in doc_lead.waiting(gen)], ["plan.md"])

    def test_a_delete_that_is_killed_or_refused_leaves_the_document_leading(self):
        self.save("his\n")
        with self.assertRaises(docs.Refused):
            docs.remove("wisp", "plan.md", docs.sha(TEXT.encode()))
        self.assertEqual((list(doc_lead.leading("wisp")), self.now()), (["plan.md"], ("his\n",) * 2))
        with mock.patch.object(doc_lead, "_aside", side_effect=Killed), self.assertRaises(Killed):
            docs.remove("wisp", "plan.md", docs.sha(b"his\n"))
        self.writer().end(True)
        self.assertEqual((list(doc_lead.leading("wisp")), self.now()), (["plan.md"], ("his\n",) * 2))

    def test_a_file_under_a_folder_with_the_same_name_is_read_itself(self):
        self.doc("outer\n", "a.md")
        self.doc("inner\n", "notes/docs/a.md")
        self.assertEqual(docs.raw("wisp", "notes/docs/notes/docs/a.md"), b"inner\n")

    def test_a_writers_start_is_kept_also_beside_one_that_was_killed(self):
        first = self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        self.writer()._f.close()
        last = self.writer()
        self.doc("one\n\ntwo\n\nTHREE\n")
        first.end(True)
        last.end(True)
        [p] = doc_lead.proposals("wisp")                          # with one killed, nobody can tell whose it is
        doc_lead.accept("wisp", p["id"])
        self.assertEqual(self.now(), ("ONE\n\ntwo\n\nTHREE\n",) * 2)

    def test_a_process_that_outlives_its_reply_can_still_write_into_what_was_the_copy(self):
        held = self.file().open("r+")
        self.addCleanup(held.close)
        w = self.writer()
        self.save("his\n")
        w.end(True)
        held.truncate(0)
        held.write("late\n")
        held.flush()
        for _ in range(2):
            self.writer().end(True)
            self.assertEqual([t for t, _ in self.waiting()], ["late\n"])
        aside = doc_lead._folder("aside", archive.generation("wisp"))
        self.assertTrue(list(aside.iterdir()))
        self.doc("his\n")                         # the sweep waits for a file to be left alone
        with mock.patch.object(doc_lead, "ASIDE_S", 0):
            archive.sync("wisp")
        self.assertEqual((list(aside.iterdir()), self.now()), ([], ("his\n",) * 2))

    def test_refused_or_failed_it_leads_as_before(self):
        backup, folder = archive.backup(), self.base / "exported"
        archive.export(folder)
        self.save("his\n")
        for go in (lambda: archive.restore(folder),               # this archive has documents
                   lambda: self.failing("_swap", lambda: archive.restore(backup)),
                   lambda: self.failing("_take_held", lambda: archive.trash(self.id))):
            with self.assertRaises((archive.Refused, archive.Unavailable, OSError)):
                go()
            self.assertEqual((list(doc_lead.leading("wisp")), self.now()), (["plan.md"], ("his\n",) * 2))

    def failing(self, what, go):
        with mock.patch.object(archive, what, side_effect=OSError("disk full")):
            go()

    def test_one_unreadable_instance_never_takes_the_list_down(self):
        gen = archive.generation("wisp")
        doc_lead._folder("proposals", gen).mkdir(parents=True)
        (doc_lead._folder("proposals", gen) / "x.json").write_text("{")
        self.assertEqual(doc_lead.states(), {self.id: {"leads": True, "waiting": []}})
        doc_lead._file(gen).write_text("{")
        self.assertEqual(doc_lead.states(), {})
        self.assertEqual([d["id"] for d in archive.listing()["documents"]], [self.id])
        with self.assertRaisesRegex(docs.Refused, "cannot be read"):
            self.save("his\n")
        self.assertEqual(self.file().read_text(), TEXT)

    def test_a_long_name_and_a_link_in_the_copys_place(self):
        rel = "n" * 240 + ".md"
        self.doc(TEXT, rel)
        archive.add("wisp", rel)
        doc_lead.lead("wisp", rel)
        self.save("his\n", rel)
        self.assertEqual(self.file(rel).read_text(), "his\n")
        (other := self.base / "other.md").write_text("not this\n")
        self.file().unlink()
        self.file().symlink_to(other)
        self.writer().end(True)
        self.assertEqual(other.read_text(), "not this\n")         # a link is refused, as everywhere, never followed
        self.file().unlink()
        self.writer().end(True)
        self.assertEqual((self.now(), self.waiting()), ((TEXT, TEXT), []))

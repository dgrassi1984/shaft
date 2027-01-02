"""Documents whose version in the archive counts (doc_lead.py): whatever the instance and the operator write, and wherever
SHAFT is killed, no text is lost and the operator's is never undone."""
from __future__ import annotations

from unittest import mock

from supervisor import archive, doc_history, doc_lead, docs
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

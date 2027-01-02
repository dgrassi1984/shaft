"""Documents whose version in the archive counts (doc_lead.py): whatever the instance and the operator write, and wherever
SHAFT is killed, no text is lost and the operator's is never undone."""
from __future__ import annotations

import contextlib
import threading
import time
from unittest import mock

from supervisor import archive, core, doc_comments as comments, doc_history, doc_lead, docs, runner
from supervisor.tests.test_archive import Base

TEXT = "one\n\ntwo\n\nthree\n"


class Killed(BaseException):
    pass


class LeadTest(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(runner, "SUP_DIR", self.base / "sup"))
        self.wrote = {}                                          # job: the digest of what stands where it writes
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

    def mine(self, text):
        """The document as the instance wrote it, no line of it the operator's."""
        self.save("-\n")
        record = doc_history.record_all                          # said so here: a text it had before is not taken from its copy
        with mock.patch.object(doc_history, "record_all", lambda name, rel, new, marks: record(
                name, rel, [(text, sha, name) for text, sha, _ in new], marks)):
            self.save(text)
        self.assertEqual(self.now(), (text, text))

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
        self.assertEqual(self.waiting(), [("one\n\nhers\n\nthree\n", doc_lead.WHY["conflict"])])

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

    def begins(self, job="report"):
        return doc_lead.job_begins("wisp", "plan.md", job, self.wrote.get(job, ""))

    def job(self, text, before="", job="report", run=None):
        """A run that writes this text: one that begins now, or that began before."""
        data = text if isinstance(text, bytes) else text.encode()
        run = self.begins(job) if run is None else run
        self.wrote[job] = docs.sha(data)
        self.assertTrue(doc_lead.publish("wisp", "plan.md", data, job, before, run))
        doc_lead.job_over("wisp", "plan.md", job)

    def test_a_job_beside_a_reply_that_ends_first_does_not_undo_the_operator(self):
        reply = self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        self.job("one\n\ntwo\n\nTHREE\n", docs.sha(TEXT.encode()))
        reply.end(True)
        self.assertEqual((self.now(), self.waiting()), (("ONE\n\ntwo\n\nTHREE\n",) * 2, []))

    def test_the_operators_words_outlive_a_hundred_publications(self):
        """Bug guarded: history keeps 50 versions, and without the operator's among them the 51st publication undid it."""
        self.job(TEXT)
        self.save("ONE\n\ntwo\n\nthree\n")
        for n in range(100):
            self.job(f"one\n\ntwo\n\nthree {n}\n")
        self.assertNotIn("operator", {r["by"] for r in doc_history.rows("wisp", "plan.md")})
        self.assertEqual((self.now(), self.waiting()), (("ONE\n\ntwo\n\nthree 99\n",) * 2, []))

    @mock.patch.object(doc_history, "MAX_VERSIONS", 4)
    def test_an_old_version_brought_back_is_known_past_what_history_keeps(self):
        self.save("ONE\n\ntwo\n\nthree\n")
        for n in range(6):
            w = self.writer()
            self.doc(f"ONE\n\ntwo\n\nthree {n}\n")
            w.end(True)
        self.assertNotIn(docs.sha(TEXT.encode()), [r["sha"] for r in doc_history.rows("wisp", "plan.md")])
        w = self.writer()
        self.doc(TEXT)
        w.end(True)
        self.assertEqual((self.now()[0], [p["reason"] for p in doc_lead.proposals("wisp")]), ("ONE\n\ntwo\n\nthree 5\n", ["older"]))

    def test_a_job_leaves_the_draft_of_a_cycle_where_it_is(self):
        cycle = self.writer()
        self.doc("DRAFT\n\ntwo\n\nthree\n")
        self.job("one\n\ntwo\n\nTHREE\n", docs.sha(TEXT.encode()))
        self.assertEqual(self.now(), ("one\n\ntwo\n\nTHREE\n", "DRAFT\n\ntwo\n\nthree\n"))
        cycle.end(True)
        self.assertEqual((self.now(), self.waiting()), (("DRAFT\n\ntwo\n\nTHREE\n",) * 2, []))

    def test_only_the_newest_text_of_a_job_waits_and_the_operators_answer_goes_on_from_it(self):
        for take in (False, True):
            with self.subTest(take=take):
                job = f"report {take}"
                self.mine("his\n\ntwo\n\nthree\n")
                for n in range(12):
                    self.job(f"hers\n\ntwo\n\nthree {n}\n", job=job)
                [p] = doc_lead.proposals("wisp")
                self.assertEqual((p["reason"], self.now()), ("first", ("his\n\ntwo\n\nthree\n",) * 2))
                if take:
                    doc_lead.accept("wisp", p["id"])
                else:
                    doc_lead.discard("wisp", p["id"])
                self.job("hers\n\ntwo\n\nthree 12\n", job=job)
                if take:
                    self.assertEqual((self.now(), self.waiting()), (("hers\n\ntwo\n\nthree 12\n",) * 2, []))
                else:                             # its last line is another again, where the operator's was kept
                    [p] = doc_lead.proposals("wisp")
                    self.assertEqual(p["reason"], "conflict")
                    doc_lead.discard("wisp", p["id"])
                self.job(f"hers\n\nTWO {take}\n\nthree 12\n", job=job)
                self.assertEqual((self.now(), self.waiting()),
                                 (((f"hers\n\nTWO {take}\n\nthree 12\n" if take else f"his\n\nTWO {take}\n\nthree\n"),) * 2, []))

    def test_a_job_publishes_after_the_operators_answer_and_never_within_it(self):
        """Bug guarded: a text of the job that came between the save and its noting was taken for older than the one the
        operator took, and the job's next one then undid an edit."""
        self.save("his\n")
        self.job("hers 1\n")
        [p] = doc_lead.proposals("wisp")
        write, beside = docs.write, []

        def slowly(*a):
            beside.append(threading.Thread(target=self.job, args=("hers 2\n",)))
            beside[0].start()
            beside[0].join(0.3)
            self.assertTrue(beside[0].is_alive())
            return write(*a)
        with mock.patch.object(docs, "write", slowly):
            doc_lead.accept("wisp", p["id"])
        beside[0].join()
        self.assertEqual((self.now(), self.waiting()), (("hers 2\n",) * 2, []))
        self.save("his\n")
        self.job("hers 3\n")
        [old] = doc_lead.proposals("wisp")
        self.job("hers 4\n")
        for answer in (doc_lead.proposal_text, doc_lead.accept, doc_lead.discard):
            with self.assertRaises(docs.Refused):                 # a newer one took its place
                answer("wisp", old["id"])
        self.assertEqual((self.now()[0], [t for t, _ in self.waiting()]), ("his\n", ["hers 4\n"]))

    def test_a_draft_written_again_after_it_was_merged_undoes_nothing(self):
        w = self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        draft = "one\n\ntwo\n\nTHREE\n"
        self.doc(draft)
        w.end(True)
        w = self.writer()
        self.doc(draft)
        w.end(True)
        self.assertEqual((self.now(), [p["reason"] for p in doc_lead.proposals("wisp")]),
                         (("ONE\n\ntwo\n\nTHREE\n",) * 2, ["older"]))

    @mock.patch.object(doc_history, "MAX_VERSIONS", 4)
    def test_an_accepted_suggestion_is_not_undone_by_a_text_from_before_it_however_old(self):
        comments.add_suggestions("wisp", "plan.md", docs.sha(TEXT.encode()), [{"old": "one", "new": "ONE"}])
        [tid] = [t["id"] for t in comments.threads("wisp", "plan.md")]
        comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "accept")
        for text in [*(f"ONE\n\ntwo\n\nthree {n}\n" for n in range(12)), TEXT]:
            w = self.writer()
            self.doc(text)
            w.end(True)
        self.assertEqual((self.now()[0], [p["reason"] for p in doc_lead.proposals("wisp")]), ("ONE\n\ntwo\n\nthree 11\n", ["older"]))

    def test_what_a_job_published_before_it_was_released_says_nothing_once_it_leads_again(self):
        self.job(TEXT)
        doc_lead.release("wisp", "plan.md")
        self.doc("ONE\n\ntwo\n\nthree\n")                       # by the job, as into any file
        doc_history.observe("wisp", {"plan.md": docs.sha(b"ONE\n\ntwo\n\nthree\n")})
        self.save(TEXT)
        doc_lead.lead("wisp", "plan.md")
        self.job("ONE\n\ntwo\n\nTHREE\n", docs.sha(b"ONE\n\ntwo\n\nthree\n"))
        self.assertEqual((self.now(), self.waiting()), (("one\n\ntwo\n\nTHREE\n",) * 2, []))

    def test_a_last_version_that_a_restore_could_not_write_is_taken_whole(self):
        """Bug guarded: taken, it changed nothing, and then it was gone."""
        backup = archive.backup()
        self.save("his\n")
        with mock.patch.object(doc_lead, "_refresh", side_effect=OSError("no")):
            self.doc(TEXT)
            archive.restore(backup)
        [p] = [p for p in doc_lead.proposals("wisp") if p["reason"] == "unwritten"]
        self.assertEqual(docs.read("wisp", "plan.md")[0], TEXT)
        self.assertEqual(doc_lead.accept("wisp", p["id"]), 1)
        self.assertEqual(self.now(), ("his\n",) * 2)

    def test_texts_of_a_document_that_a_backup_does_not_know_go_on_with_it_and_with_no_other(self):
        doc_lead.release("wisp", "plan.md")
        archive.trash(self.id)
        archive.purge(self.id)
        self.doc("first\n", "other.md")
        archive.add("wisp", "other.md")
        backup = archive.backup()
        self.id = archive.add("wisp", "plan.md")
        doc_lead.lead("wisp", "plan.md")
        w = self.writer()
        self.doc("hers\n")
        w.end(False)
        archive.restore(backup)
        self.assertEqual({d: s["waiting"] for d, s in doc_lead.states().items() if s["waiting"]}, {})
        with mock.patch.object(doc_lead, "adopt", side_effect=Killed), self.assertRaises(Killed):
            archive.add("wisp", "plan.md")                        # the same file, going on
        again = self.id = archive.ids("wisp")["plan.md"]
        doc_lead.sweep("wisp")
        self.assertEqual([(p["doc"], p["reason"]) for p in doc_lead.proposals("wisp")], [(again, "stopped")])
        archive.restore(backup)
        docs.remove("wisp", "plan.md", docs.sha(TEXT.encode()))
        self.doc("another\n")
        another = archive.add("wisp", "plan.md")
        self.assertNotIn(another, [p["doc"] for p in doc_lead.proposals("wisp")])
        self.assertNotIn(another, doc_lead.states())

    def test_deleting_an_instance_shows_a_waiting_text_even_when_the_archive_keeps_nothing_else(self):
        w = self.writer()
        self.doc("hers\n")
        w.end(False)
        doc_lead.release("wisp", "plan.md")
        with archive._db(write=True) as db:
            archive._erase(db, self.id, archive.generation("wisp"), "plan.md")     # as after an older backup
        self.assertEqual([d["path"] for d in archive.unsaved("wisp")], ["plan.md"])

    def test_a_delete_of_the_instance_that_is_stopped_loses_nothing(self):
        w = self.writer()
        self.doc("hers\n")
        w.end(False)
        archive.retire("wisp", archive.token(archive.unsaved("wisp")))
        self.assertEqual(doc_lead.leading("wisp"), {})
        archive.sync("wisp")                                      # killed there: the instance goes on
        self.assertEqual((list(doc_lead.leading("wisp")), len(self.waiting())), (["plan.md"], 1))

    def test_a_kill_while_a_document_is_deleted_for_good_leaves_no_text_of_it(self):
        w = self.writer()
        self.doc("secret\n")
        w.end(False)
        gen = archive.generation("wisp")
        archive.trash(self.id)
        with mock.patch.object(doc_lead, "purged", side_effect=Killed), self.assertRaises(Killed):
            archive.purge(self.id)
        folder = doc_lead._folder("proposals", gen)
        (folder / "x.text").write_text("secret, and its description is gone")
        archive.sync("wisp")
        self.assertEqual([p.name for k in ("proposals", "aside", "jobs") for p in doc_lead._folder(k, gen).glob("*")
                          if "secret" in p.read_text() or self.id in p.read_text()], [])

    def test_words_the_operator_took_away_again_do_not_come_back_with_a_writer_that_read_them(self):
        """Bug guarded: the base was looked for by its words, and the newest version with them was the operator's own."""
        for by in ("operator", "job"):
            with self.subTest(by=by):
                self.mine(TEXT)
                w = self.writer()
                if by == "operator":
                    self.save("SECRET, his\n\ntwo\n\nthree\n")
                else:
                    self.job(TEXT, job="other")
                    self.job("SECRET\n\ntwo\n\nthree\n", job="other")
                read = self.file().read_text()
                self.assertIn("SECRET", read)
                self.save(TEXT)
                self.doc(read.replace("three", f"three, {by}"))
                w.end(True)
                self.assertEqual((self.now(), self.waiting()), ((f"one\n\ntwo\n\nthree, {by}\n",) * 2, []))

    def test_words_taken_away_do_not_come_back_through_the_draft_of_another_writer(self):
        """Bug guarded: a writer that began later read the draft of one from before the edit, and passed for newer."""
        whole = "one\n\nkept\n\ntwo\n\nkept\n\nthree\n\nkept\n\nend\n"
        self.save(whole)
        first = self.writer()
        self.doc(whole.replace("end", "draft"))
        self.save(whole.replace("one", "-"))
        second = self.writer()
        read = self.file().read_text()
        first.end(True)
        self.assertEqual(self.now(), (whole.replace("one", "-").replace("end", "draft"),) * 2)
        self.doc(read.replace("three", "THREE"))
        second.end(True)
        self.assertEqual((self.now(), self.waiting()),
                         ((whole.replace("one", "-").replace("end", "draft").replace("three", "THREE"),) * 2, []))

    def test_a_job_that_read_the_document_before_its_text_was_taken_brings_nothing_back(self):
        """Bug guarded: what taking the text replaced came back, as if the job had just written it."""
        for n, killed in enumerate((False, True)):
            with self.subTest(killed=killed):
                self.save("one\n\nhis\n\nthree\n")
                self.job(hers := f"hers\n\nthree {n}\n", job=f"job {n}")
                read = self.now()[0]
                [p] = doc_lead.proposals("wisp")
                if killed:
                    with mock.patch.object(doc_lead, "_answered", side_effect=Killed), self.assertRaises(Killed):
                        doc_lead.accept("wisp", p["id"])
                else:
                    doc_lead.accept("wisp", p["id"])
                self.job(read.replace("three", "three, more"), docs.sha(hers.encode()), job=f"job {n}")
                self.assertNotIn("his", self.now()[0])
                for p in doc_lead.proposals("wisp"):
                    doc_lead.discard("wisp", p["id"])

    def test_a_job_that_read_the_document_before_the_answer_brings_back_nothing_that_went_with_it(self):
        """Bug guarded: only what was taken away after the answer was looked at, so SECRET came back with nothing waiting."""
        for take in (True, False):
            with self.subTest(take=take):
                job = f"report {take}"
                self.save("SECRET\n\none\n\ntwo\n\nold\n")
                self.job("one\n\ntwo\n\nthree\n\nfour\n", job=job)
                [p] = doc_lead.proposals("wisp")
                if take:
                    doc_lead.accept("wisp", p["id"])
                else:
                    self.save("one\n\ntwo\n\nold\n")
                    doc_lead.discard("wisp", p["id"])
                self.job(late := "SECRET\n\none\n\ntwo\n\nthree\n\nfour\n", job=job)
                self.assertNotIn("SECRET", self.now()[0])
                self.assertEqual([t for t, _ in self.waiting()], [late])
                doc_lead.discard("wisp", doc_lead.proposals("wisp")[0]["id"])

    def test_a_text_that_takes_too_long_to_compare_is_read_or_discarded(self):
        """Bug guarded: opening or taking one had no limit, 148 s with 239 KB in one line, and its instance waited."""
        row = "| a | b | c |\n"
        for start, end in (("w" + " w" * 60_000, " x"), (row * 15_000, row)):
            with self.subTest(start[:4]), mock.patch.object(doc_lead, "MERGE_S", 1):
                self.save(start + "\n")
                w = self.writer()
                self.doc("hers " + start + end + "\n")
                self.save("his " + start + "\n")
                began = time.monotonic()
                w.end(True)
                [p] = doc_lead.proposals("wisp")
                self.assertEqual(p["reason"], "costly")
                with self.assertRaisesRegex(docs.Refused, "takes too long"):
                    doc_lead.accept("wisp", p["id"])
                self.assertLess(time.monotonic() - began, 15)
                self.assertEqual(self.now()[0], "his " + start + "\n")
                doc_lead.discard("wisp", p["id"])

    def test_no_single_step_of_a_comparison_is_long(self):
        """Bug guarded: one step between two looks at the clock took minutes: a line of spaces after a fence, marks left
        open, many new notes. And counting the lines of a version had no limit at all."""
        notes = "".join(f"[^{i}]\n\n[^{i}]: note {i}\n\n" for i in range(9000))
        marks = docs.REF * 80_000
        for base, theirs, mine in (("a\n", "a\n[^n]\n~~~" + " " * 200_000 + "`\n", "b\na\n"), ("a\n", "a\n[^n]\n" + "~" * 200_000 + "`\n", "b\na\n"),
                                   (f"a {marks}\n", f"b {marks}\n", f"a {marks} c\n"), ("top\n", "top\n" + notes, "TOP\n"),
                                   *(("a\n", f"a\n[^n]\n{line}\n", "b\na\n") for line in
                                     ("# a" + " " * 200_000 + "b", " " * 200_000 + "-x", "[a]:" + " " * 200_000 + "("))):
            with self.subTest(theirs[:12]):
                began = time.monotonic()
                with contextlib.suppress(docs.TooMuch):
                    docs.merge3(base, theirs, mine, began + 1)
                self.assertLess(time.monotonic() - began, 5)
        old, new = ("".join(f"same {i}\n{w} {i}\n" for i in range(9000)) for w in ("old", "new"))
        with mock.patch.object(doc_history, "COUNT_S", 0.2):
            began = time.monotonic()
            self.assertEqual(doc_history._counts(old, new), (9000, 9000))
            self.assertLess(time.monotonic() - began, 3)

    def test_words_taken_away_do_not_come_back_where_lines_repeat(self):
        """Bug guarded: carried into a text that had it already, an added piece was there twice and went away once."""
        self.save("Item\nTotal\n")
        w = self.writer()
        self.save("Item\nSECRET\nItem\nTotal\n")
        read = self.file().read_text()
        self.save("Item\nTotal\n")
        self.doc(read.replace("Total", "TOTAL"))
        w.end(True)
        self.assertNotIn("SECRET", self.now()[0])
        self.assertTrue(self.now()[0] == "Item\nTOTAL\n" or self.waiting())

    def test_words_taken_away_do_not_come_back_with_lines_that_were_moved(self):
        """Bug guarded: both ways of comparing took the moved lines for an addition of the line they had passed."""
        for kept, his, wrote in (("a\nb\nc\nX\n", "a\nb\nc\n", "a\nX\nb\nc\n"),
                                 ("b c b X b c c\n", "b c b b c c\n", "b c b X c a c\n")):
            with self.subTest(kept):
                self.save(kept)
                w = self.writer()
                self.save(his)
                self.doc(wrote)
                w.end(True)
                self.assertEqual((self.now(), len(self.waiting())), ((his, his), 1))
                doc_lead.discard("wisp", doc_lead.proposals("wisp")[0]["id"])

    def test_a_job_whose_last_text_was_written_nobody_knows_when_brings_nothing_back(self):
        """Bug guarded: with its own version out of history only what history still had was looked at."""
        last = "a\n\nb\n\nc\n"
        self.save(last)
        self.save("X\n\nb\n\nc\n")
        self.save(last)
        with mock.patch.object(doc_history, "MAX_VERSIONS", 4):
            for n in range(3):
                self.save(f"a\n\nb\n\nd{n}\n")
            self.assertEqual(doc_history.rows("wisp", "plan.md")[0]["by"], "operator")
            self.assertTrue(doc_lead.publish("wisp", "plan.md", b"X\n\nb\n\nc\n\nW\n", "report", docs.sha(last.encode())))
        self.assertNotIn("X", self.now()[0])

    def test_texts_that_would_take_minutes_to_compare_wait(self):
        other = ["".join(f"{i}x\n{i}{s}\n" for i in range(14000)) for s in "ab"]
        for start, his, wrote in (("a\n" * 24000, "a\n" * 24000 + "O\n", "W\n" + "a\n" * 24000),
                                  (other[0], other[0] + "O\n", other[1])):
            with self.subTest(start[:4]), mock.patch.object(doc_lead, "MERGE_S", 1):
                self.save(start)
                w = self.writer()
                self.save(his)
                self.doc(wrote)
                began = time.monotonic()
                w.end(True)
                self.assertLess(time.monotonic() - began, 8)
                self.assertEqual((self.now()[0][-2:], len(self.waiting())), ("O\n", 1))
                doc_lead.discard("wisp", doc_lead.proposals("wisp")[0]["id"])

    def test_a_job_as_near_to_the_document_as_to_its_own_text_waits(self):
        """Bug guarded: its own text was taken for the source, and what the operator had replaced came back."""
        self.save("SECRET\n\nmiddle\n\nthree\n")
        self.job("one\n\nmiddle\n\nNEW\n")
        [p] = doc_lead.proposals("wisp")
        doc_lead.accept("wisp", p["id"])
        self.job("SECRET\n\nmiddle\n\nNEW\n")
        self.assertEqual((self.now()[0], len(self.waiting())), ("one\n\nmiddle\n\nNEW\n", 1))

    def test_a_job_that_was_silent_for_longer_than_history_lasts_brings_nothing_back(self):
        for bound in (4, 100):                                   # with history's own versions gone, and with all of them
            with self.subTest(bound=bound), mock.patch.object(doc_history, "MAX_VERSIONS", bound):
                self.mine(TEXT)
                self.job(TEXT, job=f"job {bound}")
                self.save("SECRET\n\ntwo\n\nthree\n")
                read = self.now()[0]
                for n in range(8):
                    self.save(f"one\n\ntwo\n\nthree\n\nend {n} {bound}\n")
                self.job(read.replace("two", f"TWO {bound}"), job=f"job {bound}")
                self.assertEqual((self.now(), self.waiting()),
                                 ((f"one\n\nTWO {bound}\n\nthree\n\nend 7 {bound}\n",) * 2, []))

    def test_a_waiting_text_from_before_a_release_outlives_the_jobs_next(self):
        self.save("his\n")
        self.job("hers, only here\n")
        doc_lead.release("wisp", "plan.md")
        doc_lead.lead("wisp", "plan.md")
        self.job("hers, another\n")
        self.assertEqual({t for t, _ in self.waiting()}, {"hers, only here\n", "hers, another\n"})

    def test_two_edits_within_one_line_are_brought_together(self):
        self.save("a long line with the first word and the last word in it\n")
        w = self.writer()
        self.save("a long line with the FIRST word and the last word in it\n")
        self.doc("a long line with the first word and the LAST word in it\n\nand the first word of more, with the last\n")
        w.end(True)
        self.assertEqual((self.now(), self.waiting()), (("a long line with the FIRST word and the LAST word in it\n\n"
                                                         "and the first word of more, with the last\n",) * 2, []))

    def test_a_line_saved_twice_while_a_writer_reads_the_last_is_no_conflict(self):
        w = self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        self.save("One\n\ntwo\n\nthree\n")
        self.doc("One\n\ntwo\n\nTHREE\n")
        w.end(True)
        self.assertEqual((self.now(), self.waiting()), (("One\n\ntwo\n\nTHREE\n",) * 2, []))

    def test_a_job_that_goes_on_from_where_it_was_stopped_began_then(self):
        """A long job is stopped and resumed, and may have read the document the first time; its text is as it was."""
        self.job("SECRET\n\none\n")
        self.job("one\n\ntwo\n", run="")
        self.begins()
        doc_lead.accept("wisp", doc_lead.proposals("wisp")[0]["id"])
        self.job("SECRET\n\none\n\ntwo\n\nthree\n")
        self.assertEqual((self.now()[0], [p["reason"] for p in doc_lead.proposals("wisp")]), ("one\n\ntwo\n", ["before"]))

    def test_what_a_job_added_and_the_operator_took_away_stays_away_even_after_a_kill(self):
        """Bug guarded: killed between the version and the note of its text, the job went on from the one before."""
        self.job(TEXT)
        for step in ("_keep_job", "_forget_waiting", "_catch_up"):
            with self.subTest(step=step):
                added = f"one\n\ntwo\n\nthree\n\nadded {step}\n"
                run = self.begins()
                with mock.patch.object(doc_lead, step, side_effect=Killed), self.assertRaises(Killed):
                    self.job(added, run=run)
                self.assertEqual(self.now()[0], added)
                self.save(TEXT)
                self.job(added.replace("one", f"one {step}"))
                self.assertEqual((self.now(), self.waiting()), ((f"one {step}\n\ntwo\n\nthree\n",) * 2, []))
                self.mine(TEXT)
                self.job(TEXT)

    def test_an_answer_to_a_text_from_before_a_release_says_nothing_of_what_the_job_wrote_since(self):
        """Bug guarded: discarding it put an old text back as the job's last, and its next one undid an edit."""
        for answer in (doc_lead.discard, doc_lead.accept):
            with self.subTest(answer=answer.__name__):
                self.mine("his\n\ntwo\n\nthree\n")
                self.job("hers\n\ntwo\n\nthree\n")
                [old] = doc_lead.proposals("wisp")
                doc_lead.release("wisp", "plan.md")
                wrote = "hers\n\ntwo\n\nthree\n\nadded\n"
                self.doc(wrote)                                  # by the job, as into any file
                doc_history.observe("wisp", {"plan.md": docs.sha(wrote.encode())})
                self.save("hers\n\ntwo\n\nthree\n")
                doc_lead.lead("wisp", "plan.md")
                answer("wisp", old["id"])
                self.job(wrote.replace("two", two := f"TWO {answer.__name__}"), docs.sha(wrote.encode()))
                self.assertEqual((self.now(), self.waiting()), ((f"hers\n\n{two}\n\nthree\n",) * 2, []))
                doc_lead.release("wisp", "plan.md")
                doc_lead.lead("wisp", "plan.md")

    def test_a_text_of_a_document_deleted_for_good_is_never_given_to_the_next(self):
        w = self.writer()
        self.doc("secret\n")
        w.end(False)
        archive.trash(self.id)
        with mock.patch.object(doc_lead, "purged", side_effect=Killed), self.assertRaises(Killed):
            archive.purge(self.id)
        new = archive.add("wisp", "plan.md")
        self.assertEqual((new in doc_lead.states(), {p["doc"] for p in doc_lead.proposals("wisp")}), (False, {self.id}))
        archive.sync("wisp")
        self.assertEqual([p for k in doc_lead.KINDS for p in doc_lead._folder(k, archive.generation("wisp")).glob("*")
                          if "secret" in p.read_text()], [])

    def test_a_text_that_makes_an_empty_document_cannot_be_taken(self):
        self.save("a\nb\n")
        w = self.writer()
        self.save("b\n")
        self.doc("a\n")
        w.end(True)
        [p] = doc_lead.proposals("wisp")
        with self.assertRaises(docs.Refused):
            doc_lead.accept("wisp", p["id"])
        self.assertEqual((self.now()[0], len(self.waiting())), ("b\n", 1))

    def test_a_backup_is_put_back_though_a_folder_above_a_copy_is_a_link(self):
        self.doc("deep\n", "sub/deep.md")
        archive.add("wisp", "sub/deep.md")
        doc_lead.lead("wisp", "sub/deep.md")
        backup = archive.backup()
        folder = self.file("sub")
        folder.rename(self.base / "elsewhere")
        folder.symlink_to(self.base / "elsewhere")
        archive.restore(backup)
        self.assertEqual(doc_lead.leading("wisp"), {})
        self.assertEqual([p["reason"] for p in doc_lead.proposals("wisp")], ["unwritten"])
        self.assertEqual((self.base / "elsewhere" / "deep.md").read_text(), "deep\n")

    def test_a_file_half_written_by_a_kill_goes_with_the_document(self):
        self.job(TEXT)
        with mock.patch.object(doc_lead.os, "replace", side_effect=Killed), \
                mock.patch.object(doc_lead.Path, "unlink"), self.assertRaises(Killed):
            doc_lead._keep_job(archive.generation("wisp"), doc_lead.leading("wisp")["plan.md"], "report", {}, text="secret", n=1, since=1)
        gen = archive.generation("wisp")
        left = lambda: [p for p in doc_lead._folder("jobs", gen).iterdir() if "secret" in p.read_text()]
        self.assertEqual(len(left()), 1)
        archive.trash(self.id)
        archive.purge(self.id)
        self.assertEqual(left(), [])

    def test_a_suggestion_in_the_document_before_a_kill_is_known_to_be_accepted(self):
        for decision in ("reject", "accept"):
            with self.subTest(decision=decision):
                self.save(TEXT)
                comments.add_suggestions("wisp", "plan.md", docs.sha(TEXT.encode()), [{"old": "two", "new": "two two"}])
                tid = next(t["id"] for t in comments.threads("wisp", "plan.md") if t["state"] == "open")
                with mock.patch.object(comments, "_post", side_effect=Killed), self.assertRaises(Killed):
                    comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "accept")
                self.assertEqual(self.now()[0], "one\n\ntwo two\n\nthree\n")
                if decision == "reject":
                    with self.assertRaises(comments.Refused):
                        comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "reject")
                comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "accept")
                self.assertEqual(self.now()[0], "one\n\ntwo two\n\nthree\n")
                self.assertNotIn(tid, [t["id"] for t in comments.threads("wisp", "plan.md") if t["state"] == "open"])

    def test_two_edits_that_leave_nothing_wait(self):
        self.job("a\nb\n")
        for p in doc_lead.proposals("wisp"):
            doc_lead.accept("wisp", p["id"])
        self.save("b\n")
        self.job("a\n")
        self.assertEqual((self.now()[0], [t for t, _ in self.waiting()]), ("b\n", ["a\n"]))

    def test_a_document_that_keeps_changing_or_cannot_be_reached_holds_up_no_other(self):
        for rel in ("busy.md", "link.md"):
            self.doc("other\n", rel)
            archive.add("wisp", rel)
            doc_lead.lead("wisp", rel)
        self.doc("new\n", age=1000)
        self.doc("busy\n", "busy.md", age=0)
        self.file("link.md").unlink()
        self.file("link.md").symlink_to(self.file())
        doc_lead.sweep("wisp")
        self.assertEqual([p["path"] for p in doc_lead.proposals("wisp")], ["plan.md"])
        self.assertEqual(self.file("busy.md").read_text(), "busy\n")

    def test_a_version_that_history_lost_comes_back_from_the_archive_and_the_next_follows_it(self):
        blob = doc_history._folder("wisp", "plan.md") / "blobs" / docs.sha(TEXT.encode())
        blob.unlink()
        self.save("his\n")
        self.assertEqual((self.now(), blob.read_text()), (("his\n",) * 2, TEXT))

    def test_a_draft_that_changes_while_a_suggestion_is_accepted_keeps_all_of_it(self):
        comments.add_suggestions("wisp", "plan.md", docs.sha(TEXT.encode()), [{"old": "two", "new": "TWO"}])
        [tid] = [t["id"] for t in comments.threads("wisp", "plan.md")]
        w = self.writer()
        self.doc("draft\n\ntwo\n\nthree\n")
        catch_up = doc_lead._catch_up

        def late(*a):
            catch_up(*a)
            self.doc("draft\n\ntwo\n\nthree\n\nlate\n")
        with mock.patch.object(doc_lead, "_catch_up", late):
            comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "accept")
        w.end(True)
        self.assertEqual((self.now(), self.waiting()), (("draft\n\nTWO\n\nthree\n\nlate\n",) * 2, []))

    def test_a_job_that_meets_an_edit_waits_until_the_two_part_again(self):
        self.job(TEXT)
        self.save("one\n\nhis\n\nthree\n")
        self.job("one\n\nhers\n\nthree\n")
        self.assertEqual([p["reason"] for p in doc_lead.proposals("wisp")], ["conflict"])
        self.job("one\n\ntwo\n\nTHREE\n")                       # its newest text says it all
        self.assertEqual((self.now(), self.waiting()), (("one\n\nhis\n\nTHREE\n",) * 2, []))

    def test_a_job_killed_at_any_step_says_it_again_without_harm(self):
        self.job(TEXT)
        self.save("ONE\n\ntwo\n\nthree\n")
        for n, step in enumerate(("_keep_job", "_forget_waiting", "_catch_up")):
            text = f"one\n\ntwo\n\nthree {n}\n"
            run = self.begins()
            with mock.patch.object(doc_lead, step, side_effect=Killed), self.assertRaises(Killed):
                self.job(text, run=run)
            self.job(text)
            self.writer().end(True)
            self.assertEqual((self.now(), self.waiting()), ((f"ONE\n\ntwo\n\nthree {n}\n",) * 2, []))

    def test_a_text_is_taken_only_over_the_version_that_was_shown(self):
        w = self.writer()
        self.doc("hers\n")
        w.end(False)
        [p] = doc_lead.proposals("wisp")
        seen = docs.read("wisp", "plan.md")[1]
        with self.assertRaises(doc_lead.Changed):                # the same document, but taking it would make another
            doc_lead.accept("wisp", p["id"], doc_lead.seen(seen, "what was shown\n"))
        self.save("from the other device\n")
        with self.assertRaises(doc_lead.Changed):
            doc_lead.accept("wisp", p["id"], doc_lead.seen(seen, "hers\n"))
        self.assertEqual((self.now()[0], len(self.waiting())), ("from the other device\n", 1))
        doc_lead.release("wisp", "plan.md")
        with self.assertRaises(doc_lead.Changed):
            doc_lead.lead("wisp", "plan.md", self.id, seen)
        self.assertEqual(doc_lead.leading("wisp"), {})

    def test_a_waiting_text_stays_with_its_document_and_goes_with_it(self):
        w = self.writer()
        self.doc("secret\n")
        w.end(False)
        self.job("a job's secret\n")
        gen = archive.generation("wisp")
        doc_lead.release("wisp", "plan.md")
        self.file().rename(self.file("moved.md"))
        archive.moved(self.id, "moved.md")
        self.doc("another\n")
        other = archive.add("wisp", "plan.md")
        self.assertEqual({d: len(s["waiting"]) for d, s in doc_lead.states().items()}, {self.id: 2})
        self.assertEqual({p["path"] for p in doc_lead.proposals("wisp")}, {"moved.md"})
        doc_lead.lead("wisp", "plan.md")
        docs.remove("wisp", "plan.md", docs.sha(b"another\n"))
        archive.trash(other)
        archive.trash(self.id)
        archive.purge(self.id)
        kept = [p.read_text() for k in ("proposals", "aside", "jobs") for p in doc_lead._folder(k, gen).glob("*")]
        self.assertEqual([t for t in kept if "secret" in t or self.id in t], [])
        self.assertTrue(any("another" in t for t in kept))       # of the other document, which stays
        archive.purge(other)
        self.assertEqual([p for k in ("proposals", "aside", "jobs") for p in doc_lead._folder(k, gen).glob("*")], [])

    def test_a_backup_put_back_over_a_copy_that_cannot_be_read_keeps_the_operators_text(self):
        backup = archive.backup()
        self.save("his\n")
        for n, block in enumerate(self.blocks()):
            with self.subTest(n=n):
                block()
                archive.restore(backup)
                self.assertEqual((doc_lead.leading("wisp"), self.now()), ({}, ("his\n",) * 2))
                archive.sync("wisp")
                doc_lead.lead("wisp", "plan.md")

    def blocks(self):
        """What can stand in the place of the copy and is no document."""
        def folder():
            self.file().unlink()
            self.file().mkdir()
            (self.file() / "inside.txt").write_text("kept")

        def link():
            self.file().unlink()
            self.file().symlink_to(self.base / "elsewhere")

        def big():
            self.doc("x" * (2**20 + 1))
            self.enterContext(mock.patch.object(core, "FILE_READ_MAX_MB", 1))
        return folder, link, big

    def test_a_folder_a_link_or_a_huge_file_in_the_copys_place_blocks_nothing(self):
        for n, block in enumerate(self.blocks()):
            with self.subTest(n=n):
                block()
                doc_lead.release("wisp", "plan.md")
                self.assertEqual((doc_lead.leading("wisp"), self.now()), ({}, (TEXT,) * 2))
                self.assertEqual(len(list(self.file().parent.glob("set-aside-*"))), n + 1)
                doc_lead.lead("wisp", "plan.md")
        self.file().unlink()
        self.file().mkdir()
        archive.trash(self.id)
        archive.trash(self.id, False)
        self.assertEqual(self.now(), (TEXT,) * 2)
        doc_lead.lead("wisp", "plan.md")
        self.file().unlink()
        self.file().mkdir()
        with self.assertRaises(archive.Unsaved) as e:             # the huge file, a document of its own by now
            archive.retire("wisp")
        archive.retire("wisp", e.exception.token)
        self.assertEqual(archive.read(self.id)["text"], TEXT)

    def test_a_copy_that_becomes_a_link_costs_the_other_documents_nothing(self):
        self.doc("other\n", "other.md")
        archive.add("wisp", "other.md")
        doc_lead.lead("wisp", "other.md")
        w = self.writer()
        self.doc("other, better\n", "other.md", age=0)
        self.file().unlink()
        self.file().symlink_to(self.file("other.md"))
        with mock.patch.object(doc_lead, "FRESH_S", 0.01):
            w.end(True)
        self.assertEqual(docs.read("wisp", "other.md")[0], "other, better\n")
        self.writer().end(True)
        self.assertEqual((self.now(), self.waiting()), ((TEXT,) * 2, []))

    def test_a_damaged_last_version_is_read_from_elsewhere_or_lets_go(self):
        sha = docs.sha(TEXT.encode())
        blob = doc_history._folder("wisp", "plan.md") / "blobs" / sha
        blob.write_text("damaged")
        self.file().unlink()
        self.assertEqual(docs.read("wisp", "plan.md")[0], TEXT)   # the archive has it
        self.writer().end(True)
        self.assertEqual(self.now(), (TEXT,) * 2)
        with mock.patch.object(archive, "blob", side_effect=archive.Unavailable("damaged")):
            self.assertEqual(docs.read("wisp", "plan.md")[0], TEXT)       # the copy is it
            self.file().unlink()
            doc_lead.release("wisp", "plan.md")
        self.assertEqual(doc_lead.leading("wisp"), {})

    def test_a_text_that_is_no_text_is_refused_in_words(self):
        w = self.writer()
        self.file().write_bytes(b"\xff\xfe")
        w.end(False)
        [p] = doc_lead.proposals("wisp")
        with self.assertRaisesRegex(docs.Refused, "not valid UTF-8"):
            doc_lead.accept("wisp", p["id"])
        doc_lead.discard("wisp", p["id"])
        self.assertEqual(self.waiting(), [])

    def test_killed_just_after_a_merge_nothing_waits(self):
        w = self.writer()
        self.save("ONE\n\ntwo\n\nthree\n")
        self.doc("one\n\ntwo\n\nTHREE\n")
        with mock.patch.object(doc_lead, "_refresh", side_effect=Killed), self.assertRaises(Killed):
            w.end(True)
        self.writer().end(True)
        self.assertEqual((self.now(), self.waiting()), (("ONE\n\ntwo\n\nTHREE\n",) * 2, []))

    def test_a_second_text_found_by_the_delete_is_shown_too(self):
        w = self.writer()
        self.doc("first\n")
        w.end(False)
        agreed = archive.token(archive.unsaved("wisp"))
        w = self.writer()
        self.doc("second\n")
        w._f.close()                                              # killed: nobody has seen this one yet
        with self.assertRaises(archive.Unsaved) as e:
            archive.retire("wisp", agreed)
        [one] = e.exception.documents
        self.assertEqual(one["why"].count("waits for your decision"), 2)
        gen = archive.generation("wisp")
        archive.retire("wisp", e.exception.token)
        archive.forget_generation("wisp")
        self.assertEqual([p for k in ("proposals", "aside", "jobs", "writers") for p in doc_lead._folder(k, gen).glob("*")], [])

    def test_it_is_not_made_to_lead_while_the_instance_works(self):
        """Bug guarded: a cycle that began when nothing led was not registered, and its text then had no writer."""
        doc_lead.release("wisp", "plan.md")
        with runner.run_lock("wisp", wait=False), self.assertRaises(doc_lead.Unsettled):
            doc_lead.lead("wisp", "plan.md")
        with mock.patch("supervisor.alongside.active", return_value=True), self.assertRaises(doc_lead.Unsettled):
            doc_lead.lead("wisp", "plan.md")
        self.assertEqual(doc_lead.leading("wisp"), {})
        doc_lead.lead("wisp", "plan.md")

    def test_an_accepted_suggestion_is_in_the_document_whatever_becomes_of_the_rest(self):
        comments.add_suggestions("wisp", "plan.md", docs.sha(TEXT.encode()), [{"old": "two", "new": "TWO"}])
        [tid] = [t["id"] for t in comments.threads("wisp", "plan.md")]
        w = self.writer()
        self.doc("hers\n\ntwo\n\nthree\n")
        comments.decide_operator_suggestion("wisp", "plan.md", tid, 0, "accept")
        self.assertEqual(self.now(), ("one\n\nTWO\n\nthree\n", "hers\n\nTWO\n\nthree\n"))
        w.end(False)
        self.assertEqual((self.now(), len(self.waiting())), (("one\n\nTWO\n\nthree\n",) * 2, 1))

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
        self.assertEqual(len(doc_lead.waiting(gen)), 1)           # a delete stopped now has lost nothing
        archive.forget_generation("wisp")
        self.assertEqual(doc_lead.waiting(gen), [])               # the operator agreed to lose it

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

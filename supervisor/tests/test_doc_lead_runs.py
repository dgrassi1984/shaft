"""A leading document (doc_lead.py) through what really writes it: a job's publication and a reply, done or cut short."""
from __future__ import annotations

import os
import signal
import subprocess
import time
import unittest
from unittest import mock

from supervisor import archive, core, doc_history, doc_lead, docs, jobs, runner
from supervisor.tests.test_jobs import JobCase
from supervisor.tests.test_voice_session import WarmFixture

TEXT = "one\n\ntwo\n\nthree\n"


class Led:
    def lead(self):
        archive._taken.clear()
        self.file = self.root / "notes/docs/plan.md"
        self.file.parent.mkdir(parents=True, exist_ok=True)
        if not self.file.exists():
            self.file.write_text(TEXT)
        archive.add("wisp", "plan.md")
        doc_lead.lead("wisp", "plan.md")

    def save(self, text):
        docs.write("wisp", "plan.md", text, docs.read("wisp", "plan.md")[1])

    def now(self):
        return docs.read("wisp", "plan.md")[0], self.file.read_text()

    def waiting(self):
        return [doc_lead.proposal_text("wisp", p["id"]).decode() for p in doc_lead.proposals("wisp")]


class JobTest(Led, JobCase):
    def test_a_job_that_publishes_again_keeps_what_the_operator_changed(self):
        """Bug guarded: a job writes from its own last text, so it undid an edit made before it even began."""
        self.plugin("report", """
            import os
            def run():
                os.makedirs(".jobs/report", exist_ok=True)
                n = open(".jobs/report/n").read() if os.path.exists(".jobs/report/n") else ""
                open(".jobs/report/n", "w").write(n + "!")
                open(".jobs/report/plan.md", "w").write("one\\n\\ntwo\\n\\nthree" + n + "\\n")
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.lead()
        self.assertEqual(self.now(), (TEXT, TEXT))
        self.save("ONE\n\ntwo\n\nthree\n")
        for done in ("!", "!!"):                  # the second time the version that joined the two is the instance's
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
            self.assertEqual((self.now(), self.waiting()), ((f"ONE\n\ntwo\n\nthree{done}\n",) * 2, []))

    def test_a_line_the_operator_moved_is_not_put_back(self):
        """Bug guarded: the job published the operator's order, then its own again, and the move was lost without a word."""
        self.plugin("report", """
            def run():
                open(".jobs/report/plan.md", "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        later = self.root / ".jobs/report/next"
        later.parent.mkdir(parents=True, exist_ok=True)

        def run(text):
            later.write_text(text)
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        run(TEXT)
        self.lead()
        self.save(theirs := "three\n\none\n\ntwo\n")
        run(theirs)
        run(theirs + "\nfour\n")                                 # the order stays, so nothing is asked
        self.assertEqual((self.now()[0], self.waiting()), (theirs + "\nfour\n", []))
        run(TEXT + "\nfour\n")
        self.assertEqual((self.now()[0], self.waiting()), (theirs + "\nfour\n", [TEXT + "\nfour\n"]))
        [one] = doc_lead.proposals("wisp")
        self.assertEqual(one["reason"], "yours")
        # Bug guarded: taken out first, it was put back at its old place
        run("one\n\ntwo\n\nfour\n")
        run(TEXT + "\nfour\n")
        self.assertEqual((self.now()[0], self.waiting()), ("one\n\ntwo\n\nfour\n", [TEXT + "\nfour\n"]))

    def test_which_lines_changed_places(self):
        order = lambda a, b: tuple("".join(sorted(x for x in set(a) if doc_lead._key(x) in found))
                                   for found in doc_lead._order("\n".join(a), "\n".join(b)))
        for a, b, want in (("abcd", "dabc", ("d", "abcd")), ("abc", "abc", ("", "")), ("abc", "axbyc", ("", "")), ("abc", "ca", ("a", "ac")),
                           ("cabx", "xcabx", ("", "")), ("xcab", "xcabx", ("", "")), ("xaxb", "axxb", ("x", "ax")), ("", "a", ("", ""))):
            with self.subTest(a=a, b=b):
                self.assertEqual(order(a, b), want)

    def test_a_moved_line_written_twice_does_not_go_back(self):
        """Bug guarded: written again at its old place, and then taken away from where the operator had put it."""
        self.plugin("report", """
            def run():
                open(".jobs/report/plan.md", "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        later = self.root / ".jobs/report/next"
        later.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "notes/docs/plan.md"

        def run(text):
            later.write_text(text)
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        run("one\n\ntwo\n\nthree\n")
        self.lead()
        self.save("three\n\none\n\ntwo\n")
        run("three\n\none\n\ntwo\n")
        run(twice := "three\n\none\n\ntwo\n\nthree\n")
        self.assertEqual((self.now()[0], self.waiting()), (twice, []))
        run("one\n\ntwo\n\nthree\n")
        self.assertEqual((self.now()[0], self.waiting()), (twice, ["one\n\ntwo\n\nthree\n"]))

    def test_the_order_is_looked_at_only_where_the_operator_wrote(self):
        """Bug guarded: a long history of a job's own long texts took over ten seconds, and its next one waited."""
        rows = [{"id": i, "sha": str(i), "by": "wisp"} for i in range(1, 40)]
        looked = []
        with mock.patch.object(doc_lead, "_base_text", lambda n, r, sha: f"at {sha}\n"), \
                mock.patch.object(doc_lead, "_order", lambda a, b: (looked.append(b), (set(), set()))[1]), \
                mock.patch.object(doc_lead.archive, "began_again", lambda doc: False):
            self.assertEqual(doc_lead._yours("wisp", "g", "plan.md", {"doc": "d", "era": ""}, rows, "at 39\n", "at 40\n",
                                             float("inf")), "")
        self.assertEqual(looked, ["at 40\n"])

    def test_an_accepted_move_does_not_give_up_another_line(self):
        """Bug guarded: the line that the accepted one went past was the job's to move again."""
        self.plugin("report", """
            def run():
                open(".jobs/report/plan.md", "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        later = self.root / ".jobs/report/next"
        later.parent.mkdir(parents=True, exist_ok=True)
        text = lambda order: "\n\n".join({"A": "one", "B": "two", "C": "three", "D": "four"}[x] for x in order) + "\n"

        def run(order):
            later.write_text(text(order))
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.file = self.root / "notes/docs/plan.md"
        run("ABCD")
        self.lead()
        self.save(text("CABD"))
        self.save(text("CADB"))                                  # D is theirs too, so the job's move of it asks
        run("CADB")
        run("DCAB")
        [waits] = doc_lead.proposals("wisp")
        doc_lead.accept("wisp", waits["id"])
        self.assertEqual(self.now()[0], text("DCAB"))
        run("DCAB")
        run("DABC")
        self.assertEqual((self.now()[0], self.waiting()), (text("DCAB"), [text("DABC")]))

    def test_a_job_that_was_running_when_the_operator_answered_waits(self):
        """Bug guarded: a line that the operator kept from a waiting text went away with the run that was going on."""
        self.plugin("report", """
            import os
            def run():
                open(".jobs/report/plan.md", "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        later = self.root / ".jobs/report/next"
        later.parent.mkdir(parents=True, exist_ok=True)
        later.write_text(TEXT)
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.lead()
        self.save("ONE\n\ntwo\n\nthree\n")
        later.write_text(risk := "uno\n\ntwo\n\nRisk: supplier delay\n\nthree\n")
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.assertEqual(self.waiting(), [risk])
        later.write_text(late := "one\n\ntwo\n\nthree, late\n")
        publish = jobs._publish

        def answered(*a):
            self.save(kept := "ONE\n\ntwo\n\nRisk: supplier delay\n\nthree\n")
            doc_lead.discard("wisp", doc_lead.proposals("wisp")[0]["id"])
            done = publish(*a)
            self.assertEqual((self.now(), self.waiting()), ((kept, kept), [late]))
            return done
        with mock.patch.object(jobs, "_publish", answered):
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        for n, reason in enumerate(("before", "conflict")):                # until it is answered the next may go on from it
            later.write_text(text := f"uno\n\ntwo\n\nRisk: supplier delay\n\nthree, later {n}\n")
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
            self.assertEqual((self.waiting(), doc_lead.proposals("wisp")[0]["reason"]), ([text], reason))
            doc_lead.discard("wisp", doc_lead.proposals("wisp")[0]["id"])

    def test_a_kill_between_two_documents_forgets_neither(self):
        """Bug guarded: the second one's mark replaced the first's, which then passed for published as before."""
        self.plugin("report", """
            def run():
                text = open(".jobs/report/next").read()
                for name in ("plan", "other"):
                    open(f".jobs/report/{name}.md", "w").write(text)
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md", "notes/docs/other.md": "other.md"}})
        later = self.root / ".jobs/report/next"
        later.parent.mkdir(parents=True, exist_ok=True)
        later.write_text(TEXT)
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.lead()
        later.write_text("one\n\ntwo\n\nFOUR\n")
        put = jobs._put_document

        def killed(name, root, target, *a):
            if target.endswith("other.md"):
                raise KeyboardInterrupt
            return put(name, root, target, *a)
        with mock.patch.object(jobs, "_put_document", killed), self.assertRaises(KeyboardInterrupt):
            jobs.run("wisp", "report")
        self.assertIn("FOUR", self.now()[0])
        later.write_text(TEXT)
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        # Not taken for published; it waits, as it may go on from what the killed run had read
        self.assertEqual(self.waiting(), [TEXT])

    def test_what_a_failed_run_left_from_before_the_document_led_again_waits(self):
        """Bug guarded: the next run went on from it and passed for one that had just begun."""
        self.plugin("report", """
            import os
            def run():
                left = ".jobs/report/left"
                if not os.path.exists(left):
                    open(left, "w").write(open("notes/docs/plan.md").read())
                    raise SystemExit(1)
                open(".jobs/report/plan.md", "w").write(open(left).read() + "\\nmore\\n")
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        self.save("SECRET\n\none\n")
        self.lead()
        self.assertEqual(jobs.run("wisp", "report"), 1, self.rows())
        self.save("one\n\nRisk: supplier delay\n")
        doc_lead.release("wisp", "plan.md")
        self.lead()
        jobs.mark_fixed("wisp", "report", "it is well now")
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.assertEqual((self.now()[0], self.waiting()),
                         ("one\n\nRisk: supplier delay\n", ["SECRET\n\none\n\nmore\n"]))

    def test_a_job_killed_before_it_said_what_it_had_published_publishes_the_same_again(self):
        """Bug guarded: it went back to its text from before the kill, which passed for published already."""
        self.plugin("report", """
            def run():
                open(".jobs/report/plan.md", "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        later = self.root / ".jobs/report/next"
        later.parent.mkdir(parents=True, exist_ok=True)
        later.write_text(TEXT)
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.lead()
        later.write_text("one\n\ntwo\n\nFOUR\n")
        update = jobs._update

        def killed(*a, **k):
            if k.get("published"):
                raise KeyboardInterrupt
            return update(*a, **k)
        with mock.patch.object(jobs, "_update", killed), self.assertRaises(KeyboardInterrupt):
            jobs.run("wisp", "report")
        self.assertIn("FOUR", self.now()[0])
        later.write_text(TEXT)
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        # Not taken for published; it waits, as it may go on from what the killed run had read
        self.assertEqual(self.waiting(), [TEXT])

    def test_what_goes_wrong_while_the_start_is_noted_never_stops_a_job(self):
        self.plugin("report", "def run():\n    return 'done'\n",
                    schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        self.lead()
        with mock.patch.object(doc_lead, "job_begins", side_effect=OSError("disk")):
            self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())

    def test_what_stands_where_a_job_publishes_is_a_version_first(self):
        """Bug guarded: a job's text took the place of a cycle's draft, which was then nowhere. Also of a document that
        does not lead."""
        self.plugin("report", """
            import os
            def run():
                os.makedirs(".jobs/report", exist_ok=True)
                open(".jobs/report/plan.md", "w").write("the job's\\n")
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/docs/plan.md": "plan.md"}})
        file = self.root / "notes/docs/plan.md"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("a draft\n")
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        self.assertEqual(file.read_text(), "the job's\n")
        self.assertEqual([doc_history.version("wisp", "plan.md", v["id"])["text"] for v in doc_history.versions("wisp", "plan.md")],
                         ["the job's\n", "a draft\n"])

    def test_a_draft_that_cannot_be_a_version_stays_beside_what_a_job_publishes(self):
        file = self.root / "notes/docs/plan.md"
        file.parent.mkdir(parents=True, exist_ok=True)
        put = lambda text: jobs._put_document("wisp", self.root, "notes/docs/plan.md", text.encode(), "report", "")
        kept = lambda: sorted(p.read_text()[:9] for p in file.parent.glob("set-aside-*"))
        file.write_text("too big" * 50000)
        put("one\n")
        self.assertEqual((file.read_text(), kept()), ("one\n", ["too bigto"]))
        file.write_text("draft 1")
        with mock.patch.object(doc_history, "observe"):            # it could not be written, or the draft changed after
            put("two\n")
        self.assertEqual((file.read_text(), kept()), ("two\n", ["draft 1", "too bigto"]))
        doc_history.observe("wisp", {"plan.md": docs.sha(b"two\n")})
        put("three\n")
        self.assertEqual((file.read_text(), len(kept()), [p.name for p in file.parent.glob(".*")]), ("three\n", 2, []))
        file.write_text("draft 2")
        with mock.patch.object(doc_history, "observe"), mock.patch.object(doc_lead, "keep_unknown", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):              # killed between the two renames
            put("four\n")
        put("five\n")                                          # its publisher is this live process: it may not be done
        self.assertEqual((kept(), len(list(file.parent.glob(".*")))), (["draft 1", "too bigto"], 1))
        with mock.patch.object(jobs, "_gone", return_value=True):
            put("six\n")
        self.assertEqual((file.read_text(), kept(), [p.name for p in file.parent.glob(".*")]),
                         ("six\n", ["draft 1", "draft 2", "too bigto"], []))

    def test_a_file_that_appears_while_a_job_publishes_is_kept(self):
        file = self.root / "notes/docs/new.md"
        file.parent.mkdir(parents=True, exist_ok=True)
        real = doc_lead._renamed

        def renamed(source, fd, base, how, *rest):
            done = real(source, fd, base, how, *rest)
            if not done and not file.exists():                   # right after the look that found nothing there
                file.write_text("just written")
            return done

        with mock.patch.object(doc_lead, "_renamed", renamed):
            jobs._put_document("wisp", self.root, "notes/docs/new.md", b"the job's", "report", "")
        self.assertEqual((file.read_text(), [p.read_text() for p in file.parent.glob("set-aside-*")]),
                         ("the job's", ["just written"]))

    def test_two_texts_set_aside_at_once_get_two_names(self):
        folder = self.root / "notes/docs"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "a").write_text("first")
        (folder / "b").write_text("second")
        fd = os.open(folder, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with mock.patch.object(doc_lead, "_beside", side_effect=["x.md", "x.md", "y.md"]):
            self.assertEqual([doc_lead._out_of_the_way(fd, n, "plan.md") for n in "ab"], ["x.md", "y.md"])
        self.assertEqual([(folder / n).read_text() for n in ("x.md", "y.md")], ["first", "second"])


class ReplyTest(Led, WarmFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.root / "shaft").mkdir()
        (self.root / ".git").touch()
        self.enterContext(mock.patch.object(core, "INSTANCES", self.tmp / "instances"))
        self.lead()

    def test_a_replys_text_counts_once_it_is_done_and_waits_when_it_was_cut_short(self):
        s = self.warm()
        code, _ = self.ask(s, "hello", on_event=lambda ev: ev["type"] == "content" and self.file.write_text("done\n"))
        self.assertIsNone(code)
        self.assertEqual((self.now(), self.waiting()), (("done\n",) * 2, []))
        with mock.patch.object(runner, "CYCLE_TIMEOUT_S", 0.5), mock.patch.object(runner, "journal_note"):
            s.typed = True
            self.assertEqual(s.reply({"talk_id": s.talk_id, "messages": [{"role": "user", "content": "deaf"}]},
                                     lambda ev: None, lambda *a: self.file.write_text("half\n")), 124)
        self.assertEqual((self.now(), self.waiting()), (("done\n",) * 2, ["half\n"]))

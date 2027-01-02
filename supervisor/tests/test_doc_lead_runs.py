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

    def test_a_job_runs_once_at_a_time(self):
        """Bug guarded: two runs of a job wrote one file, and the text of the earlier passed for the later's."""
        self.plugin("report", "def run():\n    return ''\n", schedule={"every_minutes": 60})
        with jobs._slot("run-wisp-report"):
            self.assertEqual(jobs.run("wisp", "report"), 3)
        self.assertEqual(self.rows()[-1]["skipped"], "it is running already")
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())

    def test_what_a_killed_run_left_at_work_ends_before_the_next(self):
        """Bug guarded: the plugin outlived its supervisor, and the next run published what it wrote as its own."""
        self.plugin("report", """
            import os, time
            def run():
                if os.path.exists(".jobs/report/go"):
                    return ""
                open(".jobs/report/pid", "w").write(str(os.getpid()))
                time.sleep(60)
            """, schedule={"every_minutes": 60})
        said = self.root / ".jobs/report/pid"
        supervisor = os.fork()
        if not supervisor:
            try:
                jobs.run("wisp", "report")
            finally:
                os._exit(0)
        try:
            for _ in range(200):
                if said.exists() and said.read_text():
                    break
                time.sleep(0.1)
            left = int(said.read_text())
        finally:
            os.kill(supervisor, signal.SIGKILL)
            os.waitpid(supervisor, 0)
        os.kill(left, 0)                                         # it goes on
        with jobs._slot("run-wisp-report") as free:
            self.assertIsNone(free)
        (self.root / ".jobs/report/go").write_text("")
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        for _ in range(50):
            try:
                os.kill(left, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("the plugin of the killed run is still at work")

    def test_only_the_jobs_own_plugin_is_ended(self):
        """Bug guarded: the number of a run long over was another process's by then."""
        other = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        try:
            with jobs._slot("run-wisp-report") as mine:
                mine.write(str(other.pid))
                mine.flush()
                jobs._end_left_over("wisp", "report")
                self.assertIsNone(other.poll())
            with jobs._slot("run-wisp-report"):                  # and the number goes with the next
                self.assertEqual((jobs._dir() / "run-wisp-report.lock").read_text(), "")
        finally:
            other.kill()
            other.wait()

    def test_what_a_job_starts_ends_with_it(self):
        """Bug guarded: a process that the plugin left behind wrote its file for the next run to publish."""
        self.plugin("report", """
            import subprocess
            def run():
                left = subprocess.Popen(["/bin/sleep", "60"], stdin=-3, stdout=-3, stderr=-3)
                open(".jobs/report/pid", "w").write(str(left.pid))
                return ""
            """, schedule={"every_minutes": 60})
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())
        left = int((self.root / ".jobs/report/pid").read_text())
        for _ in range(50):
            try:
                os.kill(left, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail("it is still at work")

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
        self.assertEqual((self.now(), self.waiting()), ((TEXT, TEXT), []))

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
        self.assertEqual((self.now(), self.waiting()), ((TEXT, TEXT), []))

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

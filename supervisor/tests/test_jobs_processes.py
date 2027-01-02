"""One run of a job at a time, whatever was killed, and what a run leaves behind (jobs.py)."""
from __future__ import annotations

import os
import signal
import subprocess
import time
import unittest
from unittest import mock

from supervisor import jobs
from supervisor.tests.test_jobs import JobCase


class JobProcessesTest(JobCase):
    def test_a_job_runs_once_at_a_time(self):
        """Bug guarded: two runs of a job wrote one file, and the text of the earlier passed for the later's."""
        self.plugin("report", "def run():\n    return ''\n", schedule={"every_minutes": 60})
        with jobs._slot("run", "wisp", "report"):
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
        with jobs._slot("run", "wisp", "report") as free:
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
            with jobs._slot("run", "wisp", "report") as mine:
                file = jobs._slot_file("run", "wisp", "report")
                for boot, later in ((jobs._boot(), 60), ("before the Mac was started again", 0), ("", 0)):
                    with self.subTest(boot=boot):
                        file.write_text(f"{other.pid} {boot}")
                        os.utime(file, (time.time() + later, time.time() + later))
                        jobs._end_left_over("wisp", "report")
                        self.assertIsNone(other.poll())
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

    def test_one_in_a_session_of_its_own_that_holds_the_output_does_not_hold_the_run(self):
        """Bug guarded: past its limit the run went on waiting for the end of an output that another still held."""
        self.plugin("report", """
            import subprocess, time
            def run():
                left = subprocess.Popen(["/bin/sleep", "40"], start_new_session=True)
                open(".jobs/report/pid", "w").write(str(left.pid))
                time.sleep(60)
            """, schedule={"every_minutes": 60})
        began = time.monotonic()
        with mock.patch.object(jobs, "TIMEOUT_S", 3), mock.patch.object(jobs, "LAST_WORDS_S", 1):
            self.assertEqual(jobs.run("wisp", "report"), 1)
        os.kill(int((self.root / ".jobs/report/pid").read_text()), signal.SIGKILL)
        self.assertLess(time.monotonic() - began, 30)
        self.assertTrue(self.rows()[-1]["timed_out"])

    def test_what_a_finished_job_gave_stays_when_another_holds_its_output(self):
        """Bug guarded: nothing was left to stop, the system refused, and the run ended with an error and no row in the log."""
        self.plugin("report", """
            import subprocess
            def run():
                left = subprocess.Popen(["/bin/sleep", "40"], start_new_session=True)
                open(".jobs/report/pid", "w").write(str(left.pid))
                open(".jobs/report/out.md", "w").write("done")
                return "all done"
            """, schedule={"every_minutes": 60, "publishes": {"notes/report.md": "out.md"}})
        with mock.patch.object(jobs, "TIMEOUT_S", 5), mock.patch.object(jobs, "LAST_WORDS_S", 1):
            self.assertEqual(jobs.run("wisp", "report"), 0)
        os.kill(int((self.root / ".jobs/report/pid").read_text()), signal.SIGKILL)
        row = self.rows()[-1]
        self.assertEqual((row["exit"], row["timed_out"], row["published"], row["delivered"]), (0, False, ["notes/report.md"], True))
        self.assertEqual((self.root / "notes/report.md").read_text(), "done")

    def test_what_a_killed_run_started_ends_without_its_first_process(self):
        """Bug guarded: the plugin was over by then, its slot was free, and what it had started wrote beside the next run."""
        first = subprocess.Popen(["/bin/sh", "-c", "sleep 60 & echo $!"], start_new_session=True, stdout=subprocess.PIPE)
        left = int(first.stdout.readline())
        first.wait()
        file = jobs._slot_file("run", "wisp", "report")
        file.parent.mkdir(parents=True)
        file.write_text(f"{first.pid} {jobs._boot()}")
        try:
            jobs._end_left_over("wisp", "report")
            for _ in range(50):
                try:
                    os.kill(left, 0)
                except ProcessLookupError:
                    return
                time.sleep(0.1)
            self.fail("it is still at work")
        finally:
            first.stdout.close()

    def test_a_stop_loses_neither_the_plugin_nor_what_it_gave(self):
        """Bug guarded: asked to stop as the plugin started, it left it at work; once the plugin was over, it lost the result."""
        self.plugin("report", "import time\ndef run():\n    time.sleep(0 if open('.jobs/report/go').read() else 60)\n    return 'hello'\n",
                    schedule={"every_minutes": 60})
        go = self.root / ".jobs/report/go"
        go.parent.mkdir(parents=True, exist_ok=True)
        started, popen, usual = [], subprocess.Popen, signal.getsignal(signal.SIGTERM)

        def starting(*a, **k):
            proc = popen(*a, **k)
            if k.get("pass_fds"):
                started.append(proc)
                signal.raise_signal(signal.SIGTERM)
            return proc
        go.write_text("")
        with mock.patch.object(subprocess, "Popen", starting), self.assertRaises(KeyboardInterrupt):
            jobs.run("wisp", "report")
        self.assertEqual(started[0].returncode, -signal.SIGKILL)
        self.assertEqual(jobs._slot_file("run", "wisp", "report").read_text(), "")
        go.write_text("go")
        outcome = jobs._outcome

        def over(*a):
            signal.raise_signal(signal.SIGTERM)
            return outcome(*a)
        with mock.patch.object(jobs, "_outcome", over):
            self.assertEqual(jobs.run("wisp", "report"), 0)
        self.assertTrue(self.rows()[-1]["delivered"])
        self.assertIs(signal.getsignal(signal.SIGTERM), usual)

    def test_a_run_that_began_while_the_last_was_being_looked_for_is_not_ended(self):
        """Bug guarded: of three started together one found the slot taken, and ended the run that had it by then."""
        healthy = subprocess.Popen(["/bin/sh", "-c", "sleep 60"], start_new_session=True)
        said, run = [], subprocess.run

        def looked(*a, **k):
            jobs._update("wisp", "report", running="now", pid=os.getpid())         # it said so before it wrote its number
            said.append(1)
            return run(*a, **k)
        try:
            with jobs._slot("run", "wisp", "report") as mine:
                mine.write(f"{healthy.pid} {jobs._boot()}")
                mine.flush()
                with mock.patch.object(subprocess, "run", looked):
                    jobs._end_left_over("wisp", "report")
                self.assertTrue(said)
                self.assertIsNone(healthy.poll())
                jobs._update("wisp", "report", running=None, pid=None)
                jobs._end_left_over("wisp", "report")            # and with nobody at it, it is what was left
                self.assertEqual(healthy.wait(5), -signal.SIGKILL)
        finally:
            healthy.kill()
            healthy.wait()

    def test_two_jobs_never_share_a_slot(self):
        """Bug guarded: `a-b` with `c` and `a` with `b-c` had one file."""
        with jobs._slot("run", "a-b", "c") as one, jobs._slot("run", "a", "b-c") as other, jobs._slot("long", "a") as long:
            self.assertTrue(one and other and long)


class PublishedTest(JobCase):
    def setUp(self):
        super().setUp()
        self.plugin("report", """
            def run():
                open(".jobs/report/out.md", "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/report.md": "out.md"}})
        self.next, self.file = self.root / ".jobs/report/next", self.root / "notes/report.md"
        self.next.parent.mkdir(parents=True, exist_ok=True)

    def run_with(self, text):
        self.next.write_text(text)
        self.assertEqual(jobs.run("wisp", "report"), 0, self.rows())

    def test_a_write_that_failed_does_not_cost_an_edit_by_hand(self):
        """Bug guarded: after it the text from before was published again, over the edit."""
        self.run_with("A")
        self.file.write_text("A, by hand")
        with mock.patch.object(jobs, "_replace_beneath", side_effect=OSError("disk")):
            self.run_with("B")
        self.run_with("A")
        self.assertEqual(self.file.read_text(), "A, by hand")
        self.assertIsNone(jobs.entry("wisp", "report").get("publishing"))
        self.run_with("C")
        self.assertEqual(self.file.read_text(), "C")

    def test_the_same_text_again_after_a_kill_does_not_cost_an_edit_by_hand(self):
        """Bug guarded: the text that the killed run had put there passed for a new one, over what was edited since."""
        for first in (None, "E", "A"):                           # E: a file that was there and no job's
            for edited in ("by hand", "deleted", "before", "back"):
                with self.subTest(first=first, edited=edited):
                    self.file.unlink(missing_ok=True)
                    jobs._update("wisp", "report", published=None, publishing=None)
                    if first == "A":
                        self.run_with(first)
                    elif first:
                        self.file.write_text(first)
                    update, put = jobs._update, jobs._put_document

                    def killed(*a, **k):
                        if k.get("published"):
                            raise KeyboardInterrupt
                        return update(*a, **k)
                    self.next.write_text("B")
                    early = mock.patch.object(jobs, "_put_document", side_effect=KeyboardInterrupt) if edited == "before" \
                        else mock.patch.object(jobs, "_update", killed)
                    with early, self.assertRaises(KeyboardInterrupt):
                        jobs.run("wisp", "report")
                    self.assertIs(jobs._put_document, put)
                    if edited == "by hand":
                        self.file.write_text("B, by hand")
                    elif edited == "deleted":
                        self.file.unlink()
                    elif edited == "back":
                        self.file.write_text(first or "")
                    self.run_with("B")
                    # With none before, a file that is not there may never have been
                    want = {"by hand": "B, by hand", "before": "B", "back": first or ""}.get(edited, None if first else "B")
                    self.assertEqual(self.file.read_text() if self.file.exists() else None, want)
                    self.assertIsNone(jobs.entry("wisp", "report").get("publishing"))
                    self.run_with("B")
                    self.assertEqual(self.file.read_text() if self.file.exists() else None, want)
                    self.run_with("C")
                    self.assertEqual(self.file.read_text(), "C")

    def killed_at(self, text, *, written):
        self.next.write_text(text)
        update = jobs._update

        def killed(*a, **k):
            if k.get("published"):
                raise KeyboardInterrupt
            return update(*a, **k)
        at = mock.patch.object(jobs, "_update", killed) if written else mock.patch.object(jobs, "_put_document", side_effect=KeyboardInterrupt)
        with at, self.assertRaises(KeyboardInterrupt):
            jobs.run("wisp", "report")

    def test_two_kills_with_two_texts(self):
        """Bug guarded: what stood before the second text passed for what stood before the first, and the edit was lost."""
        for then, want in (("B", "by hand"), ("C", "C"), ("A", "by hand")):
            with self.subTest(then=then):
                self.run_with("A")
                self.killed_at("B", written=True)
                self.file.write_text("by hand")
                self.killed_at("C", written=False)
                self.run_with(then)
                self.assertEqual(self.file.read_text(), want)
                self.assertEqual([jobs.entry("wisp", "report").get(k) for k in ("publishing", "standing")], [None, None])
                self.run_with("D")

    def test_an_earlier_text_put_back_by_hand_after_two_kills(self):
        """Bug guarded: it was one the job had tried to write, so it did not count as the operator's."""
        self.run_with("A")
        self.killed_at("B", written=False)
        self.killed_at("C", written=True)
        self.file.write_text("B")
        self.run_with("C")
        self.assertEqual(self.file.read_text(), "B")

    def test_a_kill_under_a_version_that_did_not_say_what_stood_there(self):
        for stands, want in (("A", "B"), ("by hand", "by hand")):
            with self.subTest(stands=stands):
                self.run_with("A")
                self.killed_at("B", written=False)
                jobs._update("wisp", "report", standing=None)
                self.file.write_text(stands)
                self.run_with("B")
                self.assertEqual(self.file.read_text(), want)
                self.run_with("D")

    def test_a_job_that_publishes_no_more_leaves_no_doubt(self):
        self.killed_at("B", written=False)
        jobs._publish("wisp", self.root, {"plugin": "report", "publishes": {}})
        self.assertEqual([jobs.entry("wisp", "report").get(k) for k in ("publishing", "standing")], [None, None])

    def test_a_folder_in_the_way_when_it_was_killed(self):
        """Bug guarded: once the folder was gone the text passed for published, and never was."""
        self.file.mkdir()
        self.killed_at("B", written=False)
        self.file.rmdir()
        self.run_with("B")
        self.assertEqual(self.file.read_text(), "B")

    def test_a_kill_at_the_second_file_costs_no_edit_of_the_first(self):
        """Bug guarded: what was known of the first was said only after the last, so a second kill lost it again."""
        self.plugin("report", """
            def run():
                for name in ("out.md", "more.md"):
                    open(".jobs/report/" + name, "w").write(open(".jobs/report/next").read())
                return ""
            """, schedule={"every_minutes": 60, "publishes": {"notes/report.md": "out.md", "notes/more.md": "more.md"}})
        self.run_with("A")
        put = jobs._put_document

        def killed(name, root, target, *a):
            if target == "notes/more.md":
                raise KeyboardInterrupt
            return put(name, root, target, *a)
        self.next.write_text("B")
        for _ in range(3):
            with mock.patch.object(jobs, "_put_document", killed), self.assertRaises(KeyboardInterrupt):
                jobs.run("wisp", "report")
            self.file.write_text("by hand")
        self.run_with("B")
        self.assertEqual((self.file.read_text(), (self.root / "notes/more.md").read_text()), ("by hand", "B"))

    def test_a_kill_before_it_said_what_it_had_published(self):
        """Bug guarded: B stayed for good, since A passed for published."""
        for edited in (False, True, "deleted"):
            with self.subTest(edited=edited):
                self.file.unlink(missing_ok=True)
                jobs._update("wisp", "report", published=None)
                self.run_with("A")
                update = jobs._update

                def killed(*a, **k):
                    if k.get("published"):
                        raise KeyboardInterrupt
                    return update(*a, **k)
                self.next.write_text(f"B{edited}")
                with mock.patch.object(jobs, "_update", killed), self.assertRaises(KeyboardInterrupt):
                    jobs.run("wisp", "report")
                self.assertEqual(self.file.read_text(), f"B{edited}")
                if edited == "deleted":
                    self.file.unlink()
                elif edited:
                    self.file.write_text("by hand")
                self.run_with("A")
                self.assertEqual(self.file.read_text() if self.file.exists() else "deleted",
                                 {False: "A", True: "by hand"}.get(edited, edited))
                if edited:                                       # bug guarded: put there by hand later, it was replaced
                    self.file.write_text(f"B{edited}")
                    self.run_with("A")
                    self.assertEqual(self.file.read_text(), f"B{edited}")


if __name__ == "__main__":
    unittest.main()

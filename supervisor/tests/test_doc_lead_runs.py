"""A leading document (doc_lead.py) through what really writes it: a job's publication and a reply, done or cut short."""
from __future__ import annotations

import unittest
from unittest import mock

from supervisor import archive, core, doc_lead, docs, jobs, runner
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
        self.assertEqual(list(doc_lead._folder("writers", archive.generation("wisp")).iterdir()), [])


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

"""Who writes a leading document while the operator does something to it, and which rule keeps what they did (doc_lead.py).

RULES is the whole table: a writer, an act of the operator's, the rule. Every pair is played with a writer that read the
document before the act and writes after it. The act always takes SECRET away and adds the line RISK; whatever the writer
then writes, SECRET is not back, RISK is there, and the writer's own words are in the document or wait for the operator."""
from __future__ import annotations

from supervisor import doc_lead, docs
from supervisor.tests import test_doc_lead

RISK = "Risk: supplier delay"
OLD, NEW = "SECRET\n\nbody\n\nend\n", f"body\n\n{RISK}\n\nend\n"
# What one that read before the act may write: the old document, one without the new line, one with both
TEXTS = tuple(f"{t}, more\n" for t in ("SECRET\n\nbody\n\nend", "body\n\nend", f"SECRET\n\nbody\n\n{RISK}\n\nend"))

MERGED = "its start is kept: brought together from that version, or it waits where that is not sure"
OWN = "its last text counted before it began: brought together from that one, or it waits where that is not sure"
LATE = "it began before the operator's answer: it waits"
REFUSED = "the act is refused while it is at work"
FILE = "the document does not lead any more: the job writes the file, and history has what was there"
AGAIN = "it began before the document led this time: it waits"
SEEN = "a save says which version it was made on: refused when that is not the last"

ACTS = "edit", "undo", "accept", "discard", "release", "lead again"
RULES = {
    "cycle": dict(zip(ACTS, (MERGED, MERGED, MERGED, MERGED, REFUSED, REFUSED), strict=True)),
    "reply beside a cycle": dict(zip(ACTS, (MERGED, MERGED, MERGED, MERGED, REFUSED, REFUSED), strict=True)),
    "job": dict(zip(ACTS, (OWN, OWN, LATE, LATE, FILE, AGAIN), strict=True)),
    "another job": dict(zip(ACTS, (OWN, OWN, OWN, OWN, FILE, AGAIN), strict=True)),
    "another device": dict(zip(ACTS, (SEEN,) * 6, strict=True)),
}


class CrossingsTest(test_doc_lead.LeadTest):
    """The helpers of LeadTest, none of its tests."""

    def played(self, act):
        """The document as it is before the act, and the act."""
        for p in doc_lead.proposals("wisp"):
            doc_lead.discard("wisp", p["id"])
        if act == "undo":
            self.save(NEW)
        self.save(OLD)
        for job in ("report", "other"):
            self.job(OLD, job=job)                               # its last text that counted
        if act in ("accept", "discard"):
            self.job(NEW, run="")
        self.assertEqual((self.now(), [t for t, _ in self.waiting()]),
                         ((OLD, OLD), [NEW] if act in ("accept", "discard") else []))

        def do():
            pid = next((p["id"] for p in doc_lead.proposals("wisp")), None)
            if act == "accept":
                doc_lead.accept("wisp", pid)
            elif act in ("edit", "undo"):
                self.save(NEW)
            elif act == "discard":                               # its line copied by hand
                self.save(NEW)
                doc_lead.discard("wisp", pid)
            else:
                doc_lead.release("wisp", "plan.md")
                self.save(NEW)
                if act == "lead again":
                    doc_lead.lead("wisp", "plan.md")
        return do

    def check(self, text):
        now, waits = self.now()[0], [t for t, _ in self.waiting()]
        self.assertNotIn("SECRET", now)
        self.assertIn(RISK, now)
        self.assertTrue("more" in now or text in waits, (now, waits))

    def each(self, play, *writers):
        for writer in writers:
            for act, rule in RULES[writer].items():
                for text in TEXTS:
                    with self.subTest(writer=writer, act=act, text=text):
                        play(writer, act, rule, text)

    def test_a_cycle_and_a_reply(self):
        def play(writer, act, rule, text):
            do = self.played(act)
            w = [self.writer() for _ in range(1 if writer == "cycle" else 2)]
            if rule == REFUSED:
                with self.assertRaises(docs.Refused):
                    do()
                self.assertEqual(self.now(), (OLD, OLD))
            else:
                do()
                self.doc(text)
            for one in w:
                one.end(True)
            if rule != REFUSED:
                self.check(text)
        self.each(play, "cycle", "reply beside a cycle")

    def test_a_job(self):
        def play(writer, act, rule, text):
            job = {"job": "report", "another job": "other"}[writer]
            do = self.played(act)
            run = self.begins(job)
            do()
            if rule == FILE:
                self.assertFalse(doc_lead.publish("wisp", "plan.md", text.encode(), job, "", run))
                doc_lead.lead("wisp", "plan.md")
                return
            self.job(text, job=job, run=run)
            self.check(text)
            if rule in (LATE, AGAIN):
                self.assertEqual([t for t, _ in self.waiting()], [text])
            if rule == LATE:
                self.assertEqual(doc_lead.proposals("wisp")[0]["reason"], "before")
        self.each(play, "job", "another job")

    def test_another_device(self):
        def play(_, act, _rule, text):
            do = self.played(act)
            read = docs.read("wisp", "plan.md")[1]
            do()
            with self.assertRaises(docs.Refused):
                docs.write("wisp", "plan.md", text, read)
            self.assertEqual(self.now(), (NEW, NEW))
            if act == "release":
                doc_lead.lead("wisp", "plan.md")
        self.each(play, "another device")

    def test_a_job_that_began_after_the_act_but_may_have_read_from_before_it(self):
        """Bug guarded: a cycle still had the copy from before, a job read it there, and SECRET was back."""
        for how in ("a cycle holds the copy", "its text was there", "a failed run wrote it", "nobody knows"):
            for act in ("accept", "discard"):
                for text in TEXTS:
                    with self.subTest(how=how, act=act, text=text):
                        do = self.played(act)
                        if how == "a cycle holds the copy":
                            cycle = self.writer()
                            self.doc(OLD.replace("body", "body, draft"))
                            do()
                            self.job(text)
                            self.check(text)
                            cycle.end(True)
                        else:
                            if how == "a failed run wrote it":
                                self.begins()
                                self.wrote["report"] = docs.sha(text.encode())
                            do()
                            if how == "its text was there":
                                self.wrote["report"] = docs.sha(text.encode())
                            self.job(text, run="" if how == "nobody knows" else None)
                        self.check(text)
                        self.assertIn("before", [p["reason"] for p in doc_lead.proposals("wisp")])

    def test_a_job_that_began_after_the_answer_goes_on(self):
        for act in ("accept", "discard"):
            with self.subTest(act=act):
                self.played(act)()
                self.job(NEW.replace("end", f"end {act}"))
                self.assertEqual((self.now()[0], self.waiting()), (NEW.replace("end", f"end {act}"), []))


for _name in [n for n in dir(test_doc_lead.LeadTest) if n.startswith("test_")]:
    setattr(CrossingsTest, _name, None)

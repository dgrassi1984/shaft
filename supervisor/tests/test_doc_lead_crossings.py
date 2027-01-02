"""Who writes a leading document while the operator does something to it, and which rule keeps what they did (doc_lead.py).

RULES is the whole table: a writer, an act of the operator's, the rule. Every pair is played with a writer that read the
document before the act and writes after it. The act always takes SECRET away and adds the line RISK; whatever the writer
then writes, SECRET is not back, RISK is there, and the writer's own words are in the document or wait for the operator.
Deleting and restoring end the lead first: after them it is "lead again". A document that was released is its instance's
file again, with a history: there a job writes what it likes, and what the operator had is a version."""
from __future__ import annotations

import contextlib
from unittest import mock

from supervisor import core, doc_history, doc_lead, docs, jobs
from supervisor.tests import test_doc_lead

RISK = "Risk: supplier delay"
OLD, NEW = "SECRET\n\nbody\n\nmiddle\n\nend\n", f"body\n\n{RISK}\n\nmiddle\n\nend\n"
# What one that read before the act may write: the old document, one without the new line, one with both
TEXTS = tuple(f"{t}, more\n" for t in ("SECRET\n\nbody\n\nmiddle\n\nend", "body\n\nmiddle\n\nend",
                                           f"SECRET\n\nbody\n\n{RISK}\n\nmiddle\n\nend"))

MERGED = "its start is kept: brought together from that version, or it waits where that is not sure"
OWN = "its last text counted before it began: brought together from that one, or it waits where that is not sure"
LATE = "it began before the operator's answer: it waits"
REFUSED = "the act is refused while it is at work"
FILE = "the document does not lead any more: the job writes the file, and history has what was there"
YOURS = "it began after the act: it waits when a line the operator added would go, or one they took away would be back"
AGAIN = "it began before the document led this time: it waits"
SEEN = "a save says which version it was made on: refused when that is not the last"

ACTS = "edit", "undo", "suggestion taken", "accept", "discard", "release", "lead again"
RULES = {
    "cycle": dict(zip(ACTS, (MERGED, MERGED, MERGED, MERGED, MERGED, REFUSED, REFUSED), strict=True)),
    "reply beside a cycle": dict(zip(ACTS, (MERGED, MERGED, MERGED, MERGED, MERGED, REFUSED, REFUSED), strict=True)),
    "job": dict(zip(ACTS, (OWN, OWN, OWN, LATE, LATE, FILE, AGAIN), strict=True)),
    "another job": dict(zip(ACTS, (OWN, OWN, OWN, OWN, OWN, FILE, AGAIN), strict=True)),
    "another device": dict(zip(ACTS, (SEEN,) * 7, strict=True)),
}


class CrossingsTest(test_doc_lead.LeadTest):
    """The helpers of LeadTest, none of its tests."""

    def played(self, act):
        """The document as it is before the act, and the act."""
        for p in doc_lead.proposals("wisp"):
            doc_lead.discard("wisp", p["id"])
        if act == "undo":
            self.save(NEW)
        self.mine(OLD)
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
            elif act == "suggestion taken":                      # the operator's words, which the instance accepted
                with doc_lead.deciding("wisp", "plan.md") as take:
                    take(lambda text: NEW, f"key {len(self.wrote)}")
            elif act in ("edit", "undo"):                        # going back is a save of the earlier text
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
                for n, text in enumerate(TEXTS):                 # never one that an earlier case had: that is an old version
                    text = text.replace("more", f"more for {writer} at {act}".replace(" ", "_"))
                    with self.subTest(writer=writer, act=act, text=text):
                        play(writer, act, rule, text, n)

    def test_a_cycle_and_a_reply(self):
        def play(writer, act, rule, text, n):
            do = self.played(act)
            w = [self.writer() for _ in range(1 if writer == "cycle" else 2)]
            if rule == REFUSED:
                with self.assertRaises(docs.Refused):
                    do()
                self.assertEqual(self.now(), (OLD, OLD))
            else:
                do()
                self.doc(text)
            for one in reversed(w) if n == 1 else w:
                one.end(True)
            if rule != REFUSED:
                self.check(text)
                if n == 0:                                       # nothing unsure in it: it does not wait
                    self.assertEqual((self.now()[0], [t for t, _ in self.waiting() if t != NEW]),
                                     (NEW.replace("end\n", text[text.index("end"):]), []))
        self.each(play, "cycle", "reply beside a cycle")

    def test_a_job(self):
        def play(writer, act, rule, text, n):
            job = {"job": "report", "another job": "other"}[writer]
            do = self.played(act)
            run = self.begins(job)
            do()
            if rule == FILE:
                jobs._put_document("wisp", core.instance_root("wisp"), "notes/docs/plan.md", text.encode(), job, "", run)
                self.assertEqual(self.now(), (text, text))
                self.assertIn(docs.sha(NEW.encode()), [r["sha"] for r in doc_history.rows("wisp", "plan.md")])
                doc_lead.lead("wisp", "plan.md")
                return
            self.job(text, job=job, run=run)
            self.check(text)
            if rule == OWN and n == 0:
                self.assertEqual((self.now()[0], [t for t, _ in self.waiting() if t != NEW]),
                                 (NEW.replace("end\n", text[text.index("end"):]), []))
            if rule in (LATE, AGAIN):
                self.assertEqual([t for t, _ in self.waiting()], [text])
            if rule == LATE:
                self.assertEqual(doc_lead.proposals("wisp")[0]["reason"], "before")
        self.each(play, "job", "another job")

    def test_a_job_that_began_after_the_act_and_writes_without_it(self):
        """Bug guarded: a job that makes its text from its own data, or from what a run that failed had left, took the
        operator's line away and brought back the one they had taken away."""
        for act in ACTS[:-2] + ACTS[-1:]:
            for failed in ((), ("before",), ("after",), ("before", "after")):
                for n, text in enumerate((*TEXTS, NEW.replace(f"{RISK}\n\n", "").replace("end", "end, more"))):
                    text = text.replace("more", f"more_after_{act}_{'_'.join(failed)}".replace(" ", "_"))
                    with self.subTest(act=act, failed=failed, text=text):
                        do = self.played(act)
                        if "before" in failed:
                            self.begins()
                        do()
                        if "after" in failed:
                            self.begins()
                        self.job(text, run=self.begins())
                        if act != "accept" or "before" in failed:      # of a text of its own that was taken it may change all
                            self.check(text)
                            if n != 0:                           # with SECRET back and nothing else: they can be told apart
                                self.assertIn(text, [t for t, _ in self.waiting()])
                        # And once that is answered, what leaves alone what the operator did is published, the second time at
                        # the latest: the first may look like both wanted another text
                        for line in ("middle", "body"):
                            for p in doc_lead.proposals("wisp"):
                                doc_lead.discard("wisp", p["id"])
                            own = f"{line}, of_{line}_{act}_{'_'.join(failed)}_{n}".replace(" ", "_").replace(",_", ", ")
                            self.job(now := self.now()[0].replace(line, own), run=self.begins())
                        self.assertEqual((self.now()[0], self.waiting()), (now, []))

    def test_a_line_of_the_operators_goes_only_when_they_say_so(self):
        """Bug guarded: they copied the line of a waiting text and discarded it, and the next run, which makes its text from
        its data alone, took it away."""
        for n, again in enumerate(("same", "from the document")):
            with self.subTest(again=again):
                text = lambda first, risk="", more="": f"{first}\n\nbody {n}\n\n{risk}end{more}\n"
                job, risk, own = f"report {n}", f"{RISK}\n\n", "uno\n\ndue\n\ntre"
                self.mine(text("one"))
                self.save(text("ONE"))
                self.job(text(own, risk), job=job)               # the first it ever publishes here: it waits
                self.save(kept := text("ONE", risk))
                self.job(text(own, risk, ", 2"), job=job)        # and its next, which they discard
                [p] = doc_lead.proposals("wisp")
                doc_lead.discard("wisp", p["id"])
                self.job(text(own) if again == "same" else text("ONE"), job=job)
                [p] = doc_lead.proposals("wisp")
                self.assertEqual((self.now()[0], p["reason"]), (kept, "yours"))
                doc_lead.accept("wisp", p["id"])
                self.assertEqual(self.now()[0], now := text("ONE"))
                self.job(now.replace("end", f"end, {n}"), job=job)         # asked once
                self.assertEqual((self.now()[0], self.waiting()), (now.replace("end", f"end, {n}"), []))

    def test_a_line_they_took_away_is_not_back_with_more_in_it(self):
        self.mine("one\n\nbody\n\nSECRET\n")
        self.job("one\n\nbody\n\nSECRET\n")
        self.save("one\n\nbody\n")
        self.job("one\n\nbody\n")
        self.job("one\n\nbody\n\nSECRET: more\n")
        [p] = doc_lead.proposals("wisp")
        self.assertEqual((self.now()[0], p["reason"]), ("one\n\nbody\n", "yours"))

    def test_a_run_after_one_that_failed_read_the_copy_as_it_was_then(self):
        """Bug guarded: one began with the copy up to date and failed, an old text was in the copy for the next, and the
        beginning of the first counted for it."""
        self.played("edit")
        cycle = self.writer()
        self.save(NEW)
        self.job(NEW)
        self.doc(NEW)
        self.begins()                                            # it failed
        self.doc(OLD)
        self.job(TEXTS[0], run=self.begins())
        self.check(TEXTS[0])
        self.assertEqual(doc_lead.proposals("wisp")[0]["reason"], "before")
        cycle.end(False)

    def test_whose_the_lines_are_is_read_again_from_another_history(self):
        """Bug guarded: what was kept of one history stood for what another had."""
        self.played("edit")()
        self.job(NEW.replace("end", "end, more"))
        [path] = doc_lead._folder("jobs", doc_lead.archive.generation("wisp")).glob("yours-*.json")
        for kept in ("{", '{"n": 3, "sha": "another", "added": [], "gone": {}}'):
            with self.subTest(kept=kept):
                for p in doc_lead.proposals("wisp"):
                    doc_lead.discard("wisp", p["id"])
                path.write_text(kept)
                self.job(text := TEXTS[1].replace("more", f"more {len(kept)}"))
                self.check(text)
                self.assertIn(text, [t for t, _ in self.waiting()])

    def test_looking_for_whose_lines_they_are_takes_no_longer_than_the_rest(self):
        self.played("edit")()
        with mock.patch.object(docs, "in_time", side_effect=docs.TooMuch):
            self.assertEqual(doc_lead._yours("wisp", doc_lead.archive.generation("wisp"), "plan.md",
                                             doc_lead.leading("wisp")["plan.md"], doc_history.rows("wisp", "plan.md"), NEW, NEW, 0), "costly")

    def test_another_device(self):
        def play(_, act, _rule, text, _n):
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

    def test_a_draft_that_could_not_be_settled_is_from_before_for_a_job_too(self):
        """Bug guarded: an error while a cycle's draft was settled, or a file put there from outside, and a job that read it
        brought SECRET back."""
        for how in ("error", "error twice", "from outside"):
            with self.subTest(how):
                self.played("edit")
                w = self.writer()
                self.save(NEW)
                self.job(NEW)                                    # its last text that counted
                if how == "from outside":
                    w.end(True)
                self.doc(OLD)
                if how != "from outside":
                    failing = [mock.patch.object(doc_lead, "_settle_one", side_effect=OSError("disk"))]
                    if how == "error twice":                     # nor can it be said where the cycle began
                        failing.append(mock.patch.object(doc_lead, "_save_json", side_effect=OSError("disk")))
                    with contextlib.ExitStack() as stack:
                        for one in failing:
                            stack.enter_context(one)
                        w.end(True)
                self.job(TEXTS[0])
                self.check(TEXTS[0])
                self.assertEqual(doc_lead.proposals("wisp")[0]["reason"], "before")

    def test_a_job_that_goes_on_from_its_own_waiting_text_waits_with_it(self):
        """Bug guarded: what a run had read from before the edit waited, the next run began from that text, and SECRET was
        back."""
        self.played("edit")
        cycle = self.writer()
        self.doc(draft := OLD.replace("body", "body, draft"))
        self.save(NEW)
        self.job(NEW)
        self.job(draft)
        self.assertEqual(doc_lead.proposals("wisp")[0]["reason"], "before")
        cycle.end(True)
        self.job(draft.replace("end", "end, more"))
        self.assertNotIn("SECRET", self.now()[0])
        self.assertEqual({t for t, _ in self.waiting()}, {draft, draft.replace("end", "end, more")})    # the cycle's, the job's
        for one in doc_lead.proposals("wisp"):
            doc_lead.discard("wisp", one["id"])
        self.job(draft.replace("end", "end, more").replace("middle", "middle, again"))       # answered: it goes on
        self.assertEqual((self.now()[0], self.waiting()), (NEW.replace("middle", "middle, again"), []))

    def test_a_job_publishes_on_while_a_cycle_leaves_the_document_alone(self):
        self.played("edit")
        self.writer()
        for n in range(3):
            self.job(OLD.replace("end", f"end, {n}"))
            self.assertEqual((self.now()[0], self.waiting()), (OLD.replace("end", f"end, {n}"), []))

    def test_a_cycle_that_changes_nothing_does_not_answer_for_a_draft_it_found(self):
        """Bug guarded: a draft from outside could not be settled when a cycle began, and its end made it a version."""
        save = doc_lead._save_json

        def only_writers(path, what):
            if "writers" not in path.parts:
                raise OSError("disk")
            save(path, what)
        for twice in (False, True):                              # nor can it be kept in the state that nobody explains it
            with self.subTest(twice=twice):
                self.played("edit")
                self.save(NEW)
                self.doc(draft := OLD.replace("body", f"body, draft {twice}"))
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(doc_lead, "_settle_one", side_effect=OSError("disk")))
                    if twice:
                        stack.enter_context(mock.patch.object(doc_lead, "_save_json", only_writers))
                    w = self.writer()
                w.end(True)
                self.assertEqual((self.now()[0], [t for t, _ in self.waiting()]), (NEW, [draft]))

    def test_a_source_that_cannot_be_read_makes_an_earlier_beginning_unknown(self):
        self.played("edit")
        self.save(NEW)
        self.job(NEW)
        self.begins()                                            # it failed
        run = doc_lead.job_begins("wisp", "plan.md", "report", None)
        self.job(TEXTS[0], run=run)
        self.check(TEXTS[0])
        self.assertEqual([t for t, _ in self.waiting()], [TEXTS[0]])

    def test_a_job_resumed_once_the_document_led_again_waits(self):
        """Bug guarded: a stopped job went on from what it had read before, and passed for one that had just begun."""
        for source, resumed in ((docs.sha(NEW.encode()), True), (None, False)):
            with self.subTest(resumed=resumed):
                do = self.played("accept")
                self.begins()
                do()
                doc_lead.release("wisp", "plan.md")
                doc_lead.lead("wisp", "plan.md")
                for _ in range(2):                               # stopped and resumed again
                    run = doc_lead.job_begins("wisp", "plan.md", "report", source, resumed)
                self.job(TEXTS[1], docs.sha(NEW.encode()), run=run)
                self.check(TEXTS[1])
                self.assertEqual([t for t, _ in self.waiting()], [TEXTS[1]])

    def test_a_job_that_began_after_the_answer_goes_on(self):
        for act in ("accept", "discard"):
            with self.subTest(act=act):
                self.played(act)()
                self.job(NEW.replace("end", f"end {act}"))
                self.assertEqual((self.now()[0], self.waiting()), (NEW.replace("end", f"end {act}"), []))


for _name in [n for n in dir(test_doc_lead.LeadTest) if n.startswith("test_")]:
    setattr(CrossingsTest, _name, None)

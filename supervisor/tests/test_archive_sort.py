"""The archive sorts itself (archive_sort.py): with each instance's own model, and never over what the operator said."""
from __future__ import annotations

import io
import json
import select
import signal
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest import mock

from supervisor import archive, doc_history, archive_about as about, archive_access as aa, archive_intake as intake, archive_sort as sort, core
from supervisor.tests import test_archive_intake

ASK = sort._ask


class Base(test_archive_intake.Base):
    def setUp(self):
        super().setUp()
        self.models = {"wisp": "openrouter/a", "moth": "openrouter/a", "newt": "claude-x"}
        self.asked, self.said = [], {}
        self.enter(mock.patch.object(core, "instance_config", lambda n: {"LLM_BASE_URL": "broker", "LLM_MODEL": self.models.get(n, "")}))
        self.enter(mock.patch.object(sort, "_ask", self.answer))

    def enter(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def answer(self, name, route, text):
        question = json.JSONDecoder().raw_decode(text)[0]
        self.asked.append((name, question))
        return json.dumps({"documents": [{"n": d["n"], **self.one(d["file"])} for d in question["documents"] if self.one(d["file"])]})

    def one(self, path):
        said = self.said.get(path, {})
        return said if said is None else {"title": "A title", "about": "What it says.", "topic": "Home", "tags": ["roof"], "people": ["Ada"],
                                          "dates": ["2026-05"], "working": False, **said}

    def sorted(self, **said):
        self.said.update({f"{k}.md": v for k, v in said.items()})
        self.fill()
        sort.run()

    def labels(self, path, name="wisp"):
        return {(one["kind"], one["name"], one["by"]) for one in self.of(name)[path]["labels"]}

    def topic(self, path, name="wisp"):
        return next((n for k, n, _ in self.labels(path, name) if k == "topic"), None)

    def again(self):
        with archive._db(write=True) as db:
            db.execute("UPDATE sorting SET rules=0")
        sort.run()


class SortTest(Base):
    def test_every_document_gets_a_topic_a_title_and_labels(self):
        self.doc("a\n", "roof-quotes.md")
        self.doc("b\n", "log.md")
        self.sorted(log={"working": True, "topic": ""})
        one = self.of("wisp")["roof-quotes.md"]
        self.assertEqual([one[k] for k in ("shown_title", "about", "working", "sorted", "title")],
                         ["A title", "What it says.", False, True, "roof-quotes.md"])
        self.assertEqual(self.labels("roof-quotes.md"), {("topic", "Home", "@auto"), ("tag", "roof", "@auto"),
                                                         ("person", "Ada", "@auto"), ("date", "2026-05", "@auto")})
        self.assertTrue(self.of("wisp")["log.md"]["working"])
        self.assertIsNone(self.topic("log.md"))
        self.assertEqual(sort.state(), {"documents": 2, "waiting": 0, "minutes": None, "held": []})
        sort.run()
        self.assertEqual(len(self.asked), 1)                       # and none of it twice

    def test_until_then_its_files_name_is_shown_as_words_and_the_operators_name_wins(self):
        self.doc("a\n", "roof-quotes_2026.md")
        self.fill()
        self.assertEqual(self.of("wisp")["roof-quotes_2026.md"]["shown_title"], "Roof quotes 2026")
        self.assertEqual(sort.shown({"title": "A title", "about": "", "working": 0, "rules": 1}, "My roof", "a/b.md")["shown_title"], "My roof")

    def test_an_instances_documents_go_to_its_own_model_with_nothing_of_another_providers(self):
        for name in ("moth", "newt"):
            self.instance(name)
            self.doc(f"{name}\n", f"{name}.md", name)
        self.doc("wisp\n", "wisp.md")
        self.sorted(wisp={"topic": "Health"}, newt={"topic": "Money"}, moth={"topic": "Travel"})
        self.assertEqual({(n, d["file"]) for n, q in self.asked for d in q["documents"]}, {(n, f"{n}.md") for n in ("wisp", "moth", "newt")})
        self.asked.clear()
        self.again()
        self.assertEqual({n: q["topics"] for n, q in self.asked}, {"moth": ["Health", "Travel"], "wisp": ["Health", "Travel"], "newt": ["Money"]})

    def test_the_model_sees_the_beginning_without_secrets(self):
        self.doc("token: abcdefgh12345\n" + "x" * 9000, "a.md")
        self.sorted()
        text = self.asked[0][1]["documents"][0]["text"]
        self.assertLessEqual(len(text), sort.EXCERPT + 20)
        self.assertNotIn("abcdefgh12345", text)

    def test_sorting_gives_nobody_access(self):
        self.instance("moth")
        self.doc("a\n", "a.md")
        self.fill()
        before = aa.everyone()
        self.sorted()
        self.assertEqual(aa.everyone(), before)
        self.assertEqual(aa.readers(before, self.of("wisp")["a.md"]["section"], True), [])

    def test_a_changed_document_is_sorted_again_after_a_week(self):
        self.save("a\n")
        self.doc("a\n")                                            # left alone for a while
        self.sorted()
        self.save("b\n")
        self.doc("b\n")
        archive._taken.clear()
        archive.sync("wisp")
        sort.run()
        self.assertEqual(len(self.asked), 1)
        with archive._db(write=True) as db:
            db.execute("UPDATE sorting SET at=?", ((datetime.now(timezone.utc) - timedelta(days=8)).isoformat(),))
        self.sorted(plan={"topic": "Travel", "tags": ["sea"]})
        self.assertEqual((self.topic("plan.md"), {n for k, n, _ in self.labels("plan.md") if k == "tag"}), ("Travel", {"sea"}))


class OperatorTest(Base):
    def setUp(self):
        super().setUp()
        self.doc("a\n", "a.md")
        self.doc("b\n", "b.md")
        self.sorted()
        self.a = self.of("wisp")["a.md"]["id"]

    def test_their_topic_stays_and_there_is_one(self):
        about.change_labels(self.a, [("topic", "House")], [])
        self.again()
        self.assertEqual({one for one in self.labels("a.md") if one[0] == "topic"}, {("topic", "House", "operator")})
        self.assertEqual(self.topic("b.md"), "Home")
        self.assertIn("House", self.asked[-1][1]["topics"])

    def test_what_they_took_off_stays_off(self):
        about.change_labels(self.a, [], [("topic", "Home"), ("tag", "roof")])
        self.said["a.md"] = {"topic": "Travel", "tags": ["sea"]}
        self.again()
        self.assertEqual({k for k, *_ in self.labels("a.md")}, {"person", "date"})

    def test_a_topic_they_renamed_is_not_made_again(self):
        about.rename("topic", "Home", "House")
        self.doc("c\n", "c.md")
        self.sorted()
        self.assertIsNone(self.topic("c.md"))
        self.assertEqual((self.asked[-1][1]["topics"], self.asked[-1][1]["names_to_avoid"]), (["House"], ["Home"]))
        self.assertEqual({self.topic("a.md"), self.topic("b.md")}, {"House"})

    def test_what_they_say_of_a_working_note_stays(self):
        sort.set_working(self.a, True)
        self.again()
        self.assertTrue(self.of("wisp")["a.md"]["working"])
        sort.set_working(self.a, False)
        self.said["a.md"] = {"working": True}
        self.again()
        self.assertFalse(self.of("wisp")["a.md"]["working"])
        self.assertEqual(self.of("wisp")["a.md"]["shown_title"], "A title")

    def test_a_correction_made_while_the_model_thinks_stays(self):
        def slow(name, route, text):
            about.change_labels(self.a, [("topic", "House")], [])
            return self.answer(name, route, text)
        with mock.patch.object(sort, "_ask", slow):
            self.again()
        self.assertEqual(self.topic("a.md"), "House")


class FailureTest(Base):
    def test_what_the_model_leaves_out_is_asked_again_and_then_let_be(self):
        self.doc("a\n", "a.md")
        self.doc("b\n", "b.md")
        self.sorted(b=None)
        self.assertEqual((self.of("wisp")["a.md"]["sorted"], self.topic("b.md"), sort.state()["waiting"]), (True, None, 0))
        self.assertEqual(sum(any(d["file"] == "b.md" for d in q["documents"]) for _, q in self.asked), sort.TRIES)

    def test_one_that_spoils_the_answer_does_not_hold_the_others(self):
        for i in range(5):
            self.doc(f"{i}\n", f"{i}.md", age=1000 + i)
        good = self.answer
        with mock.patch.object(sort, "_ask", lambda n, r, t: "no" if '"2.md"' in t else good(n, r, t)):
            self.fill()
            sort.run()
        self.assertEqual({p for p, d in self.of("wisp").items() if d["about"]}, {"0.md", "1.md", "3.md", "4.md"})
        self.assertEqual(sort.state()["waiting"], 0)

    def test_odd_answers_are_cleaned_or_dropped(self):
        self.doc("a\n", "a.md")
        self.sorted(a={"title": "T\n\n" + "word " * 60, "about": "x\ty " * 200, "topic": "z" * 200, "tags": [3, "", "ok", "OK"] + [str(i) for i in range(90)],
                       "dates": ["soon", "2026-02-31", "2026"]})
        one = self.of("wisp")["a.md"]
        self.assertLessEqual(len(one["shown_title"]), 80)
        self.assertLessEqual(len(one["about"]), 300)
        self.assertIsNone(self.topic("a.md"))
        self.assertEqual({n for k, n, _ in self.labels("a.md") if k == "date"}, {"2026"})
        self.assertEqual(len([1 for k, *_ in self.labels("a.md") if k == "tag"]), sort.MAX_TAGS)
        archive.verify(archive._path())

    def test_a_model_that_cannot_be_asked_says_why_and_another_is_never_taken(self):
        self.instance("moth")
        self.doc("a\n", "a.md")
        self.doc("m\n", "m.md", "moth")
        self.fill()
        good = self.answer

        def one_down(name, route, text):
            if name == "wisp":
                raise sort.Wait("its model did not answer: it is asked again in half an hour")
            return good(name, route, text)
        with mock.patch.object(sort, "_ask", one_down):
            sort.run()
        self.assertEqual([n for n, _ in self.asked], ["moth"])
        self.assertEqual([(h["instance"], h["why"][:24]) for h in sort.state()["held"]], [("wisp", "its model did not answer")])
        children = {}
        sort._next = 0.0
        sort.tick(children, mock.Mock())
        self.assertEqual(children, {})
        self.models["moth"] = ""
        self.assertRaises(sort.Wait, sort._may, "moth")

    def test_a_days_share_and_a_pause_hold_it(self):
        self.doc("a\n", "a.md")
        self.fill()
        today = datetime.now().isoformat()
        with mock.patch.object(sort.ledger, "spend", lambda path, who: [(today, 0.6)] * 2), \
                mock.patch.object(sort.cloudllm, "USAGE", archive._path()):
            self.assertIn("used up", sort.state()["held"][0]["why"])
        with mock.patch.object(core, "paused", lambda n: True):
            self.assertEqual(sort.run(), 0)
        self.assertEqual(self.asked, [])

    def test_a_machine_of_the_operators_waits_for_who_thinks_on_it(self):
        from supervisor import runner
        self.instance("moth")
        local = {"LLM_BASE_URL": "http://127.0.0.1:8080/v1", "LLM_MODEL": "m"}
        with mock.patch.object(core, "instance_config", lambda n: local), mock.patch.object(runner, "is_busy", lambda n: n == "moth"):
            self.assertRaisesRegex(sort.Wait, "busy", sort._may, "wisp")

    def test_the_scheduler_starts_one_child_when_something_is_due(self):
        self.doc("a\n", "a.md")
        self.fill()
        children, start = {}, mock.Mock()
        sort._next = 0.0
        sort.tick(children, start)
        sort._next = 0.0
        sort.tick(children, start)
        start.assert_called_once_with(["archive", "sort"])


class AskTest(test_archive_intake.Base):
    def setUp(self):
        super().setUp()
        archive._root().mkdir(parents=True, exist_ok=True)

    def ask(self, name="wisp"):
        return sort._ask(name, sort._route(name), "x")

    def route(self, url="broker", model="openrouter/a"):
        return mock.patch.object(core, "instance_config", lambda n: {"LLM_BASE_URL": url, "LLM_MODEL": model})

    def test_the_same_provider_as_the_instance_and_under_a_name_of_its_own(self):
        reply = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        with self.route(), mock.patch.object(sort.cloudllm, "complete", return_value=reply) as call, mock.patch.object(core, "secrets_env", dict):
            self.assertEqual(self.ask(), "{}")
        self.assertEqual((call.call_args[0][0], call.call_args[0][1]["model"]), ("wisp@archive", "openrouter/a"))
        with self.route(model="codex/x"), mock.patch.object(sort.planchannel, "channel_for") as channel, \
                mock.patch.object(sort.planchannel, "efforts", return_value=(("low", "high"), None)), \
                mock.patch.object(sort.planchannel, "save_rate") as saved:
            channel.return_value.complete.side_effect = sort.planchannel.ChannelFailure("the words of a document")
            with self.assertRaises(sort.Wait) as e:
                self.ask()
        self.assertNotIn("words", str(e.exception))
        channel.return_value.close.assert_called_once()
        saved.assert_called_once_with(None, "codex")                 # how much of the plan is used, for the next process

    def test_an_address_that_is_not_this_macs_gets_nothing(self):
        for url in ("http://example.com:8080/v1", "https://127.0.0.1:8080/v1", "http://127.0.0.1:1/v1", "http://127.0.0.1@example.com:8080/v1"):
            with self.subTest(url), self.route(url, "m"), mock.patch.object(sort.urllib.request, "urlopen") as opened:
                self.assertRaises(sort.Wait, self.ask)
                opened.assert_not_called()


    def test_a_reply_of_another_shape_says_nothing(self):
        for reply in ({}, [], {"choices": []}, {"choices": [{"message": None}]}, {"choices": [{"message": {"content": [{"text": "x"}]}}]},
                      {"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]}):
            with self.subTest(reply), self.route(), mock.patch.object(core, "secrets_env", dict), \
                    mock.patch.object(sort.cloudllm, "complete", return_value=reply):
                self.assertEqual(self.ask(), "")
        self.assertEqual(sort._answers("[" * 100_000), {})

    def test_the_words_of_a_document_in_a_refusal_are_not_kept(self):
        with mock.patch.object(sort.cloudllm, "USAGE", self.base / "usage.jsonl"):
            sort.cloudllm._record(sort._usage("wisp"), "openrouter/a", None, None, 0.0, 0.0, None, "HTTP 400: the words of a document")
            sort.cloudllm._record(sort._usage("wisp"), "openrouter/a", "words", 5, 0.0, 0.0, "the words", None, extra={"x": "words", "y": 2})
        kept = (self.base / "usage.jsonl").read_text()
        self.assertIn("HTTP 400", kept)
        self.assertIn('"y": 2', kept)
        self.assertNotIn("words", kept)


class PaceTest(Base):
    def setUp(self):
        super().setUp()
        self.instance("moth")
        for name in ("wisp", "moth"):
            for i in range(20):
                self.doc(f"{name} {i}\n", f"{i}.md", name)
        self.fill()
        self.now = time.time()
        self.enter(mock.patch.object(sort.time, "time", lambda: self.now))
        self.enter(mock.patch.object(sort, "MANY", 1000))            # no first filling, but where a test makes one
        self.busy = set()
        self.enter(mock.patch("supervisor.runner.is_busy", lambda name: name in self.busy))

        self.real_ask = ASK

        def counted(name, route, text):
            sort._begin(name, route)
            return self.answer(name, route, text)
        self.enter(mock.patch.object(sort, "_ask", counted))

    def test_one_provider_is_asked_now_and_then_each_instance_in_turn(self):
        """A first filling of many documents leaves the plan to the instances' own work."""
        for _ in range(3):
            sort.run()
            sort.run()                                               # too early
            self.now += sort.PAUSE_S
        self.assertEqual([n for n, _ in self.asked], ["moth", "wisp", "moth"])
        self.assertEqual(sort.state()["held"], [])

    def test_a_first_filling_goes_faster_only_while_it_takes_nothing_from_the_instances(self):
        """Both ways: each reason slows it down, and it goes fast again once that is over."""
        self.models.update(wisp="codex/x", moth="codex/x")
        window = {"expired": False, "used_percent": 20, "elapsed_percent": 40}
        self.enter(mock.patch.object(sort, "MANY", 10))
        self.enter(mock.patch.object(sort.usage, "plan_allowance", lambda plan: {"windows": [window]}))
        sort.run()
        self.now += sort.PAUSE_FIRST_S - 1
        self.assertEqual(sort._ready(), [])
        self.now += 1
        fast = sort._ready
        self.assertTrue(fast())
        for slow in ({"used_percent": 50, "elapsed_percent": 90}, {"used_percent": 41}, {"elapsed_percent": None}, {"expired": True}):
            with self.subTest(slow), mock.patch.dict(window, slow):
                self.assertEqual(fast(), [])
            self.assertTrue(fast())
        self.busy = {"moth"}                                         # a cycle, or an answer to the operator
        self.assertEqual(fast(), [])
        self.now += sort.PAUSE_S - sort.PAUSE_FIRST_S
        self.assertTrue(fast())                                      # as always then
        self.busy = set()
        sort.run()
        self.assertEqual(len(self.asked), 2)
        self.now += sort.PAUSE_FIRST_S
        sort.run()
        self.assertEqual(len(self.asked), 3)                         # a pause is never added to another

    def test_how_long_it_takes_follows_the_pace_it_goes_at(self):
        self.models["moth"] = ""
        self.enter(mock.patch.object(sort, "MANY", 10))
        self.enter(mock.patch.object(sort, "BATCH", 1))
        self.assertIsNone(sort.state()["minutes"])                   # moth's wait for the operator
        self.models["moth"] = "openrouter/a"
        slow = sort.state()
        self.assertEqual(slow["minutes"], slow["waiting"] * sort.PAUSE_S / 60)
        for _ in range(9):
            sort.run()
            self.now += sort.PAUSE_FIRST_S
        fast = sort.state()
        self.assertLess(fast["minutes"], fast["waiting"] * sort.PAUSE_S / 60 / 3)
        self.assertGreaterEqual(fast["minutes"], fast["waiting"] * sort.PAUSE_FIRST_S / 60)

    def test_an_instance_that_begins_while_the_question_is_put_together_goes_first(self):
        self.enter(mock.patch.object(sort, "MANY", 10))
        sort.run()
        self.now += sort.PAUSE_FIRST_S
        real = sort._topics

        def meanwhile(*args):
            self.busy = {"moth"}
            return real(*args)
        with mock.patch.object(sort, "_topics", meanwhile):
            sort.run()
        self.assertEqual(len(self.asked), 1)

    def test_working_notes_marked_by_hand_are_still_to_be_sorted(self):
        self.enter(mock.patch.object(sort, "MANY", 10))
        for one in self.of("wisp").values():
            sort.set_working(one["id"], True)
        with archive._db() as db:
            self.assertTrue(sort._quick(db, "wisp", sort._due(db, "wisp")))

    def test_the_last_of_a_first_filling_and_changed_ones_take_their_time(self):
        self.models["moth"] = ""
        self.enter(mock.patch.object(sort, "MANY", 10))
        sort.run()                                                   # 12 of 20 are left
        self.now += sort.PAUSE_FIRST_S
        sort.run()                                                   # and now 4
        self.assertEqual(len(self.asked), 2)
        self.now += sort.PAUSE_FIRST_S
        self.assertEqual(sort._ready(), [])
        with archive._db(write=True) as db:
            db.execute("UPDATE sorting SET rules=0")                 # 20 are due, and 16 of them have been looked at
        self.assertEqual(sort._ready(), [])
        self.now += sort.PAUSE_S - sort.PAUSE_FIRST_S
        self.assertEqual(sort._ready(), ["wisp"])

    def test_the_days_dollars_hold_a_fast_filling_too(self):
        self.enter(mock.patch.object(sort, "MANY", 10))
        sort.run()
        self.now += sort.PAUSE_FIRST_S
        self.assertTrue(sort._ready())
        with mock.patch.object(sort.ledger, "spend", lambda *_: [(datetime.now().isoformat(), sort.DAILY_USD)]), \
                mock.patch.object(type(sort.cloudllm.USAGE), "exists", lambda _: True):
            self.assertEqual(sort._ready(), [])

    def test_providers_do_not_wait_for_each_other_and_a_call_that_ends_badly_counts(self):
        self.models["moth"] = "claude-x"
        sort.run()
        self.assertEqual(sorted(n for n, _ in self.asked), ["moth", "wisp"])
        self.now += sort.PAUSE_S
        with mock.patch.object(sort, "_answers", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            sort.run()
        self.assertEqual(len(sort._ready()), 1)

    def test_a_plan_used_faster_than_time_goes_is_left_to_the_instances(self):
        self.models.update(wisp="codex/x", moth="codex/x")
        window = {"expired": False, "used_percent": 60, "elapsed_percent": 40}
        with mock.patch.object(sort.usage, "plan_allowance", lambda plan: {"windows": [window]}):
            self.assertEqual(sort._ready(), [])
            self.assertIn("allowance", sort.state()["held"][0]["why"])
            for better in ({"elapsed_percent": 80}, {"used_percent": 30}, {"expired": True}):
                with mock.patch.dict(window, better):
                    self.assertEqual(len(sort._ready()), 2)

    def refusing(self, spoilt, how):
        """The model refuses whatever holds this document: the real _ask, over a provider that answers the rest."""
        def complete(who, body, *_):
            sort_text = body["messages"][1]["content"]
            if f'"{spoilt}"' in sort_text:
                raise how
            return {"choices": [{"message": {"content": self.answer("wisp", None, sort_text)}, "finish_reason": "stop"}]}
        self.enter(mock.patch.object(sort, "_ask", self.real_ask))
        self.enter(mock.patch.object(core, "secrets_env", dict))
        self.enter(mock.patch.object(sort.cloudllm, "complete", complete))
        self.models["moth"] = ""

    def go_on(self, turns, step):
        for _ in range(turns):
            sort.run()
            self.now += step

    def sorted_but(self, rel):
        self.assertEqual({p for p, d in self.of("wisp").items() if not d["about"]}, {rel})

    def test_a_document_the_model_refuses_does_not_hold_the_others_and_is_let_be_after_three_times(self):
        """One refusal kept the whole instance waiting, and then the same eight were asked about again, for ever."""
        for how in (sort.cloudllm.CloudError(502, "cloud model refused (None)"), sort.cloudllm.CloudError(502, "cloud model call failed: HTTP 403: flagged by moderation")):
            with self.subTest(str(how)):
                with archive._db(write=True) as db:
                    db.execute("DELETE FROM sorting")
                self.refusing("3.md", how)
                self.go_on(30, sort.PAUSE_S)
                self.sorted_but("3.md")
                self.assertEqual(len(self.due("wisp")), 0)
                self.assertEqual(sort._held(), {})
        doc = self.of("wisp")["3.md"]["id"]
        about.change_labels(doc, [("topic", "Home")], [])                # by hand
        self.assertEqual({n for k, n, _ in self.labels("3.md") if k == "topic"}, {"Home"})

    def test_one_that_makes_the_model_fail_is_told_from_a_model_that_is_down(self):
        self.refusing("3.md", sort.cloudllm.CloudError(502, "cloud model call failed: network: reset"))
        self.go_on(40, sort.REST_S)
        self.sorted_but("3.md")

    def test_one_that_fails_every_time_does_not_hold_the_others_after_an_outage_either(self):
        """Once all had failed alone, the same one was asked first for ever."""
        self.refusing("3.md", sort.cloudllm.CloudError(502, "cloud model call failed: HTTP 400: no"))
        down = sort.cloudllm.CloudError(502, "cloud model call failed: HTTP 503: busy")
        with archive._db() as db:
            order = sorted(sort._due(db, "wisp"), key=lambda d: d[1] != "3.md")
        sort._write("sorting-pace.json", {**sort._pace(), "aside": {sort._text(d): self.now + n for n, d in enumerate(order)}})
        with mock.patch.object(sort.cloudllm, "complete", side_effect=down):
            self.go_on(8, sort.REST_S)
        self.go_on(60, sort.REST_S)
        self.sorted_but("3.md")
        self.assertEqual(len(self.due("wisp")), 0)

    def test_a_reply_the_provider_broke_off_is_no_answer(self):
        self.refusing("none", None)
        with mock.patch.object(sort.cloudllm, "complete", return_value={"choices": [{"message": {"content": ""}, "finish_reason": "error"}]}):
            self.go_on(40, sort.REST_S)
        with archive._db() as db:
            self.assertEqual(sort.rows(db), {})

    def test_an_answer_of_other_numbers_says_nothing(self):
        with mock.patch.object(sort, "_ask", lambda *_: json.dumps({"documents": [{"n": 99, **self.one("x")}]})):
            self.assertEqual(sort._sort("wisp"), 0)
        self.assertEqual(sort._pace()["size"], {"wisp": sort.BATCH // 2})
        with archive._db() as db:
            self.assertEqual(sort.rows(db), {})

    def test_a_call_is_sent_once(self):
        """Three times for each turn, where the provider was busy."""
        busy = sort.cloudllm.urllib.error.HTTPError("http://x.example", 503, "busy", {}, io.BytesIO(b"busy"))
        self.enter(mock.patch.object(sort.cloudllm, "USAGE", self.base / "usage.jsonl"))
        with mock.patch.object(core, "secrets_env", lambda: {"OPENROUTER_API_KEY": "k"}), mock.patch.object(sort.cloudllm, "CLOUD_MODELS", ["openrouter/a"]), \
                mock.patch.object(sort.cloudllm.urllib.request, "urlopen", side_effect=busy) as opened, self.assertRaises(sort.Wait):
            ASK("wisp", sort._route("wisp"), "x")
        self.assertEqual(opened.call_count, 1)
        self.assertFalse(sort.cloudllm.send_once.get())

    def test_it_says_about_how_long_the_rest_takes(self):
        self.enter(mock.patch.object(sort.cloudllm, "USAGE", self.base / "usage.jsonl"))
        self.refusing("none", None)
        self.models["moth"] = self.models["wisp"]
        self.assertTrue(self.due("moth"))
        calls = {name: -(-len(self.due(name)) // sort.BATCH) for name in ("wisp", "moth")}
        self.assertEqual(sort.state()["minutes"], sum(calls.values()) * sort.PAUSE_S // 60)       # they take turns at a provider
        for name in calls:
            sort.cloudllm._record(f"{name}@archive", "openrouter/a", 1, 1, 0.5, 0.0, "stop", None)            # two such calls a day
        self.assertEqual(sort.state()["minutes"], max(calls.values()) * 12 * 60)                  # each has a day's share of its own
        self.assertEqual(sort.state()["documents"], len(self.of("wisp")) + len(self.of("moth")))
        with mock.patch.object(core, "paused", lambda name: name == "moth"):                      # nobody knows until when
            self.assertIsNone(sort.state()["minutes"])

    def test_another_text_begins_its_tries_anew(self):
        """Also of one set aside: its new text was never asked about."""
        self.refusing("3.md", None)
        with archive._db(write=True) as db:
            doc, _, sha = next(d for d in sort._due(db, "wisp") if d[1] == "3.md")
            for _ in range(sort.TRIES - 1):
                sort._keep(db, doc, sha, None, "openrouter")
            self.assertEqual(sort.rows(db)[doc]["tries"], sort.TRIES - 1)
        sort._set_size("wisp", None, (doc, "3.md", sha))
        self.doc("another text altogether\n", "3.md")
        doc_history.observe("wisp", {"3.md": archive.docs.digest("wisp", "3.md")})
        archive._taken.clear()
        archive.sync("wisp")
        with archive._db(write=True) as db:
            new = next(d for d in sort._due(db, "wisp") if d[0] == doc)
            self.assertNotIn(sort._text(new), sort._pace()["aside"])
            sort._keep(db, doc, new[2], None, "openrouter")
            row = sort.rows(db)[doc]
        self.assertEqual((row["sha"], row["tries"], row["rules"]), (new[2], 1, 0))

    def test_while_the_model_is_down_no_document_is_given_up(self):
        down = sort.cloudllm.CloudError(502, "cloud model call failed: HTTP 503: busy")
        self.refusing("3.md", down)
        with mock.patch.object(sort.cloudllm, "complete", side_effect=down):
            self.go_on(60, sort.REST_S)
        with archive._db() as db:
            self.assertEqual(sort.rows(db), {})
        self.assertEqual(len(self.due("wisp")), 20)

    def due(self, name):
        with archive._db() as db:
            return sort._due(db, name)

    def test_a_paid_call_of_unknown_cost_counts_and_one_of_a_plan_does_not(self):
        self.enter(mock.patch.object(sort.cloudllm, "USAGE", self.base / "usage.jsonl"))
        for _ in range(8):
            sort.cloudllm._record("wisp@archive", "codex/x", 1, 1, None, 0.0, "stop", None)
            sort.cloudllm._record("wisp@archive", "openrouter/a", None, None, None, 0.0, None, "HTTP 401: no such key")
        sort._may("wisp")
        for _ in range(4):
            sort.cloudllm._record("wisp@archive", "openrouter/a", 1, 1, None, 0.0, "stop", None)
        self.assertEqual(sort.cloudllm.spent_today("wisp"), 1.0)
        with self.assertRaisesRegex(sort.Wait, "share"):
            sort._may("wisp")

    def test_what_sorting_costs_counts_towards_the_instances_own_limit(self):
        today = datetime.now().isoformat()
        self.enter(mock.patch.object(sort.cloudllm, "USAGE", self.base / "usage.jsonl"))
        (self.base / "usage.jsonl").write_text("".join(json.dumps({"ts": today, "instance": n, "usd": u}) + "\n"
                                                       for n, u in (("wisp", 1.0), ("wisp@archive", 0.5), ("moth", 9.0))))
        self.assertEqual(sort.cloudllm.spent_today("wisp"), 1.5)
        self.assertEqual(sort.cloudllm.spent_today("wisp@archive"), 0.5)

    def test_a_plan_on_pace_is_asked(self):
        self.models.update(wisp="codex/x", moth="codex/x")
        window = {"expired": False, "used_percent": 60, "elapsed_percent": 60}
        with mock.patch.object(sort.usage, "plan_allowance", lambda plan: {"windows": [window]}):
            self.assertEqual(len(sort._ready()), 2)

    def test_an_answer_that_says_nothing_is_asked_again_smaller_at_the_next_turn_not_at_once(self):
        self.models["moth"] = ""
        sizes = []

        def nothing(name, route, text):
            sort._begin(name, route)
            sizes.append(text.count('"file"'))
            return "no"
        with mock.patch.object(sort, "_ask", nothing):
            sort.run()
            self.assertEqual(sizes, [sort.BATCH])
            for _ in range(3):
                self.now += sort.PAUSE_S
                sort.run()
        self.assertEqual(sizes, [8, 4, 2, 1])

    def test_a_server_of_the_operators_is_never_taken_for_a_provider(self):
        self.models["moth"] = "claude-box/a"
        with mock.patch.dict(sort.selfhosted.SERVERS, {"claude-box": {"url": "http://box.example/v1"}}):
            self.assertEqual(sort._route("moth")[0], "server claude-box")

    def test_a_damaged_note_of_who_waits_stops_nobody(self):
        for bad in ('{"moth": null}', '{"moth": {"why": "x", "until": "soon"}}', "[]", "{"):
            for file in ("sorting.json", "sorting-pace.json"):
                (archive._root() / file).write_text(bad)
            self.assertEqual(len(sort._ready()), 2)
            sort.state()

    def test_one_instance_that_cannot_be_looked_at_does_not_stop_the_others(self):
        due = sort._due

        def broken(db, name):
            if name == "moth":
                raise UnicodeDecodeError("utf-8", b"x", 0, 1, "bad")
            return due(db, name)
        with mock.patch.object(sort, "_due", broken):
            self.assertEqual(sort._ready(), ["wisp"])

    def test_a_model_that_never_answers_is_ended_and_closed(self):
        closed = []

        def hung(name, route, text):
            sort._begin(name, route)
            try:
                select.select([], [], [], 30)
            finally:
                closed.append(name)
        began = time.monotonic()
        with mock.patch.object(sort, "_ask", hung):
            self.assertEqual(sort.run_within(1), 0)
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(len(closed), 1)
        self.assertIn(closed[0], sort._held())
        self.assertEqual(signal.getsignal(signal.SIGALRM), signal.SIG_DFL)

    def test_a_model_changed_meanwhile_gets_no_question_made_for_another(self):
        seen = []

        def switched(name, route, text):
            self.models[name] = "claude-x"
            seen.append(route[0])
            return "no"
        with mock.patch.object(sort, "_ask", switched):
            sort._sort("wisp")
        self.assertEqual(set(seen), {"openrouter"})

    def test_an_answer_about_an_older_text_is_dropped(self):
        def put_back(name, route, text):
            with archive._db(write=True) as db:
                db.execute("UPDATE revision SET sha=(SELECT sha FROM blob ORDER BY sha LIMIT 1) WHERE doc=?", (self.of("wisp")["0.md"]["id"],))
            return self.answer(name, route, text)
        self.doc("zero\n", "0.md", age=900)
        with mock.patch.object(sort, "_ask", put_back), mock.patch.object(sort, "BATCH", 30):
            sort._sort("wisp")
        self.assertEqual({p for p, d in self.of("wisp").items() if not d["sorted"]}, {"0.md"})


class KeptTest(Base):
    def test_it_comes_back_from_an_export_and_an_older_shaft_reads_an_archive_without_it(self):
        self.doc("a\n", "a.md")
        self.fill()
        early = self.base / "early"
        archive.export(early)
        self.assertEqual(json.loads((early / "manifest.json").read_text())["version"], 3)
        sort.run()
        doc = self.of("wisp")["a.md"]
        about.change_labels(doc["id"], [("topic", "House")], [])
        kept, late = self.of("wisp")["a.md"]["labels"], self.base / "late"
        archive.export(late)
        self.assertEqual(json.loads((late / "manifest.json").read_text())["version"], 4)
        self.assertIn("A title", (late / "history" / doc["id"] / "about.md").read_text())
        archive.check_folder(late)
        archive._path().unlink()
        archive.restore_folder(late)
        back = self.of("wisp")["a.md"]
        self.assertEqual([back[k] for k in ("shown_title", "about", "labels")], ["A title", "What it says.", kept])
        self.assertEqual(self.topic("a.md"), "House")

    def test_a_document_deleted_for_good_leaves_nothing_of_it(self):
        self.doc("a\n", "a.md")
        self.sorted()
        doc = self.of("wisp")["a.md"]["id"]
        archive.trash(doc, True)
        archive.purge(doc)
        with closing(sqlite3.connect(archive._path())) as db:
            self.assertEqual([db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("sorting", "label")], [0, 0])

    def test_what_was_only_sorted_by_itself_can_enter_again(self):
        self.doc("a\n", "a.md")
        self.sorted()
        with archive._db() as db:
            self.assertEqual(intake.refillable(db), 1)
        sort.set_working(self.of("wisp")["a.md"]["id"], True)
        with archive._db() as db:
            self.assertEqual(intake.refillable(db), 0)

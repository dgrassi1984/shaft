"""Autonomous work from isolated supervisor records, with no external model or mail calls."""
import json
import multiprocessing
import os
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import commitments, core, dashboard, mail, messages, metrics, modelcall, runner, served, waiting, work
from supervisor import battery, broker, delete, jobs, panel, provider, settings, trial, web_commitments

NAME = "example"
NOW = datetime(2026, 11, 3, 15)
AT = "2026-11-03T14:00:00"
START = "2026-11-03T13:50:00"


def answer(*ids, new=None, news=(), internal=False, change="Made progress", asks="", finished=False):
    return {"work": list(ids), "news": list(news), "new": new, "internal": internal, "change": change,
            "asks": asks, "finished": finished}


def new(title="Prepare report"):
    return {"title": title, "why": "Review the figures"}


def cycle(at=AT, **fields):
    return {"ts": at, "run_started": START, "kind": "live", "intent": {"goal": "Report"},
            "ended_by": "finish", **fields}


def add_dismissal(ident, entered, release):
    with work.edit(NAME) as data:
        entered.set()
        if release is not None:
            release.wait(5)
        data["dismissed"].append(ident)


class WorkTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sup, self.inst = base / "sup", base / "instances"
        self.root = self.inst / NAME
        self.root.mkdir(parents=True)
        (self.root / "shaft").mkdir()
        (self.root / ".git").touch()
        self.sup.mkdir()
        for module, attr, value in ((core, "SUP_DIR", self.sup), (core, "INSTANCES", self.inst),
                                    (commitments, "INSTANCES", self.inst), (commitments, "SUP_DIR", self.sup),
                                    (metrics, "INSTANCES", self.inst), (metrics, "SUP_DIR", self.sup),
                                    (work, "_now", lambda: NOW),
                                    (messages, "history", mock.Mock(return_value=[])),
                                    (dashboard, "live_activity", mock.Mock(return_value={"state": "idle"})),
                                    (waiting, "_items", mock.Mock(return_value=[]))):
            self.enterContext(mock.patch.object(module, attr, value))
        self.enterContext(mock.patch.object(work, "MODEL", "claude-haiku-5-5"))

    def episodes(self, *rows):
        path = self.root / "memory/episodes/2026-11-03.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def fake_answer(self, result, check, log):
        self.assertEqual(check(result, work.SCHEMA), "")
        log(modelcall.Call("claude-haiku-5-5", {}, 0.01, 0.1, None))
        return modelcall.Answer(json.dumps(result), {}, 0.01, "claude-haiku-5-5")

    def put(self, result, at=AT, *, ep=None, facts=(), delivered=(), key=None):
        with work.edit(NAME) as data:
            work._save_record(data, key or "cycle:" + at, at, ep or cycle(at), result, list(facts), list(delivered))
            return next(reversed(data["works"]), None)

    def test_filing_is_in_order_drops_unknown_ids_and_checks_quotes(self):
        self.episodes(cycle("2026-11-03T14:20:00"), cycle(), cycle(kind="exam"), cycle(kind="talk"),
                      cycle("2026-10-29T14:00:00"))
        messages.history.return_value = [{"from": NAME, "to": "operator", "ts": AT, "file": "note.md",
                                          "text": "Which date?", "talk": None}]
        prompts = []

        def ask(model, system, prompt, **kw):
            prompts.append(json.loads(prompt[0]["content"]))
            if len(prompts) == 1:
                self.assertEqual(prompts[-1]["works"], [])
                out = answer("w-unknown", new=new(), asks="Which date?")
            else:
                ident = prompts[-1]["works"][0]["id"]
                self.assertEqual(prompts[-1]["works"][0]["change"], "Made progress")
                out = answer(ident, "w-unknown", asks="Invented question?", news=[ident, "w-unknown"])
            return self.fake_answer(out, kw["check"], kw["log"])

        with mock.patch.object(modelcall, "ask", side_effect=ask), \
                mock.patch.object(work, "_save_record", wraps=work._save_record) as save, \
                mock.patch.object(waiting, "_question_chat", return_value="from"):
            work.file_pending(NAME)
            work.file_pending(NAME)
        data = work.load(NAME)
        self.assertIsNone(data["error"])
        self.assertTrue(data["backfilled"])
        self.assertEqual(len(prompts), 2)
        first, second = data["records"].values()
        self.assertEqual(first["at"], AT)
        self.assertEqual(first["works"], second["works"])
        self.assertEqual(save.call_args.args[4]["news"], second["works"])
        self.assertEqual(first["ask"], {"file": "note.md", "quote": "Which date?"})
        self.assertIsNone(second["ask"])
        self.assertFalse(work.listing(NAME)["works"][0]["changed"])
        self.assertEqual(len((self.sup / "work_usage.jsonl").read_text().splitlines()), 2)

    def test_pending_cycle_is_listed_before_delivery_snapshots(self):
        args = {"account": "example", "body": "Review", "subject": "Report"}
        result = "Draft left in example, not sent.\nSubject: Report\nHandle: example/draft/r-1"
        self.episodes(cycle(tools=[{"tool": "mail_draft", "args": args, "result": result}]))
        pending = work._pending

        def list_pending(*args_, **kwargs):
            messages.history.return_value = [{"from": NAME, "to": "operator", "ts": AT, "file": "note.md",
                                              "text": "Report ready", "talk": None}]
            served.run_event(NAME, START, "live", "start", datetime.fromisoformat(START))
            served.keep(NAME, "mail_draft", result, START, datetime.fromisoformat(AT), kind="live",
                        args=served.args_digest("mail_draft", args))
            served.run_event(NAME, START, "live", "end", datetime.fromisoformat(AT))
            return pending(*args_, **kwargs)

        with mock.patch.object(work, "_pending", side_effect=list_pending), \
             mock.patch.object(work, "_ask", return_value=answer(new=new(), finished=True)), \
             mock.patch.object(waiting, "_question_chat", return_value="from"):
            work.file_pending(NAME)
        facts = work.load(NAME)["records"]["cycle:" + AT]["facts"]
        self.assertEqual({(f["kind"], f["ref"]) for f in facts}, {("message", "note.md"), ("draft", "r-1")})

    def test_unreadable_episode_day_is_reported_until_recovered(self):
        self.episodes(cycle())
        day = "2026-11-03.jsonl"
        read = metrics.safe_read

        def unreadable(root, rel, *args, **kwargs):
            if rel.endswith(day):
                raise PermissionError("denied")
            return read(root, rel, *args, **kwargs)

        with mock.patch.object(work, "_ask", return_value=answer(new=new())), \
             mock.patch.object(core, "FILE_READ_MAX_MB", 0):
            work.file_pending(NAME)
            self.assertIn(day, work.listing(NAME)["error"])
            self.assertEqual(metrics.indexed_live_episodes(NAME), [])
        with mock.patch.object(metrics, "safe_read", side_effect=unreadable), \
             mock.patch.object(work, "_ask", return_value=answer(new=new())):
            work.file_pending(NAME)
            self.assertIn(day, work.listing(NAME)["error"])
            self.assertEqual(metrics.indexed_live_episodes(NAME), [])
        path = self.root / "memory/episodes" / day
        outside = self.sup / "outside.jsonl"
        path.rename(outside)
        path.symlink_to(outside)
        with mock.patch.object(work, "_ask", return_value=answer(new=new())) as ask:
            work.file_pending(NAME)
            ask.assert_not_called()
            self.assertIn(day, work.listing(NAME)["error"])
        path.unlink()
        outside.rename(path)
        with mock.patch.object(work, "_ask", return_value=answer(new=new())):
            work.file_pending(NAME)
        self.assertEqual(work.listing(NAME)["error"], "")
        self.assertIn("cycle:" + AT, work.load(NAME)["records"])

    def test_first_filing_uses_three_days_even_if_waiting_created_store_earlier(self):
        with mock.patch.object(work, "_now", return_value=NOW - timedelta(days=7)), work.edit(NAME):
            pass
        work._path(NAME).with_suffix(".file.lock").touch()
        self.episodes(cycle("2026-10-29T14:00:00"), cycle())
        self.assertEqual(work.listing(NAME)["unfiled"], 1)
        reply = modelcall.Answer(json.dumps(answer(new=new())), {}, 0, "m")
        with mock.patch.object(modelcall, "ask", return_value=reply) as ask:
            work.file_pending(NAME)
            ask.assert_called_once()
        self.assertEqual(list(work.load(NAME)["records"]), ["cycle:" + AT])

    def test_empty_backfill_persists_its_boundary_and_legacy_store_loads(self):
        path = work._path(NAME)
        path.parent.mkdir()
        old = work._empty()
        old.pop("backfilled")
        old.pop("attempts")
        path.write_text(json.dumps(old))
        self.assertFalse(work.load(NAME)["backfilled"])
        work.file_pending(NAME)
        data = work.load(NAME)
        self.assertTrue(data["backfilled"])
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(days=4)):
            self.episodes(cycle())
            self.assertEqual(work.listing(NAME)["unfiled"], 1)
            self.assertEqual(work.load(NAME)["since"], data["since"])

    def test_model_failure_leaves_unfiled_and_retries(self):
        self.episodes(cycle(), cycle("2026-11-03T14:30:00"))
        with mock.patch.object(modelcall, "ask", side_effect=modelcall.ModelCallError("unavailable")) as failed:
            work.file_pending(NAME)
            failed.assert_called_once()
        self.assertEqual(work.load(NAME)["attempts"], {})
        got = work.listing(NAME)
        self.assertEqual(got["unfiled"], 2)
        self.assertIn("unavailable", got["error"])
        reply = modelcall.Answer(json.dumps(answer(new=new())), {}, 0, "m")
        with mock.patch.object(modelcall, "ask", return_value=reply):
            work.file_pending(NAME)
        self.assertEqual(work.listing(NAME)["unfiled"], 0)
        self.assertEqual(work.listing(NAME)["error"], "")

    def test_invalid_filing_asks_again_and_then_errors(self):
        self.episodes(cycle())
        out = modelcall.Answer(json.dumps(answer("w-unknown")), {}, 0, "m")
        with mock.patch.object(modelcall, "ask", return_value=out) as ask:
            work.file_pending(NAME)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(work.listing(NAME)["unfiled"], 1)
        self.assertTrue(work.listing(NAME)["error"])

    def test_invalid_first_record_does_not_block_second_and_falls_back_after_three_passes(self):
        later = "2026-11-03T14:30:00"
        goal = "One two three four five six seven eight nine ten eleven"
        self.episodes(cycle(intent={"goal": goal}), cycle(later))
        bad = modelcall.Answer(json.dumps(answer("w-unknown")), {}, 0, "m")
        good = modelcall.Answer(json.dumps(answer(new=new(goal))), {}, 0, "m")
        with mock.patch.object(modelcall, "ask", side_effect=[bad, bad, good, bad, bad, bad, bad]) as ask:
            work.file_pending(NAME)
            data = work.load(NAME)
            self.assertEqual(list(data["records"]), ["cycle:" + later])
            self.assertEqual(data["attempts"], {"cycle:" + AT: 1})
            self.assertEqual(next(iter(data["works"].values()))["title"], "One two three four five six seven eight nine ten")
            work.file_pending(NAME)
            self.assertEqual(work.load(NAME)["attempts"], {"cycle:" + AT: 2})
            work.file_pending(NAME)
        data = work.load(NAME)
        self.assertEqual(ask.call_count, 7)
        self.assertEqual(data["attempts"], {})
        self.assertEqual(set(data["records"]), {"cycle:" + AT, "cycle:" + later})
        self.assertEqual(len(data["works"]), 2)
        self.assertIsNone(data["error"])

    def test_promise_cannot_be_classified_as_internal(self):
        record = {"promise": True, "goal": "Review report"}

        def ask(model, system, prompt, **kw):
            self.assertEqual(kw["schema"]["properties"]["internal"]["enum"], [False])
            self.assertTrue(kw["check"](answer(internal=True), work.SCHEMA))
            for instruction in ("must never be internal", "language most existing works use",
                                "one work across its days", "same outcome forward",
                                "nothing is left to do, decide or wait for", "result for the operator"):
                self.assertIn(instruction, system)
            return modelcall.Answer(json.dumps(answer(new=new("Review"))), {}, 0, "m")

        with mock.patch.object(modelcall, "ask", side_effect=ask):
            self.assertEqual(work._ask(work._empty(), record)["new"]["title"], "Review")

    def test_only_selected_full_episodes_are_loaded_and_an_unreadable_one_shows(self):
        later = "2026-11-03T14:30:00"
        self.episodes(cycle(), cycle(later), cycle(intent={"goal": 1}), cycle("invalid"))
        reply = modelcall.Answer(json.dumps(answer(new=new())), {}, 0, "m")
        full = metrics.full_episode

        def load(root, row):
            if row["ts"] == AT:
                raise ValueError("bad episode")
            return full(root, row)

        with mock.patch.object(metrics, "full_episode", side_effect=load) as read, \
             mock.patch.object(modelcall, "ask", return_value=reply):
            work.file_pending(NAME)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(list(work.load(NAME)["records"]), ["cycle:" + later])
            self.assertIn("Cannot read the cycle", work.load(NAME)["error"]["text"])
            work.file_pending(NAME)
            self.assertEqual(read.call_count, 3)

    def test_cycles_are_filed_while_the_day_s_file_grows(self):
        """2026-12-22: a pass held one snapshot across its model calls, so a cycle written while it filed the day
        before made every cycle of today unreadable, and they were left out without a word."""
        before, later, during = "2026-11-02T15:00:00", "2026-11-03T14:30:00", "2026-11-03T14:45:00"
        self.episodes(cycle(), cycle(later))
        (self.root / "memory/episodes/2026-11-02.jsonl").write_text(json.dumps(cycle(before)) + "\n")

        def ask(*_, **__):
            self.episodes(cycle(), cycle(later), cycle(during))
            return modelcall.Answer(json.dumps(answer(new=new())), {}, 0, "m")

        with mock.patch.object(modelcall, "ask", side_effect=ask):
            work.file_pending(NAME)
        data = work.load(NAME)
        self.assertEqual(list(data["records"]), ["cycle:" + at for at in (before, AT, later)])
        self.assertIsNone(data["error"])

    def test_nothing_awaits_filing_when_it_is_off(self):
        self.episodes(cycle())
        self.assertEqual(work.listing(NAME)["unfiled"], 1)
        with mock.patch.object(work, "MODEL", core.NO_FALLBACK):
            self.assertEqual(work.listing(NAME)["unfiled"], 0)

    def test_states_obey_precedence_and_need_actual_delivery(self):
        ident = self.put(answer(new=new(), finished=True))
        w = work.load(NAME)["works"][ident]
        records = work._group_records(work.load(NAME))[ident]
        p = {"status": "open", "due": "2026-11-03T16:00:00", "promise": "Review"}
        overdue = {**p, "status": "overdue", "due": "2026-11-03T12:00:00"}
        record = records[0][1]
        record["facts"] = [work._fact("document", AT, "a.md", "Report")]
        self.assertEqual(work._row(w, records, [], set(), set())["state"], "quiet")
        w["finished"] = False
        self.assertEqual(work._row(w, records, [], set(), set())["state"], "open")
        record["facts"].append(work._fact("message", AT, "note.md", "Report"))
        for expected, ps, waits, live in (("waiting", [overdue], {ident}, {ident}),
                                          ("working", [overdue], set(), {ident}), ("stuck", [overdue], set(), set()),
                                          ("scheduled", [p], set(), set()), ("delivered", [], set(), set())):
            self.assertEqual(work._row(w, records, ps, waits, live)["state"], expected)
        newer = {**record, "facts": [], "at": "2026-11-03T14:30:00"}
        self.assertEqual(work._row(w, [("cycle:new", newer), *records], [], set(), set())["state"], "open")
        w["finished"] = True
        self.assertEqual(work._row(w, [("cycle:new", newer), *records], [], set(), set())["state"], "delivered")
        w["finished"] = False
        record["ended_badly"] = True
        self.assertEqual(work._row(w, records, [p], set(), set())["state"], "scheduled")
        newer = {**record, "at": "2026-11-03T14:30:00"}
        self.assertEqual(work._row(w, [("cycle:new", newer), *records], [p], set(), set())["state"], "stuck")
        newer = {**record, "ended_badly": False, "at": "2026-11-03T14:30:00"}
        self.assertEqual(work._row(w, [("cycle:new", newer), *records], [p], set(), set())["state"], "scheduled")
        record.update(ended_badly=False, facts=[], at="2026-11-02T14:59:59")
        just_due = {**p, "status": "overdue", "due": "2026-11-03T14:30:00"}
        self.assertEqual(work._row(w, records, [just_due], set(), set())["state"], "open")
        self.assertEqual(work._row(w, records, [], set(), set())["state"], "quiet")

    def test_one_cut_short_cycle_does_not_leave_work_stuck(self):
        self.put(answer(new=new()), ep=cycle(ended_by="timeout"))
        self.assertEqual(work.listing(NAME)["works"][0]["state"], "open")
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(days=1)):
            self.assertEqual(work.listing(NAME, all_rows=True)["works"][0]["state"], "quiet")

    def test_only_kept_promise_records_make_recent_work_quiet(self):
        pid, second = "c1103-1400-1", "c1103-1400-2"
        ident = self.put(answer(new=new()), key="promise:" + pid)
        self.put(answer(ident), key="promise:" + second)
        kept = {"id": pid, "status": "kept", "due": AT, "promise": "Review", "made_at": AT,
                "criterion": "Checked"}
        for status, expected in (("kept", "quiet"), ("superseded", "open"), ("void", "open"),
                                 ("broken", "open"), ("open", "open")):
            with self.subTest(status=status), mock.patch.object(work, "_promises", return_value={
                    pid: kept, second: {**kept, "id": second, "status": status}}):
                self.assertEqual(work.detail(NAME, ident)["state"], expected)
                self.assertEqual(bool(work.listing(NAME)["works"]), expected != "quiet")
        with mock.patch.object(work, "_promises", return_value={pid: kept}):
            self.assertEqual(work.detail(NAME, ident)["state"], "open")
        self.put(answer(ident))
        with mock.patch.object(work, "_promises", return_value={pid: kept, second: {**kept, "id": second}}):
            self.assertEqual(work.detail(NAME, ident)["state"], "open")

    def test_listing_includes_every_work_except_quiet_stopped_and_merged(self):
        ids = {state: self.put(answer(new=new(state), finished=state == "quiet"),
                               work._iso(NOW - timedelta(minutes=i + 1)),
                               facts=[work._fact("message", AT, "note.md", "Report")] if state == "delivered" else [])
               for i, state in enumerate(("waiting", "working", "stuck", "open", "scheduled", "delivered",
                                          "quiet", "stopped", "merged"))}
        for i, state in ((1, "stuck"), (2, "scheduled")):
            self.put(answer(ids[state]), key=f"promise:c1103-1400-{i}")
        promises = {f"c1103-1400-{i}": {"id": f"c1103-1400-{i}", "status": "open", "due": due,
                    "promise": "Review", "made_at": AT} for i, due in
                    ((1, "2026-11-03T12:00:00"), (2, "2026-11-04"))}
        work.change(NAME, ids["stopped"], "stop")
        work.change(NAME, ids["merged"], "merge", into=ids["open"])
        waiting._items.return_value = [{"work": {"id": ids["waiting"]}}]
        with mock.patch.object(work, "_promises", return_value=promises), \
             mock.patch.object(work, "_live_now", return_value=(None, {ids["working"]}, None)):
            visible = {r["id"]: r["state"] for r in work.listing(NAME)["works"]}
            self.assertEqual(visible, {ident: state for state, ident in ids.items()
                                       if state not in ("quiet", "stopped", "merged")})
            self.assertEqual({r["id"] for r in work.listing(NAME, all_rows=True)["works"]},
                             set(ids.values()) - {ids["merged"]})

    def test_last_cycle_is_the_newest_finished_live_episode_by_parsed_time(self):
        self.assertIsNone(work.listing(NAME)["last_cycle"])
        latest = "2026-11-03T14:30:00+01:00"
        self.episodes(cycle("2026-11-03T15:00:00+02:00"), cycle(latest),
                      cycle("2026-11-03T16:00:00+01:00", kind="talk"), cycle("invalid"))
        self.assertEqual(work.listing(NAME)["last_cycle"], latest)

    def test_two_cut_short_cycles_leave_work_stuck_for_only_24_hours(self):
        ident = self.put(answer(new=new()), ep=cycle(ended_by="timeout"))
        later = "2026-11-03T14:30:00"
        self.put(answer(ident), later, ep=cycle(later, ended_by="timeout"))
        self.assertEqual(work.listing(NAME)["works"][0]["state"], "stuck")
        boundary = datetime.fromisoformat(later) + timedelta(hours=24)
        with mock.patch.object(work, "_now", return_value=boundary):
            self.assertEqual(work.listing(NAME)["works"][0]["state"], "stuck")
        with mock.patch.object(work, "_now", return_value=boundary + timedelta(seconds=1)):
            self.assertEqual(work.listing(NAME, all_rows=True)["works"][0]["state"], "quiet")
        work.close(NAME, ident, "operator")
        self.assertEqual(work.detail(NAME, ident)["state"], "quiet")

    def test_success_between_cut_short_cycles_does_not_leave_work_stuck(self):
        ident = self.put(answer(new=new()), ep=cycle(ended_by="timeout"))
        self.put(answer(ident), "2026-11-03T14:10:00")
        later = "2026-11-03T14:30:00"
        self.put(answer(ident), later, ep=cycle(later, ended_by="timeout"))
        self.assertEqual(work.listing(NAME)["works"][0]["state"], "open")

    def test_old_overdue_promise_still_leaves_work_stuck(self):
        at = "2026-10-30T14:00:00"
        ident = self.put(answer(new=new()), at)
        data = work.load(NAME)
        records = work._group_records(data)[ident]
        overdue = {"status": "overdue", "due": at, "promise": "Review"}
        self.assertEqual(work._row(data["works"][ident], records, [overdue], set(), set())["state"], "stuck")

    def test_served_result_and_arguments_are_both_required(self):
        args = {"account": "example", "body": "Review", "subject": "Report"}
        result = "Draft left in example, not sent.\nSubject: Report\nHandle: example/draft/r-1"
        served.run_event(NAME, START, "live", "start", datetime.fromisoformat(START))
        served.keep(NAME, "mail_draft", result, START, datetime.fromisoformat(AT), kind="live",
                    args=served.args_digest("mail_draft", args))
        served.run_event(NAME, START, "live", "end", datetime.fromisoformat(AT))
        step = {"tool": "mail_draft", "args": args, "result": result}
        record = served.Record(NAME)
        facts, _ = work._cycle_facts(NAME, cycle(tools=[step]), [], record)
        self.assertEqual([(f["kind"], f["ref"]) for f in facts], [("draft", "r-1")])
        for wrong in ({**step, "args": {**args, "subject": "Other"}}, {**step, "result": result + "!"}):
            self.assertEqual(work._cycle_facts(NAME, cycle(tools=[wrong]), [], record), ([], []))

    def test_written_document_exists_and_attachments_are_results(self):
        doc = self.root / "notes/docs/report.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("Report")
        call = {"tool": "write_file", "args": {"path": "notes/docs/report.md"}, "result": "wrote"}
        row = {"from": NAME, "to": "operator", "file": "note.md", "ts": AT, "talk": None, "text": "Report",
               "attachments": [{"name": "report.pdf", "path": "operator-inbox/attachments/report.pdf"}]}
        with mock.patch.object(waiting, "_question_chat", return_value="from"):
            facts, _ = work._cycle_facts(NAME, cycle(tools=[None, {"tool": [], "result": "ok"}, call]),
                                        [{**row, "attachments": [None, {"path": 1}, *row["attachments"]]}],
                                        served.Record(NAME))
        self.assertEqual({(f["kind"], f["ref"]) for f in facts},
                         {("document", "report.md"), ("message", "note.md"), ("document", "message/note.md/2")})
        doc.unlink()
        self.assertEqual(work._cycle_facts(NAME, cycle(tools=[call]), [], served.Record(NAME)), ([], []))

    def test_merge_chain_and_stopped_work_still_collects(self):
        first = self.put(answer(new=new()))
        second = self.put(answer(new=new("Check figures")), "2026-11-03T14:10:00")
        third = self.put(answer(new=new("Publish tables")), "2026-11-03T14:20:00")
        work.change(NAME, first, "merge", into=second)
        work.change(NAME, second, "merge", into=third)
        with self.assertRaises(work.Refused):
            work.change(NAME, third, "merge", into=first)
        self.assertEqual(work.detail(NAME, first)["id"], third)
        self.assertEqual(work.detail(NAME, first)["count"], 3)
        work.change(NAME, third, "stop")
        self.assertEqual(work.listing(NAME)["works"], [])
        self.assertEqual(work._choices(work.load(NAME))[0]["id"], third)
        self.put(answer(third), "2026-11-03T14:30:00")
        self.assertEqual(work.listing(NAME)["works"], [])
        self.assertEqual(work.listing(NAME, all_rows=True)["works"][0]["count"], 4)
        work.change(NAME, third, "follow")
        self.assertEqual(work.listing(NAME)["works"][0]["id"], third)

    def test_2026_12_24_checks_with_no_news_used_to_keep_old_work_open(self):
        ident = self.put(answer(new=new()), "2026-11-01T14:00:00")
        delivery = work._fact("message", AT, "report.md", "Report ready")
        self.put(answer(ident), facts=[delivery])
        self.assertTrue(work.detail(NAME, ident)["closable"])
        work.close(NAME, ident, "operator")
        closed = {"at": work._iso(NOW), "by": "operator", "why": ""}
        later = "2026-11-03T15:10:00"
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(minutes=15)):
            self.put(answer(ident, change=""), later)
            work.close(NAME, ident, "instance", "Closed earlier")
            row = work.detail(NAME, ident)
            self.assertEqual((row["state"], row["closed"], row["closable"]), ("quiet", closed, False))
            self.assertEqual(work.listing(NAME)["works"], [])
            # The operator closed it before the running cycle delivered its result.
            self.put(answer(ident), later, facts=[{**delivery, "at": later}])
            row = work.detail(NAME, ident)
            self.assertEqual((row["state"], row["closed"]), ("delivered", None))

    def test_instance_closes_running_work_and_a_later_result_reopens_it(self):
        ident = self.put(answer(new=new()))
        live = (None, {ident}, None)
        with mock.patch.object(work, "_live_now", return_value=live):
            with self.assertRaisesRegex(work.Refused, "Give a reason"):
                work.close(NAME, ident, "instance", " \n ")
            why = "  Report\n sent   token=secret-example " + "x" * 250
            work.close(NAME, ident, "instance", why)
        closure = work.load(NAME)["works"][ident]["closed"]
        self.assertEqual(closure, {"at": work._iso(NOW), "by": "instance",
                                  "why": ("Report sent token=[redacted] " + "x" * 250)[:200]})
        self.assertEqual(work.detail(NAME, ident)["state"], "quiet")
        later = "2026-11-03T15:10:00"
        delivery = work._fact("message", later, "report.md", "Report ready")
        # Both the closing cycle and a late-filed earlier cycle started before the closure.
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(minutes=20)):
            self.put(answer(ident, news=[ident]), later, facts=[delivery])
            self.put(answer(ident, news=[ident]), "2026-11-03T14:30:00")
            row = work.detail(NAME, ident)
            self.assertEqual((row["state"], row["closed"]), ("delivered", closure))
            self.put(answer(ident, news=[ident]), "2026-11-03T15:15:00",
                     ep=cycle("2026-11-03T15:15:00", run_started="2026-11-03T15:12:00"))
            row = work.detail(NAME, ident)
            self.assertEqual((row["state"], row["closed"]), ("open", None))

    def test_multi_work_delivery_and_ask_only_reopen_resolved_news_id(self):
        first = self.put(answer(new=new()))
        other = self.put(answer(new=new("Check figures")), "2026-11-03T14:10:00")
        target = self.put(answer(new=new("Publish tables")), "2026-11-03T14:20:00")
        work.change(NAME, first, "merge", into=target)
        for ident in (target, other):
            work.close(NAME, ident, "operator")
        later = "2026-11-03T15:10:00"
        self.put(answer(target, other, news=[first], asks="Which date?"), later,
                 facts=[work._fact("message", later, "note.md", "Which date?")],
                 delivered=[{"file": "note.md", "text": "Which date?"}])
        self.assertIsNone(work.detail(NAME, target)["closed"])
        self.assertEqual(work.detail(NAME, other)["closed"]["by"], "operator")

    def test_new_promise_reopens_and_open_promises_always_show(self):
        ident = self.put(answer(new=new()))
        work.close(NAME, ident, "instance", "Sent the report")
        pid = "c1103-1505-1"
        at = "2026-11-03T15:05:00"
        p = {"id": pid, "status": "open", "due": "2026-11-03T16:00:00", "made_at": at,
             "promise": "Check figures", "criterion": "Figures checked"}
        self.put(answer(ident), at, ep=p, key="promise:" + pid)
        with mock.patch.object(work, "_promises", return_value={pid: p}), \
                mock.patch.object(work, "_now", return_value=NOW + timedelta(minutes=10)):
            row = work.detail(NAME, ident)
            self.assertEqual((row["state"], row["closed"], row["closable"]), ("scheduled", None, False))
            with work.edit(NAME) as data:
                data["works"][ident]["closed"] = {"at": work._iso(NOW), "by": "operator", "why": ""}
            self.assertEqual(work.detail(NAME, ident)["state"], "scheduled")
            # Listed among the works still going on, not among the recent closures the limit can cut.
            self.assertIn("| scheduled |", work.record_text(NAME, 1))

    def test_a_cycle_with_no_recorded_start_does_not_undo_the_instances_closure(self):
        ident = self.put(answer(new=new()))
        work.close(NAME, ident, "instance", "Sent the report")
        later = "2026-11-03T15:10:00"
        self.put(answer(ident, news=[ident]), later, ep=cycle(later, run_started=None))
        self.assertIsNotNone(work.load(NAME)["works"][ident]["closed"])

    def test_closing_reads_the_slow_records_before_taking_the_lock(self):
        ident = self.put(answer(new=new()))
        locked = []

        def waits(*_):
            with work._lock(work._path(NAME).with_suffix(".lock"), wait=False) as held:
                locked.append(not held)
            return set()

        with mock.patch.object(work, "_waiting_ids", side_effect=waits):
            work.close(NAME, ident, "operator")
        self.assertEqual(locked, [False])

    def test_closure_refuses_missing_work_open_promises_waiting_and_operator_working(self):
        ident = self.put(answer(new=new()))
        with self.assertRaisesRegex(work.Missing, "no longer exists"):
            work.close(NAME, "w-00000000", "operator")
        pid = "c1103-1400-1"
        self.put(answer(ident), key="promise:" + pid)
        for who in ("operator", "instance"):
            with self.assertRaisesRegex(work.Refused, "promise must be settled"):
                work.close(NAME, "promise:" + pid, who, "Finished report")
            with mock.patch.object(work, "_promises", return_value={pid: {"status": "overdue"}}):
                with self.assertRaisesRegex(work.Refused, "promise must be settled"):
                    work.close(NAME, ident, who, "Finished report")
            waiting._items.return_value = [{"work": {"id": ident}}]
            with self.assertRaisesRegex(work.Refused, "waits for the operator's answer"):
                work.close(NAME, ident, who, "Finished report")
            waiting._items.return_value = []
        with mock.patch.object(work, "_live_now", return_value=(None, {ident}, None)):
            self.assertFalse(work.detail(NAME, ident)["closable"])
            with self.assertRaisesRegex(work.Refused, "A cycle is working"):
                work.close(NAME, ident, "operator")
        self.assertIsNone(work.detail(NAME, ident)["closed"])

    def test_merge_only_keeps_the_targets_closure_if_both_were_closed(self):
        for source_closed, target_closed in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(source_closed=source_closed, target_closed=target_closed):
                source = self.put(answer(new=new()))
                target = self.put(answer(new=new("Check figures")), "2026-11-03T14:10:00")
                if source_closed:
                    work.close(NAME, source, "instance", "Done here")
                if target_closed:
                    work.close(NAME, target, "operator")
                work.change(NAME, source, "merge", into=target)
                closed = work.detail(NAME, source)["closed"]
                expected = {"at": work._iso(NOW), "by": "operator", "why": ""} if source_closed and target_closed else None
                self.assertEqual(closed, expected)

    def test_old_store_loads_without_closed_and_malformed_closures_are_rejected(self):
        ident = self.put(answer(new=new()))
        self.assertNotIn("closed", work.load(NAME, strict=True)["works"][ident])
        self.assertIsNone(work.detail(NAME, ident)["closed"])
        good = {"at": work._iso(NOW), "by": "instance", "why": "Finished"}
        for bad in (False, [], {}, {**good, "at": "bad"}, {**good, "by": "someone"},
                    {**good, "why": None}, {**good, "extra": 1}):
            data = work.load(NAME, strict=True)
            data["works"][ident]["closed"] = bad
            with self.subTest(bad=bad):
                self.assertFalse(work._valid(data))
        work.change(NAME, ident, "reopen")
        self.assertIsNone(work.load(NAME, strict=True)["works"][ident]["closed"])

    def test_work_done_broker_simulates_without_writing_and_respects_cutoff(self):
        ident = self.put(answer(new=new(), change="Prior change"))
        future = "2026-11-03T15:10:00"
        later = self.put(answer(new=new("Later work")), future)
        self.put(answer(ident, change="Later change", finished=True), "2026-11-03T15:11:00")
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(minutes=15)):
            work.close(NAME, ident, "operator")
        path = work._path(NAME)
        before = path.read_bytes()
        with mock.patch.object(broker.Broker, "_shared_folders", return_value={}), \
                mock.patch.object(broker.Broker, "_make_egress", return_value=None):
            replay = broker.ReplayBroker(NAME, self.root.parent.parent, {}, self.sup / "broker.log",
                state_root=self.root, start_commit="a" * 40, as_of=NOW, cache={}, cache_lock=threading.Lock(),
                billed="example@trial", tools_log=self.sup / "tools.log")
            live = broker.Broker(NAME, self.root.parent.parent, {}, self.sup / "broker.log", root=self.root, network=False)
        query = {"kind": "works"}
        self.assertEqual(replay.call("record", query)["result"],
                         f"{ident} | open | Prepare report | {AT} | Prior change")
        missing = replay.call("work_done", {"work": later, "why": "Ready"})
        self.assertEqual(missing, {"ok": False, "error": "That work no longer exists."})
        args = {"work": ident, "why": "Report ready"}
        done = replay.call("work_done", args)
        self.assertEqual(done, {"ok": True, "result": "Closed “Prepare report”."})
        self.assertIn("simulated: not saved", replay.trace[-1]["tags"])
        self.assertIn("Closed by the instance", replay.call("record", query)["result"])
        self.assertEqual(path.read_bytes(), before)
        work.change(NAME, ident, "reopen")
        live.unavailable = dict(jobs.OFF_IN_JOBS)
        self.assertIn("in a scheduled job", live.call("work_done", args)["error"])
        live.unavailable = {}
        waiting._items.return_value = [{"work": {"id": ident}}]
        self.assertEqual(live.call("work_done", args),
                         {"ok": False, "error": "This work waits for the operator's answer."})
        waiting._items.return_value = []
        self.assertEqual(live.call("work_done", args), done)
        self.assertEqual(work.load(NAME)["works"][ident]["closed"]["by"], "instance")

    def test_record_works_lists_latest_first_limits_and_reports_corrupt_store(self):
        old = self.put(answer(new=new("Old check")), "2026-11-03T13:30:00")
        hidden = self.put(answer(new=new("Stopped check")), "2026-11-03T13:40:00")
        done = self.put(answer(new=new("Delivered report")), "2026-11-03T13:45:00")
        recent = self.put(answer(new=new("New check")))
        work.change(NAME, hidden, "stop")
        work.close(NAME, done, "operator")
        lines = work.record_text(NAME, 3).splitlines()
        self.assertEqual([line.split()[0] for line in lines], [recent, old, done])
        self.assertIn("Closed by the operator", lines[-1])
        self.assertEqual(work.record_text(NAME, 1).splitlines(), [lines[0], "1 more: ask with a higher limit."])
        sent = work._fact("message", "2026-11-03T14:05:00", "note.md", "Report")
        delivered = self.put(answer(new=new("Sent report"), finished=True), "2026-11-03T14:05:00", facts=[sent])
        self.assertEqual([line.split()[0] for line in work.record_text(NAME, 4).splitlines()],
                         [recent, old, delivered, done])
        work.close(NAME, delivered, "operator")
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(days=8)):
            self.assertEqual(work.record_text(NAME, 3), "No works to show.")
        work._path(NAME).write_text("{broken")
        self.assertIn("Cannot read work store", work.record_text(NAME, 1))

    def test_two_processes_edit_without_losing_updates(self):
        ctx = multiprocessing.get_context("fork")
        entered, other, release = ctx.Event(), ctx.Event(), ctx.Event()
        first = ctx.Process(target=add_dismissal, args=("ask:a", entered, release))
        second = ctx.Process(target=add_dismissal, args=("ask:b", other, None))
        first.start()
        try:
            self.assertTrue(entered.wait(3))
            second.start()
            self.assertFalse(other.wait(0.1))
        finally:
            release.set()
            first.join(3)
            if second.pid is not None:
                second.join(3)
        self.assertEqual((first.exitcode, second.exitcode), (0, 0))
        self.assertEqual(work.load(NAME)["dismissed"], ["ask:a", "ask:b"])

    def test_corrupt_store_is_reported_and_never_overwritten(self):
        path = work._path(NAME)
        path.parent.mkdir()
        path.write_text("{broken")
        self.assertIn("Cannot read", work.listing(NAME)["error"])
        with self.assertRaises(work.Refused), work.edit(NAME):
            pass
        work.file_pending(NAME)
        self.assertEqual(path.read_text(), "{broken")

    def test_unfiled_open_promise_and_pruned_keys(self):
        pid = "c1103-1400-1"
        p = {"id": pid, "promise": "Review report", "due": "2026-11-03T16:00:00", "status": "open",
             "criterion": "Figures checked", "made_at": AT, "made_to": "operator"}
        with mock.patch.object(work, "_promises", return_value={pid: p}):
            row, = work.listing(NAME)["works"]
            self.assertEqual((row["id"], row["state"]), ("promise:" + pid, "scheduled"))
            self.assertFalse(row["closable"])
        self.put(answer(internal=True), key="promise:" + pid)
        with mock.patch.object(work, "_promises", return_value={pid: p}):
            self.assertEqual(work.listing(NAME)["works"], [])
            self.assertEqual(work.listing(NAME)["unfiled"], 0)
        ident = self.put(answer(new=new()), key="promise:" + pid)
        work.close(NAME, ident, "operator")
        with mock.patch.object(work, "_now", return_value=NOW + timedelta(days=31)), work.edit(NAME) as data:
            work._prune(data, {pid: p})
            self.assertIn(ident, data["works"])
            work._prune(data, {})
            self.assertNotIn(ident, data["works"])
            self.assertIn("promise:" + pid, data["records"])

    def test_sent_draft_disappears_after_refresh(self):
        path = self.sup / "mail-drafts/example.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"r-1": {"account": "example", "subject": "Report", "created": AT}}))
        with mock.patch.object(core, "mail_grants", return_value=[{"account": "example", "draft": True}]), \
             mock.patch("supervisor.google.Account"), mock.patch.object(core, "secrets_env", return_value={}), \
             mock.patch.object(mail, "draft_message_id", side_effect=["message-id", None]) as status:
            work.refresh_drafts(NAME)
            self.assertEqual([r["draft_id"] for r in work.draft_items(NAME, work.load(NAME))], ["r-1"])
            work.refresh_drafts(NAME)
            self.assertEqual(status.call_count, 1)
            with mock.patch.object(work, "_now", return_value=NOW + timedelta(minutes=3)):
                work.refresh_drafts(NAME)
                self.assertEqual(list(work.draft_items(NAME, work.load(NAME))), [])

    def test_real_ledger_promises_are_filed_before_later_cycles(self):
        ledger = self.root / "memory/commitments.jsonl"
        ledger.parent.mkdir(parents=True)
        ledger.write_text(json.dumps({"event": "made", "id": "c1103-1330-1", "at": "2026-11-03T13:30:00",
            "source": "talk", "promise": "Review figures", "due": "2026-11-03T16:00:00",
            "criterion": "Report checked", "made_to": "operator"}) + "\n")
        self.episodes(cycle())
        self.assertEqual(work.listing(NAME)["unfiled"], 2)
        self.assertEqual(work.listing(NAME)["works"][0]["id"], "promise:c1103-1330-1")
        prompts = []

        def ask(model, system, prompt, **kwargs):
            record = json.loads(prompt[0]["content"])
            prompts.append(record["record"]["goal"])
            choices = record["works"]
            out = answer(choices[0]["id"]) if choices else answer(new=new())
            return self.fake_answer(out, kwargs["check"], kwargs["log"])

        with mock.patch.object(modelcall, "ask", side_effect=ask):
            work.file_pending(NAME)
        self.assertEqual(prompts, ["Review figures", "Report"])
        row, = work.listing(NAME)["works"]
        self.assertEqual((row["count"], row["state"]), (2, "scheduled"))
        self.assertEqual(work.detail(NAME, row["id"])["promises"][0]["id"], "c1103-1330-1")

    def test_recorded_promises_reuse_source_memo(self):
        path = self.root / "memory/commitments.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"event": "made", "id": "c1103-1330-1", "at": AT,
                                   "source": "talk", "promise": "Review", "due": "2026-11-04",
                                   "criterion": "Checked", "made_to": "operator"}) + "\n")
        with mock.patch.object(commitments, "_source_rows", wraps=commitments._source_rows) as check:
            commitments.ledger(NAME, NOW)
            self.assertEqual(len(work._promises(NAME)), 1)
            self.assertEqual(len(work._promises(NAME)), 1)
            check.assert_called_once()

    def test_listing_reads_only_the_changed_episode_day(self):
        self.episodes(cycle())
        day = self.root / "memory/episodes/2026-11-02.jsonl"
        day.write_text(json.dumps(cycle("2026-11-02T14:00:00")) + "\n")
        with mock.patch.object(metrics, "_read_index_rows", wraps=metrics._read_index_rows) as read:
            first = work.listing(NAME)
            self.assertEqual(first["unfiled"], 2)
            self.assertEqual(read.call_count, 2)
            read.reset_mock()
            self.assertEqual(work.listing(NAME), first)
            read.assert_not_called()
            newer = "2026-11-03T14:30:00"
            last = "2026-11-03T14:40:00"
            self.episodes(cycle(), cycle(newer), {**cycle(last), "intent": {"goal": ["invalid"]}},
                          cycle("2026-11-03T14:45:00", kind="talk"), cycle(["invalid"]))
            second = work.listing(NAME)
            self.assertEqual((second["unfiled"], second["last_cycle"]), (3, last))
            self.assertEqual([call.args[1][0] for call in read.call_args_list], ["2026-11-03.jsonl"])
            read.reset_mock()
            replacement = "2026-11-03T14:20:00"
            self.episodes(cycle(replacement))
            third = work.listing(NAME)
            self.assertEqual((third["unfiled"], third["last_cycle"]), (2, replacement))
            self.assertEqual([call.args[1][0] for call in read.call_args_list], ["2026-11-03.jsonl"])

    def test_listing_and_commitments_keep_different_source_memos(self):
        path = self.root / "memory/commitments.jsonl"
        path.parent.mkdir(parents=True)
        row = {"event": "made", "id": "c1103-1330-1", "at": AT, "source": "talk", "promise": "Review",
               "due": "2026-11-04", "criterion": "Checked", "made_to": "operator"}
        path.write_text(json.dumps(row) + "\n")
        self.episodes(cycle())
        with mock.patch.object(commitments, "recorded", return_value=([{**row, "promise": "Recorded review"}], {})), \
             mock.patch.object(jobs, "listing", side_effect=lambda name: {"jobs": []}), \
             mock.patch.object(commitments, "_source_rows", wraps=commitments._source_rows) as check, \
             mock.patch.object(metrics, "_read_index_rows", wraps=metrics._read_index_rows) as read:
            first = work.listing(NAME)
            web = web_commitments.load(NAME)
            self.assertEqual(work.listing(NAME), first)
            self.assertEqual(web_commitments.load(NAME), web)
        self.assertEqual(first["works"][0]["title"], "Recorded review")
        self.assertEqual(web["commitments"][0]["promise"], "Review")
        self.assertEqual(check.call_count, 2)
        read.assert_called_once()

    def test_live_classification_is_in_memory_only_and_scheduled_once(self):
        dashboard.live_activity.return_value = {"state": "in a cycle", "goal": "Review figures", "since": "14:30"}
        with mock.patch.object(work.threading, "Thread") as thread, \
             mock.patch.object(work, "_ask", return_value=answer(new=new())) as ask:
            self.assertIsNone(work.listing(NAME, background=True)["now"]["work"])
            thread.call_args.kwargs["target"]()
            row, = work.listing(NAME, background=True)["works"]
            self.assertEqual((row["state"], row["count"]), ("working", 0))
            self.assertFalse(row["closable"])
            self.assertEqual(work.detail(NAME, row["id"])["state"], "working")
            self.assertEqual(work.load(NAME)["works"], {})
            thread.assert_called_once()
            ask.assert_called_once()

    def test_paused_cycle_remains_in_now_and_keeps_its_classification_after_resume(self):
        tmp = self.root / ".tmp"
        tmp.mkdir()
        started = NOW - timedelta(minutes=30, seconds=17)
        pid = os.getpid()
        (tmp / "cycle.json").write_text(json.dumps({"pid": pid, "started": started.timestamp(),
                                                  "goal": "Review figures"}))
        dashboard.live_activity.return_value = {"state": "in a cycle", "goal": "Review figures", "since": "14:29"}
        with mock.patch.object(work.threading, "Thread") as thread, \
             mock.patch.object(work, "_ask", return_value=answer(new=new())) as ask:
            first = work.listing(NAME, background=True)["now"]
            self.assertEqual(first, {"goal": "Review figures", "since": work._iso(started), "work": None,
                                     "paused": False})
            thread.call_args.kwargs["target"]()
            running = work.listing(NAME, background=True)["now"]
            self.assertIsNotNone(running["work"])
            marker = tmp / f"paused-{pid}"
            marker.touch()
            dashboard.live_activity.return_value = {"state": "live paused for a conversation", "goal": "",
                                                    "since": "14:45"}
            self.assertEqual(work.listing(NAME, background=True)["now"], {**running, "paused": True})
            marker.unlink()
            dashboard.live_activity.return_value = {"state": "in a cycle", "goal": "", "since": "14:45"}
            self.assertEqual(work.listing(NAME, background=True)["now"], running)
            thread.assert_called_once()
            ask.assert_called_once()

    def test_stale_cycle_json_does_not_show_now(self):
        tmp = self.root / ".tmp"
        tmp.mkdir()
        path = tmp / "cycle.json"
        dashboard.live_activity.return_value = {"state": "answering (API)"}
        with mock.patch.object(dashboard, "_alive", return_value=False):
            path.write_text(json.dumps({"pid": 1234, "goal": "Old goal"}))
            self.assertIsNone(work.listing(NAME)["now"])
        path.write_text("{")
        self.assertIsNone(work.listing(NAME)["now"])
        path.write_text(json.dumps({"pid": os.getpid(), "goal": "Old goal"}))
        for state in ("idle", "in conversation", "paused by you"):
            with self.subTest(state=state):
                dashboard.live_activity.return_value = {"state": state}
                self.assertIsNone(work.listing(NAME)["now"])

    def test_cycle_without_a_goal_is_visible_without_starting_classification(self):
        tmp = self.root / ".tmp"
        tmp.mkdir()
        (tmp / "cycle.json").write_text(json.dumps({"pid": os.getpid(), "started": NOW.timestamp()}))
        dashboard.live_activity.return_value = {"state": "in a cycle"}
        with mock.patch.object(work.threading, "Thread") as thread:
            self.assertEqual(work.listing(NAME, background=True)["now"],
                             {"goal": "", "since": work._iso(NOW), "work": None, "paused": False})
            thread.assert_not_called()

    def test_failed_live_classification_retries_after_one_minute(self):
        dashboard.live_activity.return_value = {"state": "in a cycle", "goal": "Check figures", "since": "14:30"}
        with mock.patch.object(work.threading, "Thread") as thread, \
             mock.patch.object(work.time, "monotonic", return_value=100) as clock, \
             mock.patch.object(work, "_ask", side_effect=[modelcall.ModelCallError("unavailable"),
                                                        answer(new=new())]) as ask:
            self.assertIsNone(work.listing(NAME, background=True)["now"]["work"])
            thread.call_args.kwargs["target"]()
            clock.return_value = 159
            self.assertIsNone(work.listing(NAME, background=True)["now"]["work"])
            thread.assert_called_once()
            clock.return_value = 160
            work.listing(NAME, background=True)
            thread.call_args.kwargs["target"]()
            self.assertIsNotNone(work.listing(NAME, background=True)["now"]["work"])
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(thread.call_count, 2)

    def test_work_usage_is_counted_and_model_input_is_redacted(self):
        self.episodes(cycle(intent={"goal": "Review token=secret-example"},
                            finish={"unfinished": {"password": "hidden-example"}}))

        def ask(model, system, prompt, **kwargs):
            self.assertNotIn("secret-example", prompt[0]["content"])
            self.assertNotIn("hidden-example", prompt[0]["content"])
            return self.fake_answer(answer(new=new()), kwargs["check"], kwargs["log"])

        with mock.patch.object(modelcall, "ask", side_effect=ask):
            work.file_pending(NAME)
        self.assertIsNone(work.load(NAME)["error"])
        with mock.patch.object(panel, "SUP_DIR", self.sup), \
             mock.patch.object(panel, "instance_names", return_value=[]), \
             mock.patch.object(trial, "LEDGER", self.sup / "trial_usage.jsonl"), \
             mock.patch.object(panel, "codex_rate", return_value=None), \
             mock.patch.object(panel, "claude_rate", return_value=None):
            costs = panel.costs(days=1, today=NOW.date())["today"]
        self.assertEqual((costs["work"], costs["total"]), (0.01, 0.01))

    def test_work_model_is_offered_and_written_with_provider_presets(self):
        self.assertEqual(core.KNOBS["SHAFT_WORK_MODEL"].parse("none"), "none")
        with mock.patch("supervisor.codexcli.models", return_value=[]), \
             mock.patch.object(settings, "not_live", return_value={}):
            field = next(f for f in settings.listing() if f["name"] == "SHAFT_WORK_MODEL")
        self.assertIn("none", field["choices"])
        self.assertIn("claude-haiku-5-5", field["choices"])
        self.assertEqual(provider._openrouter(None)["SHAFT_WORK_MODEL"], provider.OPENROUTER_SEEING)
        with mock.patch("supervisor.codexcli.models", return_value=[]), mock.patch.object(provider, "_reads_images",
                                                                                       return_value=None):
            self.assertEqual(provider._codex(None)[0]["SHAFT_WORK_MODEL"], provider.CODEX_DEFAULT)
        with mock.patch.object(modelcall, "reads_images", return_value=None):
            self.assertEqual(provider._custom("custom/example", None)[0]["SHAFT_WORK_MODEL"], "custom/example")

    def test_delete_inventory_and_inflight_filing(self):
        self.episodes(cycle())

        def ask(*args, **kwargs):
            with mock.patch.object(delete, "SUP_DIR", self.sup), mock.patch.object(battery, "BACKUP", self.sup):
                paths = delete.own_files(NAME)
                self.assertIn(work._path(NAME), paths)
                self.assertIn(work._path(NAME).with_suffix(".lock"), paths)
                self.assertIn(work._path(NAME).with_suffix(".file.lock"), paths)
            shutil.rmtree(self.root)
            work.forget(NAME)
            return self.fake_answer(answer(new=new()), kwargs["check"], kwargs["log"])

        with mock.patch.object(modelcall, "ask", side_effect=ask):
            work.file_pending(NAME)
        self.assertEqual(list((self.sup / "work").iterdir()), [])

    def test_trial_replay_and_battery_exam_do_not_start_filing(self):
        from supervisor import cloudllm
        scratch = self.sup / "scratch"
        scratch.mkdir()
        dest = scratch / "copy"
        dest.mkdir()

        def replay_process(*args, **kwargs):
            eps = dest / "memory/episodes"
            eps.mkdir(parents=True)
            (eps / "2026-11-03.jsonl").write_text(json.dumps(cycle()) + "\n")
            return mock.Mock(wait=mock.Mock(return_value=0))

        with mock.patch.object(work, "start") as start, mock.patch.object(trial, "secrets_env", return_value={}), \
             mock.patch("supervisor.broker.ReplayBroker"), mock.patch.object(trial, "_config", return_value={}), \
             mock.patch("supervisor.autonomy.describe_schedule", return_value=""), \
             mock.patch.object(runner, "agent_command", return_value=(["fake"], {})), \
             mock.patch.object(cloudllm, "USAGE", self.sup / "cloud_usage.jsonl"), \
             mock.patch.object(trial.subprocess, "Popen", side_effect=replay_process):
            result = trial._replay_cycle(self.sup, NAME, {"start_commit": "abc", "t0": AT}, {}, scratch, dest,
                kind="live", clock=NOW, model="custom/example", cache={}, cache_lock=None, billed="example@trial",
                should_stop=lambda: False)
            self.assertTrue(result["completed"])
            start.assert_not_called()

        def exam_process(*args, **kwargs):
            kwargs["stdout"].write(b'{"answer":"ok"}\n')
            kwargs["stdout"].flush()
            return mock.Mock(poll=mock.Mock(return_value=0), returncode=0)

        with mock.patch.object(work, "start") as start, mock.patch.object(battery, "base", return_value=scratch), \
             mock.patch.object(battery.sandbox, "profile", return_value="profile"), \
             mock.patch.object(battery.sandbox, "agent_env", return_value={}), \
             mock.patch.object(battery.sandbox, "wrap", return_value=["fake"]), \
             mock.patch.object(battery.subprocess, "Popen", side_effect=exam_process), \
             mock.patch.object(battery.os, "killpg"):
            broker = mock.Mock(unreadable="", sandbox_env=mock.Mock(return_value={}))
            result = battery._exam(NAME, dest, broker, {}, None, lambda: None)
            self.assertEqual(result["answer"], "ok")
            start.assert_not_called()
        self.assertFalse(work._path(NAME).exists())

    def test_only_live_run_schedules_filing(self):
        with mock.patch.object(runner, "instance_root", return_value=self.root), \
             mock.patch.object(runner, "_Held"), mock.patch.object(runner, "_run_begun", return_value=0), \
             mock.patch.object(runner, "_run_sleep", return_value=0), \
             mock.patch.object(runner, "_second_judge_later"), \
             mock.patch.object(work, "start") as start:
            for kind in ("trial", "exam", "talk", "sleep", "reflect", "api"):
                runner.run_agent(NAME, kind, [], False)
            start.assert_not_called()
            runner.run_agent(NAME, "live", [], False)
            start.assert_called_once_with(NAME)

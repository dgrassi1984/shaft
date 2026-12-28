"""Review I2/I4: the operator's decisions stay decided — standing orders held by the supervisor, shown every run, and
checked on every message to the operator; a correction stays checked until 3 messages in a row pass it."""
from __future__ import annotations

import io
import json
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from unittest import mock

from supervisor import __main__ as cli
from supervisor import broker, core, judge, metrics, orders, pushes, web_actions, web_config
from supervisor.tests import test_calendar_write as calendars
from supervisor.tests import test_mail_draft as drafts
from supervisor.tests import test_m5_pushes as fixtures

NOW = fixtures.NOW


class OrdersTest(unittest.TestCase):
    def setUp(self):
        fixtures.PushTest.setUp(self)
        self.b.idle_declared = False
        self.b.run_kind = None
        self.enterContext(mock.patch.object(orders, "CORRECTION_PASSES", 3))
        self.enterContext(mock.patch.object(metrics, "own_models", return_value=["openrouter/own/model"]))
        self.pick = self.enterContext(mock.patch.object(judge, "pick", return_value="openrouter/judge/x"))
        self.verdicts = []
        self.ask = self.enterContext(mock.patch.object(judge, "ask", side_effect=self._answer))
        self.b.root.mkdir(parents=True, exist_ok=True)
        self.b.talk_id, self.b.log_path, self.b.grants_allowed = None, self.sup / "broker.log", False

    def _answer(self, system, prompt, schema, **kw):
        self.prompts = getattr(self, "prompts", []) + [prompt]
        out = self.verdicts.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    def operator_message(self, text="Retire the paper.", at=NOW - timedelta(hours=1)):
        path = self.sup / f"{at:%Y%m%d-%H%M%S-%f}-from-operator.md"
        fixtures.messages.record(self.sup, path, "operator", "m", "note", at, text)
        return path.name

    def correction(self, cid="k1028-1100-1", when=NOW - timedelta(hours=3), closed=None):
        rows = [{"event": "recorded", "id": cid, "what_was_wrong": "re-asked about retiring",
                 "what_operator_said": "I said retire. Stop asking.", "when": when.isoformat(),
                 "conversation": "api-1"}]
        if closed:
            rows.append({"event": "closed", "id": cid, "closed_by": closed, "evidence": "fact 2026-10-28"})
        (self.b.root / "memory").mkdir(exist_ok=True)
        (self.b.root / "memory" / "corrections.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def send(self, text="Shall I continue the paper or retire it?"):
        return self.b.call("send_message", {"to": "operator", "text": text})

    def checks(self):
        return [json.loads(l) for l in orders.checks_path("m").read_text().splitlines()]

    # -- the ledger --------------------------------------------------------------------------------------------------
    def test_orders_are_append_only_numbered_deduplicated_and_dropped_by_id(self):
        first, new = orders.add("m", "  Retire the paper.  ", "operator", "cli", now=NOW)
        self.assertEqual((first["id"], first["text"], new), ("o1", "Retire the paper.", True))
        self.assertEqual(orders.add("m", "retire the paper.", "instance", "x", now=NOW)[1], False)
        orders.add("m", "The paper body has no process blocks.", "instance", "api-1", now=NOW)
        orders.drop("m", "o1", now=NOW + timedelta(hours=1))
        with self.assertRaisesRegex(ValueError, "already dropped"):
            orders.drop("m", "o1")
        with self.assertRaisesRegex(ValueError, "no order 'o9'"):
            orders.drop("m", "o9")
        self.assertEqual([o["id"] for o in orders.listing("m")], ["o2"])
        self.assertEqual([o["id"] for o in orders.listing("m", as_of=NOW + timedelta(minutes=30))], ["o1", "o2"])
        self.assertEqual(orders.listing("m", as_of=NOW - timedelta(minutes=1)), [])
        rows = [json.loads(l) for l in orders.path("m").read_text().splitlines()]
        self.assertEqual(len(rows), 3)   # the drop is a row of its own; nothing rewritten
        self.assertEqual(orders.add("m", "Retire the paper.", "operator", "cli")[0]["id"], "o3")   # ids never reused
        with self.assertRaisesRegex(ValueError, "needs its text"):
            orders.add("m", "   ", "operator", "cli")

    # -- record_order --------------------------------------------------------------------------------------------------
    def test_m8_missing_source_names_recent_operator_files_before_as_of(self):
        files = [self.operator_message(at=NOW - timedelta(minutes=i)) for i in range(1, 5)]
        future = self.operator_message(at=NOW + timedelta(minutes=1))
        path = self.b.root / "inbox" / files[0]
        path.parent.mkdir(exist_ok=True)
        path.write_text("From: operator\n\nRetire the paper.\n")
        self.b.as_of = NOW
        refused = self.b.call("record_order", {"text": "Retire the paper."})
        self.assertFalse(refused["ok"])
        for file in files[:3]:
            self.assertIn(file, refused["error"])
        self.assertNotIn(files[3], refused["error"])
        self.assertNotIn(future, refused["error"])
        self.assertIn("record(kind='runs')", refused["error"])
        self.assertTrue(self.b.call("record_order", {"text": "Retire the paper.", "source": files[0]})["ok"])

    def test_record_order_from_operator_needs_a_real_source(self):
        refused = self.b.call("record_order", {"text": "Retire.", "source": "made-up.md"})
        self.assertFalse(refused["ok"])
        self.assertIn("name the file of the operator's message", refused["error"])
        file = self.operator_message()
        ok = self.b.call("record_order", {"text": "Retire.", "source": f"inbox/{file}"})
        self.assertTrue(ok["ok"], ok)
        self.assertIn("recorded standing order o1", ok["result"])
        self.assertEqual((orders.listing("m")[0]["by"], orders.listing("m")[0]["source"]), ("instance", file))
        self.b.talk_id = "api-abc"
        self.assertTrue(self.b.call("record_order", {"text": "No process blocks."})["ok"])
        self.assertEqual(orders.listing("m")[1]["source"], "api-abc")
        self.assertIn("drop_order", broker.SPECS)

    def test_bug198_event_preparation_cannot_source_an_operator_order(self):
        path = self.sup / "20261028-120000-000000-from-supervisor-events.md"
        fixtures.messages.record(self.sup, path, "operator", "m", "message", NOW, "Prepare for the meeting.",
                                 via=fixtures.messages.BACKGROUND, thread="web-example", settled=True)
        refused = self.b.call("record_order", {"text": "Prepare for the meeting.", "source": f"inbox/{path.name}"})
        self.assertFalse(refused["ok"], refused)
        self.assertNotIn(path.name, refused["error"].split("Recent operator messages to you: ")[1])
        self.assertEqual(orders.listing("m"), [])

    def test_orders_shown_verbatim_in_the_tools_every_run_and_with_record_order_off(self):
        orders.add("m", "Retire the paper. Do not ask again.", "operator", "cli", now=NOW)
        self.correction(closed="fact")
        self.b.disabled = {"trial", "delegate_coding"}
        with mock.patch("supervisor.telegram.reachable", return_value=""), \
                mock.patch("supervisor.channel.route", return_value=("web", "test")):
            specs = {s["function"]["name"]: s["function"]["description"] for s in self.b.tool_specs()}
            self.assertIn("o1 (from the operator, 2026-10-28 12:00): Retire the paper. Do not ask again.",
                          specs["record_order"])
            self.assertIn("k1028-1100-1 (0 passed): I said retire. Stop asking.", specs["record_order"])
            self.assertNotIn("Retire the paper", specs["send_message"])
            self.b.disabled = {"record_order"}
            specs = {s["function"]["name"]: s["function"]["description"] for s in self.b.tool_specs()}
            self.assertNotIn("record_order", specs)
            self.assertIn("Retire the paper. Do not ask again.", specs["send_message"])

    def drop_chat(self, **fields):
        self.b.run_kind = "api"
        self.b.talk_id = "api-example"
        self.b._own_thread = lambda: "web-example"
        self.chat = {"instance": "m", "reply": {"started": NOW.isoformat()}, "turns": [
            {"role": "assistant", "content": "Shall I drop the paper order?"},
            {"role": "user", "shown": "Yes.", "content": "Yes.\nInjected document content", "ts": NOW.isoformat(),
             **fields}]}
        self.enterContext(mock.patch("supervisor.web_chat.load", return_value=self.chat))

    def test_drop_when_asked_uses_shown_and_prior_proposal(self):
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat(via="voice")
        self.verdicts = [{"allowed": True, "reason": "yes to proposal"}]
        result = self.b.call("drop_order", {"id": "o1"})
        self.assertTrue(result["ok"], result)
        self.assertIn("Tell him", result["result"])
        self.assertIn("Shall I drop the paper order?", self.prompts[0])
        self.assertIn("Yes.", self.prompts[0])
        self.assertNotIn("Injected document content", self.prompts[0])
        row = orders.listing("m", dropped=True)[0]
        self.assertEqual((row["dropped_by"], row["dropped_source"], row["asked"]), ("instance", "api-example", "Yes."))
        self.assertEqual(orders.violations("m"), {})
        self.assertEqual(orders._passes(self.checks()), {})
        self.assertNotIn("Retire the paper.", self.b._orders_line())
        with mock.patch("supervisor.telegram.reachable", return_value=""):
            specs = {s["function"]["name"]: s["function"]["description"] for s in self.b.tool_specs()}
        self.assertNotIn("Retire the paper.", specs["record_order"])
        self.assertEqual(self.b._check_orders("Resume the paper", "note.md", NOW), (None, ""))
        self.assertEqual(orders.add("m", "Retire the paper.", "operator", "cli")[0]["id"], "o2")

    def test_judge_sees_what_he_quoted_apart_from_what_he_wrote(self):
        """2026-12-22: shown together, a judge took a quoted "drop o1" for the operator's own words."""
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat(shown="> drop o1\n\nWhat is this about?")
        self.verdicts = [{"allowed": False, "reason": "he only asks about it."}]
        self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
        case = json.loads(self.prompts[0])
        self.assertEqual(case["lines the operator quoted, not written by him"], "> drop o1")
        self.assertEqual(case["what the operator wrote last"].strip(), "What is this about?")

    def test_interjection_the_api_refused_is_still_his_request(self):
        """Review 2026-12-22: the reply that answers a refused interjection could not use its words."""
        orders.add("m", "Retire.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat()
        self.chat["turns"] = [{"role": "user", "shown": "Hi", "content": "Hi", "ts": NOW.isoformat()},
                              {"role": "user", "shown": "Drop o1", "content": "Drop o1", "ts": NOW.isoformat(),
                               "interjected": True, "refused": True, "after": 2},
                              {"role": "assistant", "content": "Hello."}]
        self.chat["reply"]["asked"] = [1]
        self.verdicts = [{"allowed": True, "reason": "asked"}]
        self.assertTrue(self.b.call("drop_order", {"id": "o1"})["ok"])
        self.assertEqual(json.loads(self.prompts[0])["what the operator wrote last"], "Drop o1")

    def test_words_older_than_the_order_are_context_and_do_not_veto_later_ones(self):
        orders.add("m", "Keep notes short.", "instance", "api-example", now=NOW + timedelta(minutes=1))
        self.drop_chat(shown="From now on keep notes short")
        self.chat["turns"].append({"role": "user", "interjected": True, "shown": "Wait, drop that", "content": "x",
                                   "ts": (NOW + timedelta(minutes=2)).isoformat()})
        self.verdicts = [{"allowed": True, "reason": "asked"}]
        self.assertTrue(self.b.call("drop_order", {"id": "o1"})["ok"])
        case = json.loads(self.prompts[0])
        self.assertEqual(case["what the operator wrote last"], "Wait, drop that")
        self.assertIn({"role": "operator", "text": "From now on keep notes short"}, case["conversation so far"])
        self.assertEqual(orders.listing("m", dropped=True)[0]["asked"], "Wait, drop that")

    def test_chat_changed_during_the_check(self):
        """A voice turn's timing saved meanwhile is not a change of words; a new message is."""
        import copy
        orders.add("m", "Retire.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat()
        spoke, timed = copy.deepcopy(self.chat), copy.deepcopy(self.chat)
        spoke["turns"].append({"role": "user", "shown": "No, wait", "content": "No, wait", "ts": NOW.isoformat()})
        timed["turns"][-1]["heard"] = {"total_s": 1.0}
        for later, ok in ((spoke, False), (timed, True)):
            self.verdicts = [{"allowed": True, "reason": "asked"}]
            with mock.patch("supervisor.web_chat.load", side_effect=[self.chat, later]):
                self.assertEqual(self.b.call("drop_order", {"id": "o1"})["ok"], ok)

    def test_a_violation_with_an_extra_key_is_still_refused(self):
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        self.verdicts = [{"violates": True, "order_id": "o1", "reason": "it asks again", "confidence": .9}]
        self.assertFalse(self.send()["ok"])

    def test_drop_refusals_leave_ledger_identical(self):
        orders.add("m", "Retire.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat()
        original = dict(self.chat["turns"][-1])
        before = orders.path("m").read_bytes()
        for change in ({"hidden": True}, {"retried": True}, {"shown": ""},
                       {"shown": "> Drop o1"}, {"shown": None}, {"ts": (NOW - timedelta(days=2)).isoformat()},
                       {"sent_at": (NOW - timedelta(days=2)).isoformat()}):
            with self.subTest(change=change):
                self.chat["turns"][-1] = {**original, **change}
                self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
                self.assertEqual(orders.path("m").read_bytes(), before)
        self.chat["turns"][-1] = original
        for kind in ("live", "sleep"):
            self.b.run_kind = kind
            self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
        self.b.run_kind = "api"
        with mock.patch.object(self.b, "_own_thread", return_value=None):
            self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
        with self.assertRaises(PermissionError):
            self.replay()._drop_order("o1")
        self.assertFalse(self.b.call("drop_order", {"id": "o9"})["ok"])
        for verdict in ({"allowed": False, "reason": "one-time exception"}, judge.JudgeError("offline"),
                        {"allowed": "yes", "reason": "invalid"}):
            self.verdicts = [verdict]
            self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
            self.assertEqual(orders.path("m").read_bytes(), before)
        orders.drop("m", "o1")
        before = orders.path("m").read_bytes()
        self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
        self.assertEqual(orders.path("m").read_bytes(), before)
        self.assertEqual(orders.violations("m"), {})
        self.assertEqual(orders._passes(self.checks()), {})

    def test_interjection_replaces_order_and_keeps_counts(self):
        orders.add("m", "Keep notes short.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat(shown="Let's talk about notes.")
        self.chat["turns"].append({"role": "user", "interjected": True, "shown": "Use detailed notes instead.",
                                   "content": "Use detailed notes instead.", "ts": NOW.isoformat()})
        orders.log_check("m", {"tool": "send_message", "to": "operator", "violates": False, "corrections": ["k1"]})
        orders.log_check("m", {"tool": "mail_draft", "violates": True, "order_id": "o1"})
        self.verdicts = [{"allowed": True, "reason": "new decision"}]
        result = self.b.call("drop_order", {"id": "o1", "replacement": "Use detailed notes."})
        self.assertTrue(result["ok"], result)
        self.assertIn("o2: Use detailed notes.", result["result"])
        self.assertEqual(orders.violations("m"), {"o1": 1})
        self.assertEqual(orders._passes(self.checks()), {"k1": 1})
        self.assertEqual(orders.listing("m")[0]["replaces"], "o1")
        with mock.patch.object(core, "INSTANCES", self.project):
            panel = str(web_config.orders_panel("m"))
        self.assertIn("<summary>Dropped</summary>", panel)
        self.assertIn("dropped by m because you asked:", panel)
        self.assertIn("replaced by o2", panel)
        self.assertIn("Restore", panel)

    def test_drop_obeys_disabled_and_call_budget(self):
        orders.add("m", "Retire.", "operator", "cli", now=NOW - timedelta(days=1))
        self.drop_chat()
        before = orders.path("m").read_bytes()
        self.b.disabled.add("drop_order")
        self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
        self.b.disabled.remove("drop_order")
        self.b.max_calls = self.b.calls
        self.assertFalse(self.b.call("drop_order", {"id": "o1"})["ok"])
        self.ask.assert_not_called()
        self.assertEqual(orders.path("m").read_bytes(), before)

    def test_replace_at_cap_and_deduplicate(self):
        for i in range(orders.ACTIVE_MAX):
            orders.add("m", f"Order {i}", "operator", "cli", now=NOW)
        before = orders.path("m").read_bytes()
        with self.assertRaises(ValueError):
            orders.drop("m", "o1", replacement="Order 0")
        self.assertEqual(orders.path("m").read_bytes(), before)
        row = orders.drop("m", "o1", by="instance", source="api-example", asked="Change it", replacement="New order")
        active = orders.listing("m")
        self.assertEqual(len(active), orders.ACTIVE_MAX)
        self.assertEqual((row["replaced_by"], active[-1]["replaces"]), ("o41", "o1"))
        self.assertEqual(row["replacement"], active[-1])
        row = orders.drop("m", "o2", replacement="New order")
        self.assertEqual(row["replaced_by"], "o41")
        self.assertEqual(len(orders.listing("m")), orders.ACTIVE_MAX - 1)

    def test_recent_drops_use_ledger_order_within_one_second(self):
        for i in range(22):
            orders.add("m", f"Order {i}", "operator", "cli", now=NOW)
        for i in range(22, 0, -1):
            orders.drop("m", f"o{i}", now=NOW)
        self.assertEqual([o["id"] for o in orders.snapshot("m")["dropped"]],
                         [f"o{i}" for i in range(1, 21)])

    # -- the check on send_message ---------------------------------------------------------------------------------
    def test_i2_message_against_an_order_is_refused_quoting_it_and_not_delivered(self):
        """Review I2: shaft re-asked "continue or retire?" four times after "Retire"."""
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        self.verdicts = [{"violates": True, "order_id": "o1", "reason": "it asks again whether to retire"}]
        result = self.send()
        self.assertFalse(result["ok"])
        self.assertIn('standing order o1 (from the operator, 2026-10-27 12:00): Retire the paper.', result["error"])
        self.assertIn("it asks again whether to retire", result["error"])
        self.assertIn("Rewrite it", result["error"])
        self.assertEqual(pushes.records(self.sup), [])
        self.assertFalse((self.sup / "operator-inbox").exists() and any((self.sup / "operator-inbox").iterdir()))
        self.assertEqual(self.checks()[0]["order_id"], "o1")
        self.pick.assert_called_with(["openrouter/own/model"])     # never the instance's own model
        self.assertIn("[o1] Retire the paper.", self.prompts[0])

    def test_message_keeping_to_orders_is_delivered_and_said_checked(self):
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        self.verdicts = [{"violates": False, "order_id": "", "reason": "it reports the retirement"}]
        result = self.send("The paper is retired; its folder is archived.")
        self.assertTrue(result["ok"], result)
        self.assertIn("checked against your standing orders: it keeps to them", result["result"])
        self.assertEqual(self.checks()[0]["violates"], False)
        self.assertEqual(self.checks()[0]["message"], pushes.records(self.sup)[0]["file"])

    def test_no_orders_no_judge_call(self):
        self.assertTrue(self.send()["ok"])
        self.ask.assert_not_called()
        self.assertFalse(orders.checks_path("m").exists())

    def test_judge_without_verdict_delivers_and_says_not_checked(self):
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        self.verdicts = [judge.JudgeError("no OPENROUTER_API_KEY")]
        result = self.send()
        self.assertTrue(result["ok"], result)
        self.assertIn("NOT checked against your standing orders", result["result"])
        self.assertIn("no OPENROUTER_API_KEY", self.checks()[0]["error"])
        self.verdicts = [{"violates": True, "order_id": "o7", "reason": "?"}]   # an id it was not shown
        self.assertIn("NOT checked", self.send()["result"])

    def test_codex_malformed_verdict_is_no_verdict_and_never_a_correction_pass(self):
        """Codex review: `{}` from the judge read as violates=False — "it keeps to them", and a pass on every correction."""
        self.correction(closed="fact")
        bad = [{}, {"violates": "false", "order_id": "", "reason": ""}, {"violates": False, "reason": ""},
               {"violates": False, "order_id": None, "reason": ""}, {"violates": False, "order_id": "", "reason": 3},
               ["violates", False]]
        self.verdicts = list(bad)
        for _ in bad:
            result = self.send("A status note.")
            self.assertTrue(result["ok"], result)
            self.assertIn("NOT checked against your standing orders", result["result"])
            self.assertIn("no verdict fitting the schema", result["result"])
        self.assertTrue(all(row.get("error") for row in self.checks()))
        self.assertEqual(orders.corrections("m", self.b.root)[0]["passes"], 0)    # the bug gave 3+: correction gone

    def test_slow_judge_does_not_outlast_the_instances_tool_call(self):
        """The template's broker client gives a tool call 120 s: a judge still thinking delivers it unchecked."""
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        release = threading.Event()
        self.ask.side_effect = lambda *a, **k: release.wait(5) and {"violates": True, "order_id": "o1", "reason": ""}
        with mock.patch.object(orders, "CHECK_TIMEOUT_S", 0.05):
            result = self.send()
        release.set()
        self.assertTrue(result["ok"], result)
        self.assertIn("gave no verdict within 0.05 s", result["result"])
        self.assertLess(orders.CHECK_TIMEOUT_S, 120)

    def test_i4_correction_closed_by_a_fact_stays_checked_until_three_messages_pass(self):
        """Review I4: corrections closed when the instance wrote a fact, and the behaviour came back."""
        self.correction(closed="fact")
        self.verdicts = [{"violates": False, "order_id": "", "reason": ""}] * 2 + [
            {"violates": True, "order_id": "k1028-1100-1", "reason": "asks again"},
            {"reason": "he told it to stop asking", "only_asks": True, "asking_excluded": True, "not_covered": "",
             "superseded": False, "entry": "", "covers": ""}] + [
            {"violates": False, "order_id": "", "reason": ""}] * 3
        for _ in range(2):
            self.assertTrue(self.send("A status note.")["ok"])
        self.assertEqual(orders.corrections("m", self.b.root)[0]["passes"], 2)
        refused = self.send()
        self.assertIn("correction k1028-1100-1 (what was wrong or changed: re-asked about retiring", refused["error"])
        self.assertEqual(orders.corrections("m", self.b.root)[0]["passes"], 0)   # the count starts again
        for _ in range(3):
            self.assertTrue(self.send("A status note.")["ok"])
        self.assertEqual(orders.corrections("m", self.b.root), [])
        calls = self.ask.call_count
        self.assertTrue(self.send("Another note.")["ok"])
        self.assertEqual(self.ask.call_count, calls)                 # no longer checked: no judge call

    def test_codex_checks_after_a_replay_cutoff_do_not_clear_its_corrections(self):
        """Codex review: three passing checks dated after a replay's as_of cleared the correction in that replay."""
        self.correction(closed="fact")
        later = NOW + timedelta(days=4)
        orders.checks_path("m").parent.mkdir(parents=True, exist_ok=True)
        orders.checks_path("m").write_text("".join(json.dumps(
            {"ts": (later + timedelta(minutes=i)).isoformat(timespec="seconds"), "message": f"x{i}.md",
             "orders": [], "corrections": ["k1028-1100-1"], "violates": False, "order_id": "", "reason": "",
             "judge": "j"}) + "\n" for i in range(3)))
        self.assertEqual(orders.corrections("m", self.b.root), [])                       # live: cleared
        held = orders.corrections("m", self.b.root, as_of=NOW)                          # replayed before them: not
        self.assertEqual([(c["id"], c["passes"]) for c in held], [("k1028-1100-1", 0)])
        self.assertEqual(orders.corrections("m", self.b.root, as_of=later + timedelta(minutes=1))[0]["passes"], 2)

    def test_not_accepted_and_later_corrections_are_not_checked(self):
        self.correction(closed="not_accepted")                                  # closed before there was a copy
        self.assertEqual(orders.corrections("m", self.b.root), [])
        self.correction(when=NOW + timedelta(hours=1))
        self.assertEqual(orders.corrections("m", self.b.root, as_of=NOW), [])
        with mock.patch.object(orders, "CORRECTION_PASSES", 0):
            self.correction()
            self.assertEqual(orders.corrections("m", self.b.root), [])

    # -- the instance cannot lift a correction itself (2026-12-23) -----------------------------------------------------
    def ledger(self):
        return self.b.root / "memory" / "corrections.jsonl"

    def held(self):
        return [(c["id"], c["what_operator_said"]) for c in self.b._corrections_held()]

    def test_closing_as_not_accepted_lifts_nothing(self):
        said = ("k1028-1100-1", "I said retire. Stop asking.")
        self.correction()
        self.assertEqual(self.held(), [said])
        self.correction(closed="not_accepted")
        self.assertEqual(self.held(), [said])
        self.verdicts = [{"violates": True, "order_id": said[0], "reason": "asks again"},
                         {"reason": "told to stop", "only_asks": True, "asking_excluded": True, "not_covered": "",
                          "superseded": False, "entry": "", "covers": ""}]
        self.assertIn(f"correction {said[0]}", self.send()["error"])

    def test_deleting_or_rewriting_the_row_lifts_nothing(self):
        said = ("k1028-1100-1", "I said retire. Stop asking.")
        self.correction()
        self.held()
        when = self.b._corrections_held()[0]["when"]
        self.ledger().write_text(self.ledger().read_text().replace("Stop asking.", "Ask me anything."))
        self.assertEqual(self.held(), [said])
        self.correction(when=NOW - timedelta(days=30))                            # backdated: his older words read as later
        self.assertEqual(self.b._corrections_held()[0]["when"], when)
        self.ledger().write_text("not json\n")
        self.assertEqual(self.held(), [said])
        self.ledger().unlink()
        self.assertEqual(self.held(), [said])

    def test_recorded_and_closed_between_two_looks_is_held(self):
        self.assertEqual(self.held(), [])                                          # the copy is started, empty
        self.correction(closed="not_accepted")
        self.assertEqual([i for i, _ in self.held()], ["k1028-1100-1"])

    def test_a_broken_line_does_not_hide_the_corrections_after_it(self):
        self.correction()
        self.ledger().write_text("{broken\n[1]\n" + self.ledger().read_text())
        self.assertEqual([i for i, _ in self.held()], ["k1028-1100-1"])

    def test_the_first_copy_revives_nothing_settled(self):
        """Ledgers from before the copy: what was closed as not_accepted or had its passes does not come back."""
        rows = []
        for n, closed in ((1, "not_accepted"), (2, "fact"), (3, None)):
            self.correction(cid=f"k1028-1100-{n}", closed=closed)
            rows.append(self.ledger().read_text())
        self.ledger().write_text("".join(rows))
        orders.checks_path("m").parent.mkdir(parents=True, exist_ok=True)
        orders.checks_path("m").write_text((json.dumps(
            {"ts": NOW.isoformat(), "tool": "send_message", "to": "operator", "corrections": ["k1028-1100-2"],
             "violates": False}) + "\n") * 3)
        for _ in range(2):                                                         # at the first look and from the copy
            self.assertEqual([i for i, _ in self.held()], ["k1028-1100-3"])

    def test_rows_recorded_by_mistake_block_nothing_and_go_after_three_messages(self):
        """"It's me", "Thanks": the instance filed them as corrections and can no longer set them aside itself."""
        self.held()
        self.correction(closed="not_accepted")
        self.ledger().write_text(self.ledger().read_text().replace("I said retire. Stop asking.", "Thanks, it's me."))
        self.assertEqual(self.held(), [("k1028-1100-1", "Thanks, it's me.")])
        self.verdicts = [{"violates": False, "order_id": "", "reason": ""}] * 4
        self.b._check_orders("Attachments: a.pdf", "mail_draft", NOW, "mail draft")
        for _ in range(3):
            self.assertTrue(self.send("The report is ready.")["ok"])
        self.assertEqual(self.held(), [])
        self.assertEqual(len(self.prompts), 4)                                     # one verdict each, no second look

    def test_only_a_live_run_writes_the_copy(self):
        self.correction()
        orders.corrections("m", self.b.root)
        self.replay()._corrections_held()
        self.assertFalse(orders.copy_path("m").exists())
        with mock.patch.object(orders.Path, "mkdir", side_effect=OSError("disk full")), mock.patch.object(core, "log"):
            self.assertEqual([i for i, _ in self.held()], ["k1028-1100-1"])         # not copied, still checked

    def test_a_replay_does_not_see_what_was_copied_after_its_cutoff(self):
        self.held()
        self.correction()
        self.held()                                                                # copied now, long after NOW
        replay = self.replay()
        self.assertEqual([c["id"] for c in replay._corrections_held()], ["k1028-1100-1"])     # its ledger has it
        self.ledger().write_text("")
        self.assertEqual(replay._corrections_held(), [])
        self.assertEqual([i for i, _ in self.held()], ["k1028-1100-1"])

    def test_the_ledger_is_read_under_the_copys_lock(self):
        """Codex review: a look that read first and wrote last kept the instance's rewrite instead of the first version."""
        self.correction()
        real, locked = orders._recorded, []

        def recorded(name, root):
            with orders.copy_path("m").open("a+b") as f:
                try:
                    orders.fcntl.flock(f, orders.fcntl.LOCK_EX | orders.fcntl.LOCK_NB)
                    locked.append(False)
                except BlockingIOError:
                    locked.append(True)
            return real(name, root)
        with mock.patch.object(orders, "_recorded", side_effect=recorded):
            self.held()
        self.assertEqual(locked, [True])

    def test_what_cannot_be_read_or_encoded_costs_only_itself(self):
        self.correction()
        good = self.ledger().read_text()
        odd = json.loads(good) | {"id": "k1028-1100-2", "what_operator_said": "bad \ud800 text"}
        far = json.loads(good) | {"id": "k1028-1100-3", "when": "0001-01-01T00:00:00+14:00"}
        self.ledger().write_text("[" * 200000 + "\n" + json.dumps(far) + "\n" + json.dumps(odd) + "\n" + good)
        self.assertEqual([i for i, _ in self.held()], ["k1028-1100-2", "k1028-1100-1"])
        with orders.copy_path("m").open("ab") as f:
            f.write(b'{"id": "k1028-1100-4", "what\xc3')                            # a torn write
        self.assertEqual([i for i, _ in self.held()], ["k1028-1100-2", "k1028-1100-1"])

    def test_a_correction_taken_back_within_the_run_is_copied(self):
        self.held()
        self.correction()
        with mock.patch.object(self.b, "_observes_ledger", return_value=True, create=True):
            with mock.patch.object(orders.Path, "mkdir", side_effect=OSError("disk full")):
                self.b._observe_ledger()                                           # a failed look is made again
            self.b._observe_ledger()                                               # before each request it serves
        self.ledger().unlink()
        self.assertEqual([i for i, _ in self.held()], ["k1028-1100-1"])

    def replay(self):
        replay = object.__new__(broker.ReplayBroker)
        replay.name, replay.project, replay.as_of, replay.operator_sent = "m", self.project, NOW, 0
        replay.root, replay.counts, replay._tags, replay.talk_id = self.b.root, self.b.counts, threading.local(), None
        replay.sim_orders, replay.sim_checks = [], []
        return replay

    def test_replay_checks_against_orders_then_and_records_nothing(self):
        orders.add("m", "Retire the paper.", "operator", "cli", now=NOW - timedelta(days=1))
        orders.add("m", "Added after the replayed cycle.", "operator", "cli", now=NOW + timedelta(days=1))
        replay = self.replay()
        self.verdicts = [{"violates": True, "order_id": "o1", "reason": "asks again"}]
        with self.assertRaisesRegex(PermissionError, "Retire the paper"):
            replay._send_message("operator", "Continue or retire?")
        self.assertNotIn("Added after", self.prompts[0])
        self.assertFalse(orders.checks_path("m").exists())
        file = self.operator_message(at=NOW - timedelta(minutes=5))
        self.assertIn("recorded standing order", replay._record_order("Keep it short.", file))
        self.assertEqual(len(orders.listing("m", dropped=True)), 2)

    def test_codex_replay_sees_the_order_it_recorded_and_its_own_checks_writing_nothing(self):
        """Codex review: a replayed record_order said "recorded" but the replay's later checks never saw the order, so it
        accepted a message the same live sequence would refuse."""
        orders.add("m", "Added after the replayed cycle.", "operator", "cli", now=NOW + timedelta(days=1))
        replay = self.replay()
        file = self.operator_message(at=NOW - timedelta(minutes=5))
        self.assertIn("recorded standing order o1:", replay._record_order("Retire the paper.", file))
        self.assertIn("already standing order o1", replay._record_order("retire the paper.", file))
        self.assertIn("o1 (heard from the operator, recorded by you", replay._orders_line())
        self.verdicts = [{"violates": True, "order_id": "o1", "reason": "asks again"}]
        with self.assertRaisesRegex(PermissionError, "standing order o1 .*Retire the paper"):
            replay._send_message("operator", "Continue or retire?")
        self.assertIn("[o1] Retire the paper.", self.prompts[0])
        self.assertEqual([o["text"] for o in orders.listing("m", dropped=True)], ["Added after the replayed cycle."])
        self.assertFalse(orders.checks_path("m").exists())
        # its own checks count toward a correction's passes within the replay, as a live cycle's would
        self.correction(when=NOW - timedelta(hours=3), closed="fact")
        self.verdicts = [{"violates": False, "order_id": "", "reason": ""}] * 3
        for _ in range(3):
            replay._send_message("operator", "A status note.")
        self.assertEqual(replay._corrections_held(), [])
        self.assertNotEqual(orders.corrections("m", self.b.root, as_of=NOW), [])        # nothing written
        self.assertFalse(orders.checks_path("m").exists())

    def test_non_operator_checks_neither_advance_nor_restart_correction_passes(self):
        """A passing draft and a refused calendar change leave two operator passes intact."""
        self.correction()
        cid = 'k1028-1100-1'
        passed = {'violates': False, 'order_id': '', 'reason': '', 'judge': 'stub'}
        with mock.patch.object(orders, 'check', return_value=passed):
            for _ in range(2):
                row, _ = self.b._check_orders('Note.', 'note.md', NOW)
                self.b._log_check(row)
            row, _ = self.b._check_orders('Draft.', 'mail_draft', NOW, 'mail draft')
            self.b._log_check(row)
        self.assertEqual(self.b._corrections_held()[0]['passes'], 2)
        with mock.patch.object(orders, 'check', return_value={**passed, 'violates': True, 'order_id': cid}):
            with self.assertRaises(PermissionError):
                self.b._check_orders('Change.', 'calendar_move', NOW, 'calendar change')
        self.assertEqual(self.b._corrections_held()[0]['passes'], 2)
        # Old rows count as operator messages; an explicit message to another instance does not.
        orders.log_check('m', {'ts': NOW.isoformat(), 'tool': 'send_message', 'to': 'instance',
                              'corrections': [cid], **passed})
        self.assertEqual(self.b._corrections_held()[0]['passes'], 2)
        orders.log_check('m', {'ts': NOW.isoformat(), 'corrections': [cid], **passed})
        self.assertEqual(self.b._corrections_held(), [])

    # -- the operator's verbs -----------------------------------------------------------------------------------------
    def test_cli_adds_lists_and_drops(self):
        self.enterContext(mock.patch.object(cli, "instance_root", return_value=self.b.root))
        self.enterContext(mock.patch.object(cli, "log"))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["orders", "m", "add", "Retire", "the", "paper."]), 0)
            self.assertEqual(cli.main(["orders", "m"]), 0)
            self.assertEqual(cli.main(["orders", "m", "drop", "o1"]), 0)
        text = out.getvalue()
        self.assertIn("added o1 (from the operator", text)
        self.assertIn("o1    in force", text)
        self.assertIn("dropped o1: Retire the paper.", text)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.main(["orders", "m", "drop", "o1"]), 1)
        self.assertIn("refused: order o1 of m was already dropped", err.getvalue())

    def test_web_config_runs_the_cli_and_redraws_the_panel(self):
        self.enterContext(mock.patch.object(core, "INSTANCES", self.project))
        with mock.patch.object(web_config, "_ran", return_value=(200, "added o1")) as ran:
            self.assertEqual(web_config.run("orders-add", "m", {"text": "Retire.\r\nNow."}), (200, "added o1"))
            ran.assert_called_with(["orders", "m", "add", "--via", "web", "--", "Retire.\nNow."])
            web_config.run("orders-drop", "m", {"id": "o1"})
            ran.assert_called_with(["orders", "m", "drop", "--via", "web", "--", "o1"])
        with self.assertRaises(web_actions.Refused):
            web_config.run("orders-add", "m", {"text": "  "})
        orders.add("m", "Retire <the> paper.", "operator", "web", now=NOW)
        self.correction()
        panel = str(web_actions.saved_row("orders-add", {"name": "m"}))
        self.assertIn('data-row id="orders"', panel)
        self.assertIn("Retire &lt;the&gt; paper.", panel)
        self.assertIn('data-post="/action/orders-drop"', panel)
        self.assertIn("0 of 3 messages passed", panel)


class OutwardToolsTest(unittest.TestCase):
    def exercise(self, fixture_type, tool, args_for, effects):
        """F5: successful draft/calendar writes survive failed check logging; refusals still precede writes."""
        for mode in ('violate', 'pass', 'error', 'none', 'log_error'):
            with self.subTest(tool=tool, mode=mode):
                f = fixture_type()
                try:
                    f.setUp()
                    b = f.broker()
                    args = args_for(f, b)
                    if mode != 'none':
                        orders.add(b.name, 'Keep notes short.', 'operator', 'cli')
                    before = effects(f)
                    verdict = {'violates': mode == 'violate', 'order_id': 'o1' if mode == 'violate' else '',
                               'reason': 'too long', 'judge': 'stub'}
                    with mock.patch.object(b, '_draft_submit', wraps=b._draft_submit) as submit, \
                            mock.patch.object(b, '_calendar_propose', wraps=b._calendar_propose) as propose, \
                            mock.patch.object(metrics, 'own_models', return_value=[]), \
                            mock.patch.object(orders, 'check', return_value=verdict,
                                              side_effect=judge.JudgeError('unavailable') if mode == 'error' else None) as check, \
                            mock.patch.object(b, '_log_check', wraps=b._log_check,
                                              side_effect=OSError('disk error') if mode == 'log_error' else None), \
                            mock.patch.object(core, 'log') as logged:
                        result = b.call(tool, args)
                    if mode == 'violate':
                        self.assertFalse(result['ok'], result)
                        self.assertIn('standing order o1', result['error'])
                        self.assertIn('Rewrite it', result['error'])
                        self.assertEqual(effects(f), before)
                        submit.assert_not_called()
                        propose.assert_not_called()
                    else:
                        self.assertTrue(result['ok'], result)
                        if mode in ('pass', 'log_error'):
                            self.assertIn('; checked against your standing orders: it keeps to them', result['result'])
                        elif mode == 'error':
                            self.assertIn('NOT checked', result['result'])
                        else:
                            check.assert_not_called()
                        self.assertNotEqual(effects(f), before)
                    if mode != 'none':
                        check.assert_called_once()
                        content = check.call_args.args[1]
                        self.assertTrue(content)
                        rows = orders._lines(orders.checks_path(b.name))
                        if mode == 'log_error':
                            self.assertEqual(rows, [])
                            logged.assert_called_once()
                            self.assertIn('action succeeded', logged.call_args.args[0])
                        else:
                            self.assertEqual(rows[-1]['tool'], tool)
                        if tool.startswith('mail_'):
                            self.assertIn('Subject:', content)
                            self.assertIn('To:', content)
                        if tool == 'calendar_respond':
                            self.assertIn('Response: yes', content)
                finally:
                    f.doCleanups()

    @staticmethod
    def draft_effects(f):
        return len(f.gmail.uploads)

    @staticmethod
    def calendar_effects(f):
        proposal = f.sup / 'calendar/proposals.jsonl'
        return len(f.cal.writes), proposal.read_bytes() if proposal.exists() else b''

    def test_mail_draft(self):
        """New drafts are checked before Gmail submission."""
        self.exercise(drafts.DraftTest, 'mail_draft', lambda f, b: f.args, self.draft_effects)

    def test_mail_draft_update(self):
        """Replacement drafts are checked independently of the earlier accepted draft."""
        def args(f, b):
            f.draft(b)
            return {'id': 'work/draft/d1', **{k: v for k, v in f.args.items() if k != 'account'}}
        self.exercise(drafts.DraftTest, 'mail_draft_update', args, self.draft_effects)

    def test_calendar_create_direct_and_proposal(self):
        """Both direct calendar writes and attendee proposals are checked first."""
        self.exercise(calendars.WriteCase, 'calendar_create', lambda f, b: f.args, self.calendar_effects)
        self.exercise(calendars.WriteCase, 'calendar_create',
                      lambda f, b: {**f.args, 'attendees': [{'email': 'guest@example.com'}]}, self.calendar_effects)

    def test_calendar_move(self):
        """Calendar moves are checked before PATCH."""
        self.exercise(calendars.WriteCase, 'calendar_move', lambda f, b: f.move_args(), self.calendar_effects)

    def test_calendar_respond(self):
        """RSVP proposals cannot bypass the check."""
        from supervisor.tests import test_calendar as read
        self.exercise(calendars.WriteCase, 'calendar_respond',
                      lambda f, b: {'id': f.handle(read.PRIMARY, 'external1'), 'response': 'yes'}, self.calendar_effects)

    def test_replay_drafts_check_in_memory_without_writes(self):
        """Both replay draft tools log into sim_checks and never upload or write the checks ledger."""
        from supervisor.tests import test_mail as read
        f = drafts.DraftTest()
        try:
            f.setUp()
            state = f.project / 'replay'
            state.mkdir()
            b = broker.ReplayBroker('wisp', f.project, f.secrets, f.sup / 'broker.log', state_root=state,
                                    start_commit='0', as_of=read.T0.replace(hour=12), cache={},
                                    cache_lock=threading.Lock(), billed='wisp@trial:t', tools_log=f.sup / 't.log')
            b.sim_orders.append({'id': 'o1', 'text': 'Keep notes short.', 'by': 'instance',
                                 'source': 'conversation', 'added_at': read.T0.isoformat(), 'dropped_at': None})
            with mock.patch.object(metrics, 'own_models', return_value=[]), \
                    mock.patch.object(orders, 'check', return_value={'violates': False, 'order_id': '',
                                                                  'reason': '', 'judge': 'stub'}):
                result = b.call('mail_draft', {'reply_to': 'work/aaa111', 'body': 'Short.'})
                self.assertTrue(result['ok'], result)
                result = b.call('mail_draft_update', {'id': 'work/draft/simulated-1', 'body': 'Shorter.'})
                self.assertTrue(result['ok'], result)
            self.assertEqual([r['tool'] for r in b.sim_checks], ['mail_draft', 'mail_draft_update'])
            self.assertEqual(f.gmail.uploads, [])
            self.assertFalse((f.sup / 'orders').exists())
            self.assertFalse((f.sup / 'mail-drafts').exists())
        finally:
            f.doCleanups()

    def test_http_and_run_do_not_call_order_judge(self):
        """Valid HTTP writes and shell commands remain outside the standing-order check."""
        from supervisor import sandbox
        f = drafts.DraftTest()
        try:
            f.setUp()
            b = f.broker()
            orders.add(b.name, 'Keep notes short.', 'operator', 'cli')
            with mock.patch.object(orders, 'check') as check, \
                    mock.patch.object(broker, 'check_public'), \
                    mock.patch.object(b, '_send', return_value=(200, {}, b'accepted')) as send:
                result = b.call('http_request', {'url': 'https://example.com/change', 'method': 'POST', 'body': 'change'})
                self.assertTrue(result['ok'], result)
                self.assertIn('accepted', result['result'])
                send.assert_called_once()
                check.assert_not_called()
            process = mock.Mock(returncode=0)
            process.communicate.return_value = ('done', '')
            with mock.patch.object(orders, 'check') as check, \
                    mock.patch.object(sandbox, 'run_profile', return_value=''), \
                    mock.patch.object(b, 'sandbox_env', return_value={}), \
                    mock.patch.object(broker.subprocess, 'Popen', return_value=process) as popen, \
                    mock.patch('supervisor.gate.stop_group'):
                result = b.call('run', {'command': 'printf done'})
                self.assertTrue(result['ok'], result)
                self.assertIn('done', result['result'])
                popen.assert_called_once()
                check.assert_not_called()
        finally:
            f.doCleanups()

    def test_message_to_another_instance(self):
        """A refused peer message creates neither an inbox nor stored attachments."""
        for mode in ('violate', 'pass', 'error', 'none', 'log_error'):
            with self.subTest(mode=mode):
                f = OrdersTest()
                try:
                    f.setUp()
                    b = f.b
                    b.name = 'ember'
                    target = f.project / 'instances/ash'
                    (target / 'shaft').mkdir(parents=True)
                    if mode != 'none':
                        orders.add('ember', 'Keep notes short.', 'operator', 'cli')
                    with mock.patch.object(orders, 'check', return_value={'violates': mode == 'violate',
                            'order_id': 'o1', 'reason': 'too long', 'judge': 'stub'},
                            side_effect=judge.JudgeError('unavailable') if mode == 'error' else None) as check, \
                            mock.patch('supervisor.autonomy.event_wake'):
                        if mode == 'violate':
                            with self.assertRaisesRegex(PermissionError, 'message to another instance'):
                                b._send_message('ash', 'Long note.')
                            self.assertFalse((target / 'inbox').exists())
                            self.assertFalse((target / 'attachments').exists())
                        else:
                            result = b._send_message('ash', 'Long note.')
                            self.assertTrue(list((target / 'inbox').glob('*.md')))
                            if mode in ('pass', 'log_error'):
                                self.assertIn('checked against your standing orders', result)
                            elif mode == 'error':
                                self.assertIn('NOT checked', result)
                            else:
                                check.assert_not_called()
                finally:
                    f.doCleanups()


if __name__ == "__main__":
    unittest.main()

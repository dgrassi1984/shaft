"""The gate tells a red baseline from a failing change and holds the change instead of losing it.

Regression for Tundra's record (measured 2026-10-31): 24 of its 69 gate reverts were the supervisor's — shared
supervisor tests failing, the invariant tests timing out, a protected-copy regression, the gate erroring — and each
lost the change; nothing told it when the gate was green again (~14 h once), and its gate logs were out of its reach.
"""
from __future__ import annotations

import fcntl
import shutil
import tempfile
import threading
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import autonomy, broker, core, gate, gate_held, jobs, runner
from supervisor.tests import test_gate as tg
from supervisor.tests import test_run_transaction as trx

NEW = "def run(**args):\n    return 'stats, better'\n"
OTHER = "def run(**args):\n    return 'stats, another way'\n"
EDITS = f"import pathlib\npathlib.Path('plugins/text_stats/main.py').write_text({NEW!r})\n"
EDITS_OTHER = f"import pathlib\npathlib.Path('plugins/text_stats/main.py').write_text({OTHER!r})\n"
SHARED_FAIL = "FAIL: test_shared_broken (supervisor.tests.test_x.T.test_shared_broken)"
OWN_FAIL = "FAIL: test_text_stats (tests.test_text_stats.T.test_text_stats)"


class ClassifyTest(tg.SharedFixtureCase):
    """run_tests says whose failure a failed gate is (gate.Output), from the real gate on a committed stand-in project."""

    def cause(self, timeout_s: int = 120) -> gate.Output:
        with mock.patch("supervisor.core.log"):
            ok, out = self.gate(timeout_s)
        self.assertIsInstance(out, gate.Output)
        self.assertEqual(ok, out.cause is None, out)
        return out

    def test_a_passing_gate_has_no_cause(self):
        self.assertIsNone(self.cause().cause)

    def test_failing_shared_supervisor_tests_are_the_baseline_s(self):
        self.fail_flag.write_text("x")
        out = self.cause()
        self.assertEqual(out.cause, "baseline", out)
        self.assertIn("the shared supervisor tests fail", out.why)
        self.assertTrue(any("test_counted" in n for n in out.failing), out.failing)
        self.assertEqual(out.recheck, ())

    def test_shared_supervisor_tests_out_of_time_are_the_baseline_s(self):
        self.hang_flag.write_text("x")
        out = self.cause(timeout_s=3)
        self.assertEqual(out.cause, "baseline", out)
        self.assertIn("ran out of time", out.why)

    def test_the_gate_s_own_error_is_the_baseline_s(self):
        with mock.patch.object(gate, "_stage", side_effect=FileNotFoundError("/usr/bin/sandbox-exec")):
            out = self.cause()
        self.assertEqual(out.cause, "baseline", out)
        self.assertIn("the gate itself failed", out.why)

    def test_no_committed_copy_is_the_baseline_s(self):
        shutil.rmtree(self.project / ".git")
        out = self.cause()
        self.assertEqual(out.cause, "baseline", out)

    def test_a_supervisor_test_that_reads_the_change_failing_is_the_change_s_to_recheck(self):
        (self.inst / "BAD").write_text("x")
        out = self.cause()
        self.assertEqual(out.cause, "candidate", out)
        self.assertTrue(out.recheck and all("test_instance_is_good" in n for n in out.recheck), out.recheck)

    def test_the_instance_s_own_failing_test_is_the_change_s_never_rechecked(self):
        (self.inst / "tests").mkdir()
        (self.inst / "tests" / "test_own.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n"
                                                         "    def test_own(self):\n        self.fail('mine')\n")
        out = self.cause()
        self.assertEqual(out.cause, "candidate", out)
        self.assertIn("my own tests fail", out.why)
        self.assertTrue(any("test_own" in n for n in out.failing), out.failing)
        self.assertEqual(out.recheck, ())

    def test_a_change_s_failure_wins_over_a_red_baseline(self):
        self.fail_flag.write_text("x")
        (self.inst / "tests").mkdir()
        (self.inst / "tests" / "test_own.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n"
                                                         "    def test_own(self):\n        self.fail('mine')\n")
        self.assertEqual(self.cause().cause, "candidate")

    def test_a_link_where_tmp_should_be_is_the_change_s(self):
        (self.inst / ".tmp").symlink_to(self.tmp, target_is_directory=True)
        out = self.cause()
        self.assertEqual(out.cause, "candidate", out)

    def test_the_instance_part_alone_names_what_fails_on_a_tree(self):
        # What runner._cause runs against the approved code: [] when it passes, the failing names when not.
        with mock.patch("supervisor.core.log"):
            self.assertEqual(gate.instance_part_failures(self.inst), [])
            (self.inst / "BAD").write_text("x")
            names = gate.instance_part_failures(self.inst)
        self.assertTrue(names and "test_instance_is_good" in names[0], names)


class HeldCase(trx.RunTransactionCase):
    """A real instance worktree; the gate a stand-in whose verdict each test sets."""

    def setUp(self):
        super().setUp()
        self.sup = self.project / ".supervisor"
        self.verdict = "pass"
        self.recheck: list[str] | None = None

    def fake_gate(self, root: Path, home: Path, env_root: Path | None = None, data_root: Path | None = None):
        self.gated.append((root / "plugins" / "text_stats" / "main.py").read_text())
        if self.verdict == "pass":
            return True, gate.Output("== supervisor invariants (abc) ==\n-- instance part: 1 tests --\n")
        if self.verdict == "baseline":
            return False, gate.Output(f"== supervisor invariants (abc) ==\n{SHARED_FAIL}\nTraceback …\nfull log: x",
                                      "baseline", f"the shared supervisor tests fail: {SHARED_FAIL}", [SHARED_FAIL])
        return False, gate.Output(f"== instance tests ==\n{OWN_FAIL}\nAssertionError", "candidate",
                                  "my own tests fail", [OWN_FAIL])

    @contextmanager
    def patched(self):
        with ExitStack() as s:
            for target, attr, value in ((runner, "SUP_DIR", self.sup), (core, "SUP_DIR", self.sup),
                                        (runner, "PROJECT", self.project), (core, "PROJECT", self.project),
                                        (core, "INSTANCES", self.project / "instances")):
                s.enter_context(mock.patch.object(target, attr, value))
            s.enter_context(mock.patch.object(runner, "instance_root", return_value=self.root))
            s.enter_context(mock.patch.object(gate, "run_tests", side_effect=self.fake_gate))
            self.logged = s.enter_context(mock.patch.object(runner, "log"))
            s.enter_context(mock.patch("supervisor.metrics.start_probation"))
            yield

    def regate(self) -> None:
        with self.patched():
            runner.regate_held("kiln")

    def held(self) -> list[dict]:
        with mock.patch.object(core, "SUP_DIR", self.sup):
            return gate_held.pending("kiln")

    def rows(self) -> list[dict]:
        with mock.patch.object(core, "SUP_DIR", self.sup):
            return gate_held.rows("kiln")

    def told(self) -> list[str]:
        """The gate's messages in the instance's inbox, oldest first."""
        return [p.read_text() for p in sorted((self.root / "inbox").glob("*-from-supervisor-gate.md"))]

    def record(self) -> str:
        b = broker.Broker("kiln", self.project, {}, self.sup / "broker.log")
        with mock.patch.object(core, "SUP_DIR", self.sup):
            return b._record("gate")

    def hold_one(self) -> dict:
        self.verdict = "baseline"
        self.assertEqual(self.cycle(EDITS), 0)
        held, = self.held()
        return held


class HeldReplyTest(HeldCase):
    PLUGIN = "plugins/text_stats/main.py"

    def hold(self, kind: str) -> None:
        self.verdict = "baseline"
        with self.patched():
            before = runner._snapshot(self.root)
            (self.root / self.PLUGIN).write_text(NEW)
            self.assertTrue(runner._settle("kiln", self.root, kind, before, []))
        self.assertEqual(len(self.held()), 1)

    def test_a_replys_held_change_that_fails_later_is_told_to_the_operator_too(self):
        """Bug guarded: held, then undone at its next gate, a change he had been told of was reported to the instance only."""
        for verdict, sent in (("candidate", 1), ("pass", 0)):
            with self.subTest(verdict=verdict), mock.patch("supervisor.webpush.notify") as push:
                self.hold("api")
                push.assert_not_called()             # nothing is decided yet
                self.verdict = verdict
                self.regate()
                self.assertEqual((self.held(), push.call_count), ([], sent))
                self.assertEqual("while answering the operator" in self.told()[-1], bool(sent))
                if sent:
                    self.assertIn(self.PLUGIN, push.call_args.args[0]["body"])

    def test_a_replys_unchecked_change_undone_with_a_later_one_is_told_too(self):
        """Bug guarded (review): joined to a later cycle's change, which failed, it was forgotten that a reply made it."""
        outcome = {"result": "candidate-failed", "files": [self.PLUGIN, "tests/test_x.py"], "joined": [[[self.PLUGIN], []]]}
        for kind in ("live", "api"):
            with self.subTest(kind=kind), self.patched(), mock.patch("supervisor.webpush.notify") as push:
                runner._tell_undone("kiln", self.root, kind, runner.datetime.now(), [], outcome)
                self.assertIn(f"({self.PLUGIN})", push.call_args.args[0]["body"])
        meta = {"id": "x", "gave_way": True, "on_code": True, "files": {}, "replies": [[self.PLUGIN], []]}
        out: dict = {}
        with self.patched(), mock.patch.object(runner, "_with_unchecked", side_effect=lambda n, c: (c, [meta])):
            before = runner._snapshot(self.root)
            (self.root / self.PLUGIN).write_text(NEW)
            self.verdict = "pass"
            runner._settle("kiln", self.root, "live", before, [], outcome=out)
        self.assertEqual(out["joined"], [meta["replies"]])

    def test_a_held_change_the_code_came_to_hold_anyway_is_not_said_to_be_undone(self):
        with mock.patch("supervisor.webpush.notify") as push:
            for text, sent in ((NEW, 0), ("def run(**args):\n    return 'other'\n", 1)):
                with self.subTest(sent=sent):
                    self.hold("api")
                    (self.root / self.PLUGIN).write_text(text)
                    with self.patched(), mock.patch.object(runner, "_reconcile", side_effect=lambda n, r: gate.snapshot(r)):
                        runner.regate_held("kiln")
                    self.assertEqual((self.held(), push.call_count), ([], sent))
                    (self.root / self.PLUGIN).write_text(trx.COMMITTED)
        self.assertIn("no longer fits its code", push.call_args.args[0]["body"])

    def test_a_held_file_that_replaced_a_folder_is_put_on_again(self):
        folder = self.root / "plugins/text_stats"
        new = {"plugins/text_stats": b"a file"}
        with self.patched():
            before = gate.snapshot(self.root)
            paths = [p for p in before if p.startswith("plugins/text_stats/")] + list(new)
            hid = gate_held.save("kiln", "base", before, new, paths, "red", [])
            gate_held.apply("kiln", self.root, next(m for m in self.held() if m["id"] == hid))
        self.assertEqual(folder.read_bytes(), b"a file")

    def test_a_replys_config_line_that_a_red_baseline_undoes_is_told(self):
        """Bug guarded (review): config lines are never held; they were undone and only the instance's journal said so."""
        for result in ("held", "baseline-failed"):
            with self.subTest(result=result), self.patched(), mock.patch("supervisor.webpush.notify") as push, \
                    mock.patch.object(runner.alongside, "left_config", return_value=[{"key": "LLM_MODEL"}]), \
                    mock.patch.object(runner.alongside, "config_settled"), \
                    mock.patch.object(runner, "_note_replies_part"), \
                    mock.patch.object(runner, "_settle_now", side_effect=lambda *a: a[8].update(
                        result=result, files=["shaft/x.py"], lines=["LLM_MODEL"], held="h") or True):
                runner._settle("kiln", self.root, "live", {"started": None}, [])
                self.assertIn("(LLM_MODEL)", push.call_args.args[0]["body"])
                self.assertIn("a reason of their own", self.told()[-1])

    def test_a_secret_in_a_files_name_is_not_sent(self):
        with self.patched(), mock.patch("supervisor.webpush.notify") as push, \
                mock.patch("supervisor.redact.secret_values", return_value={"example-secret-1234": "KEY"}):
            runner._push_undone("kiln", self.root, ["plugins/example-secret-1234.py"], [])
        self.assertNotIn("example-secret", str(push.call_args_list) + str(self.logged.call_args_list))

    def test_a_cycles_own_held_change_is_not(self):
        with mock.patch("supervisor.webpush.notify") as push:
            self.hold("live")
            self.assertNotIn("replies", self.held()[0])
            self.verdict = "candidate"
            self.regate()
        push.assert_not_called()
        self.assertNotIn("while answering the operator", self.told()[-1])


class WithdrawTest(HeldCase):
    def hold_one(self) -> dict:
        path = "plugins/text_stats/main.py"
        with self.patched():
            hid = gate_held.save("kiln", "base", {path: trx.COMMITTED.encode()}, {path: NEW.encode()}, [path], "red", [])
            gate_held.log_run("kiln", "held", [path], "red", held=hid)
        held, = self.held()
        return held

    def test_m4_withdraw_then_regate_never_restores_the_change(self):
        held = self.hold_one()
        b = broker.Broker("kiln", self.project, {}, self.sup / "broker.log")
        with self.patched(), runner.run_lock("kiln", wait=False, kind="live"):
            answer = b.call("withdraw_held", {"id": held["id"], "reason": "the operator said no"})
            self.assertTrue(answer["ok"], answer)
            self.assertIn(held["id"], answer["result"])
            self.assertEqual(gate_held.waiting(), [])
        self.verdict = "pass"
        self.gated.clear()
        self.regate()
        self.assertEqual(self.gated, [])
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.assertEqual((self.rows()[-1]["result"], self.rows()[-1]["why"]),
                         ("withdrawn", "the operator said no"))
        self.assertIn("withdrawn", self.record())

    def test_m4_withdraw_refuses_another_instances_id_and_missing_reason(self):
        held = self.hold_one()
        with self.patched():
            own = gate_held.save("wisp", "base", {}, {"shaft/x.py": b"x"}, ["shaft/x.py"], "red", [])
            b = broker.Broker("wisp", self.project, {}, self.sup / "broker.log")
            refused = b.call("withdraw_held", {"id": held["id"], "reason": "no"})
            self.assertFalse(refused["ok"])
            self.assertIn(own, refused["error"])
            refused = b.call("withdraw_held", {"id": own, "reason": " "})
            self.assertFalse(refused["ok"])
            self.assertIn("reason is required", refused["error"])
            b.unavailable = jobs.OFF_IN_JOBS
            refused = b.call("withdraw_held", {"id": own, "reason": "no"})
            self.assertFalse(refused["ok"])
            self.assertIn("decided by the cycle", refused["error"])
        self.assertEqual(len(self.held()), 1)

    def test_m4_withdraw_refuses_an_active_regate_with_retry(self):
        held = self.hold_one()
        b = broker.Broker("kiln", self.project, {}, self.sup / "broker.log")
        with self.patched(), runner.run_lock("kiln", wait=False, kind="re-gate"):
            refused = b.call("withdraw_held", {"id": held["id"], "reason": "no"})
            self.assertFalse(refused["ok"])
            self.assertIn("retry withdraw_held", refused["error"])
        self.assertEqual(len(self.held()), 1)

    def test_m4_withdraw_refuses_a_regate_lock_held_outside_this_process_registry(self):
        held = self.hold_one()
        b = broker.Broker("kiln", self.project, {}, self.sup / "broker.log")
        locks = self.sup / "locks"
        locks.mkdir(exist_ok=True)
        with self.patched(), (locks / "kiln.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            refused = b.call("withdraw_held", {"id": held["id"], "reason": "no"})
            self.assertFalse(refused["ok"])
            self.assertIn("retry withdraw_held", refused["error"])
        self.assertEqual(len(self.held()), 1)

    def test_m4_replay_withdraw_answers_and_records_without_changing_held_state(self):
        held = self.hold_one()
        with self.patched():
            b = broker.ReplayBroker("kiln", self.project, {}, self.sup / "replay.log", state_root=self.root,
                                    start_commit="base", as_of=datetime.now() + timedelta(seconds=1), cache={},
                                    cache_lock=threading.Lock(), billed="trial", tools_log=self.sup / "broker.log")
            before = gate_held.rows("kiln")
            answer = b.call("withdraw_held", {"id": held["id"], "reason": "no"})
            self.assertTrue(answer["ok"], answer)
            self.assertIn("withdrawn held change", answer["result"])
            self.assertEqual(b.trace[-1]["tool"], "withdraw_held")
            self.assertFalse(b.call("withdraw_held", {"id": held["id"], "reason": "no"})["ok"])
            self.assertEqual(gate_held.rows("kiln"), before)
        self.assertEqual(len(self.held()), 1)


class HoldTest(HeldCase):
    def test_a_red_baseline_holds_the_change_and_tells_the_instance(self):
        held = self.hold_one()
        self.assertEqual(self.plugin(), trx.COMMITTED)                         # reverted, as every failed change is
        self.assertEqual(self.code_status(), "")
        self.assertEqual(list(held["files"]), ["plugins/text_stats/main.py"])
        d = self.sup / gate_held.HELD / "kiln" / held["id"]
        self.assertEqual((d / "files" / "plugins/text_stats/main.py").read_text(), NEW)   # the bytes it wrote
        self.assertIn("+    return 'stats, better'", (d / "candidate.patch").read_text())
        self.assertEqual(held["base_sha"], trx.git(self.root, "rev-parse", "HEAD").strip())
        self.assertIn(SHARED_FAIL, held["failing"])
        told, = self.told()
        self.assertIn("held: the gate's baseline is red", told)
        self.assertIn(SHARED_FAIL, told)
        self.assertIn("re-gated automatically when the baseline is green", told)
        self.assertIn("code change held", (self.root / "memory" / "journal.md").read_text())
        self.assertEqual(self.rows()[-1]["outcome"], "held")
        self.assertIn(f"held as {held['id']}", self.logs())

    def test_a_genuine_failure_of_the_change_is_reverted_as_today_and_not_held(self):
        self.verdict = "candidate"
        self.assertEqual(self.cycle(EDITS), 0)
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.assertEqual(self.held(), [])
        self.assertEqual(self.told(), [])
        self.assertIn("were reverted because the tests failed", (self.root / "memory" / "journal.md").read_text())
        row = self.rows()[-1]
        self.assertEqual(row["outcome"], "candidate-failed")
        self.assertEqual(row["failing"], [OWN_FAIL])

    def test_a_kept_change_is_a_row_too(self):
        self.assertEqual(self.cycle(EDITS), 0)
        self.assertEqual(self.plugin(), NEW)
        self.assertEqual(self.rows()[-1]["outcome"], "kept")
        self.assertEqual(self.held(), [])


class RegateTest(HeldCase):
    def test_a_green_baseline_re_gates_the_held_change_and_keeps_it(self):
        held = self.hold_one()
        self.verdict = "pass"
        self.regate()
        self.assertEqual(self.plugin(), NEW)                                      # back, as it wrote it
        self.assertEqual(self.code_status(), "", "kept but not committed")
        self.assertIn("kiln: re-gate", trx.git(self.root, "log", "--format=%s", "-n", "1"))
        self.assertEqual(self.held(), [])
        self.assertIn("re-gated: kept", self.told()[-1])
        self.assertEqual(self.rows()[-1]["outcome"], "re-gated")
        self.assertEqual(self.rows()[-1]["result"], "kept")
        self.assertEqual(self.gated[-1], NEW)
        self.assertIn(held["id"], self.logs())

    def test_a_held_change_that_no_longer_applies_is_dropped_with_a_message(self):
        self.hold_one()
        self.verdict = "pass"
        self.assertEqual(self.cycle(EDITS_OTHER), 0)                              # it wrote the same file again
        self.assertEqual(self.plugin(), OTHER)
        gated = len(self.gated)
        self.regate()
        self.assertEqual(self.plugin(), OTHER)                                    # never written over newer work
        self.assertEqual(len(self.gated), gated)                                  # nothing gated
        self.assertEqual(self.held(), [])
        told = self.told()[-1]
        self.assertIn("no longer applies", told)
        self.assertIn("plugins/text_stats/main.py changed since", told)
        self.assertIn("+    return 'stats, better'", told)                       # what it held, still readable
        self.assertEqual(self.rows()[-1]["result"], "dropped")

    def test_a_re_gate_that_fails_on_the_change_reverts_it_and_drops_it(self):
        self.hold_one()
        self.verdict = "candidate"
        self.regate()
        self.assertEqual(self.plugin(), trx.COMMITTED)                            # as strict as any gate
        self.assertEqual(self.code_status(), "")
        self.assertEqual(self.held(), [])
        told = self.told()[-1]
        self.assertIn("re-gated: failed", told)
        self.assertIn(OWN_FAIL, told)
        self.assertEqual(self.rows()[-1]["result"], "candidate-failed")

    def test_a_red_baseline_on_the_first_re_gate_leaves_the_others_their_tries(self):
        self.hold_one()
        self.assertEqual(self.cycle("import pathlib\npathlib.Path('shaft/extra.py').write_text('X = 1\\n')\n"), 0)
        first, second = self.held()
        self.regate()
        self.assertEqual([h["tries"] for h in self.held()], [1, 0])
        self.assertEqual(len(self.gated), 3)                     # two cycles and the first re-gate; never the second

    def test_a_still_red_baseline_keeps_it_held_until_its_tries_run_out(self):
        self.hold_one()
        for i in range(1, gate_held.TRIES):
            self.regate()
            held, = self.held()
            self.assertEqual(held["tries"], i)
            self.assertEqual(self.plugin(), trx.COMMITTED)
            self.assertIn("re-gated: still held", self.told()[-1])
        self.regate()
        self.assertEqual(self.held(), [])
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.assertIn("re-gated: dropped", self.told()[-1])
        self.assertEqual(self.rows()[-1]["result"], "dropped")

    def test_a_busy_instance_is_not_re_gated_and_keeps_its_held_change(self):
        self.hold_one()
        self.verdict = "pass"
        with mock.patch.object(runner, "SUP_DIR", self.sup), runner.run_lock("kiln", wait=True, kind="live"):
            self.regate()
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.assertEqual(len(self.held()), 1)
        self.assertIn("busy", self.logs())

    def test_a_paused_instance_is_not_re_gated(self):
        self.hold_one()
        self.verdict = "pass"
        (self.sup / "paused-kiln").write_text("")
        self.regate()
        self.assertEqual(self.plugin(), trx.COMMITTED)
        self.assertEqual(len(self.held()), 1)


class RecheckTest(HeldCase):
    """A supervisor test that reads the change fails: it is the baseline's only if it fails on the approved code too."""

    def cause(self, on_baseline):
        approved = gate.snapshot(self.root)
        out = gate.Output("x", "candidate", "the supervisor's tests that read my code fail", ["FAIL: t (m.T.t)"],
                          ["FAIL: t (m.T.t)"])
        with self.patched(), mock.patch.object(gate, "instance_part_failures", return_value=on_baseline) as again:
            cause = runner._cause("kiln", self.root, approved, out)
        self.assertEqual(again.call_count, 1)
        self.assertNotEqual(again.call_args.args[0], self.root)                  # a protected copy, never the folder
        return cause

    def test_failing_on_the_approved_code_too_is_the_baseline_s(self):
        cause, why = self.cause(["FAIL: t (m.T.t)", "FAIL: other (m.T.other)"])
        self.assertEqual(cause, "baseline")
        self.assertIn("on my approved code too", why)

    def test_passing_on_the_approved_code_is_the_change_s(self):
        self.assertEqual(self.cause([])[0], "candidate")

    def test_no_answer_from_the_approved_code_leaves_it_the_change_s(self):
        self.assertEqual(self.cause(None)[0], "candidate")

    def test_a_plain_text_verdict_is_the_change_s_as_before(self):
        self.assertEqual(runner._cause("kiln", self.root, {}, "FAIL: x")[0], "candidate")


class RecordTest(HeldCase):
    def test_record_gate_lists_the_runs_with_failing_names_and_never_another_instance_s(self):
        self.hold_one()
        with mock.patch.object(core, "SUP_DIR", self.sup):
            gate_held.log_run("wisp", "candidate-failed", ["shaft/wisp_only.py"], "my own tests fail",
                              ["FAIL: test_wisp_secret (tests.test_w.T.test_wisp_secret)"], "wisp's output")
        text = self.record()
        self.assertIn("held: plugins/text_stats/main.py", text)
        self.assertIn(SHARED_FAIL, text)
        self.assertIn("last output:", text)
        self.assertIn("held changes: 1", text)
        self.assertNotIn("wisp", text)
        self.assertNotIn("test_wisp_secret", text)

    def test_the_output_kept_in_a_row_is_its_last_3000_characters(self):
        with mock.patch.object(core, "SUP_DIR", self.sup):
            gate_held.log_run("kiln", "candidate-failed", ["shaft/x.py"], "w", [], "a" * 5000 + "THE END")
        row, = self.rows()
        self.assertEqual(len(row["output"]), gate_held.TAIL_CHARS)
        self.assertTrue(row["output"].endswith("THE END"))

    def test_a_replay_sees_only_the_runs_before_its_cycle(self):
        self.hold_one()
        with mock.patch.object(core, "SUP_DIR", self.sup):
            before = gate_held.describe("kiln", as_of=gate_held.datetime(2000, 1, 1))
            after = gate_held.describe("kiln", as_of=gate_held.datetime(2999, 1, 1))
        self.assertNotIn("held:", before)
        self.assertIn("held: plugins/text_stats/main.py", after)
        self.assertNotIn("held changes", after)                                  # what is held now is not then's


class SchedulerTest(unittest.TestCase):
    """A green warm-up starts `shaft gate regate` when a change is held; a red one does not."""

    def setUp(self):
        self.started = []

    def start(self, args):
        self.started.append(args)
        return object()

    def test_a_held_change_starts_one_re_gate(self):
        children = {}
        autonomy.regate_after_warm(children, self.start, "example")
        autonomy.regate_after_warm(children, self.start, "example")                    # running: not a second one
        self.assertEqual(self.started, [["gate", "regate", "--instance", "example"]])

    def test_recorded_gate_pass_starts_one_regate_without_a_warm_up(self):
        children, st = {}, autonomy.WarmState()
        rec = {"passed_at": "2026-11-06T12:00:00"}
        attempted = datetime.fromisoformat("2026-11-06T12:00:01").timestamp()
        with mock.patch.object(gate_held, "waiting", return_value=["example"]), \
                mock.patch.object(gate, "commits_id", return_value="current"), \
                mock.patch.object(gate, "shared_key", return_value={"commits": "current"}), \
                mock.patch.object(gate, "recorded_pass", return_value=rec) as recorded, \
                mock.patch.object(autonomy.time, "time", return_value=attempted):
            autonomy.regate_recorded(children, st, self.start)
            autonomy.regate_recorded(children, st, self.start)
            self.assertEqual(self.started, [["gate", "regate", "--instance", "example"]])
            children.clear()             # the change is still held after the attempt
            autonomy.regate_recorded(children, st, self.start)
            self.assertEqual(self.started, [["gate", "regate", "--instance", "example"]])
            rec["passed_at"] = "2026-11-06T12:00:02"
            autonomy.regate_recorded(children, st, self.start)
            self.assertEqual(self.started, [["gate", "regate", "--instance", "example"]] * 2)
            self.assertEqual(recorded.call_args.args[0],
                             autonomy.PROJECT / gate.TREES / "current" / autonomy.PROJECT.name)

    def test_busy_instance_does_not_spend_its_attempt_and_regates_at_next_idle_tick(self):
        children, st = {}, autonomy.WarmState()
        rec = {"passed_at": "2026-12-18T11:06:00"}
        with mock.patch.object(gate_held, "waiting", return_value=["example", "other"]), \
                mock.patch.object(autonomy, "_awake", side_effect=lambda n: "live" if n == "example" else ""), \
                mock.patch.object(gate, "commits_id", return_value="current"), \
                mock.patch.object(gate, "shared_key", return_value={}), \
                mock.patch.object(gate, "recorded_pass", return_value=rec):
            autonomy.regate_recorded(children, st, self.start)
            self.assertNotIn("example", st.regated_pass)
            self.assertNotIn("example", st.regated_at)
            self.assertFalse(autonomy.updating("example", children))
            self.assertTrue(autonomy.updating("other", children))
            children.clear()
            with mock.patch.object(autonomy, "_awake", return_value=""):
                autonomy.regate_recorded(children, st, self.start)
                self.assertEqual(self.started, [["gate", "regate", "--instance", "other"],
                                                ["gate", "regate", "--instance", "example"]])
                self.assertEqual(st.regated_pass["example"], rec["passed_at"])
                self.assertTrue(autonomy.updating("example", children))
                self.assertFalse(autonomy.updating("other", children))
                children.clear()
                autonomy.regate_recorded(children, st, self.start)
                self.assertEqual(len(self.started), 2)
                self.assertFalse(autonomy.updating("example", children))

    def test_recorded_pass_starts_no_regate_while_a_drain_is_requested(self):
        with mock.patch.object(autonomy, "restart_request", return_value={"pid": autonomy.os.getpid()}), \
                mock.patch.object(gate_held, "waiting") as waiting:
            autonomy.regate_recorded({}, autonomy.WarmState(), self.start)
        waiting.assert_not_called()
        self.assertEqual(self.started, [])

    def test_nothing_held_starts_nothing(self):
        with mock.patch.object(gate_held, "waiting", return_value=[]):
            autonomy.regate_recorded({}, autonomy.WarmState(), self.start)
        self.assertEqual(self.started, [])

    def test_a_re_gate_that_cannot_start_never_stops_the_scheduler(self):
        def broken(args):
            raise OSError("fork: resource temporarily unavailable")
        with mock.patch.object(autonomy, "log") as log:
            autonomy.regate_after_warm({}, broken, "example")
        self.assertIn("could not start", log.call_args.args[0])

    def serve_with_warm_ending(self, code: int) -> list:
        class Stop(Exception):
            pass

        class Done:
            returncode, stderr = code, None

            def poll(self):
                return code
        seen, regates = {}, []
        recorded = mock.Mock(return_value=None)

        def fake_warm(children, st, start, now=None):
            seen.setdefault("children", children)

        def fake_sleep(_):
            if "ticked" in seen:
                raise Stop
            seen["ticked"] = True
            seen["children"]["gate warm"] = (Done(), 0.0)
            if code == 0:
                recorded.return_value = {"passed_at": datetime.now().isoformat()}
        sup = Path(tempfile.mkdtemp(prefix="shaft-sched-"))
        self.addCleanup(shutil.rmtree, sup, True)
        with mock.patch.object(autonomy, "gate_warm", fake_warm), mock.patch.object(autonomy, "warm_ended"), \
                mock.patch.object(gate_held, "waiting", return_value=["example"]), \
                mock.patch.object(gate, "commits_id", return_value="current"), \
                mock.patch.object(gate, "shared_key", return_value={}), \
                mock.patch.object(gate, "recorded_pass", recorded), \
                mock.patch.object(autonomy, "regate_after_warm", lambda c, s, n: regates.append(s)), \
                mock.patch.object(autonomy.time, "sleep", fake_sleep), \
                mock.patch.object(autonomy, "SUP_DIR", sup), mock.patch.object(autonomy, "log"), \
                mock.patch.object(autonomy, "stop_children_on_signal"), \
                mock.patch("supervisor.version.record_service"), \
                mock.patch("supervisor.browser.startup_note", return_value=""), \
                mock.patch.object(autonomy, "instance_names", return_value=[]), \
                mock.patch.object(autonomy, "_state", return_value={}), \
                mock.patch.object(autonomy, "sleep_due", return_value=False), \
                mock.patch.object(autonomy, "_batteries"), mock.patch("supervisor.jobs.tick"), \
                mock.patch("supervisor.trial.has_work", return_value=False):
            with self.assertRaises(Stop):
                autonomy.serve(poll_s=0)
        return regates

    def test_the_scheduler_loop_re_gates_after_a_green_warm_up_only(self):
        self.assertEqual(self.serve_with_warm_ending(0), [autonomy._start])
        self.assertEqual(self.serve_with_warm_ending(gate.WARM_FAILED), [])

    def test_shaft_gate_regate_runs_the_re_gate(self):
        from supervisor import __main__ as cli
        with mock.patch.object(gate, "stop_stages_on_signal"), \
                mock.patch.object(runner, "regate_all", return_value=0) as regate:
            self.assertEqual(cli.main(["gate", "regate"]), 0)
        regate.assert_called_once_with()

    def test_targeted_regate_reports_a_lost_run_lock_race(self):
        from supervisor import __main__ as cli
        with mock.patch.object(gate, "stop_stages_on_signal"), \
                mock.patch.object(runner, "_regate_held", return_value=False) as regate:
            self.assertEqual(cli.main(["gate", "regate", "--instance", "example"]), 3)
        regate.assert_called_once_with("example")


if __name__ == "__main__":
    unittest.main()

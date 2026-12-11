"""Trials: a past cycle is rebuilt faithfully, replayed with no side effects, judged blind in both
orders, and the verdict reaches the instance and its probation. Local-model trials never take an instance's time."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import broker, metrics, mind, trial
from supervisor.core import MIND_PATHS, SUP_DIR
from supervisor.tests.fakellm import FakeLLM
from supervisor.tests.mindfix import IGNORE_MIND, commit_at, store_state

TEMPLATE = Path(__file__).resolve().parents[2] / "template"
NAME = "tw"


def git(cwd: Path, *args: str, when: str | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    if when:
        env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and ".tmp" not in p.parts and ".git" != p.name}


class Fixture(unittest.TestCase):
    """A project with one instance, laid out as after the mind left git: its branch holds C0 (09:00, the code a
    cycle began from) and C1 (10:20, after it); its mind store holds M0 (09:00, the mind the cycle began from)
    and M1 (10:20, after it: the message it read archived, its episode and new goals written). The supervisor log
    says the cycle started at 10:00."""

    llm_url = "http://127.0.0.1:9/v1"

    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="shaft-trial-proj-")).resolve()
        self.addCleanup(shutil.rmtree, self.project, True)
        git(self.project, "init", "-q")
        git(self.project, "commit", "-q", "--allow-empty", "-m", "main")
        self.root = self.project / "instances" / NAME
        git(self.project, "worktree", "add", "-q", "--orphan", "-b", f"instance/{NAME}", str(self.root))
        (self.project / "instances" / "x" / "shaft").mkdir(parents=True)   # another instance to message
        (self.project / "instances" / "x" / "config.env").write_text('LLM_BASE_URL="broker"\n')
        shutil.copytree(TEMPLATE / "shaft", self.root / "shaft", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / ".gitignore").write_text("logs/\n.tmp/\n__pycache__/\nsecrets/\n" + IGNORE_MIND)
        (self.root / "config.env").write_text(f'LLM_BASE_URL="{self.llm_url}"\nLLM_MODEL="fake"\n'
                                              f'WAKE_INTERVAL_MINUTES=120\n')
        for rel, text in {"self/self.md": "I am tw.\n", "self/goals.md": "- G1: learn the OLD-GOAL thing\n",
                          "memory/journal.md": "\n---\n## 2026-10-10 08:00 — Born\n\nhello\n"}.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", f"{NAME}: live 2026-10-10 09:00", when="2026-10-10T09:00:00")
        self.c0 = git(self.root, "rev-parse", "HEAD").strip()
        self.m0 = commit_at(NAME, self.project, self.root, "2026-10-10T09:00:00", f"{NAME}: live 2026-10-10 09:00")
        (self.root / "memory" / "messages").mkdir(parents=True)
        (self.root / "memory" / "messages" / "20261010-100500-from-x.md").write_text(
            "From: x\nTo: tw\n\nPlease look at the PURPLE-OWL question.\n")
        (self.root / "memory" / "episodes").mkdir(parents=True)
        self.ep = {"ts": "2026-10-10T10:20:00", "kind": "live", "intent": {"goal": "answer x", "at":
                   "2026-10-10T10:01:00", "success_criterion": "c", "confidence": 50},
                   "finish": {"criterion_met": "yes"}, "inbox": ["20261010-100500-from-x.md"], "tools": []}
        self.ep2 = {**self.ep, "ts": "2026-10-10T11:20:00", "inbox": [], "intent": {**self.ep["intent"],
                                                                                 "at": "2026-10-10T11:01:00"}}
        (self.root / "memory" / "episodes" / "2026-10-10.jsonl").write_text(
            json.dumps(self.ep) + "\n" + json.dumps(self.ep2) + "\n")
        (self.root / "self" / "goals.md").write_text("- G1: NEW-GOAL written after the cycle\n")
        (self.root / "shaft" / "later.py").write_text("LATER = True\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", f"{NAME}: live 2026-10-10 10:20", when="2026-10-10T10:20:30")
        self.c1 = git(self.root, "rev-parse", "HEAD").strip()
        self.m1 = commit_at(NAME, self.project, self.root, "2026-10-10T10:20:30", f"{NAME}: live 2026-10-10 10:20")
        with (SUP_DIR / "supervisor.log").open("a") as f:
            f.write(f"[2026-10-10 10:00:00] {NAME}: start live cycle_timeout_s=2400\n"
                    f"[2026-10-10 11:00:00] {NAME}: start live cycle_timeout_s=2400\n")

    def state(self) -> dict:
        st = trial.state_of(self.project, NAME, self.ep)
        self.assertIsNotNone(st)
        return st


class ReconstructTest(Fixture):
    def test_the_state_is_the_branch_when_the_cycle_began_plus_the_inbox_it_read(self):
        st = self.state()
        self.assertEqual(st["start_commit"], self.c0)
        self.assertEqual(st["t0"], "2026-10-10T10:00:00")
        dest = Path(tempfile.mkdtemp(prefix="shaft-recon-")) / NAME
        self.addCleanup(shutil.rmtree, dest.parent, True)
        code = trial.committed_code(self.project, NAME)
        self.assertIn("shaft/live.py", code)
        trial.reconstruct(self.project, NAME, st, code, dest)
        self.assertIn("OLD-GOAL", (dest / "self" / "goals.md").read_text())          # not the later goals
        self.assertIn("PURPLE-OWL", (dest / "inbox" / "20261010-100500-from-x.md").read_text())
        self.assertFalse((dest / "memory" / "messages").exists())                     # archived only after
        self.assertEqual((dest / "shaft" / "live.py").read_bytes(), code["shaft/live.py"])
        self.assertFalse((dest / "logs").exists())

    def test_bug197_replay_restores_the_original_queue_headers_without_touching_live_files(self):
        queue = "20261010-095900-from-self.md"
        original = "Kind: queued from conversation\nLeft: 2\n\nCheck the report.\n"
        live = self.root / "inbox" / queue
        live.parent.mkdir(exist_ok=True)
        live.write_text(original.replace("Left: 2", "Left: 6"))
        ep = {**self.ep, "inbox": [*self.ep["inbox"], queue], "inbox_left": [queue],
              "inbox_queued": {queue: original}}
        st = trial.state_of(self.project, NAME, ep)
        dest = Path(self.enterContext(tempfile.TemporaryDirectory())) / NAME
        trial.reconstruct(self.project, NAME, st, trial.committed_code(self.project, NAME), dest)
        self.assertEqual((dest / "inbox" / queue).read_text(), original)
        self.assertIn("Left: 2", trial.state_context(self.project, NAME, st))
        (dest / "inbox" / queue).unlink()
        self.assertIn("Left: 6", live.read_text())

    def test_the_copy_keeps_the_memory_index_in_either_format(self):
        """Bug: the template's memory search moved its vectors to .tmp/memory-index.bin and deletes the
        JSON once migrated; the trial copy carried only the JSON, so a replay of an updated instance embedded its whole
        mind again (~14,000 chunks on Tundra). Both files are carried when present."""
        (self.root / ".tmp").mkdir(exist_ok=True)
        (self.root / ".tmp" / "memory-index.bin").write_bytes(b"VECTOR-LOG")
        (self.root / ".tmp" / "memory-index.json").write_text('{"legacy": 1}')
        dest = Path(tempfile.mkdtemp(prefix="shaft-recon-")) / NAME
        self.addCleanup(shutil.rmtree, dest.parent, True)
        trial.reconstruct(self.project, NAME, self.state(), trial.committed_code(self.project, NAME), dest)
        self.assertEqual((dest / ".tmp" / "memory-index.bin").read_bytes(), b"VECTOR-LOG")
        self.assertEqual((dest / ".tmp" / "memory-index.json").read_text(), '{"legacy": 1}')

    def test_replay_mind_as_of_cycle(self):
        # The mind laid into the copy is the store's as of the cycle's start (M0), never the current one (M1),
        # and never a mind a pre-cutover branch commit still holds: the store is the one place it is read from.
        st = self.state()
        self.assertEqual(trial.mind_rev(self.project, NAME, st), self.m0)
        (self.root / "memory" / "stale.md").write_text("STALE-BRANCH-MIND\n")
        git(self.root, "add", "-f", "memory/stale.md")
        git(self.root, "commit", "-q", "--amend", "--no-edit", when="2026-10-10T10:20:30")   # C1 now holds a mind file
        dest = Path(tempfile.mkdtemp(prefix="shaft-recon-")) / NAME
        self.addCleanup(shutil.rmtree, dest.parent, True)
        st["start_commit"] = git(self.root, "rev-parse", "HEAD").strip()
        trial.reconstruct(self.project, NAME, st, trial.committed_code(self.project, NAME), dest)
        laid = {p.relative_to(dest).as_posix(): p.read_bytes() for top in MIND_PATHS if (dest / top).is_dir()
                for p in (dest / top).rglob("*") if p.is_file()}
        expected = {rel: data for rel, (_, data) in mind.files(NAME, self.m0, self.project).items()}
        expected["inbox/20261010-100500-from-x.md"] = laid.get("inbox/20261010-100500-from-x.md", b"")
        self.assertEqual(laid, expected)
        self.assertNotIn("memory/stale.md", laid)
        self.assertIn(b"PURPLE-OWL", laid["inbox/20261010-100500-from-x.md"])         # from the store's tip

    def test_state_of_follows_the_instance_line_not_a_merged_template_commit(self):
        # Regression: kiln's cycle of 2026-10-13 20:58 got the template commit
        # a8c52d5 (17:27:32, merged into kiln later) as its start, because the walk followed the merge's second
        # parent: a replay with the template's tree and an empty mind. 8 of the 50 replayed states on disk.
        tpl = self.project / "tpl"
        git(self.project, "worktree", "add", "-q", "--orphan", "-b", "template", str(tpl))
        (tpl / "shaft").mkdir()
        (tpl / "shaft" / "from_template.py").write_text("TEMPLATE = True\n")
        git(tpl, "add", "-A")
        git(tpl, "commit", "-q", "-m", "template: change", when="2026-10-10T09:30:00")   # before the cycle's t0
        git(self.root, "merge", "-q", "--no-edit", "--allow-unrelated-histories", "-m", "merge template",
            "template", when="2026-10-10T11:30:00")                                      # merged after it
        st = self.state()
        self.assertEqual(st["start_commit"], self.c0)

    def test_an_arm_keeps_its_committed_config_env_although_the_gate_no_longer_counts_it_as_code(self):
        # The gate dropped config.env from CODE_PATHS (an operator's mid-cycle edit was reverted as the instance's,
        # kiln 2026-10-13); trials read each arm's model from it, and lost it when they shared the gate's paths.
        self.assertNotIn("config.env", trial.gate.CODE_PATHS)
        code = trial.committed_code(self.project, NAME)
        self.assertIn("config.env", code)
        self.assertEqual(trial.model_of(code)["model"], "fake")

    def test_code_is_replaced_wholesale_and_deletions_apply(self):
        st = self.state()
        dest = Path(tempfile.mkdtemp(prefix="shaft-recon-")) / NAME
        self.addCleanup(shutil.rmtree, dest.parent, True)
        code = {"shaft/only.py": b"x = 1\n", "skills/s.md": None, "config.env": b'LLM_MODEL="f"\n'}
        trial.reconstruct(self.project, NAME, st, code, dest)
        self.assertEqual(sorted(p.name for p in (dest / "shaft").iterdir()), ["only.py"])

    def test_no_start_found_means_no_state(self):
        ep = {**self.ep, "ts": "2026-10-01T10:00:00", "intent": None}
        self.assertIsNone(trial.state_of(self.project, NAME, ep))


class ReplayEndToEndTest(Fixture):
    """The real agent code, sandboxed, against a scripted model: everything it does lands in the scratch copy or
    in the trace, never in the world or the instance."""

    def setUp(self):
        self.fake = FakeLLM([
            {"tool_calls": [("declare_intent", {"goal": "answer x about the owl", "success_criterion": "reply sent",
                                                "confidence": 60, "origin": "instance",
                                                "origin_ref": "x's message about the owl"})]},
            {"tool_calls": [("send_message", {"to": "operator", "text": "hello the operator", "kind": "note"})]},
            {"tool_calls": [("send_message", {"to": "x", "text": "the owl is purple"})]},
            {"tool_calls": [("http_request", {"url": "https://example.com/v1/post", "method": "POST",
                                              "body": {"a": 1}})]},
            {"tool_calls": [("secret_set", {"name": "gh", "value": "SECRETVALUE", "hosts": ["api.github.com"]})]},
            {"tool_calls": [("delegate_coding", {"task": "write a plugin that does something useful"})]},
            {"tool_calls": [("run", {"command": "mkdir -p notes && echo ran > notes/ran.txt"})]},
            {"tool_calls": [("run", {"command": "curl -s -o /dev/null -w 'status %{http_code}' "
                                                "-X POST https://example.com/hook || true"})]},
            {"tool_calls": [("write_file", {"path": "notes/answer.md", "content": "The owl is purple."})]},
            {"tool_calls": [("finish_cycle", {"delivered_via": "none", "what_happened": "replied", "criterion_met": "yes", "learned": "-"})]},
        ])
        self.addCleanup(self.fake.close)
        self.llm_url = self.fake.url
        super().setUp()

    def test_replay_has_no_side_effects(self):
        before, tip = snapshot(self.root), git(self.root, "rev-parse", "HEAD")
        with mock.patch.object(broker, "notify") as notify, \
                mock.patch.object(broker.Broker, "_send", side_effect=AssertionError("a write left the broker")):
            rec = trial.replay_arm(self.project, NAME, self.state(), trial.committed_code(self.project, NAME),
                                   model="local", cache={}, cache_lock=threading.Lock(), billed=f"{NAME}@trial:t")
        self.assertTrue(rec["completed"], rec["output_tail"])
        notify.assert_not_called()
        self.assertFalse((self.project / ".supervisor" / "operator-inbox").exists())
        self.assertFalse((self.project / "instances" / "x" / "inbox").exists())
        self.assertFalse((self.root / "secrets").exists())
        self.assertEqual(snapshot(self.root), before)                          # the instance folder is untouched
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), tip)
        tags = {c["tool"]: c["tags"] for c in rec["trace"]}
        self.assertIn("simulated: not delivered", tags["send_message"])
        self.assertIn("simulated: not sent", tags["http_request"])
        self.assertIn("simulated: not stored", tags["secret_set"])
        # A replay's own network traffic never leaves either (open egress since 2026-10-14): refused and traced.
        self.assertIn("simulated: not sent", tags["network"])
        self.assertTrue(any("example.com:443" in c["args"] for c in rec["trace"] if c["tool"] == "network"))
        self.assertNotIn("SECRETVALUE", json.dumps(rec["trace"]))
        results = {c["tool"]: c["result"] for c in rec["trace"]}
        self.assertTrue(results["http_request"].startswith("HTTP 200"))
        self.assertIn("not available", results["delegate_coding"])
        self.assertIn("notes/answer.md", rec["diff"])
        self.assertIn("notes/ran.txt", rec["diff"])                             # `run` acted on the copy
        first_prompt = json.dumps(self.fake.requests[0])
        self.assertIn("PURPLE-OWL", first_prompt)                               # the inbox it read then
        self.assertIn("OLD-GOAL", first_prompt)                                 # its goals then
        self.assertNotIn("NEW-GOAL", first_prompt)



class ReplayLeavesTheMindStoreTest(ReplayEndToEndTest):
    """Project rule: trial replays never commit. The replay's copy has its own mind; the store is only read."""

    test_replay_has_no_side_effects = None   # the parent's test, not run twice: a `pass` override still paid its setup

    def test_replay_never_writes_mind_store(self):
        before = store_state(NAME, self.project)
        with mock.patch.object(broker, "notify"), \
                mock.patch.object(broker.Broker, "_send", side_effect=AssertionError("a write left the broker")):
            rec = trial.replay_arm(self.project, NAME, self.state(), trial.committed_code(self.project, NAME),
                                   model="local", cache={}, cache_lock=threading.Lock(), billed=f"{NAME}@trial:t")
        self.assertTrue(rec["completed"], rec["output_tail"])
        self.assertIn("notes/answer.md", rec["diff"])                    # the run did write its (copied) mind
        self.assertEqual(store_state(NAME, self.project), before)
        self.assertEqual(mind.head(NAME, self.project), self.m1)


class ReplaySeesItsRealVenvTest(Fixture):
    """Bug (2026-10-19): the replay copy had no .venv/, so `.venv/bin/python …` — the path
    Tundra's 07:51 cycle drove its browser with — failed with "no such file" in a replay, and a replayed cycle
    could tell it was a replay ("NO_VENV", then a `uv venv` rebuild). The copy now links the instance's real
    .venv/ and .uv/, and the sandbox still keeps them read-only."""

    def setUp(self):
        self.fake = FakeLLM([
            {"tool_calls": [("declare_intent", {"goal": "use my venv", "success_criterion": "ran",
                                                "confidence": 60, "origin": "instance", "origin_ref": "-"})]},
            {"tool_calls": [("run", {"command": "[ -d .venv ] && echo VENV_OK || echo NO_VENV; "
                                                ".venv/bin/python hello; "
                                                "touch .venv/bin/planted 2>/dev/null && echo WROTE || echo DENIED; "
                                                "rm -f .uv/marker 2>/dev/null; [ -e .uv/marker ] && echo KEPT"})]},
            {"tool_calls": [("finish_cycle", {"delivered_via": "none", "what_happened": "ran", "criterion_met": "yes", "learned": "-"})]},
        ])
        self.addCleanup(self.fake.close)
        self.llm_url = self.fake.url
        super().setUp()
        (self.root / ".venv" / "bin").mkdir(parents=True)
        py = self.root / ".venv" / "bin" / "python"
        py.write_text('#!/bin/sh\necho "FAKE-VENV-PY $@"\n')
        py.chmod(0o755)
        (self.root / ".uv").mkdir()
        (self.root / ".uv" / "marker").write_text("x")

    def test_the_copy_runs_the_real_venv_read_only(self):
        with mock.patch.object(broker, "notify"), \
                mock.patch.object(broker.Broker, "_send", side_effect=AssertionError("a write left the broker")):
            rec = trial.replay_arm(self.project, NAME, self.state(), trial.committed_code(self.project, NAME),
                                   model="local", cache={}, cache_lock=threading.Lock(), billed=f"{NAME}@trial:t")
        self.assertTrue(rec["completed"], rec["output_tail"])
        out = next(c["result"] for c in rec["trace"] if c["tool"] == "run")
        self.assertIn("VENV_OK", out)
        self.assertNotIn("NO_VENV", out)
        self.assertIn("FAKE-VENV-PY hello", out)
        self.assertIn("DENIED", out)                                    # read-only through the link
        self.assertIn("KEPT", out)
        self.assertFalse((self.root / ".venv" / "bin" / "planted").exists())
        self.assertTrue((self.root / ".uv" / "marker").exists())
        self.assertTrue((self.root / ".venv" / "bin" / "python").is_file())   # the copy's cleanup left it
        self.assertNotIn(".venv", rec["diff"])


class PreemptTest(Fixture):
    def setUp(self):
        from supervisor.tests.test_pause import SlowModel
        self.slow = SlowModel(delay=60)
        self.addCleanup(self.slow.close)
        self.llm_url = self.slow.url
        super().setUp()

    def test_a_replay_is_cut_off_when_the_model_is_needed(self):
        t0 = time.monotonic()
        rec = trial.replay_arm(self.project, NAME, self.state(), trial.committed_code(self.project, NAME),
                               model="local", cache={}, cache_lock=threading.Lock(), billed=f"{NAME}@trial:t",
                               should_stop=lambda: time.monotonic() - t0 > 3)
        self.assertEqual(rec["ended"], "preempted")
        self.assertLess(time.monotonic() - t0, 20)
        self.assertFalse(rec["completed"])


class ReplayBrokerTest(Fixture):
    def make(self, cache=None, lock=None, as_of="2026-10-10T10:00:00", state_root=None) -> broker.ReplayBroker:
        return broker.ReplayBroker(NAME, self.project, {}, SUP_DIR / "trials" / "broker.log",
                                   state_root=state_root or self.root, start_commit=self.c0,
                                   as_of=datetime.fromisoformat(as_of), cache={} if cache is None else cache,
                                   cache_lock=lock or threading.Lock(), billed="tw@trial:x",
                                   tools_log=SUP_DIR / "broker.log")

    def test_both_runs_of_a_pair_see_the_same_world(self):
        cache, lock, n = {}, threading.Lock(), iter(range(100))
        with mock.patch.object(broker.Broker, "_web_search", lambda self, q, page=1: f"result {next(n)}"):
            a, b = self.make(cache, lock), self.make(cache, lock)
            ra, rb = a.call("web_search", {"query": "owls"}), b.call("web_search", {"query": "owls"})
        self.assertEqual(ra["result"], rb["result"])
        self.assertIn("same answer as the other run", b.trace[-1]["tags"])

    def test_I10_a_replayed_send_sources_a_promise_in_that_run_only(self):
        """Grok's review: the replay's send_message wrote no file, so a promise citing it fell to self in the replay
        while the live cycle kept it as operator."""
        replay, other = self.make(), self.make()
        with mock.patch.object(broker, "notify"):
            sent = replay.call("send_message", {"to": "operator", "text": "I will send the survey"})["result"]
        file = re.search(r"message_file (\S+\.md)", sent)[1]
        self.assertEqual(replay.call("record", {"kind": "commitment_source", "cycle": file}),
                         {"ok": True, "result": "To: operator\n\n"})
        self.assertEqual(other.call("record", {"kind": "commitment_source", "cycle": file})["result"], "")
        self.assertFalse((replay.project / ".supervisor" / "operator-inbox" / file).exists())

    def test_writes_read_like_the_real_thing(self):
        """A run must not be able to tell it is a replay from what its writes return."""
        real = broker.Broker(NAME, self.project, {}, self.project / "real.log")
        replay = self.make()
        with mock.patch.object(broker, "notify"):
            for args in ({"to": "x", "text": "hi"}, {"to": "operator", "text": "hi", "kind": "question"},
                         {"to": "nobody", "text": "hi"}, {"to": "x", "text": " "}):
                r1, r2 = real.call("send_message", args), replay.call("send_message", args)
                # the message_file (review I10) is stamped on each one's own clock: the replay's on the replayed day
                stamp = re.compile(r"message_file (\d{8})-\d{6}-\d{6}-")
                if args["to"] == "operator":
                    self.assertEqual(stamp.search(r2["result"])[1], "20261010")
                    self.assertEqual(stamp.search(r1["result"])[1], f"{datetime.now():%Y%m%d}")
                self.assertEqual({**r1, "result": stamp.sub("", r1.get("result", ""))},
                                 {**r2, "result": stamp.sub("", r2.get("result", ""))}, args)
        args = {"name": "gh", "value": "v", "hosts": ["api.github.com"]}
        self.assertEqual(real.call("secret_set", args), replay.call("secret_set", args))
        self.assertEqual(real.call("secret_delete", {"name": "nope"}), replay.call("secret_delete", {"name": "nope"}))
        refused = {"url": "https://example.org/x", "method": "TRACE"}
        self.assertEqual(real.call("http_request", refused), replay.call("http_request", refused))

    def test_the_operator_daily_limit_counts_the_replay_day(self):
        replay = self.make()
        with mock.patch.object(broker, "notify"), mock.patch.object(broker, "OPERATOR_DAILY_LIMIT", 3):
            ok = [replay.call("send_message", {"to": "operator", "text": f"q{i}"})["ok"]
                  for i in range(4)]
        self.assertEqual(ok, [True] * 3 + [False])

    def test_history_ends_where_the_cycle_began(self):
        # Both heads stop at the replayed cycle: the code at its starting commit, the mind as of its start.
        log = self.make().call("history", {})
        self.assertTrue(log["ok"], log)
        self.assertIn(f"{self.c0[:7]} [code]", log["result"])
        self.assertIn(f"{self.m0[:7]} [mind]", log["result"])
        self.assertNotIn("10:20", log["result"])
        for later in (self.c1[:10], self.m1[:10]):
            self.assertFalse(self.make().call("history", {"commit": later})["ok"])
        self.assertIn("OLD-GOAL", self.make().call("history", {"commit": self.m0[:10]})["result"])

    def test_history_save_as_writes_only_the_replay_copy(self):
        copy = Path(tempfile.mkdtemp(prefix="shaft-replay-copy-")).resolve()
        self.addCleanup(shutil.rmtree, copy, True)
        replay = self.make(state_root=copy)
        later = replay.call("history", {"commit": self.m1[:10], "path": "self/goals.md", "save_as": "goals.later"})
        self.assertFalse(later["ok"], later)                       # after the replayed cycle began: not its history
        r = replay.call("history", {"commit": self.m0[:10], "path": "self/goals.md", "save_as": "goals.old"})
        self.assertTrue(r["ok"], r)
        self.assertEqual((copy / "goals.old").read_text(), "- G1: learn the OLD-GOAL thing\n")
        self.assertFalse((self.root / "goals.old").exists())        # the instance's real folder is untouched

    def test_record_shows_only_what_was_known_then(self):
        jpath = SUP_DIR / "judgments" / f"{NAME}.jsonl"
        jpath.parent.mkdir(parents=True, exist_ok=True)
        jpath.write_text(json.dumps({"episode_ts": "a", "judged_at": "2026-10-10T09:30:00", "reasoning": "EARLY"})
                         + "\n" + json.dumps({"episode_ts": "b", "judged_at": "2026-10-10T10:30:00",
                                              "reasoning": "LATE"}) + "\n")
        self.addCleanup(jpath.unlink, True)
        text = self.make().call("record", {"kind": "judgments"})["result"]
        self.assertIn("EARLY", text)
        self.assertNotIn("LATE", text)
        runs = self.make(as_of="2026-10-10T09:59:00").call("record", {"kind": "runs"})["result"]
        self.assertNotIn("10:00:00", runs)

    def test_no_coder_and_no_nested_trial(self):
        b = self.make()
        self.assertFalse(b.call("delegate_coding", {"task": "x" * 40})["ok"])
        self.assertFalse(b.call("trial", {"hypothesis": "x" * 30, "files": []})["ok"])

    def test_cloud_spend_is_billed_to_the_trial(self):
        self.assertEqual(self.make().usage_name, "tw@trial:x")
        self.assertEqual(broker.Broker(NAME, self.project, {}, self.project / "l").usage_name, NAME)


class VerdictTest(unittest.TestCase):
    def test_sign_test_thresholds(self):
        self.assertEqual(trial.verdict(["win"] * 4 + ["tie"] * 2)["label"], "better")      # p = 0.0625
        self.assertEqual(trial.verdict(["win"] * 5 + ["loss"])["label"], "no clear difference")   # p = 0.109
        self.assertEqual(trial.verdict(["loss"] * 5 + ["tie"])["label"], "worse")
        self.assertEqual(trial.verdict(["tie"] * 6)["label"], "no clear difference")
        self.assertEqual(trial.verdict(["win", "loss"] * 3)["label"], "no clear difference")
        self.assertEqual(trial.verdict(["win"] * 7 + ["loss"] + ["tie"] * 2)["label"], "better")  # extended

    def test_a_state_counts_only_when_both_orders_agree(self):
        ok = {"A": {"completed": True}, "B": {"completed": True}}
        j = lambda w: {"winner": w}   # noqa: E731
        self.assertEqual(trial.decide(ok, [j("second"), j("first")])[0], "win")    # B both times
        self.assertEqual(trial.decide(ok, [j("first"), j("second")])[0], "loss")   # A both times
        self.assertEqual(trial.decide(ok, [j("first"), j("first")])[0], "split")   # position bias: not a tie
        self.assertEqual(trial.decide(ok, [j("second"), None])[0], "unjudged")

    def test_a_run_that_did_not_complete_loses_whatever_the_judge_says(self):
        self.assertEqual(trial.decide({"A": {"completed": True}, "B": {"completed": False}}, [None, None])[0], "loss")
        self.assertEqual(trial.decide({"A": {"completed": False}, "B": {"completed": True}}, [None, None])[0], "win")


class BakeoffReviewFixesTest(unittest.TestCase):
    """Defects the 2026-11-08 review of the bake-offs found in what a judge is shown and how a pair is decided
    (a private review record)."""
    OK = {"completed": True}

    def test_disagreeing_orders_are_a_split_not_a_tie(self):
        j = lambda w: {"winner": w}   # noqa: E731
        self.assertEqual(trial.decide({"A": self.OK, "B": self.OK}, [j("tie"), j("tie")])[0], "tie")
        self.assertEqual(trial.decide({"A": self.OK, "B": self.OK}, [j("second"), j("tie")])[0], "split")
        v = trial.verdict(["win"] * 4 + ["split"] * 3 + ["tie"])
        self.assertEqual((v["W"], v["T"], v["S"], v["label"]), (4, 1, 3, "better"))   # splits stay out of the test

    def test_a_run_cut_by_the_provider_leaves_the_pair_unjudged(self):
        # Mercury 3, 11-05: HTTP 429 after three retries, exit 1, scored a loss twice
        cut = {"completed": False, "exit": 1, "ended": "ok", "usage": {"calls": 17, "errors": 3}}
        outcome, why = trial.decide({"A": self.OK, "B": cut}, [None, None])
        self.assertEqual(outcome, "unjudged")
        self.assertIn("3 of 17 calls", why)
        self.assertEqual(trial.decide({"A": cut, "B": self.OK}, [None, None])[0], "unjudged")
        self.assertEqual(trial.decide({"A": self.OK, "B": {"completed": False, "ended": "not replayed: x"}},
                                      [None, None])[0], "unjudged")
        # MiMo, 10-30: the provider's refusal came back as an answer (exit 0, no error): the path's own behaviour
        refused = {"completed": False, "exit": 0, "ended": "ok", "usage": {"calls": 1, "errors": 0}}
        self.assertEqual(trial.decide({"A": refused, "B": self.OK}, [None, None])[0], "win")
        timeout = {"completed": False, "exit": None, "ended": "timeout", "usage": {"calls": 9, "errors": 0}}
        self.assertEqual(trial.decide({"A": self.OK, "B": timeout}, [None, None])[0], "loss")
        multi = {"completed": False, "exit": 1, "cycles": [{"completed": True, "exit": 0}, cut], "sleeps": []}
        self.assertTrue(trial.infra_failure(multi))
        # an error the run recovered from (llm.py retries) is not what killed it: the crash is the run's own
        recovered = {**cut, "last_call_failed": False, "output_tail": "Traceback ...\nKeyError: 'goal'"}
        self.assertEqual(trial.decide({"A": self.OK, "B": recovered}, [None, None])[0], "loss")
        self.assertEqual(trial.infra_failure({**recovered, "exit": -9, "ended": "timeout", "last_call_failed": True}), "")
        # a stream error is raised but never logged as an error (template shaft/llm.py): the output tells
        stream = {**recovered, "usage": {"calls": 9, "errors": 0},
                  "output_tail": "shaft.llm.LLMError: stream error: provider overloaded"}
        self.assertTrue(trial.infra_failure(stream))
        rejected = {**cut, "last_call_failed": True,   # Hy4, 11-09: Tencent answered 400 "request invalid"
                    "output_tail": 'shaft.llm.LLMError: HTTP 400 from https://openrouter.ai: {"error": "invalid"}'}
        self.assertEqual(trial.decide({"A": self.OK, "B": rejected}, [None, None])[0], "loss")
        for code in (429, 502, 403):
            self.assertTrue(trial.infra_failure({**rejected, "output_tail": f"LLMError: HTTP {code} from x"}), code)
        empty = {**stream, "output_tail": "shaft.llm.LLMError: live: model returned an empty answer twice"}
        self.assertEqual(trial.infra_failure(empty), "")   # the model's own failure

    def test_the_judge_is_not_told_which_run_met_the_world_first_nor_how_long_it_took(self):
        arm = {"exit": 0, "ended": "ok", "seconds": 794.2, "episode": {"intent": {"goal": "g"}, "steps": 3},
               "trace": [{"tool": "web_search", "args": "q", "ok": True, "result": "r",
                          "tags": ["same answer as the other run"]},
                         {"tool": "fetch_page", "args": "u", "ok": True, "result": "r",
                          "tags": ["the other run's answer, less what is no longer visible"]},
                         {"tool": "send_message", "args": "m", "ok": True, "result": "r",
                          "tags": ["simulated: not sent"]}], "diff": ""}
        text = trial._run_text(arm)
        self.assertNotIn("other run", text)   # 390 such tags on candidates against 25 on baselines (11-08)
        self.assertNotIn("794", text)
        self.assertIn("[simulated: not sent]", text)

    def test_a_long_diff_keeps_every_file_in_view(self):
        before = {"memory/a.md": b"", "self/goals.md": b"old\n"}
        after = {"memory/a.md": "x\n".encode() * 20000, "self/goals.md": b"new goal\n"}
        text = trial.file_diff(before, after, limit=2000)
        self.assertIn("+new goal", text)   # cut in path order, memory/ took it all and self/ vanished
        self.assertIn("this file's diff cut here", text)
        self.assertLess(len(text), 2200)
        small = trial.file_diff({"a": b"1\n"}, {"a": b"2\n"})
        self.assertNotIn("cut here", small)
        many = {f"memory/f{i:04d}.md": b"x\n" * 1000 for i in range(1000)}   # 68,000 chars over 16,000 (review)
        text = trial.file_diff({}, {**many, "self/goals.md": b"g\n"})
        self.assertLessEqual(len(text), 16000)
        self.assertIn("+++ b/self/goals.md", text)   # the smallest change is shown whole
        self.assertIn("more files changed, not shown: memory/f", text)
        for n in (3, 30, 300):
            text = trial.file_diff({}, {f"f{i}": b"y\n" * 3000 for i in range(n)}, limit=16000)
            self.assertLessEqual(len(text), 16000, n)

    def test_a_trial_summary_shows_its_splits(self):
        t = {"id": "t", "by": "you", "status": "done", "hypothesis": "h", "files": [], "states": [],
             "verdict": {"label": "no clear difference", "W": 0, "L": 0, "T": 0, "S": 6, "p": 1.0, "usd": 0}}
        self.assertIn("W0 L0 T0 S6", trial.describe(t))
        t["verdict"].pop("S")   # a verdict saved before splits
        self.assertIn("W0 L0 T0 p=", trial.describe(t))

    def test_the_judge_is_told_a_replay_s_clocks_can_show_the_replay_date(self):
        # 11-09: Sol settled a 15:00 reminder as missed on a clock reading the replay's date, two days later
        self.assertIn("later replay date", trial.JUDGE_SYSTEM)
        self.assertIn("Do not count against a run what follows from such a reading", trial.JUDGE_SYSTEM)

    def test_judge_pair_blinds_the_case_it_sends(self):
        sent = {}
        def ask(system, case, schema, **kw):
            sent["case"] = case
            return {"winner": "tie", "first": {}, "second": {}}
        with mock.patch("supervisor.judge.ask", side_effect=ask):
            trial.judge_pair("ran deepseek", {"diff": ""}, {"diff": ""}, "p", redact=lambda t: t.replace("deepseek", "[model]"))
        self.assertIn("ran [model]", sent["case"])


class RequestTest(Fixture):
    def setUp(self):
        super().setUp()
        (self.root / "notes" / "proposals").mkdir(parents=True)
        new = (self.root / "shaft" / "prompts.py").read_text() + "\n# a proposed tweak\n"
        (self.root / "notes" / "proposals" / "prompts.py").write_text(new)
        self.files = [{"path": "shaft/prompts.py", "from": "notes/proposals/prompts.py"}]
        self.addCleanup(shutil.rmtree, SUP_DIR / "trials" / NAME, True)

    def ask(self, **kw):
        args = {"files": self.files, "hypothesis": "clearer goals make cycles more useful", "episodes": [], "n": 0,
                "extend": ""}
        args.update(kw)
        return trial.request(NAME, project=self.project, **args)

    def test_a_valid_request_is_frozen_and_queued_for_its_tests(self):
        out = self.ask()
        self.assertIn("queued", out)
        t = trial.all_trials(NAME)[-1]
        self.assertEqual(t["status"], "testing")
        self.assertEqual(len(t["states"]), 2)
        cand = trial._files(NAME, t["id"], "candidate")
        self.assertIn(b"a proposed tweak", cand["shaft/prompts.py"])
        (self.root / "notes" / "proposals" / "prompts.py").write_text("changed after asking\n")
        self.assertIn(b"a proposed tweak", trial._files(NAME, t["id"], "candidate")["shaft/prompts.py"])
        with self.assertRaises(trial.TrialError) as ctx:
            self.ask()
        self.assertIn("one at a time", str(ctx.exception))

    def test_refusals(self):
        (self.root / "notes" / "same.py").write_text((self.root / "shaft" / "prompts.py").read_text())
        (self.root / "notes" / "cfg.env").write_text('LLM_BASE_URL="broker"\nLLM_MODEL="other"\n')
        for kw, why in (({"files": [{"path": "shaft/prompts.py", "from": "notes/same.py"}]}, "identical"),
                        ({"files": [{"path": "self/self.md", "from": "notes/same.py"}]}, "only files under"),
                        ({"files": [{"path": "../x/shaft/a.py", "from": "notes/same.py"}]}, "only files under"),
                        ({"files": [{"path": "config.env", "from": "notes/cfg.env"}]}, "not models"),
                        ({"files": [{"path": "shaft/a.py", "from": "../../etc/passwd"}]}, "outside"),
                        ({"hypothesis": "x"}, "hypothesis")):
            with self.subTest(why=why), self.assertRaises(trial.TrialError) as ctx:
                self.ask(**kw)
            self.assertIn(why, str(ctx.exception))

    def test_daily_cap_names_its_knob(self):
        with mock.patch.object(trial, "TRIALS_PER_DAY", 0):
            with self.assertRaises(trial.TrialError) as ctx:
                self.ask()
        self.assertIn("SHAFT_TRIALS_PER_DAY", str(ctx.exception))


class LocalTimeTest(Fixture):
    """the operator (2026-10-13): a trial "should not cannibalise its time. Otherwise, it can use Mimo"."""

    llm_url = "http://127.0.0.1:8780/v1"

    def setUp(self):
        super().setUp()
        self.sched = SUP_DIR / "schedule.json"
        self.old = self.sched.read_text() if self.sched.exists() else None
        self.addCleanup(self.restore)

    def restore(self):
        if self.old is None:
            self.sched.unlink(missing_ok=True)
        else:
            self.sched.write_text(self.old)

    def schedule(self, last_wake: datetime, slept: datetime | None = None):
        self.sched.write_text(json.dumps({"wakes": {NAME: last_wake.isoformat(timespec="seconds")},
                                          "sleep": (slept or datetime.now()).isoformat(timespec="seconds")}))

    def test_not_free_when_a_wake_comes_due(self):
        now = datetime.now()
        if now.hour == 3 or (now.hour == 4 and now.minute < 5):
            self.skipTest("too close to the nightly sleep")
        self.schedule(now - timedelta(minutes=110))                # next wake in 10 minutes
        free, why = trial.local_free_for(900, self.project)
        self.assertFalse(free)
        self.assertIn("next wake", why)
        self.schedule(now - timedelta(minutes=10))                 # next wake in 110 minutes
        self.assertTrue(trial.local_free_for(900, self.project)[0])

    def test_not_free_while_the_instance_runs(self):
        self.schedule(datetime.now() - timedelta(minutes=10))
        from supervisor.runner import run_lock
        with run_lock(NAME, wait=False, kind="live"):
            self.assertFalse(trial.local_free_for(900, self.project)[0])
        self.assertTrue(trial.local_free_for(900, self.project)[0])   # released: no holder left behind

    def test_an_instance_that_wakes_too_often_goes_to_the_cloud_at_once(self):
        (self.root / "config.env").write_text(f'LLM_BASE_URL="{self.llm_url}"\nLLM_MODEL="b"\nWAKE_INTERVAL_MINUTES=10\n')
        t = {"model": "auto", "llm": {"local": True}, "created": datetime.now().isoformat(), "instance": NAME,
             "by": "instance"}
        self.assertEqual(trial._pair_model(t, {"preempted": 0}, self.project), trial.FALLBACK_MODEL)

    def test_preempted_twice_or_waiting_too_long_goes_to_the_cloud(self):
        self.schedule(datetime.now() - timedelta(minutes=110))   # busy soon: no local slot now
        t = {"model": "auto", "llm": {"local": True}, "created": datetime.now().isoformat(), "instance": NAME,
             "by": "instance"}
        self.assertIsNone(trial._pair_model(t, {"preempted": 0}, self.project))
        self.assertEqual(trial._pair_model(t, {"preempted": 2}, self.project), trial.FALLBACK_MODEL)
        t["queued_at"] = (datetime.now() - timedelta(hours=trial.LOCAL_WAIT_H + 1)).isoformat()
        self.assertEqual(trial._pair_model(t, {"preempted": 0}, self.project), trial.FALLBACK_MODEL)

    def test_fallback_none_never_moves_a_pair_to_a_cloud_model(self):
        """SHAFT_TRIAL_FALLBACK_MODEL=none (no cloud provider for trials): a local trial's pairs wait for the local
        model's idle time however long or often preempted; a trial that would run on the cloud is refused when
        asked for, not left to fail."""
        self.enterContext(mock.patch.object(trial, "FALLBACK_MODEL", "none"))
        self.schedule(datetime.now() - timedelta(minutes=110))   # busy soon: no local slot now
        t = {"model": "auto", "llm": {"local": True}, "created": datetime.now().isoformat(), "instance": NAME,
             "by": "instance", "queued_at": (datetime.now() - timedelta(hours=trial.LOCAL_WAIT_H + 1)).isoformat()}
        self.assertIsNone(trial._pair_model(t, {"preempted": 2}, self.project))
        self.schedule(datetime.now() - timedelta(minutes=10))    # free: the local model, never the cloud
        self.assertEqual(trial._pair_model(t, {"preempted": 2}, self.project), "local")
        self.assertIsNone(trial._pair_model({**t, "model": "cloud"}, {"preempted": 0}, self.project))
        with self.assertRaisesRegex(trial.TrialError, "SHAFT_TRIAL_FALLBACK_MODEL=none"):
            trial.create(NAME, {"shaft/x.py": b"# x\n"}, "on the cloud", by="operator", project=self.project,
                         model="cloud")


class FlowTest(Fixture):
    """Judging, verdict, delivery and probation, with the replays and the judge stubbed."""

    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, SUP_DIR / "trials" / NAME, True)
        new = b"# proposed\n"
        self.t = trial.create(NAME, {"shaft/extra.py": new}, "an extra module helps", project=self.project, n=2)
        self.t["status"] = "queued"
        trial.save(self.t)

    def arm(self, completed=True):
        return {"completed": completed, "exit": 0, "ended": "ok", "seconds": 1.0, "usd": 0.01, "model": "own",
                "episode": {"intent": {"goal": "g"}, "finish": {"criterion_met": "yes"}, "tools": []}, "trace": [],
                "diff": "", "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "output_tail": ""}

    def test_worse_verdict_reaches_the_inbox_unblinded_and_tightens_probation(self):
        verdicts = iter([{"winner": "first", "reasoning": "Run 1 did the work; Run 2 idled."},
                         {"winner": "second", "reasoning": "Run 2 did the work."}] * 4)
        with mock.patch.object(trial, "replay_arm", lambda *a, **k: self.arm()), \
                mock.patch.object(trial, "judge_pair", lambda *a, **k: {**next(verdicts), "margin": "clear"}):
            for i in range(len(self.t["states"])):
                trial.run_pair(self.project, trial.load(NAME, self.t["id"]), i, "own")
        t = trial.load(NAME, self.t["id"])
        self.assertEqual([s["outcome"] for s in t["states"]], ["loss"] * len(t["states"]))
        t["states"] += [dict(t["states"][0]) for _ in range(3)]    # 5 losses: enough for 'worse'
        trial.conclude(self.project, t)
        t = trial.load(NAME, self.t["id"])
        self.assertEqual(t["verdict"]["label"], "worse")
        msg = next((self.root / "inbox").glob(f"*trial-{t['id']}.md")).read_text()
        self.assertIn("worse", msg)
        self.assertIn("The current run did the work; the proposed run idled.", msg)   # unblinded, capitalised
        self.assertIn("current better", msg)
        # adopting the trialled edit links probation to the verdict, with no margin
        (self.root / "shaft" / "extra.py").write_bytes(b"# proposed\n")
        tried = trial.match(NAME, self.root, ["shaft/extra.py"], {})
        self.assertEqual((tried or {}).get("verdict"), "worse")
        self.assertIsNone(trial.match(NAME, self.root, ["shaft/extra.py", "shaft/other.py"], {}))
        (self.root / "shaft" / "extra.py").write_bytes(b"# proposed!\n")
        self.assertIsNone(trial.match(NAME, self.root, ["shaft/extra.py"], {}))   # another edit: not that trial
        with mock.patch.object(metrics, "judgments", lambda n: []):
            metrics.start_probation(NAME, "abc", ["shaft/extra.py"], trial=tried)
        entry = json.loads(metrics._probation_path(NAME).read_text())[-1]
        self.addCleanup(metrics._probation_path(NAME).unlink, True)
        self.assertEqual(entry["margin"], 0.0)
        self.assertEqual(entry["trial"]["id"], t["id"])
        self.assertIn("Trials of my proposed changes", "\n".join(trial.stats_lines(NAME)))

    def test_the_trialled_edit_is_recognised_on_a_file_that_moved_on(self):
        """wisp adopted its trialled sentence on top of a template merge that had landed in prompts.py meanwhile;
        a byte-for-byte match missed it, so its probation never knew the verdict (2026-10-13)."""
        base = trial.committed_code(self.project, NAME)["shaft/prompts.py"]
        cand = base.replace(b"\n", b"\nTRIALLED SENTENCE\n", 1)
        t = trial.create(NAME, {"shaft/prompts.py": cand}, "a sentence helps", project=self.project, n=2)
        t.update(status="done", verdict={"label": "better", "W": 4, "L": 0, "T": 2})
        trial.save(t)
        moved = base + b"\n# a template merge landed here meanwhile\n"
        (self.root / "shaft" / "prompts.py").write_bytes(moved.replace(b"\n", b"\nTRIALLED SENTENCE\n", 1))
        self.assertEqual((trial.match(NAME, self.root, ["shaft/prompts.py"], {"shaft/prompts.py": moved})
                          or {}).get("id"), t["id"])
        (self.root / "shaft" / "prompts.py").write_bytes(moved.replace(b"\n", b"\nANOTHER SENTENCE\n", 1))
        self.assertIsNone(trial.match(NAME, self.root, ["shaft/prompts.py"], {"shaft/prompts.py": moved}))

    def test_both_orders_of_a_pair_have_one_judge_never_the_instances_model(self):
        # 2026-10-14, judge rotation: the order swap checks position bias; a different judge per order would mix in
        # judge variance. And the model the instance thinks with never grades it.
        seen = []
        own = trial._config(self.project, NAME).get("LLM_MODEL")
        pool = ["openrouter/xiaomi/mimo-v2.6-pro", "claude-haiku-5-5", "claude-sonnet-5-5", own or "x"]
        with mock.patch.object(trial, "replay_arm", lambda *a, **k: self.arm(True)), \
                mock.patch.object(trial, "judge_pair", lambda *a, **k: seen.append(k["model"]) or
                                  {"winner": "first", "margin": "clear", "reasoning": "r"}), \
                mock.patch("supervisor.judge.JUDGE_MODELS", pool):
            for _ in range(6):
                seen.clear()
                trial.run_pair(self.project, trial.load(NAME, self.t["id"]), 0, "own")
                self.assertEqual(len(seen), 2)
                self.assertEqual(seen[0], seen[1])
                self.assertNotEqual(seen[0], own)
        self.assertEqual(trial.load(NAME, self.t["id"])["states"][0]["judge"], seen[0])

    def test_the_proposed_run_that_crashes_loses_without_a_judge(self):
        arms = iter([self.arm(True), self.arm(False)] * 4)
        judge = mock.Mock(side_effect=AssertionError("no judge needed"))
        with mock.patch.object(trial, "replay_arm", lambda *a, **k: next(arms)), \
                mock.patch.object(trial, "judge_pair", judge), mock.patch.object(trial.random, "Random") as rnd:
            rnd.return_value.shuffle = lambda order: None   # A first, then B
            trial.run_pair(self.project, trial.load(NAME, self.t["id"]), 0, "own")
        self.assertEqual(trial.load(NAME, self.t["id"])["states"][0]["outcome"], "loss")

    def test_operator_trials_are_not_sent_to_the_instance(self):
        t = trial.create(NAME, {}, "A/A calibration", by="operator", allow_empty=True, project=self.project, n=2)
        t["status"] = "queued"
        for s in t["states"]:
            s.update(status="done", outcome="tie")
        trial.conclude(self.project, t)
        self.assertEqual(list((self.root / "inbox").glob(f"*{t['id']}*")), [])
        self.assertEqual(trial.load(NAME, t["id"])["verdict"]["label"], "no clear difference")


class WorkerTest(Fixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, SUP_DIR / "trials" / NAME, True)

    def test_scratch_left_by_a_killed_worker_is_swept_but_not_a_running_one(self):
        old = Path(tempfile.mkdtemp(prefix="shaft-trial-"))
        new = Path(tempfile.mkdtemp(prefix="shaft-trial-"))
        self.addCleanup(shutil.rmtree, new, True)
        os.utime(old, (time.time() - 3 * trial.CYCLE_TIMEOUT_S,) * 2)
        trial.sweep_scratch()
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_trials_asked_for_together_get_their_own_ids(self):
        """Four operator trials created in the same second shared one id and overwrote each other (2026-10-13)."""
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(4) as pool:
            ts = list(pool.map(lambda k: trial.create(NAME, {"shaft/x.py": f"# {k}\n".encode()}, f"variant {k}",
                                                      by="operator", project=self.project, n=2), range(4)))
        self.assertEqual(len({t["id"] for t in ts}), 4)
        for k, t in enumerate(ts):
            self.assertEqual(trial._files(NAME, t["id"], "candidate")["shaft/x.py"], f"# {k}\n".encode())

    def test_two_instances_trials_with_the_same_id_both_get_their_tests(self):
        """wisp's and shaft's trials made in the same second shared an id; the worker took wisp's tests for done
        once shaft's ran, and wisp's trial sat in 'testing' (2026-10-13)."""
        other = self.project / "instances" / "tx"
        git(self.project, "worktree", "add", "-q", "--orphan", "-b", "instance/tx", str(other))
        shutil.copytree(self.root / "shaft", other / "shaft")
        shutil.copy(self.root / "config.env", other / "config.env")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "tx: live", when="2026-10-10T09:00:00")
        mind.init("tx", self.project)
        self.addCleanup(shutil.rmtree, SUP_DIR / "trials" / "tx", True)
        with mock.patch.object(trial, "_new_id", lambda name: "t-same"), \
                mock.patch.object(trial, "_choose", lambda *a, **k: [self.state(), self.state()]):
            for name in (NAME, "tx"):
                (SUP_DIR / "trials" / name / "t-same").mkdir(parents=True, exist_ok=True)
                trial.create(name, {"shaft/x.py": b"# x\n"}, "same id", by="operator", project=self.project)
        gated = []
        with mock.patch.object(trial, "gate_check", lambda p, n, t: (gated.append(n), (False, "no"))[1]):
            trial.work(self.project)
        self.assertEqual(sorted(gated), sorted([NAME, "tx"]))
        self.assertEqual({trial.load(n, "t-same")["status"] for n in (NAME, "tx")}, {"rejected"})

    def test_the_worker_runs_trials_side_by_side_but_one_pair_per_trial_at_a_time(self):
        ts = []
        for k in range(3):
            t = trial.create(NAME, {"shaft/x.py": f"# {k}\n".encode()}, f"variant {k}", by="operator",
                             project=self.project, n=2, model="cloud")
            t["status"] = "queued"
            trial.save(t)
            ts.append(t)
        lock, running, peak, per_trial = threading.Lock(), set(), [0], {}

        def fake_pair(project, t, i, model):
            with lock:
                self.assertNotIn(t["id"], {r[0] for r in running}, "two pairs of one trial at once")
                running.add((t["id"], i))
                peak[0] = max(peak[0], len(running))
            time.sleep(0.3)
            with lock:
                running.discard((t["id"], i))
            t = trial.load(t["instance"], t["id"])
            t["states"][i].update(status="done", outcome="tie", model=model)
            trial.save(t)
        with mock.patch.object(trial, "run_pair", fake_pair), mock.patch.object(trial, "PARALLEL", 3):
            self.assertEqual(trial.work(self.project), 0)
        self.assertGreaterEqual(peak[0], 2)
        for t in ts:
            self.assertEqual(trial.load(NAME, t["id"])["status"], "done")


if __name__ == "__main__":
    unittest.main()

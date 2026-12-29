"""The supervisor's daily episode index preserves selection and the snapshot boundary."""
import json
import tarfile
from datetime import datetime, timedelta
from unittest import mock

from supervisor import (
    battery, commitments, core, corrections, delete, families, idle, judge, judge_probe, messages, metrics, outcomes,
    projects, pushback, runner, unrecorded, use_regrade, wakereasons,
)
from supervisor.tests.test_idle_exit import IsolatedCase, NOW


class EpisodeIndexTest(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "memory/episodes"
        self.index = self.sup / "episode-index/ember"
        self.old = self.folder / "2026-11-01.jsonl"
        self.today = self.folder / "2026-11-02.jsonl"
        self.a = {"kind": "live", "ts": "2026-11-01T10:00:00", "tools": [
            {"tool": "read_file", "args": "x" * 10000, "result": "y" * 10000, "_log_step": 4}]}
        self.b = {"kind": "talk", "ts": "2026-11-02T10:00:00", "role": "user", "talk_id": "one", "content": "Hi"}
        self.write(self.old, [self.a])
        self.write(self.today, [self.b])

    def read(self):
        return metrics.indexed_episodes(self.root)

    def projected(self):
        return metrics.projected_episodes(self.root, "test", lambda row: {"ts": row["ts"]})

    def compare_readers(self, read, *args):
        with mock.patch.object(metrics, "_PROJECTED", {}), \
                mock.patch.object(metrics, "_index_rows",
                                  side_effect=lambda root, stamp, *a, **k: metrics._parse_episode_file(root, stamp)):
            full = read("ember", *args)
        with mock.patch.object(metrics, "live_episodes", side_effect=AssertionError("full history read")) as read_full:
            indexed = read("ember", *args)
        read_full.assert_not_called()
        self.assertEqual(indexed, full)
        return indexed

    def test_correction_alert_ages_only_live_cycles(self):
        self.write(self.root / corrections.FILE, [{
            "event": "recorded", "id": "k1101-0900-1", "when": "2026-11-01T09:00:00",
            "what_was_wrong": "Wrong total", "what_operator_said": "Recount", "conversation": "one",
        }])
        self.write(self.today, [self.b, {**self.a, "ts": "2026-11-02T11:00:00"}])
        alert, = self.compare_readers(corrections.alerts, 1, NOW)
        self.assertIn("open for 2 live cycles", alert["text"])

        unreadable = self.folder / "2026-11-03.jsonl"
        self.write(unreadable, [{**self.a, "ts": "2026-11-03T10:00:00"}])
        read = metrics.safe_read

        def fail_one_day(root, rel, *args, **kwargs):
            if rel.endswith(unreadable.name):
                raise PermissionError("test")
            return read(root, rel, *args, **kwargs)

        with mock.patch.object(metrics, "safe_read", side_effect=fail_one_day):
            self.assertEqual(corrections.alerts(self.root.name, 1, NOW), [])

    def open_project(self):
        pid = "p1101-0900-1"
        self.write(self.root / projects.FILE, [{
            "event": "opened", "id": pid, "at": "2026-11-01T09:00:00", "deadline": "2026-11-30T00:00:00",
            "name": "Report", "success": "Report sent", "budget_calls": 3,
        }])
        self.write(self.old, [{**self.a, "intent": {"project": pid}, "project_usage": {"calls": 4, "usd": 0.25}}])
        return pid

    def test_project_section_reports_indexed_budget(self):
        pid = self.open_project()
        with mock.patch.object(projects, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            lines = self.compare_readers(projects.section)
        self.assertTrue(any(pid in line and "past boundary: budget_calls" in line and "calls 4/3" in line
                            for line in lines), lines)

    def test_project_panel_reports_indexed_usage(self):
        self.open_project()

        def panel_without_memo(name):
            with mock.patch.object(projects, "_USAGE_MEMO", {}):
                return projects.panel(name, NOW)

        row, = self.compare_readers(panel_without_memo)["rows"]
        self.assertEqual((row["calls"], row["usd"], row["health"]), (4, 0.25, "past boundary: budget_calls"))

    def test_project_panel_retries_a_failed_day_without_a_stamp_change(self):
        self.open_project()
        name = self.root.name
        read = metrics.safe_read

        def fail_one_day(root, rel, *args, **kwargs):
            if rel.endswith(self.old.name):
                raise error
            return read(root, rel, *args, **kwargs)

        with mock.patch.object(projects, "_USAGE_MEMO", {}) as memo:
            with mock.patch.object(metrics, "safe_read", side_effect=fail_one_day):
                error = PermissionError("test")
                self.assertIn("PermissionError", projects.panel(name, NOW)["error"])
                self.assertNotIn(name, memo)
                error = core.TooBig("test")
                self.assertEqual(projects.panel(name, NOW)["rows"][0]["calls"], 0)
                self.assertNotIn(name, memo)
            self.assertEqual(projects.panel(name, NOW)["rows"][0]["calls"], 4)

    def test_wake_reasons_include_indexed_project_boundary(self):
        pid = self.open_project()
        self.assertEqual(self.compare_readers(wakereasons.reasons, NOW),
                         [(f"project:{pid}", f"project {pid} is past its boundary (budget_calls)")])

    def test_probation_tools_come_from_indexed_live_cycles(self):
        self.write(self.today, [{**self.b, "tools": [{"tool": "send_message"}]}])
        self.assertEqual(self.compare_readers(metrics._tools_by_cycle), {self.a["ts"]: {"read_file"}})

    def test_unreadable_day_blocks_probation_check_and_status(self):
        name = self.root.name
        path = metrics._probation_path(name)
        path.parent.mkdir(parents=True)
        original = json.dumps([{"commit": "a" * 40, "files": ["plugins/read_file/main.py"], "judged_before": 0}], indent=1)
        path.write_text(original)
        read = metrics.safe_read

        def fail_one_day(root, rel, *args, **kwargs):
            if rel.endswith(self.old.name):
                raise PermissionError("test")
            return read(root, rel, *args, **kwargs)

        with mock.patch.object(metrics, "safe_read", side_effect=fail_one_day):
            for check in (metrics.check_probation, metrics.probation_status):
                with self.subTest(check=check.__name__), self.assertRaises(OSError):
                    check(name)
        self.assertEqual(path.read_text(), original)
        self.assertEqual(metrics._tools_by_cycle(name), {self.a["ts"]: {"read_file"}})

    def test_stashed_judge_models_include_the_indexed_cycle_model(self):
        self.write(self.root / "logs/llm_usage.jsonl",
                   [{"ts": self.a["ts"], "purpose": "live", "model": "example-model"}])
        self.assertEqual(self.compare_readers(metrics._stashed_own, self.a["ts"]), ["example-model"])

    def test_cutoff_rates_use_indexed_finish(self):
        second = {**self.a, "ts": "2026-11-02T11:00:00", "finish": {"criterion_met": "yes"}}
        self.write(self.today, [self.b, second])
        judgments = [{"episode_ts": ep["ts"], "model": "example-model"} for ep in (self.a, second)]
        line, = self.compare_readers(metrics.ran_out_by_model, judgments)
        self.assertIn("example-model 50% of 2", line)

    def test_family_changes_use_indexed_run_windows(self):
        self.write(self.old, [{**self.a, "run_started": "2026-11-01T09:30:00"}])
        self.write(self.sup / "judgments/ember.jsonl", [{"episode_ts": self.a["ts"], "goal": "Example"}])
        with mock.patch.object(metrics, "change_outcomes",
                               return_value=[{"ts": "2026-11-01T09:45:00", "outcome": "passed"}]):
            family, = self.compare_readers(families.families)
        self.assertEqual((family["changes_kept"], family["changes_survived"]), (1, 1))

    def test_offer_counts_use_indexed_run_windows(self):
        self.write(self.old, [{**self.a, "run_started": "2026-11-01T09:30:00"}])
        self.write(self.sup / "judgments/ember.jsonl", [{"episode_ts": self.a["ts"], "origin": "self"}])
        offer = {"ts": "2026-11-01T09:45:00", "evidence": "reply", "quoted": True}
        with mock.patch.object(outcomes, "records", return_value=[offer]):
            line, = self.compare_readers(outcomes.offer_lines, datetime(2026, 11, 2), 1)
        self.assertIn("1 — replied by quote 1", line)

    def test_pushback_archive_uses_retained_send_message_payload(self):
        sent = datetime(2026, 11, 1, 9, 59, 30)
        send = {"tool": "send_message", "args": '{"to":"operator","text":"Disagree"}', "result": "delivered"}
        self.write(self.old, [{**self.a, "run_started": "2026-11-01T09:30:00", "tools": [*self.a["tools"], send]}])
        messages.record(self.sup, self.base / "push.md", "ember", "operator", "note", sent, "Disagree")
        self.write(self.sup / "dismissals.jsonl", [{"action": "archive", "ts": self.a["ts"], "ref": "push.md"}])
        self.assertEqual(self.compare_readers(pushback.annoyance, [{"episode_ts": self.a["ts"], "pushback": "cited"}],
                                              NOW), 1)

    def test_projected_day_is_retried_after_read_failure(self):
        read = metrics._read_index_rows

        def fail_one_day(root, stamp, path):
            if stamp[0] == self.old.name:
                raise PermissionError("test")
            return read(root, stamp, path)

        with mock.patch.object(metrics, "_read_index_rows", side_effect=fail_one_day):
            self.assertEqual(self.projected(), [{"ts": self.b["ts"]}])
        with mock.patch.object(metrics, "_read_index_rows", wraps=read) as retries:
            self.assertEqual(self.projected(), [{"ts": self.a["ts"]}, {"ts": self.b["ts"]}])
        self.assertEqual([call.args[1][0] for call in retries.call_args_list], [self.old.name])

    def test_projected_removed_day_cleans_index_and_drops_rows(self):
        self.projected()
        self.old.unlink()
        with mock.patch.object(metrics, "_read_index_rows", wraps=metrics._read_index_rows) as read:
            self.assertEqual(self.projected(), [{"ts": self.b["ts"]}])
        read.assert_not_called()
        self.assertFalse((self.index / "2026-11-01.json").exists())
        self.assertNotIn(self.old.name, metrics._PROJECTED[self.root, "test"])

    def test_projected_frozen_day_revalidates_warm_row(self):
        self.projected()
        stamps = metrics._episode_key(self.root)
        changed = {**self.a, "ts": "2026-11-01T11:00:00"}
        self.write(self.old, [changed])
        self.assertNotEqual(metrics._episode_key(self.root), stamps)
        with mock.patch.object(metrics._REBUILD, "snapshot", (self.root, stamps), create=True):
            self.assertEqual(self.projected(), [{"ts": self.b["ts"]}])
        self.assertEqual(self.projected(), [{"ts": changed["ts"]}, {"ts": self.b["ts"]}])

    def test_persistent_hit_and_record_position(self):
        with metrics.shared_episodes():
            first = self.read()
        self.assertEqual(first[0]["tools"][0]["_log_step"], 4)
        with self.assertRaisesRegex(KeyError, "cut from episode index"):
            first[0]["tools"][0].get("args", "")
        self.assertEqual(metrics.full_episode(self.root, first[0]), self.a)
        self.assertLess((self.index / "2026-11-01.json").stat().st_size, 500)
        opened = []
        original = core._open_file_beneath

        def opening(root, parts, *args, **kwargs):
            if tuple(parts[:2]) == ("memory", "episodes"):
                opened.append(parts[-1])
            return original(root, parts, *args, **kwargs)

        # No shared scope survives either call. The second reader must use the disk index.
        with mock.patch.object(core, "_open_file_beneath", side_effect=opening):
            self.assertEqual(self.read(), first)
            self.assertEqual(opened, [])
            duplicate = {**self.b, "content": "different"}
            self.write(self.today, [self.b, duplicate])
            second = self.read()
            self.assertTrue(opened)
            self.assertEqual(set(opened), {self.today.name})
            self.assertEqual(metrics.full_episode(self.root, second[-1]), duplicate)

    def test_changes_truncation_removal_and_bad_cache(self):
        self.read()
        path = self.index / "2026-11-01.json"
        self.write(self.old, [{**self.a, "ts": "changed"}])
        self.assertEqual(self.read()[0]["ts"], "changed")
        self.write(self.old, [])
        self.assertEqual(self.read(), [self.b])
        self.write(self.old, [self.a])
        self.assertEqual(self.read()[0]["ts"], self.a["ts"])
        good = path.read_text()
        header, payload = good.split("\n", 1)
        data = json.loads(header)
        for bad in ("{", json.dumps({**data, "version": 0}) + "\n" + payload, header + "\n[1]",
                    json.dumps({**data, "stamp": []}) + "\n" + payload, header + "\n[]"):
            path.write_text(bad)
            self.assertEqual(self.read()[0]["ts"], self.a["ts"])
            self.assertEqual(path.read_text(), good)
        self.old.unlink()
        self.assertEqual(self.read(), [self.b])
        self.assertFalse(path.exists())

    def test_snapshot_growth_does_not_publish_prefix(self):
        stamps = metrics._episode_key(self.root)
        self.write(self.today, [self.b, {**self.b, "content": "new"}])
        metrics._REBUILD.snapshot = (self.root, stamps)
        try:
            with metrics.shared_episodes():
                self.assertEqual(self.read()[-1], self.b)
                self.assertFalse((self.index / "2026-11-02.json").exists())
        finally:
            del metrics._REBUILD.snapshot
        self.assertEqual(self.read()[-1]["content"], "new")
        path = self.index / "2026-11-02.json"
        current = path.read_bytes()
        metrics._REBUILD.snapshot = (self.root, stamps)
        try:
            self.assertEqual(self.read()[-1], self.b)
            self.assertEqual(path.read_bytes(), current)
        finally:
            del metrics._REBUILD.snapshot
        self.today.unlink()
        metrics._REBUILD.snapshot = (self.root, stamps)
        try:
            self.assertEqual(len(self.read()), 1)
            self.assertFalse((self.index / "2026-11-02.json").exists())
        finally:
            del metrics._REBUILD.snapshot

    def test_removed_frozen_day_still_uses_shared_full_records(self):
        with metrics.shared_episodes():
            stamps = metrics._episode_key(self.root)
            frozen = metrics._parse_episode_file(self.root, stamps[0])[0]
            self.old.unlink()
            metrics._REBUILD.snapshot = (self.root, stamps)
            try:
                rows = self.read()
                self.assertEqual(len(rows), 2)
                self.assertIs(metrics.full_episode(self.root, rows[0]), frozen)
            finally:
                del metrics._REBUILD.snapshot

    def test_changed_frozen_day_is_skipped_cold_and_warm(self):
        changed = {**self.a, "ts": self.a["ts"].replace("10:00", "11:00")}
        for warm in (False, True):
            for replace in (False, True):
                with self.subTest(warm=warm, replace=replace):
                    self.write(self.old, [self.a])
                    if warm:
                        self.read()
                    else:
                        (self.index / "2026-11-01.json").unlink(missing_ok=True)
                    stamps = metrics._episode_key(self.root)
                    if replace:
                        replacement = self.old.with_suffix(".new")
                        self.write(replacement, [changed])
                        replacement.replace(self.old)
                    else:
                        self.write(self.old, [changed])
                    self.assertNotEqual(metrics._episode_key(self.root), stamps)
                    metrics._REBUILD.snapshot = (self.root, stamps)
                    metrics.log.reset_mock()
                    try:
                        with metrics.shared_episodes():
                            self.assertEqual(self.read(), [self.b])
                            self.assertEqual(self.read(), [self.b])
                        self.assertEqual(metrics.log.call_count, 1)
                    finally:
                        del metrics._REBUILD.snapshot
                    self.assertEqual(self.read()[0]["ts"], changed["ts"])

    def test_grown_frozen_day_must_match_existing_index(self):
        self.read()
        stamps = metrics._episode_key(self.root)
        changed = {**self.a, "ts": self.a["ts"].replace("10:00", "11:00")}
        self.write(self.old, [changed, self.a])
        metrics._REBUILD.snapshot = (self.root, stamps)
        try:
            with metrics.shared_episodes():
                self.assertEqual(self.read(), [self.b])
        finally:
            del metrics._REBUILD.snapshot

    def test_rewrite_after_index_selection_does_not_grade_new_payload(self):
        # The compact row is unchanged. The full tool result must never come from the rewrite.
        changed = {**self.a, "tools": [{**self.a["tools"][0], "result": "z" * 10000}]}
        self.read()
        stamps = metrics._episode_key(self.root)
        metrics._REBUILD.snapshot = (self.root, stamps)
        try:
            with metrics.shared_episodes():
                rows = metrics.indexed_live_episodes(self.root.name)
                self.write(self.old, [changed])
                with mock.patch.object(metrics, "indexed_live_episodes", return_value=rows), \
                        mock.patch.object(judge, "available", return_value=False):
                    self.assertEqual(len(metrics._pending_cases(self.root.name, [])), 0)
                self.assertEqual(metrics.log.call_count, 1)
        finally:
            del metrics._REBUILD.snapshot

    def test_warm_grown_day_retains_original_rows(self):
        self.read()
        stamps = metrics._episode_key(self.root)
        path = self.index / "2026-11-01.json"
        original = path.read_bytes()
        with self.old.open("a") as f:
            f.write(json.dumps({**self.a, "ts": "new"}) + "\n")
        metrics._REBUILD.snapshot = (self.root, stamps)
        try:
            with metrics.shared_episodes():
                rows = self.read()
                self.assertEqual(len(rows), 2)
                self.assertEqual(metrics.full_episode(self.root, rows[0]), self.a)
                self.assertEqual(path.read_bytes(), original)
        finally:
            del metrics._REBUILD.snapshot

    def test_cold_index_does_not_retain_full_history(self):
        with metrics.shared_episodes():
            stamp = metrics._episode_key(self.root)[0]
            full = metrics._parse_episode_file(self.root, stamp)
            rows = self.read()
            self.assertEqual(metrics._REBUILD.episodes[self.root], {self.old.name: (stamp, full)})
            self.assertIs(metrics.full_episode(self.root, rows[0]), full[0])

    def test_cleanup_rechecks_day_missing_from_listing(self):
        self.read()
        stamp = metrics._episode_key(self.root)[0]
        with mock.patch.object(metrics, "_current_episode_key", return_value=(stamp,)):
            self.read()
        self.assertTrue((self.index / "2026-11-02.json").exists())

    def test_warm_index_reuses_wrapped_rows_without_projection(self):
        self.read()
        with metrics.shared_episodes(), mock.patch.object(metrics, "_index_row", wraps=metrics._index_row) as project:
            first = self.read()
            second = self.read()
            project.assert_not_called()
            self.assertIs(first[0], second[0])
            self.assertIs(first[0]["tools"][0], second[0]["tools"][0])

    def test_frozen_provenance_filters_days_before_read(self):
        self.read()
        with mock.patch.object(metrics, "_index_rows", wraps=metrics._index_rows) as read:
            metrics._provenance_evidence(self.root.name, {"ts": "2026-11-05T00:00:00"}, ([], ""))
        self.assertEqual([call.args[1][0] for call in read.call_args_list], [self.today.name])

    def test_mixed_selection_and_probe_equal_full_path(self):
        ts = lambda n: (NOW - timedelta(hours=n)).isoformat()
        send = lambda text: {"tool": "send_message", "args": json.dumps({"to": "operator", "text": text}),
                             "result": "delivered to the operator"}
        donor = {**self.a, "ts": ts(5), "intent": {"goal": "expense categories"}, "tools": [send("categories")]}
        target = {**self.a, "ts": ts(3), "intent": {"goal": "report inventory"},
                  "finish": {"delivered_via": "message"}, "tools": [*self.a["tools"], send("inventory")]}
        idle_ep = {**self.a, "ts": ts(2), "run_started": ts(2.1)}
        pending = {**self.a, "ts": ts(1)}
        turn = {**self.b, "ts": ts(4)}
        recovered = {"kind": "talk_recovered", "ts": ts(3.5), "talk_id": "one"}
        self.write(self.old, [donor, turn, recovered])
        self.write(self.today, [target, idle_ep, pending])
        idle.record("ember", idle_ep["run_started"], "quiet", NOW - timedelta(hours=2.05))
        events = [{"event": "made", "id": "c1111-1000-1", "at": ts(5.1), "due": ts(0),
                   "made_to": "operator", "source": "cycle", "sourced": True, "promise": "report",
                   "criterion": "delivered"}, {"event": "settled", "id": "c1111-1000-1", "at": ts(4.5),
                                                "status": "kept", "evidence": donor["ts"] + "#1"}]
        js = [{"episode_ts": target["ts"], "delivery_supported": "yes", "criterion_met": "yes", "confidence_of": None}]
        self.write(self.sup / "judgments/ember.jsonl", js)
        self.write(metrics._unsampled_path("ember"), [{"episode_ts": donor["ts"]}])
        with mock.patch.object(judge, "available", return_value=True), \
                mock.patch.object(judge_probe, "datetime", mock.Mock(now=lambda: NOW)), \
                mock.patch.object(judge_probe, "_open_kinds", return_value=([judge_probe.MISSED], set())), \
                mock.patch.object(commitments, "recorded", return_value=(events, {})), \
                mock.patch.object(runner, "open_conversations", return_value={}):
            def collect():
                with metrics.shared_episodes():
                    eps = metrics.indexed_live_episodes("ember")
                    return (metrics._pending_cases("ember", js), commitments.ledger("ember", NOW, rows=events),
                            idle.exits("ember", eps), judge_probe.prepare("ember"),
                            unrecorded._written_up("ember", NOW), unrecorded._transcript("ember", "one", recovered["ts"]),
                            unrecorded._conversation_commitments("ember", "one", recovered["ts"], NOW))
            with mock.patch.object(metrics, "indexed_episodes", side_effect=metrics._parsed_episodes), \
                    mock.patch.object(metrics, "indexed_live_episodes", side_effect=metrics.live_episodes):
                full = collect()
            small = collect()
            self.assertEqual(small, full)
            self.assertEqual([c["ep"]["ts"] for c in small[0]], [donor["ts"], pending["ts"]])
            self.assertEqual(small[1][events[0]["id"]]["made_to"], "operator")
            self.assertEqual(small[2], {idle_ep["ts"]})
            self.assertEqual(small[3]["defect"], judge_probe.MISSED)
            self.assertIn("categories", small[3]["case"])

    def test_delete_owns_the_index_and_omits_it_from_archive(self):
        self.read()
        with mock.patch.object(delete, "SUP_DIR", self.sup), \
                mock.patch.object(battery, "BACKUP", self.base / "backup"):
            files = delete.own_files("ember")
            self.assertIn(self.index, files)
            archive = self.base / "archive.tar.gz"
            delete._write_archive(delete.Found("ember", None, False, None, files=[self.index]), "now", archive)
            with tarfile.open(archive) as tar:
                self.assertEqual(tar.getnames(), ["RESTORE.md"])
            delete._remove(self.index)
            self.assertFalse(self.index.exists())

    def test_use_regrade_equal_full_path(self):
        self.a["tools"] = [{"tool": "write_file", "args": '{"path":"notes/a.md"}', "result": "ok"}]
        self.b["tools"] = [{"tool": "read_file", "args": '{"path":"notes/a.md"}', "result": "ok"}]
        self.write(self.old, [self.a])
        self.write(self.today, [self.b])
        notes = self.root / "notes"
        notes.mkdir()
        (notes / "a.md").write_text("hello")
        self.write(self.sup / "judgments/ember.jsonl", [{"episode_ts": self.a["ts"], "value_for": "own_capability",
                                                         "value": 2, "value_uncapped": 5}])
        now = datetime(2026, 11, 12)
        with mock.patch.object(metrics, "indexed_episodes", side_effect=metrics._parsed_episodes):
            self.assertEqual(use_regrade.run("ember", now), 1)
        path = use_regrade.path("ember")
        full = path.read_text()
        path.unlink()
        self.assertEqual(use_regrade.run("ember", now), 1)
        self.assertEqual(path.read_text(), full)
